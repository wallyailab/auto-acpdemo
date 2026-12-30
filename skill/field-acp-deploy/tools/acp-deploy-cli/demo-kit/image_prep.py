"""Prepare immutable amd64 demo images before creating consumers."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import hashlib
import ipaddress
import os
import re
import subprocess as sp
import json
import tarfile
import time

WEB = {
    "docker.io/library/busybox:1.36.1": "sha256:b7f3d86d6e84fc17718c48bcde1450807faa2d56704205c697b4bd5df7b9e29f",
    "docker.io/library/nginx:1.27-alpine": "sha256:62223d644fa234c3a1cc785ee14242ec47a77364226f1c811d2f669f96dc2ac8",
}



KIT = Path(__file__).resolve().parent
BUNDLE = KIT / "offline"
def catalog():
    return dict(WEB)


def check_oci(path, target, digest):
    with tarfile.open(path, "r:") as archive:
        def read(name):
            f=archive.getmember(name)
            if not f.isfile():
                raise ValueError(name)
            return archive.extractfile(f).read()
        def blob(desc):
            key=desc["digest"]
            if not re.fullmatch(r"sha256:[0-9a-f]{64}",key):
                raise ValueError(key)
            data=read("blobs/"+key.replace(":","/"))
            if len(data)!=desc["size"] or hashlib.sha256(data).hexdigest()!=key[7:]:
                raise ValueError("OCI 内容校验失败 "+target)
            return data
        if json.loads(read("oci-layout"))["imageLayoutVersion"]!="1.0.0":
            raise ValueError(target)
        desc,=json.loads(read("index.json"))["manifests"]
        if desc["digest"]!=digest or desc["annotations"]["io.containerd.image.name"]!=target:
            raise ValueError("OCI 标签或摘要不符 "+target)
        manifest=json.loads(blob(desc))
        config=json.loads(blob(manifest["config"]))
        if (config["os"],config["architecture"])!=("linux","amd64") or not manifest["layers"]:
            raise ValueError("镜像架构或层不符 "+target)
        for layer in manifest["layers"]:
            blob(layer)


def payload(target, digest, diagnostic=False):
    if target in WEB and WEB[target]==digest:
        expected=json.loads((KIT/"offline-lock.json").read_text())[target]
        path=BUNDLE/(digest[7:]+".tar")
    else:
        raise ValueError("清单外镜像或摘要不匹配")
    if not path.is_file() or path.is_symlink():
        raise RuntimeError("离线包缺失 " + target)
    data = path.read_bytes()
    if diagnostic and hashlib.sha256(data).hexdigest() != expected:
        raise RuntimeError("离线包校验失败 " + target)
    if diagnostic: check_oci(path,target,digest)
    return data


def preflight():
    for target, digest in catalog().items():
        payload(target, digest, diagnostic=True)
    print("2 个 Demo 业务镜像完整，SHA256 校验通过", flush=True)


def remote(node, cmd, data=None):
    return sp.check_output(
        ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=12",
         "-o", "StrictHostKeyChecking=accept-new", "-i", os.path.expanduser("~/.ssh/id_rsa"),
         "root@" + str(ipaddress.ip_address(node)), cmd],
        input=data, timeout=420, stderr=sp.PIPE)


def prepare(nodes, images):
    for target, digest in images.items():
        data = payload(target, digest)
        # checksum = hashlib.sha256(data).hexdigest()
        command = f"""
set -eu
command -v ctr >/dev/null && command -v crictl >/dev/null || exit 43
matches() {{
  ctr -n k8s.io images ls | awk -v n={target} -v d={digest} '$1==n && $3==d {{ok=1}} END {{exit !ok}}'
}}
if matches && crictl inspecti {target} >/dev/null; then exit 0; fi
if ctr -n k8s.io images ls -q | grep -Fxq {target} && ! matches; then exit 42; fi
exit 41
"""
        install = f"""
set -eu
file=$(mktemp)
trap 'rm -f "$file"' EXIT
cat > "$file"
# SSL/SSH transport, ctr reports import failure.
ctr -n k8s.io images import --platform linux/amd64 "$file"
"""

        def attempt(node):
            try:
                remote(node, command)
                return
            except sp.CalledProcessError as exc:
                if exc.returncode == 255:
                    raise
                if exc.returncode != 41:
                    reason = {42:"已有标签摘要冲突",43:"节点缺少已有的 ctr 或 crictl"}.get(exc.returncode,"节点检查失败")
                    raise RuntimeError(f"{node} {target} {reason}") from exc
            try:
                remote(node, install, data)
            except sp.CalledProcessError as exc:
                if exc.returncode == 255:
                    raise
                raise RuntimeError(f"{node} {target} 导入或摘要验收失败") from exc

        def distribute(node):
            for retry in (False, True):
                try:
                    # Always probe again. A lost response may follow a successful import.
                    return attempt(node)
                except (sp.TimeoutExpired, sp.CalledProcessError) as exc:
                    if retry:
                        raise RuntimeError(f"{node} {target} SSH 重试失败，请检查网络并恢复原任务") from exc
                    print(f"{node} {target} SSH 中断，10 秒后重新核对摘要", flush=True)
                    time.sleep(10)

        with ThreadPoolExecutor(4) as pool:
            list(pool.map(distribute, nodes))
        print(target, "节点镜像已准备", flush=True)


if __name__ == "__main__":
    from demo_resources import ensure
    ensure(profile="web")
    preflight()
