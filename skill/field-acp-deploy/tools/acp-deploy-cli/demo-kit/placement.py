"""Choose a stable Prometheus node using Kubernetes scheduling and disk data."""
import json
import re
import subprocess
import shlex
from decimal import Decimal
from run_progress import read, write


def quantity(value):
    match = re.fullmatch(r"(\d+(?:\.\d+)?)([numkKMGTPE]i?)?", str(value))
    if not match:
        raise ValueError("不支持的资源单位")
    unit = match[2] or ""
    if unit in ("n", "u", "m", ""):
        return Decimal(match[1]) * Decimal(10) ** {"n":-9, "u":-6, "m":-3, "":0}[unit]
    return Decimal(match[1]) * (1024 if unit.endswith("i") else 1000) ** ("KMGTPE".index(unit[0].upper())+1)


def requested(pod, key):
    spec = pod["spec"]
    def amount(c):
        return quantity(c.get("resources", {}).get("requests", {}).get(key, 0))
    regular = sum(map(amount, spec.get("containers", [])))
    init = max(map(amount, spec.get("initContainers", [])), default=0)
    return max(regular, init) + quantity(spec.get("overhead", {}).get(key, 0))


def choose(rows, nodes, pods, policy, free, pinned=None):
    options = policy["placement"]
    storage = policy["storage"]
    if storage["capacityGiB"] < 30 or storage["reservedGiB"] < 0:
        raise ValueError("Prometheus 容量至少 30 GiB，预留不能为负")
    candidates = []
    for row in rows:
        name, ip = row["instanceName"], row["privateIP"]
        if not name.startswith("global-worker") or (pinned and pinned != ip):
            continue
        preferred = options["preferredNode"] in (ip, name)
        if not pinned and not preferred and not options["allowFallback"]:
            continue
        node = nodes.get(ip)
        if not node or node["spec"].get("unschedulable") or node["metadata"].get("deletionTimestamp"):
            continue
        if any(t["effect"] in ("NoSchedule", "NoExecute") for t in node["spec"].get("taints", [])):
            continue
        conditions = {c["type"]: c["status"] for c in node["status"]["conditions"]}
        if conditions.get("Ready") != "True" or any(conditions.get(k) == "True" for k in ("DiskPressure","MemoryPressure","PIDPressure")):
            continue
        used = [p for p in pods if p["spec"].get("nodeName") == ip and
                p.get("status", {}).get("phase") not in ("Succeeded", "Failed")]
        def available(key):
            return quantity(node["status"]["allocatable"][key]) - sum(requested(p, key) for p in used)
        cpu, mem = available("cpu"), available("memory")
        if cpu < quantity(options["minCPU"]) or mem < quantity(options["minMemory"]):
            continue
        try:
            disk = free(ip)
        except (OSError, ValueError, subprocess.SubprocessError):
            continue
        if disk >= storage["capacityGiB"] + storage["reservedGiB"]:
            candidates.append((preferred, cpu, mem, disk, ip))
    if not candidates:
        raise ValueError("Prometheus 无合格节点，检查固定落点、调度限制、可分配资源及磁盘")
    return max(candidates)[-1]


def placement(rows, policy, folder, ssh, installed=False):
    path = folder / "prometheus-node.json"
    previous = read(path)
    pods = json.loads(ssh("kubectl get pods -A -o json"))["items"]
    live = [p["spec"].get("nodeName") for p in pods if p["metadata"]["namespace"] == "cpaas-system"
            and p["metadata"]["name"] == "prometheus-kube-prometheus-0-0"]
    ip = previous.get("ip")
    workers = {r["privateIP"]: r for r in rows if r["instanceName"].startswith("global-worker")}
    storage = policy["storage"]
    if not storage["path"].startswith("/") or storage["capacityGiB"] < 30:
        raise ValueError("Prometheus 存储配置错误")
    if previous and (ip not in workers or previous["instanceID"] != workers[ip]["instanceID"] or previous["storage"] != storage):
        raise ValueError("Prometheus 固定节点或存储策略发生变化")
    if live:
        if live[0] not in workers or ip and ip != live[0]:
            raise ValueError("Prometheus 实际落点与台账不一致或未调度")
        ip = live[0]
    elif installed and not ip:
        raise ValueError("既有 Prometheus 尚未确认落点，禁止迁移")
    elif not installed:
        nodes = {n["metadata"]["name"]: n for n in json.loads(ssh("kubectl get nodes -o json"))["items"]}
        def free(node):
            cmd = 'p=' + shlex.quote(storage["path"]) + '; while ! test -d "$p"; do p=$(dirname "$p"); done; df -Pk "$p" | awk \'END {print $4}\''
            return int(ssh(cmd, ip=node)) / 1024**2
        ip = choose(rows, nodes, pods, policy, free, ip)
    options = policy["placement"]
    if not options["allowFallback"] and options["preferredNode"] not in (ip, workers[ip]["instanceName"]):
        raise ValueError("Prometheus 既有落点与固定节点不符，禁止自动迁移")
    write(path, dict(ip=ip, instanceID=workers[ip]["instanceID"], storage=storage))
    return ip
