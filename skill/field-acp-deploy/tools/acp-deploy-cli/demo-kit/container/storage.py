"""ACP 4.4.2 Storage Essentials management API."""
import json
import shlex
import subprocess
import time

NS = "nativestor-system"
PACKAGES = {"localstorage":"local-storage-operator", "snapshot":"csi-snapshot-operator",
            "topolvm":"topolvm-operator"}


def enable(get, ssh, version):
    for name in PACKAGES.values():
        manifest = get("packagemanifest " + name)["status"]
        channel = "alpha" if name == "topolvm-operator" else "stable"
        if not any(c["name"] == channel and c["currentCSV"] == name+"."+version(name)
                   for c in manifest["channels"]):
            raise ValueError("存储目录版本不匹配 " + name)
    for attempt in range(5):
        sf = get("storagefoundation default")
        operators = sf["spec"].get("operators", [])
        update = list(operators)
        for name in PACKAGES:
            old = next((x for x in operators if x["name"] == name), None)
            if old and not old["enabled"]:
                raise ValueError("存储组件已显式禁用 " + name)
            if not old:
                update.append(dict(name=name, enabled=True, upgradePolicy=dict(mode="Automatic")))
        if operators != update:
            patch = dict(metadata=dict(resourceVersion=sf["metadata"]["resourceVersion"]),
                         spec=dict(operators=update))
            try:
                ssh("kubectl patch storagefoundation default --type=merge -p " + shlex.quote(json.dumps(patch)))
            except subprocess.CalledProcessError as exc:
                if exc.returncode != 1 or attempt == 4:
                    raise
                time.sleep(1)
                if get("storagefoundation default")["metadata"]["resourceVersion"] == sf["metadata"]["resourceVersion"]:
                    raise
                continue
        break
    for _ in range(120):
        sf = get("storagefoundation default")
        if ready(sf, version):
            return
        time.sleep(5)
    raise RuntimeError("StorageFoundation 未就绪，请检查订阅、InstallPlan 和目录状态")


def ready(sf, version):
    state = sf.get("status", {})
    rows = {x["name"]:x for x in state.get("operators", [])}
    return state.get("phase") == "Ready" and all(
        rows.get(key, {}).get("phase") == "Ready" and
        rows[key].get("subscription", {}).get("installedCSV") == name+"."+version(name)
        for key, name in PACKAGES.items())


def cluster(workers):
    nodes = [dict(name=ip, devices=[dict(name="/dev/vdb", type="disk")]) for ip in workers]
    return dict(apiVersion="storage.alauda.io/v1alpha1", kind="StorageCluster",
                metadata=dict(name="topolvm", namespace=NS),
                spec=dict(type="TopoLVM", topolvm=dict(
                    deviceClasses=[dict(name="hdd", nodes=nodes)],
                    managedResources=dict(storageClasses=dict(enabled=False),
                                          topoLVMCluster=dict(reconcilePolicy="CreateOnce")))))


def groups(obj, workers):
    status = obj.get("status", {})
    if status.get("phase") != "Ready" or not status.get("operand", {}).get("ready"):
        raise ValueError("StorageCluster 未就绪")
    nodes = {n["name"]:n["volumeGroup"] for c in status["topolvm"]["deviceClasses"]
             for n in c["nodes"] if n["phase"] == "Ready" and n.get("volumeGroup")
             and any(d["name"] == "/dev/vdb" and d["state"] == "Online" for d in n["devices"])}
    if set(nodes) != set(workers):
        raise ValueError("管理层磁盘或节点不匹配")
    return nodes


def console_ready(remote, workers, version):
    # Same named subscriptions queried by the 4.4 Local Storage frontend.
    command = "set -e; " + "; ".join(
        "kubectl -n " + ns + " get subscription.operators.coreos.com " + name +
        " -o jsonpath='{.status.installedCSV}'; echo"
        for ns, name in [("acp-storage", "acp-storage-operator"), (NS, "topolvm-operator")])
    command += "; kubectl get storagefoundation default -o json; echo; kubectl -n nativestor-system get storagecluster topolvm -o json"
    essentials, topo, resources = remote(command, timeout=60).split("\n", 2)
    for name, csv in [("acp-storage-operator", essentials), ("topolvm-operator", topo)]:
        if csv != name + "." + version(name):
            raise ValueError("控制台订阅版本不匹配 " + name)
    sf, offset = json.JSONDecoder().raw_decode(resources)
    if not ready(sf, version):
        raise ValueError("StorageFoundation 未就绪")
    return groups(json.loads(resources[offset:]), workers)


def wait_drivers(get, workers, attempts=45, delay=5):
    if not workers:
        raise ValueError("缺少存储 Worker")
    for attempt in range(attempts):
        missing = []
        for node in workers:
            spec = get("csinode " + node).get("spec") or {}
            drivers = spec.get("drivers") or []
            if not any(isinstance(d, dict) and d.get("name") == "topolvm.cybozu.com"
                       for d in drivers):
                missing.append(node)
        if not missing:
            return
        if attempt + 1 < attempts:
            time.sleep(delay)
    raise TimeoutError("TopoLVM CSI 未注册: " + ", ".join(missing))
