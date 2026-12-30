"""Run the isolated ACP sidecar and traffic routing demo."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import base64
import fcntl
import ipaddress
import json
import os
import re
import shlex
import subprocess
import sys
import time

import yaml

KIT = Path(__file__).resolve().parents[1]
CLI = KIT.parent
sys.path.insert(0, str(KIT))
from servicemesh.packages import OP, KIALI, selection, parallel, stage_packages
from run_progress import read, write, stage, now
from batches import transport, web_inputs
import package_guard
import image_prep

NS = "acp-mesh"
OWNER = "app.kubernetes.io/managed-by"
IMAGE = "docker.io/library/busybox:1.36.1"


def require(ok, reason):
    if not ok:
        raise RuntimeError(reason)


def extension(name, tag, master, version, out, path):
    raw = Path(__file__).with_name("extension.yaml").read_text()
    cfg = yaml.safe_load(raw.replace("__GLOBAL__", master))
    cfg.update(acpVersion=version, targetClusters=[])
    cfg["run"].update(name="mesh-" + name, pollIntervalSeconds=5)
    cfg["output"] = {key: str(out / val.replace("__COMPONENT__", name))
                     for key, val in cfg["output"].items()}
    cfg["violet"]["workingDirectory"] = str(Path(path).parent)
    item = dict(name=name, targetCluster="global", packagePath=path, push=dict(enabled=True),
                package=dict(appID=name, appVersion=tag))
    if name in (OP, KIALI):
        item.update(namespace="sail-operator" if name == OP else KIALI, packageName=name, subscriptionName=name,
                    channel="stable", startingCSV=name + "." + tag, source="platform",
                    sourceNamespace="cpaas-system", targetNamespaces="", createNamespace=True,
                    installPlanApproval="Manual", approveInstallPlan=True)
        cfg["extensions"] = dict(operators=[item])
    else:
        item.update(version=tag, moduleInfoName="global-multus")
        cfg["extensions"] = dict(plugins=[item])
    return cfg


TRAFFIC = """trap 'exit 0' TERM INT
while :; do
  normal=0
  for i in 1 2 3 4; do
    if [ "$(wget -T 3 -t 1 -qO- http://echo/)" = v1 ]; then normal=$((normal+1)); fi
    sleep 1
  done
  canary=$(wget -T 3 -t 1 -qO- --header 'x-demo: canary' http://echo/) || canary=error
  echo "normal_v1=$normal/4 canary=$canary"
  sleep 1
done"""


def workloads():
    for version in ("v1", "v2", "client"):
        app = "client" if version == "client" else "echo"
        labels = dict(app=app, version=version)
        container = dict(name=app, image=IMAGE, imagePullPolicy="Never")
        if app == "echo":
            container.update(command=["sh", "-ec", f"echo {version} >/tmp/index.html; exec httpd -f -p 8080 -h /tmp"],
                             ports=[dict(containerPort=8080, name="http")],
                             readinessProbe=dict(httpGet=dict(path="/", port=8080)))
        else:
            container.update(command=["sh", "-c", TRAFFIC])
        yield dict(apiVersion="apps/v1", kind="Deployment",
                   metadata=dict(name=app + "-" + version if app == "echo" else app, namespace=NS),
                   spec=dict(replicas=1, selector=dict(matchLabels=labels),
                             template=dict(metadata=dict(labels=labels), spec=dict(containers=[container]))))
    yield dict(apiVersion="v1", kind="Service", metadata=dict(name="echo", namespace=NS),
               spec=dict(selector=dict(app="echo"), ports=[dict(name="http", port=80, targetPort=8080)]))
    api = "networking.istio.io/v1"
    meta = dict(name="echo", namespace=NS)
    yield dict(apiVersion=api, kind="DestinationRule", metadata=meta,
               spec=dict(host="echo", subsets=[dict(name=v, labels=dict(version=v)) for v in ("v1","v2")]))
    yield dict(apiVersion=api, kind="VirtualService", metadata=meta,
               spec=dict(hosts=["echo"], http=[
                   dict(match=[dict(headers={"x-demo": dict(exact="canary")})],
                        route=[dict(destination=dict(host="echo", subset="v2"))]),
                   dict(route=[dict(destination=dict(host="echo", subset="v1"))])]))


class Mesh:
    def __init__(self, run, folder):
        self.run = run
        self.folder = folder
        self.job = CLI / "global-orchestrator/jobs" / run
        spec = yaml.safe_load((self.job / "spec.yaml").read_text())
        self.shared_monitoring = "container" in spec.get("demoModules", [])
        self.version = spec["acpVersion"].removeprefix("v")
        self.packages = selection(self.version)
        require(spec.get("runId", run) == run and
                (spec.get("scenarioKey") or spec.get("scenario", {}).get("key")) == "quick-create-democluster",
                "需要原 Global Demo 任务")
        platform = read(self.job / "global-state.json")
        verify = platform["stages"]["verify"]
        require(platform["status"] == verify["status"] == "success" and not verify.get("dryRun"),
                "需要 Global 实际验收成功")
        rows = read(self.job / "instances-state.json")["instances"]
        self.nodes = [str(ipaddress.IPv4Address(row["privateIP"])) for row in rows]
        self.master, = [row["privateIP"] for row in rows if row["instanceName"].startswith("global-master")]
        self.values = yaml.safe_load((self.job / f"global-values-{run}.yaml").read_text())
        require(self.values["installerHost"]["ip"] == self.master, "Global 节点不匹配")
        self.external_auth = None
        if self.version.startswith("4.5."):
            sys.path.insert(0, str(CLI / "series/4.5"))
            from registry45 import external
            self.registry, self.external_auth = external(self.job, self.values, rows)
            self.nodes.remove(self.registry)
            require(len(set(self.nodes)) == len(self.nodes) == 5, "需五个集群节点")
        transport(folder)
        self.out = folder / "servicemesh"
        self.out.mkdir(exist_ok=True)
        (folder / "dependencies").mkdir(exist_ok=True)
        require(package_guard.product_version(self.get("productbase", "base")) == self.version, "平台版本不符")
        live = {a["address"] for node in self.get("nodes")["items"]
                for a in node["status"]["addresses"] if a["type"] == "InternalIP"}
        require(live == set(self.nodes), "集群节点与台账不符")

    def kube(self, *args, data=None):
        return image_prep.remote(self.master, shlex.join(["kubectl", *args]),
                                 None if data is None else json.dumps(data).encode()).decode().strip()

    def get(self, *args):
        return json.loads(self.kube("get", *args, "-o", "json") or "{}")

    def ensure_project(self):
        project = "acp-demo-project"
        def lookup():
            return self.get("project.auth.alauda.io", project, "--ignore-not-found")
        obj = lookup()
        if not obj:
            doc = yaml.safe_load((KIT / "templates/project.yaml").read_text())
            doc["spec"]["clusters"][0]["name"] = "global"
            try:
                self.kube("create", "-f", "-", data=doc)
                return
            except subprocess.CalledProcessError:
                obj = lookup()  # A concurrent branch can create the shared project.
                if not obj:
                    raise
        require(any(c["name"] == "global" for c in obj["spec"]["clusters"]), "项目未关联 global")

    def namespace(self, name):
        ns = self.get("namespace", name, "--ignore-not-found")
        labels = {OWNER: self.run, "istio-injection": "enabled"} if name == NS else {}
        if name == NS:
            self.ensure_project()
            labels["cpaas.io/project"] = "acp-demo-project"
        if not ns:
            self.kube("create", "-f", "-", data=dict(apiVersion="v1", kind="Namespace",
                      metadata=dict(name=name, labels=labels)))
        elif name == NS:
            current = ns["metadata"].get("labels", {})
            require(current.get(OWNER) == self.run and current.get("istio-injection") == "enabled"
                    and current.get("cpaas.io/project", "acp-demo-project") == "acp-demo-project"
                    and "istio.io/rev" not in current,
                    "拒绝接管已有命名空间或修改注入策略")

            if "cpaas.io/project" not in current:
                self.kube("label", "namespace", NS, "cpaas.io/project=acp-demo-project")

    def install(self, name):
        with stage(self.folder, "mesh." + name):
            pkg = self.packages[name]
            path = "/root/acp-extensions/mesh-" + self.version + "/" + pkg["archive"]
            cfg = extension(name, pkg["version"], self.master, self.version, self.out, path)
            if name in (OP, KIALI):
                namespace = cfg["extensions"]["operators"][0]["namespace"]
                self.namespace(namespace)
                current = self.get("csv", "-n", namespace)["items"]
                for row in current:
                    if row["metadata"]["name"].startswith(name + "."):
                        require(row["metadata"]["name"] == name + "." + pkg["version"], "已有 Operator 版本不符")
                        if row.get("status", {}).get("phase") == "Succeeded":
                            return
            else:
                existing = self.get("moduleinfo", "-l", "cpaas.io/cluster-name=global,cpaas.io/module-name=multus")["items"]
                if existing:
                    require(len(existing) == 1 and existing[0]["spec"]["version"] == pkg["version"],
                            "已有 Multus 实例或版本冲突")
                    cfg["extensions"]["plugins"][0]["moduleInfoName"] = existing[0]["metadata"]["name"]
            env = dict(os.environ, ACP_TRANSFER_DIR=str(self.folder / "dependencies"), ACP_TRANSFER_LIMIT="2")
            if self.external_auth:
                cfg["registry"]["address"] = self.registry
                auth = dict(zip(("username", "password"), self.external_auth))
            else:
                secret = self.get("secret", "registry-admin", "-n", "cpaas-system")["data"]
                auth = {k: base64.b64decode(secret[k]).decode() for k in ("username", "password")}
            for key in ("username", "password"):
                env["ACP_PLATFORM_" + key.upper()] = self.values["global"]["admin"][key]
                env["ACP_REGISTRY_" + key.upper()] = auth[key]
            file = self.out / (name + ".yaml")
            write(file, yaml.safe_dump(cfg))
            subprocess.run([sys.executable, "-u", CLI / "cluster-extensions/cluster_extensions.py",
                            "--values", file, "--step", "all", "--yes"], cwd=CLI, env=env, check=True)
            # 扩展安装已等待 CSV Ready。

    def sail(self, kind, ns, values):
        with stage(self.folder, "mesh." + kind):
            self.install_sail(kind, ns, values)

    def install_sail(self, kind, ns, values):
        self.namespace(ns)
        resource = kind.lower() + ".sailoperator.io"
        old = self.get(resource, "default", "--ignore-not-found")
        if old:
            spec = old["spec"]
            require(spec.get("namespace") == ns and spec.get("version") == "v1.30.4",
                    "已有 Sail 配置不匹配")
            if kind == "IstioCNI":
                require(spec.get("values", {}).get("cni", {}).get("cniConfDir") == "/etc/cni/multus/net.d",
                        "IstioCNI 未配置 Multus")
            else:
                require(spec.get("updateStrategy", {}).get("type", "InPlace") == "InPlace",
                        "此 Demo 要求 InPlace 注入策略")
        else:
            self.kube("create", "-f", "-", data=dict(apiVersion="sailoperator.io/v1", kind=kind,
                      metadata=dict(name="default"), spec=dict(namespace=ns, version="v1.30.4", values=values)))
        self.kube("wait", "--for=condition=Ready", resource + "/default", "--timeout=360s")

    def control_plane(self):
        # ACP versions refer to the installed chart, not the upstream image.
        release = self.get("apprelease", "cni-kube-ovn", "-n", "cpaas-system", "--ignore-not-found")
        if release:
            status = release["status"]
            require(any(c["type"] == "Health" and c["status"] == "True" for c in status["conditions"]),
                    "kube-ovn 未就绪")
            version = status["charts"]["acp/chart-kube-ovn"]["installedRevision"]
        else:
            ovn, = self.get("moduleinfo", "-l", "cpaas.io/cluster-name=global,cpaas.io/module-name=kube-ovn")["items"]
            version = ovn["spec"]["version"]
        match = re.match(r"v?(\d+)\.(\d+)\.(\d+)", version)
        require(match and tuple(map(int, match.groups())) >= (4,1,5), "需要 kube-ovn >= 4.1.5")
        print("ACP kube-ovn", version, flush=True)
        # Multus is required before the Operator subscription.
        self.install("multus")
        self.install(OP)
        self.sail("IstioCNI", "istio-cni", dict(cni=dict(cniConfDir="/etc/cni/multus/net.d",
                                                        excludeNamespaces=["istio-cni","kube-system"])))
        self.sail("Istio", "istio-system", {"global":{"proxy":{"seccompProfile":{"type":"RuntimeDefault"}}}})
        self.kube("wait", "--for=jsonpath={.status.state}=Healthy", "istio.sailoperator.io/default", "--timeout=300s")

    def demo(self):
        self.namespace(NS)
        for obj in workloads():
            old = self.get(obj["kind"].lower(), obj["metadata"]["name"], "-n", NS, "--ignore-not-found")
            if old:
                require(old["metadata"].get("labels", {}).get(OWNER) == self.run, "拒绝接管其他任务资源")
            obj["metadata"]["labels"] = {OWNER: self.run}
            self.kube("apply", "-f", "-", data=obj)
        for name in ("client","echo-v1","echo-v2"):
            self.kube("-n", NS, "rollout", "status", "deployment/" + name, "--timeout=300s")
        pods = self.get("pods", "-n", NS)["items"]
        injected = {}
        for pod in pods:
            if pod["metadata"].get("deletionTimestamp"):
                continue
            labels = pod["metadata"]["labels"]
            statuses = pod["status"].get("containerStatuses", []) + pod["status"].get("initContainerStatuses", [])
            require(any(c["name"] == "istio-proxy" and c["ready"] for c in statuses), "Sidecar 未就绪")
            injected[labels["version"]] = pod["metadata"]["name"]
        require(set(injected) == {"client","v1","v2"}, "缺少已注入的实例")
        for attempt in range(30):
            try:
                results = [self.kube("-n", NS, "exec", injected["client"], "-c", "client", "--",
                                     "wget", "-T", "3", "-qO-", *headers, "http://echo/")
                           for headers in ([], ["--header", "x-demo: canary"]) * 3]
                if results == ["v1", "v2"] * 3:
                    return dict(pods=injected, routes=results)
            except subprocess.CalledProcessError as exc:
                print("请求失败", exc.returncode, flush=True)
            else:
                print("路由尚未收敛", results, flush=True)
            time.sleep(2)
        raise RuntimeError("默认和灰度路由验收失败")

    def images(self):
        web_inputs(self.folder)
        image_prep.prepare(self.nodes, {IMAGE: image_prep.WEB[IMAGE]})

    def deploy(self):
        from servicemesh import kiali
        if not self.values["installerHost"].get("demoMesh"):
            stage_packages(self.values, self.job)
            stage_packages(self.values, self.job, publish=True)
        with ThreadPoolExecutor(max_workers=4) as pool:
            operator = pool.submit(self.install, KIALI)
            monitoring = pool.submit(kiali.monitoring, self)
            images = pool.submit(self.images)
            with stage(self.folder, "mesh.control-plane"):
                self.control_plane()
            console = pool.submit(kiali.deploy, self, operator, monitoring)
            images.result()
            with stage(self.folder, "mesh.traffic"):
                result = self.demo()
            result["kialiURL"] = console.result()
            result.update(kiali.traffic(self, result["kialiURL"]))
            return result


def main(action, run):
    require(re.fullmatch("[a-z0-9-]+", run), "任务号无效")
    folder = CLI / "submissions" / run
    receipt = folder / "mesh-acceptance.json"
    if action == "status":
        print(json.dumps(read(receipt) or dict(status="NOT_RUN"), indent=2))
        return
    require(action == "deploy", "需要 deploy 或 status")
    folder.mkdir(parents=True, exist_ok=True)
    with (folder / "mesh.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        record = dict(run=run, namespace=NS, status="RUNNING", started=now())
        write(receipt, record)
        try:
            mesh = Mesh(run, folder)
            record.update(version=mesh.version, packages=mesh.packages)
            record.update(mesh.deploy(), status="PASS")
        except Exception:
            record.update(status="FAILED")
            raise
        finally:
            record.update(finished=now())
            write(receipt, record)


if __name__ == "__main__":
    os.umask(0o077)
    main(*sys.argv[1:])
