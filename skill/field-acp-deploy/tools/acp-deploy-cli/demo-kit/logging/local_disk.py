"""Dedicated local PV pool for the four claims in ck-single. No CSI or disk initialization."""
import ipaddress
from contextlib import nullcontext

from placement import choose, placement_lock
from run_progress import read, write

CLASS = "acp-log-local"
ROOT = "/cpaas/logging"
OWNER = "acp.demo/log-cluster"
SIZES = ("KEEPER_STORAGE_SIZE", "KAFKA_STORAGE_SIZE", "KAFKA_CONTROLLER_STORAGE_SIZE", "CK_STORAGE_SIZE")


def resources(uid, hostname, cfg):
    labels = {OWNER: uid}
    sc = dict(apiVersion="storage.k8s.io/v1", kind="StorageClass",
              metadata=dict(name=CLASS, labels=labels), provisioner="kubernetes.io/no-provisioner",
              volumeBindingMode="WaitForFirstConsumer", reclaimPolicy="Retain")
    affinity = dict(required=dict(nodeSelectorTerms=[dict(matchExpressions=[
        dict(key="kubernetes.io/hostname", operator="In", values=[hostname])])]))
    volumes = []
    for i, key in enumerate(SIZES):
        volumes.append(dict(apiVersion="v1", kind="PersistentVolume",
                            metadata=dict(name=f"{CLASS}-{i}", labels=labels),
                            spec=dict(capacity=dict(storage=cfg[key]), accessModes=["ReadWriteOnce"],
                                      volumeMode="Filesystem", storageClassName=CLASS,
                                      persistentVolumeReclaimPolicy="Retain",
                                      local=dict(path=f"{ROOT}/{uid}/vol-{i}"), nodeAffinity=affinity)))
    return [sc, *volumes]


def missing(desired, classes, volumes):
    existing = {x["metadata"]["name"]: x for x in [*classes, *volumes]}
    names = {x["metadata"]["name"] for x in desired[1:]}
    for vol in volumes:
        if vol["spec"].get("storageClassName") == CLASS and vol["metadata"]["name"] not in names:
            raise ValueError("日志存储类中存在非本次管理的 PV")
    todo = []
    for obj in desired:
        name = obj["metadata"]["name"]
        live = existing.get(name)
        if not live:
            todo.append(obj)
            continue
        meta = live["metadata"]
        if (meta.get("labels", {}).get(OWNER) != obj["metadata"]["labels"][OWNER]
                or meta.get("deletionTimestamp") or live["kind"] != obj["kind"]):
            raise ValueError("本地卷资源归属不符 " + name)
        if obj["kind"] == "StorageClass":
            if (any(live.get(k) != obj[k] for k in ("provisioner", "volumeBindingMode", "reclaimPolicy"))
                    or any(k.endswith("/is-default-class") and v == "true"
                           for k, v in meta.get("annotations", {}).items())):
                raise ValueError("日志存储类配置冲突")
        else:
            spec = live["spec"]
            if (any(spec.get(k) != v for k, v in obj["spec"].items())
                    or live.get("status", {}).get("phase") not in ("Available", "Bound", "Pending")
                    or spec.get("claimRef", {}).get("namespace", "cpaas-system") != "cpaas-system"):
                raise ValueError("本地 PV 状态或配置冲突 " + name)
    return todo


def prepare(cfg, uid, folder, rows, get, ssh, create, apply):
    allowed = {str(ipaddress.IPv4Address(row["privateIP"])) for row in rows}
    nodes = {}
    for node in get("nodes")["items"]:
        for address in node["status"]["addresses"]:
            if address["type"] == "InternalIP" and address["address"] in allowed:
                nodes[address["address"]] = node
    pods = get("pods", "-A")["items"]
    # The scheduler records node names, while ACP inventory identifies machines by IP.
    name_to_ip = {n["metadata"]["name"]: ip for ip, n in nodes.items()}
    for pod in pods:
        name = pod["spec"].get("nodeName")
        if name in name_to_ip:
            pod["spec"]["nodeName"] = name_to_ip[name]
    monitoring = {p["spec"].get("nodeName") for p in pods if
                  p["metadata"]["name"] == "prometheus-kube-prometheus-0-0"
                  and p["metadata"]["namespace"] == "cpaas-system"}
    policy = dict(placement=dict(preferredNode="global-worker-03", allowFallback=True,
                                 minCPU="1500m", minMemory="5Gi"),
                  storage=dict(capacityGiB=sum(int(cfg[k][:-2]) for k in SIZES), reservedGiB=8))
    path = folder / "logging-node.json"

    def free(ip):
        result = ssh(ip, 'p=/cpaas/logging; while ! test -d "$p"; do p=$(dirname "$p"); done; '
                         'df -Pk "$p" | awk \'END {print $4}\'')
        return int(result) / 1024**2

    with placement_lock(folder) if apply else nullcontext():
        prior = read(path)
        monitoring.add(read(folder / "prometheus-node.json").get("ip"))
        candidates = [r for r in rows if r["privateIP"] not in monitoring or len(rows) == 1]
        if prior:
            # Existing logs occupy space and CPU already. Never move them on a retry.
            ip = prior["ip"]
        else:
            ip = choose(candidates, nodes, pods, policy, free, component="日志")
        matches = [r for r in candidates if r["privateIP"] == ip]
        if len(matches) != 1 or ip not in nodes:
            raise ValueError("日志节点不在当前 Worker 台账内或与 Prometheus 冲突")
        host = matches[0]
        hostname = nodes[ip]["metadata"]["labels"]["kubernetes.io/hostname"]
        record = dict(ip=ip, instanceID=host["instanceID"], uid=uid, hostname=hostname,
                      nodeUID=nodes[ip]["metadata"]["uid"],
                      sizes=[cfg[k] for k in SIZES])
        if prior and prior != record:
            raise ValueError("日志节点或容量与原记录不符，禁止迁移")
        desired = resources(uid, hostname, cfg)
        todo = missing(desired, get("storageclass")["items"], get("pv")["items"])
        if prior and free(ip) < policy["storage"]["reservedGiB"]:
            raise ValueError("原日志节点剩余空间不足 8 GiB，停止重试")
        print(f"日志本地卷 {ip} {ROOT}/{uid}", flush=True)
        if not apply:
            return
        write(path, record)

    # A root-only parent isolates writable mount roots from other users on the host.
    # Never re-create a lost directory for an existing PV.
    new_dirs = [v["spec"]["local"]["path"] for v in todo if v["kind"] == "PersistentVolume"]
    paths = [v["spec"]["local"]["path"] for v in desired[1:]]
    script = f"""set -eu
umask 077
test ! -L /cpaas
test -d /cpaas || mkdir -m 0755 /cpaas
for d in {ROOT} {ROOT}/{uid}; do
  test ! -L "$d"
  test -d "$d" || mkdir "$d"
done
test "$(stat -c '%u:%a' {ROOT}/{uid})" = 0:700
"""
    for d in paths:
        script += f'test ! -L {d}\n'
        if d in new_dirs:
            script += f'test -d {d} || mkdir -m 0777 {d}\ntest -z "$(ls -A {d})"\n'
        else:
            script += f'test -d {d}\n'
    ssh(ip, script)
    for obj in todo:
        create(obj)


def verify(get, uid):
    items = [v for v in get("pv")["items"] if v["spec"].get("storageClassName") == CLASS]
    if len(items) != 4 or any(
        v["metadata"].get("labels", {}).get(OWNER) != uid or v["status"]["phase"] != "Bound"
        or v["spec"]["claimRef"]["namespace"] != "cpaas-system" for v in items
    ):
        raise ValueError("日志的四个本地卷尚未全部绑定到 cpaas-system")
