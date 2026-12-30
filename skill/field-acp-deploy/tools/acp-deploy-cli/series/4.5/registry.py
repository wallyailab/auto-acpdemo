"""Run on the controller. Credentials are transferred only through SSH stdin."""
import ipaddress
import json
from pathlib import Path
import secrets
import shlex
import subprocess
import sys
import yaml

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / 'package-resolver'))
from bootstrap_packages import ssh_args

INSTALL = """set -eu
umask 077
mkdir -p /root/acp45
cd /root/acp45
mountpoint -q /cpaas/registry
if ! systemctl is-active --quiet mirror-registry; then
  curl -fsSL --retry 3 --max-time 600 'https://packages.invalid/example-bucket/mirror-registry/release/x86_64/mirror-registry-v3.1.4-0.x86_64.tar.gz?download=1' -o mirror.tgz
  echo 'a30504b7e5c4827730547b175a7cb93bfaf31fc3c1fb7b178bde1d1fdc6e48e1  mirror.tgz' | sha256sum -c -
  tar xzf mirror.tgz
  cd mirror-registry-v3.1.4-0.x86_64
  ./mirror-registry install --auth-file /root/acp45/auth --data-dir /cpaas/registry/data
fi
systemctl is-active mirror-registry
"""
CHECK = """set -eu
cd /root/acp45
curl --retry 5 --retry-connrefused -kfsS -u "$(head -1 auth):$(tail -1 auth)" https://localhost/v2/_catalog
"""
SPACE = "df -Pk / /cpaas/registry | awk 'NR>1 {print $4}'"

def run(cmd, script, timeout=1800):
    return subprocess.check_output(cmd + ['bash -se'], input=script, text=True, timeout=timeout)

def deploy(values):
    host = values['installerHost']
    mirror = host['mirror']
    address = str(ipaddress.IPv4Address(mirror['privateIP']))
    ledger = Path(values['paths']['instanceStateFile'])
    nodes = json.loads(ledger.read_text())['instances']
    matches = [n for n in nodes if n.get('groupKey') == 'global-registry']
    if (len(matches) != 1 or matches[0]['instanceID'] != mirror['instanceID']
            or matches[0]['privateIP'] != address or host['ip'] == address
            or [n['privateIP'] for n in nodes if n.get('groupKey') == 'global-master'] != [host['ip']]
            or values['global']['version']['acpVersion'] not in ('4.5.1', '4.5.2')):
        raise ValueError('Registry 或 Master 与本次任务不匹配')
    master = ssh_args(values)
    registry = ssh_args(dict(values, installerHost=dict(host, ip=address)))
    key = ledger.parent / 'registry-password'
    if not key.exists():
        with key.open('x') as out:
            key.chmod(0o600)
            out.write(secrets.token_hex(24))
    password = key.read_text().strip()
    if len(password) != 48 or not password.isalnum():
        raise ValueError('仓库凭据文件异常')
    print('Checking dedicated registry disk', flush=True)
    run(registry, "python3 - <<'PYDISK'\n" + (HERE/'disk.py').read_text() + "\nPYDISK\n")
    run(registry, f"umask 077; mkdir -p /root/acp45; printf '%s\\n' acp {password} > /root/acp45/auth\n")
    print(run(registry, INSTALL), flush=True)
    json.loads(run(registry, CHECK))['repositories']
    run(master, f"""umask 077
mkdir -p /root/acp45
cd /root/acp45
echo 'address={address} user=acp password={password}' > access
cat > setup.sh <<'SCRIPT'
{(HERE/'setup.sh').read_text()}
SCRIPT
""")
    directory = shlex.quote(host.get('setupDir') or '/root/installer')
    for mode in ['all','necessary']:
        print('Uploading', mode, flush=True)
        script = f'cd {directory}\nsource /root/acp45/access\nbash res/upload.sh {mode} "$address" "$user" "$password"\n'
        with subprocess.Popen(master + ['bash -se'], stdin=subprocess.PIPE, text=True,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as proc:
            proc.stdin.write(script)
            proc.stdin.close()
            try:
                while True:
                    free = [int(x)//1024 for x in (run(registry, SPACE, 40) + run(master,"df -Pk / | awk 'NR==2 {print $4}'",40)).split()]
                    print('Free MiB (Registry root, data, Master root)', free, flush=True)
                    if len(free) != 3 or min(free) < 4096:
                        raise RuntimeError('可用空间低于 4 GiB，停止上传')
                    try:
                        if proc.wait(30):
                            raise RuntimeError('upload.sh failed: '+mode)
                        break
                    except subprocess.TimeoutExpired:
                        pass
            finally:
                if proc.poll() is None:
                    proc.terminate()
    repos = json.loads(run(registry, CHECK))['repositories']
    if not repos:
        raise RuntimeError('Registry catalog empty after upload')
    print('Registry repositories:', len(repos))

if __name__ == '__main__':
    deploy(yaml.safe_load(Path(sys.argv[1]).read_text()))
