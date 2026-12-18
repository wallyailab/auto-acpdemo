from __future__ import annotations

import secrets
from dataclasses import dataclass
from typing import Any, Callable, Dict, Iterable, List, Optional

from .config import Environment

def _demo_value(env):
    """Keep the probe value stable across plan, apply and drift checks."""
    import hashlib
    import os
    from pathlib import Path
    import tempfile
    root = Path.home() / ".local" / "state" / "acp-demo"
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    scope = str(env.path.resolve()) + "|" + env.namespace
    path = root / hashlib.sha256(scope.encode()).hexdigest()
    if not path.exists():
        with tempfile.NamedTemporaryFile(dir=root, mode="w") as temp:
            temp.write(secrets.token_hex(24))
            temp.flush()
            try:
                os.link(temp.name, path)
            except FileExistsError:
                pass
    return path.read_text()


LABEL_MANAGER = "app.kubernetes.io/managed-by"
LABEL_VALUE = "acp-autodemo"
LABEL_DEMO = "acp.autodemo/demo-id"

DEMO_PAGE_HTML = r'''<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>ACP Container Platform Demo</title>
  <style>
    :root { color-scheme: dark; --bg:#0b1220; --panel:#111c2e; --panel2:#16263e; --text:#edf4ff; --muted:#9fb2cc; --cyan:#55d6be; --blue:#70a7ff; --line:#28405f; }
    * { box-sizing:border-box; } body { margin:0; font:15px/1.55 Inter,ui-sans-serif,system-ui,-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif; color:var(--text); background:linear-gradient(135deg,#0b1220 0%,#101c31 55%,#10253a 100%); }
    .wrap { max-width:1180px; margin:0 auto; padding:32px 22px 54px; } .hero { display:flex; gap:24px; align-items:flex-start; justify-content:space-between; padding:28px; border:1px solid var(--line); border-radius:20px; background:linear-gradient(135deg,rgba(27,48,78,.95),rgba(17,28,46,.9)); box-shadow:0 20px 50px rgba(0,0,0,.22); }
    .eyebrow { color:var(--cyan); letter-spacing:.16em; font-size:12px; font-weight:700; } h1 { margin:8px 0 8px; font-size:clamp(28px,5vw,48px); line-height:1.05; } h2 { margin:0 0 8px; font-size:20px; } p { color:var(--muted); margin:8px 0 0; } .badge { white-space:nowrap; border:1px solid rgba(85,214,190,.55); color:var(--cyan); padding:8px 12px; border-radius:999px; font-weight:700; font-size:13px; }
    .grid { display:grid; grid-template-columns:repeat(12,1fr); gap:16px; margin-top:16px; } .card { grid-column:span 3; padding:20px; border:1px solid var(--line); border-radius:16px; background:rgba(17,28,46,.84); } .card strong { display:block; font-size:28px; color:var(--blue); } .card span { color:var(--muted); }
    .panel { grid-column:span 6; padding:22px; border:1px solid var(--line); border-radius:16px; background:rgba(17,28,46,.84); } .wide { grid-column:span 12; } .steps { display:grid; grid-template-columns:repeat(4,1fr); gap:10px; margin-top:16px; } .step { padding:14px; border-radius:12px; background:var(--panel2); border:1px solid #2c4668; } .step b { color:var(--cyan); display:block; margin-bottom:4px; }
    .endpoints { display:grid; grid-template-columns:repeat(2,1fr); gap:10px; margin-top:14px; } code { color:#c8dcff; background:#0b1526; padding:3px 7px; border-radius:6px; } .endpoint { display:flex; justify-content:space-between; gap:12px; padding:10px 12px; border:1px solid #253c5a; border-radius:10px; } .endpoint a { color:var(--blue); text-decoration:none; } .footer { color:var(--muted); text-align:center; margin-top:22px; font-size:13px; }
    @media (max-width:760px) { .hero { flex-direction:column; } .card,.panel,.wide { grid-column:span 12; } .steps,.endpoints { grid-template-columns:1fr; } }
  </style>
</head>
<body>
  <div class="wrap">
    <header class="hero">
      <div><div class="eyebrow">ALAUDA CONTAINER PLATFORM · HANDS-ON DEMO</div><h1>Container Platform Launchpad</h1><p>Explore workload delivery, configuration, service health, and operational signals from one small ACP environment.</p></div>
      <div class="badge" id="health">● checking health</div>
    </header>
    <section class="grid">
      <article class="card"><strong>01</strong><span>Workload delivery</span><p>Deployment and Service keep the application reachable.</p></article>
      <article class="card"><strong>02</strong><span>Configuration</span><p>ConfigMap and Secret values are injected at runtime.</p></article>
      <article class="card"><strong>03</strong><span>Release control</span><p>Change a version, watch a rollout, then restore the baseline.</p></article>
      <article class="card"><strong>04</strong><span>Observability</span><p>Health, readiness, version, and application metrics are available.</p></article>
      <article class="panel"><h2>Deployment flow</h2><p>Use the Console or the Kubernetes API to follow the same path a production team uses.</p><div class="steps"><div class="step"><b>01 · Plan</b>Choose a small, repeatable workload.</div><div class="step"><b>02 · Apply</b>Create configuration, identity, and routing.</div><div class="step"><b>03 · Observe</b>Read health, events, logs, and metrics.</div><div class="step"><b>04 · Restore</b>Return the environment to its baseline.</div></div></article>
      <article class="panel"><h2>Live endpoints</h2><p>These endpoints are intentionally simple so a customer can verify behavior from a browser or a terminal.</p><div class="endpoints"><div class="endpoint"><span>Health</span><a href="/healthz"><code>/healthz</code></a></div><div class="endpoint"><span>Readiness</span><a href="/readyz"><code>/readyz</code></a></div><div class="endpoint"><span>Release marker</span><a href="/version"><code>/version</code></a></div><div class="endpoint"><span>App metric</span><a href="/metrics"><code>/metrics</code></a></div></div></article>
      <article class="panel wide"><h2>What to look for in ACP</h2><p>Open the workload in Console and correlate the page with its Deployment, Pod, Service, labels, probes, resource requests, and events. The page is static by design; the status badge below is fetched from the running container so the browser check still exercises the live Service path.</p></article>
    </section>
    <div class="footer">ACP Container Demo · English customer walkthrough · no credentials are displayed</div>
  </div>
  <script>fetch('/healthz',{cache:'no-store'}).then(r=>{document.getElementById('health').textContent=r.ok?'● operational':'● check failed';}).catch(()=>{document.getElementById('health').textContent='● unreachable';});</script>
</body>
</html>
'''

BUSYBOX_WEB = r'''set -eu
mkdir -p /tmp/acp-www/cgi-bin
printf 'ok\n' > /tmp/acp-www/healthz
printf 'ok\n' > /tmp/acp-www/readyz
printf '%s\n' "${DEMO_VERSION:-v1}" > /tmp/acp-www/version
cat > /tmp/acp-www/index.html <<'HTML'
''' + DEMO_PAGE_HTML + r'''
HTML
# ConfigMap pages are mounted read-only; copy the managed page into the
# writable document root before starting BusyBox.
if [ -f /tmp/acp-site/index.html ]; then cp /tmp/acp-site/index.html /tmp/acp-www/index.html; fi
printf 'acp_demo_up 1\n' > /tmp/acp-www/metrics
cat > /tmp/acp-www/cgi-bin/config <<'CGI'
#!/bin/sh
printf 'Content-Type: application/json\r\n\r\n'
env_ok=false; file_ok=false; config_ok=false
[ -n "${DEMO_SECRET:-}" ] && env_ok=true
[ -f /demo-secret/DEMO_SECRET ] && [ "$(cat /demo-secret/DEMO_SECRET)" = "${DEMO_SECRET:-}" ] && [ "$env_ok" = true ] && file_ok=true
[ "${DEMO_MESSAGE:-}" = 'ACP demo configuration' ] && [ -f /demo-config/DEMO_MESSAGE ] && config_ok=true
printf '{"config_matches":%s,"secret_env_matches":%s,"secret_file_matches":%s}\n' "$config_ok" "$env_ok" "$file_ok"
CGI
chmod +x /tmp/acp-www/cgi-bin/config
echo acp-demo-http-ready
exec busybox httpd -f -p 8080 -h /tmp/acp-www
'''


@dataclass(frozen=True)
class DemoDefinition:
    demo_id: str
    title: str
    description: str
    build: Callable[[Environment], List[Dict[str, Any]]]
    required_capabilities: tuple[str, ...] = ()


def _labels(demo_id: str) -> Dict[str, str]:
    return {LABEL_MANAGER: LABEL_VALUE, LABEL_DEMO: demo_id}


def _meta(name: str, namespace: str, demo_id: str) -> Dict[str, Any]:
    return {"name": name, "namespace": namespace, "labels": _labels(demo_id)}


def _uses_busybox(env: Environment, image: str, runtime: Optional[str] = None) -> bool:
    selected = runtime or env.registry.get("web_runtime", "nginx-static")
    repository = image.rsplit("/", 1)[-1].split(":")[0].split("@")[0]
    return selected == "busybox-httpd" or (selected == "nginx-static" and repository == "alpine")


def _site_mount(env: Environment, image: str, runtime: Optional[str] = None) -> Dict[str, Any]:
    path = "/tmp/acp-site/index.html" if _uses_busybox(env, image, runtime) else "/usr/share/nginx/html/index.html"
    return {"name": "demo-site", "mountPath": path, "subPath": "index.html", "readOnly": True}


def _container(env: Environment, name: str, image: str, port: int = 8080, command: Optional[List[str]] = None, runtime: Optional[str] = None) -> Dict[str, Any]:
    defaults = env.defaults
    result: Dict[str, Any] = {
        "name": name,
        "image": image,
        "ports": [{"name": "http", "containerPort": port}],
        "imagePullPolicy": "Never" if env.registry.get("preloaded") else "IfNotPresent",
        "resources": {"requests": {"cpu": defaults.get("cpu_request", "10m"), "memory": defaults.get("memory_request", "32Mi")}, "limits": {"cpu": defaults.get("cpu_limit", "200m"), "memory": defaults.get("memory_limit", "128Mi")}},
        "readinessProbe": {"httpGet": {"path": "/readyz", "port": port}, "periodSeconds": 5},
        "livenessProbe": {"httpGet": {"path": "/healthz", "port": port}, "periodSeconds": 10},
    }
    if command:
        result["command"] = command
    elif _uses_busybox(env, image, runtime):
        result["command"] = ["sh", "-c", BUSYBOX_WEB]
    else:
        # The official nginx image listens on 80 by default.  ACP probes and
        # Services use the common Demo port 8080, so make that change explicit
        # and create the probe/version files before nginx starts.
        result["command"] = ["sh", "-c", "set -eu; sed -i -E 's/listen[[:space:]]+80;/listen 8080;/' /etc/nginx/conf.d/default.conf; printf 'ok\\n' > /usr/share/nginx/html/healthz; printf 'ok\\n' > /usr/share/nginx/html/readyz; printf '%s\\n' \"${DEMO_VERSION:-v1}\" > /usr/share/nginx/html/version; printf 'acp_demo_up 1\\n' > /usr/share/nginx/html/metrics; exec nginx -g 'daemon off;'"]
    return result


def _pod_spec(env: Environment, containers: List[Dict[str, Any]], service_account: Optional[str] = None, volumes: Optional[List[dict]] = None) -> Dict[str, Any]:
    spec: Dict[str, Any] = {"containers": containers}
    if env.defaults.get('tolerations'):
        spec['tolerations'] = env.defaults['tolerations']
    pull_secret = env.registry.get("image_pull_secret")
    if pull_secret:
        spec["imagePullSecrets"] = [{"name": pull_secret}]
    if service_account:
        spec["serviceAccountName"] = service_account
    if volumes:
        spec["volumes"] = volumes
    return spec


def _deployment(env: Environment, demo_id: str, name: str, image: str, replicas: int = 1, env_vars: Optional[List[dict]] = None, site_config_name: Optional[str] = None, runtime: Optional[str] = None) -> Dict[str, Any]:
    labels = _labels(demo_id)
    container = _container(env, name, image, runtime=runtime)
    if env_vars:
        container["env"] = env_vars
    pod = _pod_spec(env, [container])
    if site_config_name:
        pod.setdefault("volumes", []).append({"name": "demo-site", "configMap": {"name": site_config_name, "items": [{"key": "index.html", "path": "index.html"}]}})
        container.setdefault("volumeMounts", []).append(_site_mount(env, image, runtime))
    return {"apiVersion": "apps/v1", "kind": "Deployment", "metadata": _meta(name, env.namespace, demo_id), "spec": {"replicas": replicas, "selector": {"matchLabels": labels}, "strategy": {"type": "RollingUpdate", "rollingUpdate": {"maxUnavailable": 0, "maxSurge": 1}}, "template": {"metadata": {"labels": labels}, "spec": pod}}}


def _site_configmap(env: Environment, demo_id: str, name: str, title: str) -> Dict[str, Any]:
    return {"apiVersion": "v1", "kind": "ConfigMap", "metadata": _meta(name, env.namespace, demo_id), "data": {"index.html": DEMO_PAGE_HTML.replace("Container Platform Launchpad", title, 1)}}


def _service(env: Environment, demo_id: str, name: str, selector: Optional[dict] = None) -> Dict[str, Any]:
    return {"apiVersion": "v1", "kind": "Service", "metadata": _meta(name, env.namespace, demo_id), "spec": {"type": "ClusterIP", "selector": selector or _labels(demo_id), "ports": [{"name": "http", "port": 80, "targetPort": "http"}]}}


def _web_basic(env: Environment) -> List[Dict[str, Any]]:
    demo = "web-basic"
    name = "acp-demo-web"
    site = name + "-site"
    resources = [_site_configmap(env, demo, site, "ACP Web Workload Demo"), _deployment(env, demo, name, env.image("web", "docker.io/library/nginx:1.27-alpine"), int(env.demos.get("web_basic", {}).get("replicas", 1)), site_config_name=site), _service(env, demo, name)]
    if env.demos.get("web_basic", {}).get("live_backend"):
        # Resolve the Service for each request so startup does not depend on deployment order.
        pod = resources[1]["spec"]["template"]["spec"]
        server = pod["containers"][0]
        if _uses_busybox(env, server["image"]):
            raise ValueError("live_backend requires the Nginx web image")
        page = resources[0]["data"]["index.html"]
        panel = """<article class="panel wide"><h2>实时服务调用</h2>
<div style="display:flex;align-items:center;gap:14px;flex-wrap:wrap;margin:16px 0">
<b>浏览器</b> → <b>Gateway</b> → <b>acp-demo-web</b> → <b>acp-demo-config</b></div>
<button id="probe" style="border:0;border-radius:8px;padding:10px 18px;background:#55e4d1;color:#071525;font-weight:bold;cursor:pointer">发起请求</button>
<output id="response" aria-live="polite" style="padding:12px"></output>
<script>
const probe=document.getElementById('probe'), responseBox=document.getElementById('response');
probe.onclick=async()=>{
  probe.disabled=true;
  responseBox.textContent='请求中…';
  const start=performance.now();
  try {
    const r=await fetch('/api/config',{cache:'no-store',signal:AbortSignal.timeout(8000)});
    const data=await r.json();
    if(!r.ok||!data.config_matches||!data.secret_env_matches||!data.secret_file_matches) throw Error();
    responseBox.textContent='GET /api/config · HTTP '+r.status+' · '+Math.round(performance.now()-start)+' ms · 后端配置校验通过';
  } catch(e) { responseBox.textContent='调用失败，请检查后端服务与配置'; }
  finally {probe.disabled=false;}
};
probe.click();
</script></article>"""
        resources[0]["data"]["index.html"] = page.replace('<section class="grid">','<section class="grid">'+panel)
        server["command"][-1] = server["command"][-1].replace("exec nginx", r"""dns=$(awk '/^nameserver / {print $2;exit}' /etc/resolv.conf)
test -n "$dns"
cat > /etc/nginx/conf.d/default.conf <<NGINX
server {
    listen 8080;
    root /usr/share/nginx/html;
    location = /api/config {
        resolver $dns valid=10s ipv6=off;
        set \$backend acp-demo-config.NAMESPACE.svc.cluster.local;
        proxy_pass http://\$backend/cgi-bin/config;
        proxy_pass_request_headers off;
        proxy_connect_timeout 3s;
        proxy_read_timeout 5s;
    }
}
NGINX
exec nginx""".replace("NAMESPACE",env.namespace))
    service = next(item for item in resources if item["kind"] == "Service")
    mode = env.exposure.get("mode", "internal")
    if mode in ('nodeport', 'loadbalancer'):
        service['spec']['type'] = 'NodePort' if mode == 'nodeport' else 'LoadBalancer'
        if mode == 'nodeport' and env.exposure.get('node_port'):
            service['spec']['ports'][0]['nodePort'] = int(env.exposure['node_port'])
    if mode == "ingress":
        host = env.demos.get("web_basic", {}).get("host") or f"{name}.{env.exposure.get('base_domain', 'localhost')}"
        ingress = {"apiVersion": "networking.k8s.io/v1", "kind": "Ingress", "metadata": _meta(name, env.namespace, demo), "spec": {"rules": [{"host": host, "http": {"paths": [{"path": "/", "pathType": "Prefix", "backend": {"service": {"name": name, "port": {"number": 80}}}}]}}]}}
        if env.exposure.get("ingress_class"):
            ingress["spec"]["ingressClassName"] = env.exposure["ingress_class"]
        resources.append(ingress)
    elif mode == "httproute":
        host = env.demos.get("web_basic", {}).get("host") or f"{name}.{env.exposure.get('base_domain', 'localhost')}"
        resources.append({"apiVersion": "gateway.networking.k8s.io/v1", "kind": "HTTPRoute", "metadata": _meta(name, env.namespace, demo), "spec": {"hostnames": [host], "rules": [{"matches": [{"path": {"type": "PathPrefix", "value": "/"}}], "backendRefs": [{"name": name, "port": 80}]}]}})
    return resources


def _config_secret(env: Environment) -> List[Dict[str, Any]]:
    demo = "config-secret"
    name = "acp-demo-config"
    config = {"apiVersion": "v1", "kind": "ConfigMap", "metadata": _meta(name, env.namespace, demo), "data": {"DEMO_MESSAGE": "ACP demo configuration"}}
    secret = {"apiVersion": "v1", "kind": "Secret", "metadata": _meta(name, env.namespace, demo), "type": "Opaque", "stringData": {"DEMO_SECRET": _demo_value(env)}}
    deployment = _deployment(env, demo, name, env.image("config_secret", "docker.io/library/busybox:1.36.1"), 1, [{"name": "DEMO_MESSAGE", "valueFrom": {"configMapKeyRef": {"name": name, "key": "DEMO_MESSAGE"}}}, {"name": "DEMO_SECRET", "valueFrom": {"secretKeyRef": {"name": name, "key": "DEMO_SECRET"}}}], runtime="busybox-httpd")
    pod = deployment['spec']['template']['spec']
    pod['volumes'] = [{'name': 'config', 'configMap': {'name': name}}, {'name': 'secret', 'secret': {'secretName': name}}]
    pod['containers'][0]['volumeMounts'] = [{'name': 'config', 'mountPath': '/demo-config', 'readOnly': True}, {'name': 'secret', 'mountPath': '/demo-secret', 'readOnly': True}]
    return [config, secret, deployment, _service(env, demo, name)]


def _release(env: Environment) -> List[Dict[str, Any]]:
    site = "acp-demo-release-site"
    deployment = _deployment(env, "release-rollback", "acp-demo-release", env.image("web", "docker.io/library/nginx:1.27-alpine"), 1, site_config_name=site)
    deployment['spec']['template']['spec']['containers'][0]['env'] = [{'name': 'DEMO_VERSION', 'value': 'v1'}]
    return [_site_configmap(env, "release-rollback", site, "ACP Release and Rollback Demo"), deployment, _service(env, "release-rollback", "acp-demo-release")]


def _stateful(env: Environment) -> List[Dict[str, Any]]:
    demo = "stateful-storage"
    name = "acp-demo-stateful"
    volume_claim = {"metadata": {"name": "data", "labels": _labels(demo)}, "spec": {"accessModes": ["ReadWriteOnce"], "resources": {"requests": {"storage": env.defaults.get("storage_size", "256Mi")}}}}
    if env.defaults.get("storage_class"):
        volume_claim["spec"]["storageClassName"] = env.defaults["storage_class"]
    site = name + "-site"
    container = _container(env, name, env.image("stateful", "docker.io/library/nginx:1.27-alpine"))
    container["volumeMounts"] = [{"name": "data", "mountPath": "/data"}]
    pod = _pod_spec(env, [container])
    pod.setdefault("volumes", []).append({"name": "demo-site", "configMap": {"name": site, "items": [{"key": "index.html", "path": "index.html"}]}})
    container["volumeMounts"].append(_site_mount(env, container["image"]))
    return [_site_configmap(env, demo, site, "ACP Stateful Storage Demo"), {"apiVersion": "apps/v1", "kind": "StatefulSet", "metadata": _meta(name, env.namespace, demo), "spec": {"serviceName": name, "replicas": 1, "selector": {"matchLabels": _labels(demo)}, "template": {"metadata": {"labels": _labels(demo)}, "spec": pod}, "volumeClaimTemplates": [volume_claim]}}, {"apiVersion": "v1", "kind": "Service", "metadata": _meta(name, env.namespace, demo), "spec": {"clusterIP": "None", "selector": _labels(demo), "ports": [{"port": 80, "targetPort": "http"}]}}]


def _jobs(env: Environment) -> List[Dict[str, Any]]:
    demo = "jobs"
    image = env.image("worker", "busybox:1.36")
    worker = {'name': 'worker', 'image': image, 'imagePullPolicy': 'Never' if env.registry.get('preloaded') else 'IfNotPresent', 'command': ['sh', '-c', 'echo acp-demo-job; sleep 1'], 'resources': {'requests': {'cpu': env.defaults.get('cpu_request','10m'), 'memory': env.defaults.get('memory_request','32Mi')}, 'limits': {'cpu': env.defaults.get('cpu_limit','200m'), 'memory': env.defaults.get('memory_limit','128Mi')}}}
    pod = dict(_pod_spec(env, [worker]), restartPolicy='Never')
    cron_pod = dict(_pod_spec(env, [dict(worker, command=['sh','-c','echo acp-demo-cronjob'])]), restartPolicy='Never')
    return [{"apiVersion": "batch/v1", "kind": "Job", "metadata": _meta("acp-demo-job", env.namespace, demo), "spec": {"backoffLimit": 1, "template": {"metadata": {"labels": _labels(demo)}, "spec": pod}}}, {"apiVersion": "batch/v1", "kind": "CronJob", "metadata": _meta("acp-demo-cron", env.namespace, demo), "spec": {"schedule": "*/5 * * * *", "concurrencyPolicy": "Forbid", "successfulJobsHistoryLimit": 1, "failedJobsHistoryLimit": 1, "jobTemplate": {"spec": {"backoffLimit": 0, "activeDeadlineSeconds": 30, "template": {"metadata": {"labels": _labels(demo)}, "spec": cron_pod}}}}}]


def _hpa(env: Environment) -> List[Dict[str, Any]]:
    demo = "hpa"
    name = "acp-demo-hpa"
    settings = env.demos.get("hpa", {})
    site = name + "-site"
    return [_site_configmap(env, demo, site, "ACP Autoscaling Demo"), _deployment(env, demo, name, env.image("web", "docker.io/library/nginx:1.27-alpine"), int(settings.get("min_replicas", 1)), site_config_name=site), _service(env, demo, name), {"apiVersion": "autoscaling/v2", "kind": "HorizontalPodAutoscaler", "metadata": _meta(name, env.namespace, demo), "spec": {"scaleTargetRef": {"apiVersion": "apps/v1", "kind": "Deployment", "name": name}, "minReplicas": int(settings.get("min_replicas", 1)), "maxReplicas": int(settings.get("max_replicas", 2)), "metrics": [{"type": "Resource", "resource": {"name": "cpu", "target": {"type": "Utilization", "averageUtilization": int(settings.get("cpu_target", 70))}}}]}}]


def _rbac(env: Environment) -> List[Dict[str, Any]]:
    demo = "rbac"
    name = "acp-demo-reader"
    return [{"apiVersion": "v1", "kind": "ServiceAccount", "metadata": _meta(name, env.namespace, demo)}, {"apiVersion": "rbac.authorization.k8s.io/v1", "kind": "Role", "metadata": _meta(name, env.namespace, demo), "rules": [{"apiGroups": [""], "resources": ["pods"], "verbs": ["get", "list", "watch"]}]}, {"apiVersion": "rbac.authorization.k8s.io/v1", "kind": "RoleBinding", "metadata": _meta(name, env.namespace, demo), "subjects": [{"kind": "ServiceAccount", "name": name, "namespace": env.namespace}], "roleRef": {"apiGroup": "rbac.authorization.k8s.io", "kind": "Role", "name": name}}]


def _network(env: Environment) -> List[Dict[str, Any]]:
    demo = "network-policy"
    name = "acp-demo-network"
    labels = _labels(demo)
    site = name + "-site"
    return [_site_configmap(env, demo, site, "ACP Network Policy Demo"), _deployment(env, demo, name, env.image("web", "docker.io/library/nginx:1.27-alpine"), 1, site_config_name=site), _service(env, demo, name), {"apiVersion": "networking.k8s.io/v1", "kind": "NetworkPolicy", "metadata": _meta(name, env.namespace, demo), "spec": {"podSelector": {"matchLabels": labels}, "policyTypes": ["Ingress"], "ingress": [{"from": [{"podSelector": {"matchLabels": {"acp.autodemo/access": "allowed"}}}], "ports": [{"protocol": "TCP", "port": 8080}]}]}}]


def _observability(env: Environment) -> List[Dict[str, Any]]:
    site = "acp-demo-observe-site"
    return [_site_configmap(env, "observability", site, "ACP Observability Demo"), _deployment(env, "observability", "acp-demo-observe", env.image("web", "docker.io/library/nginx:1.27-alpine"), 1, site_config_name=site), _service(env, "observability", "acp-demo-observe")]


DEMO_CATALOG: Dict[str, DemoDefinition] = {
    "web-basic": DemoDefinition("web-basic", "基础 Web 应用", "Deployment、Service 与入口访问", _web_basic, ("workloads", "services")),
    "config-secret": DemoDefinition("config-secret", "配置与密钥", "ConfigMap 和 Secret 注入", _config_secret, ("workloads", "configuration")),
    "release-rollback": DemoDefinition("release-rollback", "滚动发布与回滚", "滚动更新和历史版本", _release, ("workloads",)),
    "stateful-storage": DemoDefinition("stateful-storage", "持久化应用", "StatefulSet 和 PVC", _stateful, ("workloads", "storage")),
    "jobs": DemoDefinition("jobs", "任务执行", "Job 和 CronJob", _jobs, ("jobs",)),
    "hpa": DemoDefinition("hpa", "自动扩缩容", "基于 CPU 的 HPA", _hpa, ("workloads", "metrics")),
    "rbac": DemoDefinition("rbac", "权限控制", "ServiceAccount、Role、RoleBinding", _rbac, ("rbac",)),
    "network-policy": DemoDefinition("network-policy", "网络策略", "允许和阻断入口流量", _network, ("network-policy",)),
    "observability": DemoDefinition("observability", "可观测性", "日志、事件和指标验证资源", _observability, ("workloads", "observability")),
}


def selected_demos(selection: str, env: Optional[Environment] = None) -> List[DemoDefinition]:
    if selection in ("configured", "selected"):
        configured = env.demos.get("selected", []) if env else []
        if not configured:
            raise ValueError("未配置 demos.selected，请使用 --demo 指定 Demo，或在配置文件中填写选择列表")
        selection = ",".join(configured)
    if selection in ("all", "*"):
        return list(DEMO_CATALOG.values())
    ids = [item.strip() for item in selection.split(",") if item.strip()]
    unknown = [item for item in ids if item not in DEMO_CATALOG]
    if unknown:
        raise ValueError("未知 Demo: " + ", ".join(unknown))
    return [DEMO_CATALOG[item] for item in ids]

