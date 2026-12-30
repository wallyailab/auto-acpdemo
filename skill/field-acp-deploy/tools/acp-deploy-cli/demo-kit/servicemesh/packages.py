"""4.4 Mesh archives. Stage separately from the aligned Core contract."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import ipaddress
import subprocess
import re
import time
import threading
import shlex
import sys

CLI = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(CLI / "demo-kit"))
import package_guard as guard
from run_progress import read, write, stage

OP = "servicemesh-operator2"
KIALI = "kiali-operator"
VERSIONS = ("4.4.1", "4.4.2", "4.5.2")


def selection(version):
    if version not in VERSIONS:
        raise ValueError("Mesh 仅支持 ACP 4.4.1、4.4.2 和 4.5.2")
    inv = guard.Inventory(version)
    result = {}
    for name in ("multus", OP, KIALI):
        tag, archive = inv.select(name, name, [])
        if name in inv.core or not archive or archive != guard.pinned(name, inv):
            raise ValueError("缺少独立包 " + name)
        result[name] = dict(version=tag, archive=archive)
    if result[OP]["version"] != "v2.2.0-r1":
        raise ValueError("需重新核对 Sail 版本")
    return result


def parallel(fn, items):
    with ThreadPoolExecutor(max_workers=len(items)) as pool:
        return dict(zip(items, pool.map(fn, items)))


def stage_packages(values, folder, publish=False):
    sys.path.insert(0, str(CLI / "package-resolver"))
    from bootstrap_packages import ssh_args
    version = values["global"]["version"]["acpVersion"]
    packages = selection(version)
    host = values["installerHost"]
    setup = host.get("setupDir") or str(Path(host.get("extractDir", "/root")) / "installer")
    ssh = ssh_args(values)
    master = str(ipaddress.IPv4Address(host["ip"]))
    worker = str(ipaddress.IPv4Address(values["global"]["nodes"]["workers"][0]["ip"]))
    worker_ssh = ssh_args(dict(values, installerHost=dict(host, ip=worker)))
    node = Path(__file__).with_name("transfer_node.py").read_text()
    helper = (CLI / "demo-kit/cloud_archive.py").read_text()
    folder = folder / "servicemesh"
    folder.mkdir(parents=True, exist_ok=True)
    inv = guard.Inventory(version)

    send_gate = threading.Barrier(len(packages), timeout=35)

    def transfer(name):
        phase = "push" if publish else "download"
        with stage(folder, phase + "." + name):
            return transfer_one(name)

    def transfer_one(name):
        item = packages[name]
        archive = item["archive"]
        receipt = folder / (name + ".json")
        cache = "/root/acp-extensions/mesh-" + version + "/" + archive
        if publish:
            if read(receipt).get("archive") != archive:
                raise ValueError("Mesh 下载回执不匹配")
            dest = str(Path(setup) / "plugins" / archive)
            receiver = shlex.join(["python3","-c",node,"receive",master,worker,cache,dest])
            with subprocess.Popen([*ssh,receiver], stdout=subprocess.PIPE, text=True) as server:
                port, pin = server.stdout.readline().split()
                sender = shlex.join(["python3","-c",node,"send",master,port,pin,cache])
                send_gate.wait()
                start = time.time()
                sent = subprocess.check_output([*worker_ssh,sender],text=True,timeout=300).split()
                write(folder / (name+".wire.json"), dict(start=float(sent[0]),end=float(sent[1]),size=int(sent[2])))
                if server.wait(timeout=180):
                    raise ValueError("Mesh 推送失败 " + name)

        else:
            url = guard.resolve([name], folder / (name + ".source.json"), inv)[name]["url"]
            guard.validate(name, archive, url, inv)
            command = f"""set -eu
umask 077
mkdir -p {Path(cache).parent}
trap 'rm -f {cache}.part' EXIT
python3 -c {shlex.quote(helper)} {shlex.quote(url)} {cache}.part
 # tar tzf {cache}.part >/dev/null
mv {cache}.part {cache}
# sha256sum {cache}
"""
            start = time.time()
            subprocess.run([*worker_ssh,command],check=True,timeout=1200)
        write(folder / (("push" if publish else "download") + "." + name + ".transfer.json"),
              dict(start=start, end=time.time(), worker=worker, installer=master))
        write(receipt, dict(**item, staged=publish, path=cache))
        print("Mesh", "STAGED" if publish else "DOWNLOADED", archive, flush=True)
        return archive

    return parallel(transfer, packages)


def catalog_ready(query, tag, package=OP):
    for attempt in range(12):
        try:
            return catalog_snapshot(query, tag, package)
        except (RuntimeError, ValueError) as exc:
            if attempt == 11 or not any(x in str(exc) for x in (
                "Operator 目录尚未就绪", "Operator 目录数据不完整",
                'doesn\'t have a resource type "packagemanifest"',
                "unable to handle the request (get packagemanifests",
                "could not find the requested resource (get packagemanifests")):
                raise
            time.sleep(5)


def catalog_snapshot(query, tag, package=OP):
    """The installer can import the bundle before OLM creates the platform catalog."""
    ns = "cpaas-system"
    catalog = query("catalogsource", "platform", "-n", ns)
    if catalog["status"]["connectionState"]["lastObservedState"] != "READY":
        raise ValueError("Operator 目录尚未就绪")
    entries = query("packagemanifest", "-n", ns)["items"]
    matches = [row["status"] for row in entries if row["metadata"]["name"] == package]
    if not matches:
        if not any(row["status"].get("catalogSource") == "platform" for row in entries):
            raise ValueError("Operator 目录数据不完整")
        return False
    status, = matches
    heads = [c["currentCSV"] for c in status["channels"] if c["name"] == "stable"]
    if (status.get("catalogSource") != "platform" or status.get("catalogSourceNamespace") != ns
            or heads != [package + "." + tag]):
        raise ValueError("Mesh Operator 目录版本或来源冲突")
    return True
