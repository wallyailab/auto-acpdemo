import base64, json, os, shlex, subprocess, sys, yaml
from pathlib import Path
os.umask(0o077)
out=Path(__file__).resolve().parent
base=out.parents[1]/'skill/field-acp-deploy/tools/acp-deploy-cli'
sys.path.insert(0,str(base/'workload-cluster'))
import workload_cluster as wc
job=base/'global-orchestrator/jobs'/"__RUN__"
def read(p):return yaml.safe_load(p.read_text())
def command(args,env=None):
    subprocess.run(args,check=True,cwd=base,env=env)
def main():
    name,step=sys.argv[1:]
    if step not in ['stage','push','apply','wait','verify','all','dry-run']:raise ValueError(step)
    path=out/f'values-{name}.yaml'
    values=read(path)
    g=read(job/f'global-values-__RUN__.yaml')
    ip=g['installerHost']['ip']
    if ip!=values['global']['host']['ip']:raise ValueError('Wrong target')
    item=(values['extensions']['operators']+values['extensions']['plugins'])[0]
    if step == "apply" and item.get("namespace") == "olm-recommended":
        target = values["targetClusters"][0]["host"]["ip"]
        args = ["ssh","-o","BatchMode=yes","-i",str(Path.home()/".ssh/id_rsa"),"root@"+target,
                "kubectl get packagemanifest "+name+" -o json"]
        import time
        for _ in range(60):
            proc=subprocess.run(args,stdout=subprocess.PIPE)
            if proc.returncode == 0:
                status=json.loads(proc.stdout)["status"]
                channel=next((c for c in status["channels"] if c["name"]==item["channel"]),{})
                suggested=channel.get("currentCSVDesc",{}).get("annotations",{}).get("operatorframework.io/suggested-namespace")
                if suggested:
                    item["namespace"]=suggested
                    path.write_text(yaml.safe_dump(values))
                    break
            time.sleep(5)
        else:raise RuntimeError(name+" 无法确认 OperatorHub 推荐安装命名空间")
    archive=Path(item['packagePath']).name
    if name!=item['name']:raise ValueError(name)
    if not item.get("push",{}).get("enabled",True):
        if step not in ("apply","wait","verify","dry-run"):raise ValueError("Core 不单独上传")
    elif archive not in json.loads((out/'package-paths.json').read_text()):raise ValueError(name)
    if step=='stage':
        url=json.loads((out/'package-paths.json').read_text())[archive][1]
        if not url.startswith('https://packages.invalid/'):raise ValueError('Unexpected source')
        cmd=f"""set -eu
mkdir -p /root/acp-extensions
cd /root/acp-extensions
test "$(df -P / | awk 'NR==2{{print $4}}')" -gt 8200000
f={shlex.quote(archive)}
if ! test -s "$f"; then
 curl --fail --silent --show-error -L --retry 2 --max-time 900 {shlex.quote(url)} -o "$f.part"
 tar tzf "$f.part" >/dev/null
 mv "$f.part" "$f"
fi
sha256sum "$f"
df -h /
"""
        subprocess.run(['ssh','-o','BatchMode=yes','-o','IdentitiesOnly=yes','-o','UserKnownHostsFile='+str(out/'hosts'),'-i',str(Path.home()/'.ssh/id_rsa'),'root@'+ip,'bash -s'],input=cmd,text=True,check=True)
        return
    env=os.environ.copy()
    if step in ('push','all'):
        w=read(job/f'workload-values-__RUN__.yaml')
        reg=wc.registry_secret_data(w,60)
        for key in ['username','password']:
            env['ACP_PLATFORM_'+key.upper()]=g['global']['admin'][key]
            env['ACP_REGISTRY_'+key.upper()]=base64.b64decode(reg['registry'+key.title()]).decode()
    command([sys.executable,'-u','cluster-extensions/cluster_extensions.py','--values',str(path),'--step',step,'--yes'],env)
if __name__=='__main__':main()
