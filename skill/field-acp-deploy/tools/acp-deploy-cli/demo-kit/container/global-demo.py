"""Install selected ACP 4.4.x Global demo dependencies and verify live resources."""

import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import package_guard as guard
from package_guard import NETWORK, STORAGE
from functools import partial
import json, os, sys, subprocess as sp, yaml, shlex, time, ipaddress, re
from pathlib import Path

os.umask(0o077)
kit = Path(__file__).resolve().parents[1]
base = kit.parent
os.chdir(base)
run, step = sys.argv[1:3]
if not re.fullmatch("[a-z0-9-]+", run):
    raise ValueError(run)
job = base / "global-orchestrator/jobs" / run
out = base / "submissions" / run / "dependencies"
out.mkdir(parents=True, exist_ok=True)


def read(p):
    return yaml.safe_load(p.read_text())


def require(ok, msg):
    if not ok:
        raise ValueError(msg)


inventory = guard.demo_inventory(read(job / "spec.yaml")["acpVersion"])
policy45 = None
if inventory.version.startswith("4.5."):
    policy45 = read(inventory.prometheus_template.parent / "demo.yaml")
    (registry_host,) = [r["privateIP"] for r in read(job / "instances-state.json")["instances"]
                        if r["groupKey"] == "global-registry"]
    if step not in ("reserve", "allocate", "prefetch"):
        conf = read(job / f"global-values-{run}.yaml")["global"]["registry"]
        require(conf["domain"] == registry_host and policy45["registry"] == "external", "外部仓库与任务不符")
resolve = partial(guard.resolve, inventory=inventory)
expected_version = partial(guard.expected_version, inventory=inventory)
package_actions = partial(guard.package_actions, inventory=inventory)
rows = read(job / "instances-state.json")["instances"]
(master,) = [
    r["privateIP"] for r in rows if r["instanceName"].startswith("global-master")
]
workers = [
    r["privateIP"] for r in rows if r["instanceName"].startswith("global-worker")
]


def ssh(cmd, data=None, ip=master):
    return sp.check_output(
        [
            "ssh",
            "-o",
            "BatchMode=yes",
            "-o",
            "StrictHostKeyChecking=accept-new",
            "-o",
            "ConnectTimeout=15",
            "-i",
            os.path.expanduser("~/.ssh/id_rsa"),
            "root@" + str(ipaddress.ip_address(ip)),
            cmd,
        ],
        input=data,
        text=True,
        timeout=960,
    ).strip()


def call(*a, **kw):
    sp.run([sys.executable, *a], check=True, **kw)


from batches import parallel, transport
from transfer import slot
transport(out.parent)
from run_progress import stage, write
from placement import placement
from reconcile import reserve_once
from threading import Lock


def download(archive, url):
    ssh(
        f"""set -eu; mkdir -p /root/acp-extensions; cd /root/acp-extensions; exec 9>{archive}.lock; flock -w 60 9
  if ! test -s {archive}; then curl -fsSL --retry 2 --max-time 850 {shlex.quote(url)} -o {archive}.part; mv {archive}.part {archive}; fi"""
    )


if step == "prefetch":
    def images():
        from batches import web_inputs
        from image_prep import preflight
        web_inputs(out.parent)
        # preflight()

    def packages():
        names = [n for n in STORAGE + ["prometheus", "gatewayapi-plugin"] if n not in inventory.core]
        entries = resolve(names, out / "internal-packages.json")
        for attempt in range(30):
            try:
                ssh("true")
                break
            except sp.CalledProcessError:
                if attempt == 29:
                    raise
                time.sleep(6)
        def prepare(name):
            with slot(out, name, "prepare", 4):
                download(entries[name]["archive"], entries[name]["url"])
        parallel([lambda n=n: prepare(n) for n in names])

    def timed(key, task):
        with stage(out.parent, key):
            task()
    parallel([lambda: timed("web-images", images), lambda: timed("extension-packages", packages)])
    sys.exit(0)

envfile = out.parent / "env.yaml"
storage_only = os.environ.get("ACP_JAVA_STORAGE_ONLY") == "1" and step in ("operators","disks","storage","default")
ns = "istio-system" if step == "operators" and sys.argv[3:] == ["prometheus"] else "acp-java" if storage_only else ("acp-demo-workloads" if step in ("reserve","allocate") else read(envfile)["acp"]["namespace"])
require(re.fullmatch("[a-z0-9-]+", ns), "namespace")
require(
    step
    in "reserve operators disks network lb gateway storage default pvc verify-storage persistence verify-network verify-hpa metrics hpa deploy havip allocate".split(),
    "unknown stage",
)
if step == "reserve":
    (net,) = {(r["regionID"], r["vpcID"], *r["subnetIDList"]) for r in rows}
    region, vpc, subnet = net
    def request(stream):
        call("service-exposure/service_exposure.py", "reserve", "--region-id", region,
             "--vpc-id", vpc, "--subnet-id", subnet, "--description", "ACP " + run + " MetalLB", stdout=stream)
    sys.path.insert(0, str(base / "instance-manager"))
    import ctyun_instance_manager as cloud

    client = cloud.CtyunRelayClient(cloud.DEFAULT_ENDPOINT, *cloud.load_credentials())
    active = [
        h
        for h in read(job / "instances-state.json").get("havips", [])
        if h.get("purpose") == "demo-metallb"
        and h.get("runId") == run
        and h.get("lifecycle") in ("created", "bound")
    ]
    def validate(r):
        if active:
            (h,) = active
            require(
                h["creatorCredentialFingerprint"]
                == cloud.credential_fingerprint(cloud.load_credentials()[0]),
                "cloud account mismatch",
            )
            actual = cloud.havip_summary(client.havip_show(region, h["havipID"]))
            require(
                (actual["ipv4"], actual["vpcID"], actual["subnetID"])
                == (r["ip"], vpc, subnet),
                "HAVIP mismatch",
            )
            if h["lifecycle"] == "bound":
                require(
                    {b["portID"] for b in actual["bindPorts"]}
                    == {x["networkCardID"] for x in rows if x["privateIP"] in workers[:2]},
                    "HAVIP bindings changed",
                )
            print("Verified cloud HAVIP", actual["ipv4"], len(actual["bindPorts"]))
            return
        check = cloud.validate_havip_ip_lease(
            client.ip_list(),
            ip_address=r["ip"],
            vip_type="v4",
            region_id=region,
            vpc_id=vpc,
            subnet_id=subnet,
        )
        print(check)
    reserve_once(out, net, dict(run=run, account=cloud.credential_fingerprint(cloud.load_credentials()[0])), request, validate, client.ip_list)
if step == "operators":
    requested = sys.argv[3:] or STORAGE + NETWORK + ["prometheus"]
    unsupported = set(requested) - set(STORAGE + NETWORK + ["prometheus"])
    require(not unsupported, "新增插件请通过 cluster-extensions 的对应模板部署 " + ", ".join(sorted(unsupported)))
    if "topolvm-operator" in requested:
        requested = STORAGE + [n for n in requested if n not in STORAGE]
    if "metallb" in requested:
        requested = [n for n in requested if n != "metallb-operator"]
        requested.insert(requested.index("metallb"), "metallb-operator")
    product, modules, csvs = guard.read_inventory(lambda: json.loads(ssh(guard.inventory_command())), requested)
    actions = package_actions(requested, product, modules["items"], csvs["items"])
    group = requested[0]
    (out / (group + "-actions.json")).write_text(json.dumps(actions, indent=2))
    uploads = [n for n in requested if actions[n] == "upload"]
    cache = out / "internal-packages.json"
    source = out / (group + "-packages.json")
    if cache.exists():
        source.write_bytes(cache.read_bytes())
    packages = resolve(uploads, source) if uploads else {}
    def prepare_extension(name):
        if actions[name] == "installed" or name == "metallb-operator":
            print(name, actions[name], flush=True)
            return None
        if name == "metallb" and actions[name] == "catalog":
            module = json.loads(ssh("kubectl get moduleplugin metallb -o json"))
            require(any(c["version"] == expected_version(name)
                        for app in module["spec"]["appReleases"] for c in app["chartVersions"]),
                    "Core 缺少匹配的 MetalLB 插件，请核对平台安装状态")
        upload = actions[name] == "upload"
        archive = packages[name]["archive"] if upload else ""
        t = kit / "templates" / ("values-" + name + ".yaml")
        if not t.exists():
            t = kit / "templates/values-envoy-gateway-operator.yaml"
        raw = (
            t.read_text()
            .replace("__RUN__", run)
            .replace("__OUT__", str(out))
            .replace("__GLOBAL__", master)
            .replace("__MASTER__", master)
        )
        if name in STORAGE:
            target = "acp-storage" if name == "acp-storage-operator" else "nativestor-system"
            raw = raw.replace("envoy-gateway-operator", name).replace("envoy-gateway-system", target)
        v = yaml.safe_load(raw)
        v["acpVersion"] = inventory.version
        if policy45:
            v["registry"]["address"] = registry_host
        if name in STORAGE:
            v["extensions"]["operators"][0].update(
                channel="alpha" if name == "topolvm-operator" else "stable", source="platform")
        if name == "topolvm-operator":
            # The controller needs the Storage CR. Verify pods after creating it.
            v["extensions"]["operators"][0]["verifyPods"]["enabled"] = False
        v["targetClusters"] = []
        plugin = name in ("gatewayapi-plugin", "metallb", "prometheus")
        if plugin:
            v["extensions"] = {
                "operators": [],
                "plugins": [
                    dict(
                        name=name,
                        version=expected_version(name),
                        package=dict(appID=name, appVersion=""),
                        moduleInfoName="global-" + name,
                        annotations={"cpaas.io/module-name": name},
                        config={},
                        valuesOverride={},
                        push={"enabled": True},
                        wait={"enabled": True},
                    )
                ],
            }
            v["output"] = {
                k: x.replace("envoy-gateway-operator", name) for k, x in v["output"].items()
            }
            v["run"]["name"] = name + "-" + run
        if name == "prometheus":
            cfg = read(inventory.prometheus_template)
            storage = cfg["storage"]
            policy = read(inventory.prometheus_template.parent / "demo.yaml")["prometheus"]
            storage.update(capacity=policy["storage"]["capacityGiB"], path=policy["storage"]["path"],
                           nodes=[placement(rows, policy, out, ssh)])
            v["extensions"]["plugins"][0]["config"] = cfg
        op = (v["extensions"]["operators"] + v["extensions"]["plugins"])[0]
        op.update(targetCluster="global", packagePath="/root/acp-extensions/" + archive if upload else "")
        if name in STORAGE:
            op.update(subscriptionName=name, installPlanApproval="Manual", targetNamespaces="")
        op["push"]["enabled"] = upload
        v.setdefault("run",{})["pollIntervalSeconds"]=5
        if upload:
            wd="/root/acp-extensions/"+run+"/"+name
            ssh("mkdir -p "+shlex.quote(wd))
            v["violet"]["workingDirectory"]=wd
        path = out / ("values-" + name + ".yaml")
        path.write_text(yaml.safe_dump(v))
        if not upload:
            return name, plugin, path, os.environ.copy(), op
        url = packages[name]["url"]
        print("stage", name, flush=True)
        with slot(out,name,"prepare",4):
            download(archive, url)
        env = os.environ.copy()
        import base64

        reg = None if policy45 else json.loads(
            ssh("kubectl get secret registry-admin -n cpaas-system -o json")
        )["data"]
        for k in ["username", "password"]:
            env["ACP_PLATFORM_" + k.upper()] = read(job / f"global-values-{run}.yaml")[
                "global"
            ]["admin"][k]
            env["ACP_REGISTRY_" + k.upper()] = (
                (conf["username"] if k == "username" else (job / "registry-password").read_text().strip())
                if policy45 else base64.b64decode(reg[k]).decode())
        env["ACP_TRANSFER_DIR"]=str(out)
        env["ACP_TRANSFER_LIMIT"]="2"
        call("cluster-extensions/cluster_extensions.py", "--values", path,
             "--step", "push", "--yes", env=env)
        return name, plugin, path, env, op
    def install(entry):
        if not entry:
            return
        name, plugin, path, env, op=entry
        if name in guard.FOUNDATION_PACKAGES + ["topolvm-operator"]:
            return  # StorageFoundation owns these subscriptions.
        if not plugin:
            ssh(f"for i in {{1..60}}; do kubectl get packagemanifest {name} >/dev/null 2>&1 && exit 0; sleep 5; done; exit 1")
            expected = expected_version(name)
            channel = op["channel"]
            manifest = json.loads(ssh(f"kubectl get packagemanifest {name} -o json"))
            selected, = [row for row in manifest["status"]["channels"] if row["name"] == channel]
            csv_name = name + "." + expected
            known = {selected["currentCSV"]} | {e["name"] for e in selected.get("entries", [])}
            require(csv_name in known, f"目录未提供本次上传版本 {csv_name}")
            current = ssh("kubectl -n " + op["namespace"] + " get subscription.operators.coreos.com " +
                          op["subscriptionName"] + " --ignore-not-found -o jsonpath='{.status.installedCSV}'")
            require(not current or current == csv_name, f"现有订阅版本不一致 {current}")
            values = read(path)
            values["extensions"]["operators"][0]["startingCSV"] = csv_name
            path.write_text(yaml.safe_dump(values))
        if name in STORAGE:
            ssh("kubectl get ns " + op["namespace"] + " || kubectl create ns " + op["namespace"])
        for phase in ("apply", "wait", "verify"):
            try:
                call("cluster-extensions/cluster_extensions.py", "--values", path,
                     "--step", phase, "--yes", env=env)
            except sp.CalledProcessError:
                if phase != "verify":
                    raise
                # Managed Operators can create child Pods after the first Ready snapshot.
                # Wait again, then require the same full verification to pass.
                for retry_phase in ("wait", "verify"):
                    call("cluster-extensions/cluster_extensions.py", "--values", path,
                         "--step", retry_phase, "--yes", env=env)
        if not plugin:
            ssh("kubectl -n " + op["namespace"] + " get csv " + shlex.quote(csv_name) + " --no-headers | grep Succeeded")
            installed = ssh("kubectl -n " + op["namespace"] + " get subscription.operators.coreos.com " +
                            op["subscriptionName"] + " -o jsonpath='{.status.installedCSV}'")
            require(installed == csv_name, "安装版本与上传包不一致")

    from batches import ready_extensions
    ready_extensions(requested,prepare_extension,install,guard.FOUNDATION_PACKAGES)
if step == "disks":
    from concurrent.futures import ThreadPoolExecutor

    existing = ssh(
        "kubectl get topolvmclusters.topolvm.cybozu.com -A --ignore-not-found -o name 2>/dev/null || true"
    )
    if existing:
        require((out / "topolvm.yaml").exists(), "unmanaged TopoLVM instance")
    require(
        workers
        and set(
            ssh(
                "kubectl get nodes -l '!node-role.kubernetes.io/control-plane' -o name | cut -d/ -f2"
            ).split()
        )
        == set(workers),
        "worker inventory mismatch",
    )

    known_groups = {}
    if existing:
        for entry in read(out / "topolvm.yaml")["spec"]["storage"]["deviceClasses"]:
            known_groups[entry["nodeName"]] = entry["classes"][0]["volumeGroup"]

    def prepare(ip):
        a, b = next(x["attachedVolume"] for x in rows if x["privateIP"] == ip)
        print(
            ip,
            ssh(
                shlex.join(
                    [
                        "bash",
                        "-s",
                        "--",
                        str((policy45["workerDiskGiB"] if policy45 else 70) * 1024**3),
                        mode,
                        a,
                        b,
                        "owned" if existing else "new",
                        known_groups[ip] if existing else "acp_demo_vg",
                    ]
                ),
                (kit / "container/templates/topolvm-worker.sh").read_text(),
                ip,
            ),
        )

    for mode in ["check"]:
        with ThreadPoolExecutor(4) as pool:
            list(pool.map(prepare, workers))

require(re.fullmatch("[a-z0-9-]+", ns), "namespace")


def get(resource, namespace=""):
    return json.loads(
        ssh(
            "kubectl get "
            + resource
            + (" -n " + namespace if namespace else "")
            + " -o json"
        )
    )


def apply(*docs):
    print(ssh("kubectl apply -f -", yaml.safe_dump_all(docs)), flush=True)


def wait(cmd):
    print(
        ssh(
            "end=$((SECONDS+600)); while ((SECONDS < end)); do if (set -o pipefail; "
            + cmd
            + "); then exit 0; fi; sleep 5; done; exit 1"
        ),
        flush=True,
    )


def csv(namespace, name):
    wait(
        f"kubectl get csv -n {namespace} --no-headers | grep '^{name}[.]' | grep Succeeded"
    )


if step in ["network", "lb", "gateway"]:
    vip = str(ipaddress.IPv4Address(read(out / "reservation.json")["ip"]))
    require(vip not in [x["privateIP"] for x in rows], "node address")
    namespace, pool, l2, ctl, gw, route = yaml.safe_load_all(
        (kit / "templates/exposure.yaml")
        .read_text()
        .replace("__VIP__", vip)
        .replace("acp-demo-workloads", ns)
    )
    if step != "gateway":
        wait("kubectl get moduleinfo -l cpaas.io/cluster-name=global,cpaas.io/module-name=metallb --no-headers | grep Running")
        wait(
            "kubectl get moduleinfo | grep gatewayapi-plugin | grep Running | grep -F " + shlex.quote(expected_version("gatewayapi-plugin"))
        )
        csv("metallb-system", "metallb-operator")
        wait("kubectl get metallb.metallb.io metallb -n metallb-system -o name")
        wait(
            "kubectl -n metallb-system get deploy controller -o jsonpath='{.status.availableReplicas}' | grep -E '^[1-9]' && kubectl -n metallb-system rollout status ds/speaker --timeout=8s"
        )
        pool["spec"]["autoAssign"] = False
        if any(
            h.get("purpose") == "demo-metallb" and h.get("lifecycle") == "bound"
            for h in read(job / "instances-state.json").get("havips", [])
        ):
            l2["spec"]["nodeSelectors"] = [
                {"matchLabels": {"kubernetes.io/hostname": ip}} for ip in workers[:2]
            ]
        apply(pool, l2)
    if step != "lb":
        csv("envoy-gateway-system", "envoy-gateway-operator")
        schema = get("crd envoygatewayctls.envoy-gateway.alauda.io")
        version, = [v for v in schema["spec"]["versions"] if v["name"] == "v1" and v["served"]]
        properties = version["schema"]["openAPIV3Schema"]
        for field in ("spec", "deployment"):
            properties = properties.get("properties", {}).get(field, {})
        properties = properties.get("properties", {})
        if not properties:
            csv_obj = get("csv envoy-gateway-operator." + expected_version("envoy-gateway-operator"), "envoy-gateway-system")
            examples = json.loads(csv_obj["metadata"]["annotations"]["alm-examples"])
            require(any(x["kind"] == ctl["kind"] and x["spec"]["deployment"] == ctl["spec"]["deployment"] for x in examples), "Envoy deployment mismatch")
            properties = ctl["spec"]["deployment"]
        deploy = ctl["spec"]["deployment"]
        if "envoyGateway" not in properties:
            require("resources" in properties and "replicas" in properties, "无法核实 Envoy 部署结构")
            ctl["spec"]["deployment"] = dict(replicas=1, resources=deploy["envoyGateway"]["resources"])
        apply(namespace, ctl)
        wait(
            "kubectl wait --for=condition=Accepted gatewayclass/"
            + gw["spec"]["gatewayClassName"]
            + " --timeout=8s"
        )
        gw["spec"]["infrastructure"] = {
            "annotations": {
                "metallb.io/loadBalancerIPs": vip,
                "metallb.io/address-pool": "acp-demo-pool",
            }
        }
        proxy = read(kit / "container/templates/global-envoy-proxy.yaml")
        proxy["metadata"]["namespace"] = ns
        gw["spec"]["infrastructure"]["parametersRef"] = dict(
            group="gateway.envoyproxy.io",
            kind="EnvoyProxy",
            name=proxy["metadata"]["name"],
        )
        apply(proxy, gw, route)
        wait(
            f"kubectl -n {ns} wait --for=condition=Programmed gateway/acp-demo-gateway --timeout=60s"
        )
from container import storage as management


def essentials():
    sub = get("subscription.operators.coreos.com acp-storage-operator", "acp-storage")
    require(sub["status"].get("installedCSV") == "acp-storage-operator."+expected_version("acp-storage-operator")
            and sub["spec"]["channel"] == "stable", "控制台所需的 Storage Essentials 订阅未就绪")


if step == "storage":
    # A same-run resume must wait until the creator has recorded its backend.
    import fcntl
    storage_lock = (out / "storage.lock").open("a")
    fcntl.flock(storage_lock, fcntl.LOCK_EX)
    csv("acp-storage", "acp-storage-operator")
    essentials()
    wait("kubectl get storagefoundation default && kubectl get packagemanifest " +
         " ".join(management.PACKAGES.values()) + " >/dev/null")
    management.enable(get, ssh, expected_version)
    csv("nativestor-system", "topolvm-operator")
    cr = management.cluster(workers)
    path = out / "storagecluster.yaml"
    existing = get("storageclusters.storage.alauda.io -A")["items"]
    topo = [x for x in existing if x["spec"]["type"] == "TopoLVM"]
    live = get("topolvmclusters.topolvm.cybozu.com -A")["items"]
    if live:
        require(len(live) == 1 and live[0]["metadata"]["name"] == "topolvm"
                and live[0]["metadata"]["namespace"] == management.NS
                and (out/"topolvm.yaml").exists()
                and live[0]["spec"]["storage"]["deviceClasses"] ==
                read(out/"topolvm.yaml")["spec"]["storage"]["deviceClasses"],
                "refuse to overwrite unrelated storage")
    if topo:
        require(len(topo)==1 and topo[0]["metadata"]["name"]=="topolvm"
                and topo[0]["metadata"]["namespace"]==management.NS
                and topo[0]["spec"]["topolvm"]["deviceClasses"]==cr["spec"]["topolvm"]["deviceClasses"]
                and (path.exists() or live), "未确认存储集群归属")
    else:
        if policy45 or os.getenv("ACP_DEMO_DISKS_PREPARED") != run:
            call(__file__, run, "disks")
        path.write_text(yaml.safe_dump(cr))
        ssh("kubectl create -f -", yaml.safe_dump(cr))
    wait("kubectl -n nativestor-system wait --for=condition=Ready storagecluster/topolvm --timeout=90s")
    management.groups(get("storagecluster topolvm", management.NS), workers)
    backend = get("topolvmcluster topolvm", management.NS)
    (out/"topolvm.yaml").write_text(yaml.safe_dump(backend))
from demo_checks import network_ok, storage_ok, check_classes


def online():
    essentials()
    require(management.ready(get("storagefoundation default"), expected_version), "StorageFoundation 未就绪")
    groups = management.groups(get("storagecluster topolvm", management.NS), workers)
    storage_ok(
        get("topolvmcluster topolvm", "nativestor-system")["status"][
            "nodeStorageState"
        ],
        workers, groups,
    )
    management.wait_drivers(get, workers)


if step == "default":
    wait(
        "kubectl rollout status -n nativestor-system deployment/topolvm-controller --timeout=10s && kubectl rollout status -n nativestor-system deployment -l app=topolvm-node --timeout=10s"
    )
    for i in range(45):
        try:
            online()
            break
        except (ValueError, KeyError, sp.CalledProcessError):
            if i == 44:
                raise
            time.sleep(5)
    check_classes(get("sc")["items"])
    project = "acp-demo-project" if storage_only else read(envfile)["acp"]["project"]
    require(
        re.fullmatch("[a-z0-9-]+", project)
        and get("namespace " + ns)["metadata"]["labels"]["cpaas.io/project"] == project,
        "unverified storage project",
    )
    sc = read(kit / "container/templates/topolvm-default.yaml")
    sc["metadata"]["labels"] = {"project.cpaas.io/" + project: "true"}
    apply(sc)
    probe = dict(
        apiVersion="v1",
        kind="PersistentVolumeClaim",
        metadata=dict(generateName="acp-default-check-", namespace=ns),
        spec=dict(
            accessModes=["ReadWriteOnce"], resources=dict(requests=dict(storage="1Gi"))
        ),
    )
    require(
        ssh(
            "kubectl create --dry-run=server -f - -o jsonpath='{.spec.storageClassName}'",
            yaml.safe_dump(probe),
        )
        == "topolvm",
        "project cannot use default class",
    )
if step in ["pvc", "hpa"]:
    env = read(out.parent / "env.yaml")
    require(
        env["acp"]["endpoint"].rstrip("/") == "https://" + master
        and env["acp"]["cluster"] == "global",
        "target mismatch",
    )
    require(
        get("namespace " + ns)["metadata"]["labels"]["cpaas.io/project"]
        == env["acp"]["project"],
        "project mismatch",
    )
    env["defaults"].update(storage_size="1Gi", storage_class="")
    work = out / step
    work.mkdir(exist_ok=True)
    cfg = work / "env.yaml"
    cfg.write_text(yaml.safe_dump(env))
    credentials = os.environ.copy()
    credentials.pop("ACP_TOKEN", None)
    for k in ["username", "password"]:
        credentials["ACP_" + k.upper()] = read(job / f"global-values-{run}.yaml")[
            "global"
        ]["admin"][k]
    app = base.parents[2] / "acp-container-demo-automation"
    for phase in ["plan", "apply", "verify-applications"]:
        call(
            app / "scripts/acp_demo.py",
            phase,
            "--config",
            cfg,
            "--demo",
            "stateful-storage" if step == "pvc" else "hpa",
            cwd=work,
            env=credentials,
        )
    if step == "pvc":
        wait(
            f"kubectl rollout status -n {ns} statefulset/acp-demo-stateful --timeout=10s"
        )
if step == "persistence":
    def identity():
        sts = get("sts acp-demo-stateful", ns)
        claim = get("pvc data-acp-demo-stateful-0", ns)
        return dict(run=run, namespace=ns, sts=sts["metadata"]["uid"], generation=sts["metadata"]["generation"],
                    claim=claim["metadata"]["uid"], pv=claim["spec"]["volumeName"])
    proof = out / "persistence.json"
    if proof.exists() and read(proof) == identity():
        print("复用本次任务同一 StatefulSet 版本和卷的持久化验收，继续实时读写检查")
    else:
        print(ssh("bash -s -- " + ns, (kit / "container/templates/check-persistence.sh").read_text()))
        write(proof, identity())
if step == "verify-storage":
    wait(f"kubectl -n {ns} rollout status sts/acp-demo-stateful --timeout=8s")
    online()
    sc = get("sc topolvm")
    require(
        sc["metadata"]["annotations"]["storageclass.kubernetes.io/is-default-class"]
        == "true",
        "not default",
    )
    pvc = get("pvc data-acp-demo-stateful-0", ns)
    require(
        pvc["status"]["phase"] == "Bound"
        and pvc["spec"]["storageClassName"] == "topolvm",
        "PVC not bound",
    )
    pv = get("pv " + pvc["spec"]["volumeName"])
    require(
        pv["spec"]["csi"]["driver"] == sc["provisioner"]
        and pv["spec"]["claimRef"]["uid"] == pvc["metadata"]["uid"],
        "wrong PV",
    )
    require(
        get("statefulset acp-demo-stateful", ns)["status"]["readyReplicas"] == 1,
        "not ready",
    )
    print(
        ssh(
            f"kubectl -n {ns} exec acp-demo-stateful-0 -- sh -ec 'f=$(mktemp /data/check.XXXXXX); echo ok >$f; sync; grep -x ok $f; rm $f'"
        )
    )
    print(pv["metadata"]["name"], pvc["status"]["capacity"])
if step == "verify-network":
    wait(
        f"kubectl get endpointslice -n {ns} -l kubernetes.io/service-name=acp-demo-web -o jsonpath='{{.items[*].endpoints[*].conditions.ready}}' | grep true"
    )
    wait("kubectl -n metallb-system rollout status ds/speaker --timeout=10s")
    vip = str(ipaddress.IPv4Address(read(out / "reservation.json")["ip"]))
    network_ok(
        get("gateway acp-demo-gateway", ns),
        get("httproute acp-demo-route", ns),
        get("svc", "envoy-gateway-operator")["items"],
        get("servicel2statuses", "metallb-system")["items"],
        vip,
    )
    for path, expected in [
        ("/", "ACP Container Platform Demo"),
        ("/healthz", "ok"),
        ("/readyz", "ok"),
        ("/version", "v1"),
        ("/api/config", '"config_matches":true'),
    ]:
        url = "http://" + vip + path

        def probe():
            return sp.check_output(
                [
                    "curl",
                    "--noproxy",
                    "*",
                    "--max-time",
                    "10",
                    "--retry",
                    "2",
                    "-fsS",
                    "-w",
                    "%{http_code}",
                    url,
                ],
                text=True,
            )

        try:
            body = probe()
        except sp.CalledProcessError as exc:
            if (
                path != "/"
                or exc.returncode not in (7, 28)
                or not os.getenv("CTYUN_RELAY_AK")
            ):
                raise
            require(
                ssh("curl -fsS --max-time 8 " + url + "healthz") == "ok",
                "VIP not healthy inside cluster",
            )
            call(__file__, run, "havip")
            time.sleep(12)
            body = probe()
        require(body.endswith("200") and expected in body[:-3], url)
        if path == "/api/config":
            result = json.loads(body[:-3])
            require(all(result.get(key) is True for key in ("config_matches","secret_env_matches","secret_file_matches")), "后端配置未生效")
        print(url, "200")
if step == "metrics":
    policy = read(inventory.prometheus_template.parent / "demo.yaml")["prometheus"]
    node = placement(rows, policy, out, ssh, installed=True)
    wait("kubectl -n cpaas-system get pod prometheus-kube-prometheus-0-0 "
         "-o jsonpath='{.spec.nodeName}' | grep -Fx " + shlex.quote(node))
    wait("kubectl wait --for=condition=Available apiservice/v1beta1.metrics.k8s.io --timeout=10s")
    wait("kubectl get --raw /apis/metrics.k8s.io/v1beta1/nodes | grep -q timestamp")
if step == "verify-hpa":
    wait(
        f"kubectl get hpa acp-demo-hpa -n {ns} -o jsonpath='{{.status.currentMetrics}}' | grep averageUtilization"
    )
if step in ("havip", "allocate"):
    r = read(out / "reservation.json")
    state = job / "instances-state.json"
    args = ["instance-manager/ctyun_instance_manager.py", "havip"]
    options = [
        "--state-file",
        state,
        "--run-id",
        run,
        "--purpose",
        "demo-metallb",
        "--region-id",
        r["regionID"],
        "--vpc-id",
        r["vpcID"],
        "--subnet-id",
        r["subnetID"],
        "--yes",
    ]

    def records():
        return [
            x
            for x in read(state).get("havips", [])
            if x.get("runId") == run
            and x.get("purpose") == "demo-metallb"
            and x.get("lifecycle") in ("created", "bound")
        ]

    if not records():
        pending = out / "havip-create.pending"
        require(not pending.exists(), "HAVIP 创建结果不明，核对云端与本次台账后再操作")
        pending.touch(exist_ok=False)
        call(
            *args,
            "create",
            *options,
            "--ip-address",
            r["ip"],
            "--description",
            "ACP " + run + " MetalLB",
        )
    (h,) = records()
    require(h["ipv4"] == r["ip"], "cloud VIP mismatch")
    targets = workers[:2]
    require(len(targets) == 2, "two workers required for failover")
    bindings = [
        ["--binding", x["instanceID"] + ":" + x["networkCardID"]]
        for x in rows
        if x["privateIP"] in targets
    ]
    if h["lifecycle"] != "bound":
        call(*args, "bind", h["havipID"], *options, *sum(bindings, []))
    if step == "allocate":
        sys.exit(0)
    selectors = [{"matchLabels": {"kubernetes.io/hostname": ip}} for ip in targets]
    print(
        ssh(
            "kubectl patch l2advertisement acp-demo-pool -n metallb-system --type merge -p "
            + shlex.quote(json.dumps({"spec": {"nodeSelectors": selectors}}))
        )
    )
if step == "deploy":
    from demo_checks import stages
    from datetime import datetime, timezone

    plan = read(out.parent / "plan.yaml")
    require(
        plan["executionStatus"] == "READY" and plan["namespace"] == ns, "plan mismatch"
    )
    cfg = read(envfile)["acp"]
    require(
        cfg["cluster"] == "global"
        and cfg["endpoint"].rstrip("/") == "https://" + master
        and cfg["project"] == plan["project"],
        "wrong target",
    )
    from demo_checks import completed_prefix
    identity = os.getenv("ACP_DEMO_IDENTITY", "")
    previous = read(out / "result.json") if (out / "result.json").exists() else {}
    attempt_id = os.getenv("ACP_DEMO_ATTEMPT")
    report = {"run": run, "attemptId":attempt_id, "identity": identity, "status": "RUNNING", "checks": {}}

    lock = Lock()

    def save():
        with lock:
            tmp = out / "result.tmp"
            tmp.write_text(json.dumps(report, indent=2))
            tmp.replace(out / "result.json")

    require(
        get("namespace " + ns)["metadata"]["labels"]["cpaas.io/project"]
        == plan["project"],
        "wrong project",
    )
    groups = stages(plan)
    for key, commands in groups.items():
        passed = completed_prefix(previous, run, identity, key, commands)
        report["checks"][key] = {"status": "PASS" if len(passed) == len(commands) else "RUNNING",
                                 "stages": passed}
    save()

    def signal_storage(status):
        write(out.parent/"storage-state.json",dict(run=run,attemptId=attempt_id,status=status,
              finished=datetime.now(timezone.utc).isoformat()))

    def branch(check):
        record = report["checks"][check]
        commands = groups[check]
        for command in commands[len(record["stages"]):]:
            item = {
                "command": command,
                "started": datetime.now(timezone.utc).isoformat(),
            }
            record["stages"].append(item)
            save()
            try:
                if os.getenv("ACP_DEMO_IMAGE_GATE"):
                    from batches import wait_for_images
                    wait_for_images(Path(os.environ["ACP_DEMO_IMAGE_GATE"]), command)
                if command == "verify-network":
                    wait(f"kubectl -n {ns} rollout status deployment/acp-demo-web --timeout=10s")
                if command == "verify-network" and "config-secret" in plan.get("containerDemoIds", []):
                    wait(f"kubectl -n {ns} rollout status deployment/acp-demo-config --timeout=10s")
                if command == "storage" and not policy45 and any(
                        x["command"] == "disks" and x.get("status") == "PASS" for x in record["stages"]):
                    call(__file__, run, command, env=dict(os.environ, ACP_DEMO_DISKS_PREPARED=run))
                else:
                    call(__file__, run, *command.split())
            except sp.CalledProcessError:
                item["finished"] = datetime.now(timezone.utc).isoformat()
                record["status"] = item["status"] = "BLOCKED"
                try:
                    pods = get("pods -A")["items"]
                    item["imageErrors"] = [
                        dict(namespace=p["metadata"]["namespace"], pod=p["metadata"]["name"],
                             node=p["spec"].get("nodeName"), image=c["image"], reason=reason)
                        for p in pods if p["metadata"]["namespace"] in {
                            ns, "nativestor-system", "metallb-system", "kube-system",
                            "envoy-gateway-operator", "gatewayapi-plugin"}
                        for field in ("initContainerStatuses", "containerStatuses")
                        for c in p.get("status", {}).get(field, [])
                        for reason in [c.get("state", {}).get("waiting", {}).get("reason")]
                        if reason in {"ImagePullBackOff", "ErrImagePull", "InvalidImageName"}
                    ]
                except (sp.SubprocessError, ValueError, KeyError):
                    item["diagnostics"] = "无法读取 Pod 状态"
                save()
                break
            if command=="default":
                signal_storage("READY")
            if command=="verify-network":
                url="http://"+str(ipaddress.IPv4Address(read(out/"reservation.json")["ip"]))+"/"
                write(out.parent/"web-ready.json",dict(run=run,attemptId=attempt_id,url=url,status="PASS",finished=datetime.now(timezone.utc).isoformat()))
                print("Web Demo 已通过外部验收",url,flush=True)
            item["status"] = "PASS"
            item["finished"] = datetime.now(timezone.utc).isoformat()
            save()
        else:
            record["status"] = "PASS"
        save()
    def guarded_branch(key):
        if key != "verify-storage":
            return branch(key)
        try:
            branch(key)
        finally:
            if report["checks"][key]["status"] != "PASS":
                signal_storage("FAILED")
    parallel([lambda key=key: guarded_branch(key) for key in groups])
    if any(v["status"] != "PASS" for v in report["checks"].values()):
        report["status"] = "BLOCKED"
        save()
    require(
        report["checks"]
        and all(v["status"] == "PASS" for v in report["checks"].values()),
        "incomplete dependencies: " + str(out / "result.json"),
    )
    report["status"] = "DEPENDENCIES_VERIFIED"
    save()
