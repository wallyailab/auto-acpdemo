"""ACP 4.4 single-cluster Kiali console and mesh metrics."""
import base64
from pathlib import Path
import subprocess
import sys
import time

from run_progress import stage

SYSTEM = "istio-system"
OWNER = "app.kubernetes.io/managed-by"
KIT = Path(__file__).resolve().parents[1]


def monitoring(mesh):
    with stage(mesh.folder, "mesh.monitoring"):
        if not mesh.shared_monitoring:
            # Reuse only the platform plugin installer, not the container Demo.
            subprocess.run([sys.executable, KIT / "container/global-demo.py", mesh.run,
                            "operators", "prometheus"], check=True)
        deadline = time.monotonic() + 1800
        while time.monotonic() < deadline:
            db = mesh.get("feature", "monitoring", "--ignore-not-found").get(
                "spec", {}).get("accessInfo", {}).get("database", {})
            if db.get("address") and db.get("basicAuth", {}).get("secretName"):
                return db
            time.sleep(10)
        raise TimeoutError("等待 ACP 监控地址及认证配置超时")


def managed(mesh, api, kind, name, **fields):
    resource = kind.lower() + ("." + api.split("/")[0] if "/" in api else "")
    old = mesh.get(resource, name, "-n", SYSTEM, "--ignore-not-found")
    if old and old["metadata"].get("labels", {}).get(OWNER) != mesh.run:
        raise RuntimeError("拒绝覆盖非本任务资源 " + kind + "/" + name)
    meta = dict(name=name, namespace=SYSTEM, labels={OWNER: mesh.run})
    if kind.endswith("Monitor"):
        meta["labels"]["prometheus"] = "kube-prometheus"
    if old:
        meta["resourceVersion"] = old["metadata"]["resourceVersion"]
    body = dict(apiVersion=api, kind=kind, metadata=meta, **fields)
    if old and kind == "Secret" and old.get("data") == fields["data"]:
        return
    mesh.kube("replace" if old else "create", "-f", "-", data=body)


def monitors(mesh):
    api = "monitoring.coreos.com/v1"
    managed(mesh, api, "ServiceMonitor", "acp-mesh-istiod", spec=dict(
        targetLabels=["app"], selector=dict(matchLabels={"istio":"pilot"},
            matchExpressions=[dict(key="istio.io/tag", operator="DoesNotExist")]),
        endpoints=[dict(port="http-monitoring", interval="60s")]))
    managed(mesh, api, "PodMonitor", "acp-mesh-envoy", spec=dict(
        namespaceSelector=dict(matchNames=["acp-mesh"]), jobLabel="envoy-stats",
        selector=dict(matchExpressions=[dict(key="istio-prometheus-ignore",operator="DoesNotExist")]),
        podMetricsEndpoints=[dict(port="http-envoy-prom",path="/stats/prometheus",interval="60s",
            relabelings=[dict(sourceLabels=["__meta_kubernetes_pod_label_"+k],
                              targetLabel=k,action="replace") for k in ("app","version")])]))


def configure(mesh, db):
    info = mesh.get("cm","global-info","-n","kube-public")["data"]
    if info["clusterName"] != "global":
        raise ValueError("Kiali 仅适用于 Global")
    url = info["platformURL"].rstrip("/")
    root = "/clusters/global/kiali"
    system = info.get("systemNamespace") or "cpaas-system"
    def secret(name):
        return mesh.get("secret", name, "-n", system)["data"]
    ca = secret("dex.tls")
    if info.get("oidcClientSecretRef"):
        auth = secret(info["oidcClientSecretRef"])
        client = base64.b64decode(auth["client-id"]).decode()
        password = auth["client-secret"]
    else:
        client = info["oidcClientID"]
        password = base64.b64encode(info["oidcClientSecret"].encode()).decode()
    credentials = secret(db["basicAuth"]["secretName"])
    mesh.kube("label","namespace",SYSTEM,"cpaas.io/project=cpaas-system")
    managed(mesh,"v1","Secret","kiali",data={"oidc-secret":password})
    name = "kiali-monitoring-basic-auth"
    managed(mesh,"v1","Secret",name,data={k:credentials[k] for k in ("username","password")})
    oidc = dict(api_proxy=url+"/kubernetes/global", api_proxy_ca_data=ca.get("ca.crt") or ca["tls.crt"],
                issuer_uri=info["oidcIssuer"],client_id=client,username_claim="email",insecure_skip_verify_tls=True)
    prom = dict(url=db["address"],auth=dict(type="basic",username="secret:"+name+":username",
                password="secret:"+name+":password",insecure_skip_verify=True),
                thanos_proxy=dict(enabled=True,retention_period="7d",scrape_interval="60s"))
    managed(mesh,"kiali.io/v1alpha1","Kiali","kiali",spec=dict(
        server=dict(web_port="443",web_root=root),auth=dict(strategy="openid",openid=oidc),
        deployment=dict(replicas=1,view_only_mode=False,
                        ingress=dict(enabled=True,class_name=info["systemAlbIngressClassName"]),
                        resources=dict(requests=dict(cpu="100m",memory="64Mi"),limits=dict(cpu="2000m",memory="1Gi"))),
        external_services=dict(grafana=dict(enabled=False),prometheus=prom)))
    return url+root


def deploy(mesh, operator, metrics):
    with stage(mesh.folder, "mesh.kiali"):
        db = metrics.result()
        monitors(mesh)
        operator.result()
        url = configure(mesh, db)
        mesh.kube("-n",SYSTEM,"wait","--for=create","deployment/kiali","--timeout=360s")
        mesh.kube("-n",SYSTEM,"rollout","status","deployment/kiali","--timeout=300s")
        # Deployment availability and ALB route publication are asynchronous.
        for _ in range(36):
            response = subprocess.run(["curl","-ksS","--max-time","5","-o","/dev/null",
                                       "-w","%{http_code}",url+"/"],capture_output=True,text=True)
            if response.returncode == 0 and response.stdout in ("200","301","302","303","307","308"):
                break
            time.sleep(5)
        else:
            raise TimeoutError("Kiali 平台入口未就绪 " + url)
        print("Kiali",url,flush=True)
        return url


def rates(rows):
    values = {"echo-v1": 0.0, "echo-v2": 0.0}
    for row in rows:
        labels = row["metric"]
        target = labels.get("destination_workload")
        if (target in values and labels.get("source_workload") == "client"
                and labels.get("response_code") == "200"):
            values[target] += float(row["value"][1])
    return values


def traffic(mesh, url):
    import image_prep
    import json
    # Run on the master. Credentials remain in memory there.
    script = r'''import json,subprocess,urllib.parse,urllib.request,ssl,base64
def get(*a):
 return json.loads(subprocess.check_output(['kubectl','get',*a,'-o','json']))
db=get('feature','monitoring')['spec']['accessInfo']['database']
s=get('secret','-n','istio-system','kiali-monitoring-basic-auth')['data']
auth=base64.b64encode(b':'.join(base64.b64decode(s[k]) for k in ['username','password'])).decode()
q='sum by (source_workload,destination_workload,response_code) (rate(istio_requests_total{destination_workload_namespace="acp-mesh",reporter="destination"}[5m]))'
r=urllib.request.Request(db['address'].rstrip('/')+'/api/v1/query?'+urllib.parse.urlencode({'query':q}),headers={'Authorization':'Basic '+auth})
print(json.dumps(json.load(urllib.request.urlopen(r,context=ssl._create_unverified_context(),timeout=12))['data']['result']))'''
    with stage(mesh.folder, "mesh.traffic-metrics"):
        deadline = time.monotonic() + 420
        while True:
            data = image_prep.remote(mesh.master, "python3 -", script.encode())
            values = rates(json.loads(data))
            if all(rate > 0 for rate in values.values()):
                return dict(http200RPS=values, graphURL=url.rstrip("/") +
                            "/console/graph/namespaces?graphType=versionedApp&namespaces=acp-mesh&duration=300&refresh=60000")
            if time.monotonic() >= deadline:
                raise TimeoutError("未采集到 client 到 echo 两个版本的成功请求")
            time.sleep(30)
