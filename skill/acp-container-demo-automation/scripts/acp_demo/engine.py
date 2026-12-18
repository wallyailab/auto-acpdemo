from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
import os
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

import requests

from .catalog import DEMO_CATALOG, DemoDefinition, LABEL_DEMO, LABEL_MANAGER, LABEL_VALUE, selected_demos
from .client import ApiError, BaseClient
from .config import Environment
from . import applications as apps


class EngineError(RuntimeError):
    pass


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _run_id() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S") + "-" + uuid.uuid4().hex[:8]


def _resources_for(env: Environment, demos: Iterable[DemoDefinition], run_id: Optional[str] = None) -> List[Dict[str, Any]]:
    resources: List[Dict[str, Any]] = []
    for demo in demos:
        for resource in demo.build(env):
            item = json.loads(json.dumps(resource))
            metadata = item.setdefault("metadata", {})
            labels = metadata.setdefault("labels", {})
            if labels.get(LABEL_MANAGER) != LABEL_VALUE or labels.get(LABEL_DEMO) != demo.demo_id:
                raise EngineError(f"Demo {demo.demo_id} 生成了不受管控的资源 {resource.get('kind')}/{metadata.get('name')}")
            if run_id:
                labels["acp.autodemo/run-id"] = run_id
            resources.append(item)
    return resources


def _resource_label(resource: Dict[str, Any]) -> str:
    metadata = resource.get("metadata", {})
    return f"{resource.get('kind', '?')}/{metadata.get('name', '?')}"


def _status_ready(resource: Dict[str, Any]) -> bool:
    kind = resource.get("kind")
    status = resource.get("status", {}) or {}
    spec = resource.get("spec", {}) or {}
    if kind in ("Deployment", "StatefulSet", "DaemonSet"):
        desired = int(status.get("desiredNumberScheduled", 1) if kind == "DaemonSet" else spec.get("replicas", 1))
        if status.get("observedGeneration", 0) < resource.get("metadata", {}).get("generation", 0):
            return False
        ready = status.get("readyReplicas", status.get("numberReady", 0))
        available = status.get("availableReplicas", ready)
        conditions = {item.get("type"): item for item in status.get("conditions", []) if isinstance(item, dict)}
        progressing = conditions.get("Progressing", {})
        if progressing.get("status") == "False" or progressing.get("reason") == "ProgressDeadlineExceeded":
            return False
        available_condition = conditions.get("Available", {})
        if available_condition and available_condition.get("status") != "True":
            return False
        return int(ready or 0) >= desired and int(available or 0) >= desired
    if kind == "Pod":
        if status.get("phase") != "Running" or resource.get("metadata", {}).get("deletionTimestamp"):
            return False
        containers = status.get("containerStatuses", [])
        return bool(containers) and all(item.get("ready") is True and not item.get("state", {}).get("waiting") for item in containers)
    if kind == "Job":
        return int(status.get("succeeded", 0) or 0) >= 1
    if kind in ("Service", "ConfigMap", "Secret", "Role", "RoleBinding", "ServiceAccount", "NetworkPolicy", "Ingress", "HTTPRoute", "PersistentVolumeClaim"):
        if kind == "PersistentVolumeClaim":
            return status.get("phase") == "Bound"
        return True
    if kind == "HorizontalPodAutoscaler":
        return any(x.get("type") == "ScalingActive" and x.get("status") == "True" for x in status.get("conditions", []))
    if kind == "CronJob":
        return True
    return True


def _check(name: str, status: str, detail: str, **extra: Any) -> Dict[str, Any]:
    result = {"name": name, "status": status, "detail": detail}
    result.update(extra)
    return result


def preflight(client: BaseClient, env: Environment, selection: str = "configured") -> Dict[str, Any]:
    demos = selected_demos(selection, env)
    checks: List[Dict[str, Any]] = []
    demo_checks: Dict[str, List[Dict[str, Any]]] = {d.demo_id: [] for d in demos}
    if not hasattr(client, 'kube_path'):
        return {"status": "PASS", "simulated": True, "checks": [], "demos": {d.demo_id: {"status": "PASS", "checks": []} for d in demos}}
    base = f"{client.prefix}/{env.cluster}"
    def probe(name: str, path: str, target: Optional[str] = None, predicate=None):
        try:
            body = client.probe(path)
            ok = predicate(body) if predicate else True
            result = _check(name, "PASS" if ok else "BLOCKED", "前置条件满足" if ok else "缺少所需能力或资源")
        except ApiError as exc:
            result = _check(name, "BLOCKED" if exc.status_code == 404 else "FAIL", str(exc))
        (demo_checks[target] if target else checks).append(result)
    probe('api-access', base + '/api/v1')
    if any(apps.enabled(env, d.demo_id) for d in demos):
        probe('applications-api', base + '/apis/' + apps.VERSION,
              predicate=lambda body: any(r.get('name') == 'applications' and 'create' in r.get('verbs', [])
                                         for r in body.get('resources', [])))
    probe('project-access', f'/apis/auth.alauda.io/v1/projects/{env.project}')
    probe('namespace-access', base + f'/api/v1/namespaces/{env.namespace}', predicate=lambda x: x.get('metadata',{}).get('labels',{}).get('cpaas.io/project') == env.project)
    for demo in demos:
        if demo.demo_id == 'stateful-storage':
            probe('storage', base + '/apis/storage.k8s.io/v1/storageclasses', demo.demo_id, lambda x: any(i['metadata']['name'] == env.defaults['storage_class'] for i in x.get('items',[])) if env.defaults.get('storage_class') else any(i['metadata'].get('annotations',{}).get('storageclass.kubernetes.io/is-default-class') == 'true' for i in x.get('items',[])))
        if demo.demo_id == 'hpa':
            probe('cpu-metrics', base + '/apis/metrics.k8s.io/v1beta1/nodes', demo.demo_id, lambda x: bool(x.get('items')))
        if demo.demo_id == 'web-basic' and env.exposure.get('mode') == 'ingress':
            probe('ingress-class', base + '/apis/networking.k8s.io/v1/ingressclasses', demo.demo_id, lambda x: any(i['metadata']['name'] == env.exposure.get('ingress_class') for i in x.get('items',[])))
        for resource in demo.build(env):
            try:
                client.list_resources(resource['apiVersion'], resource['kind'], env.namespace)
            except ApiError as exc:
                demo_checks[demo.demo_id].append(_check(resource['kind'] + '-api', 'BLOCKED' if exc.status_code == 404 else 'FAIL', str(exc)))
        if not demo_checks[demo.demo_id]:
            demo_checks[demo.demo_id].append(_check('resource-apis','PASS','所选 Demo 的资源 API 可读'))
    registry = env.registry.get('endpoint')
    if registry:
        try:
            response = requests.get(registry.rstrip('/') + '/v2/', verify=bool(env.acp.get('verify_ssl', True)), timeout=10)
            checks.append(_check('registry-transport', 'PASS' if response.status_code in (200,401) else 'BLOCKED', f'HTTP {response.status_code}，镜像拉取权限在实际 Pod 启动时验证'))
        except requests.RequestException as exc:
            checks.append(_check('registry-transport','BLOCKED',str(exc)))
    else:
        image_values = []
        for demo in demos:
            for resource in demo.build(env):
                template = resource.get('spec', {}).get('template') or resource.get('spec', {}).get('jobTemplate', {}).get('spec', {}).get('template', {})
                image_values.extend(c.get('image', '') for c in template.get('spec', {}).get('containers', []))
        public_only = bool(image_values) and all(image.startswith(('docker.io/', 'nginx:', 'busybox:')) for image in image_values)
        checks.append(_check('registry-transport', 'PASS' if public_only else 'BLOCKED', '选用固定 tag 的公网镜像；拉取权限和实际 imageID 仍须在 Pod 启动时验收' if public_only else '缺少 registry.endpoint，且所选镜像不是明确的公网镜像'))
    def overall(results):
        return 'FAIL' if any(x['status']=='FAIL' for x in results) else ('BLOCKED' if any(x['status']=='BLOCKED' for x in results) else 'PASS')
    by_demo = {key: {'status': overall(checks + values), 'checks': values} for key,values in demo_checks.items()}
    return {'status': overall(checks + [x for values in demo_checks.values() for x in values]), 'checked_at': _now(), 'cluster': env.cluster, 'project': env.project, 'namespace': env.namespace, 'checks': checks, 'demos': by_demo}


def plan(env: Environment, selection: str) -> Dict[str, Any]:
    demos = selected_demos(selection, env)
    resources = _resources_for(env, demos)
    summaries = []
    for demo in demos:
        if apps.enabled(env, demo.demo_id):
            app = apps.application(env, demo.demo_id, [])
            summaries.append(dict(kind="Application", apiVersion=apps.VERSION,
                                  name=app["metadata"]["name"], namespace=env.namespace,
                                  endpoint=apps.endpoint(env), components=[_resource_label(r) for r in resources
                                      if r["metadata"]["labels"][LABEL_DEMO] == demo.demo_id]))
    for item in resources:
        spec = item.get('spec', {})
        template = spec.get('template') or spec.get('jobTemplate', {}).get('spec', {}).get('template', {})
        summary = {"kind":item['kind'], "apiVersion":item['apiVersion'], "name":item['metadata']['name'], "namespace":item['metadata'].get('namespace')}
        if template:
            summary['replicas'] = spec.get('replicas', 1)
            summary['containers'] = [{'image':x['image'], 'resources':x.get('resources',{})} for x in template.get('spec',{}).get('containers',[])]
        if spec.get('volumeClaimTemplates'):
            summary['storage'] = [x['spec'] for x in spec['volumeClaimTemplates']]
        if item['kind'] == 'Service':
            summary['service_type'] = spec.get('type','ClusterIP')
        summaries.append(summary)
    return {"status": "PASS", "cluster": env.cluster, "project": env.project, "namespace": env.namespace, "demos": [{"id": demo.demo_id, "title": demo.title, "description": demo.description} for demo in demos], "resources": summaries}


def apply(client: BaseClient, env: Environment, selection: str, run_id: Optional[str] = None) -> Dict[str, Any]:
    run_id = run_id or _run_id()
    demos = selected_demos(selection, env)
    prerequisites = preflight(client, env, selection)
    applied: List[Dict[str, Any]] = []
    demo_results = []
    for demo in demos:
        condition = prerequisites['demos'][demo.demo_id]
        if condition['status'] != 'PASS':
            demo_results.append({'id': demo.demo_id, **condition})
            continue
        try:
            resources = _resources_for(env, [demo], run_id)
            if apps.enabled(env, demo.demo_id):
                app = apps.application(env, demo.demo_id, resources)
                action = apps.submit(client, env, app)
                applied.append(dict(resource=_resource_label(app), kind="Application",
                                    name=app["metadata"]["name"], status=action))
                demo_results.append(dict(id=demo.demo_id, status="APPLIED", detail=action))
                continue
            # Refuse collisions before changing any resources in this Demo.
            for resource in resources:
                existing = client.get_resource(resource)
                if existing is not None:
                    from .client import HttpAcpClient
                    HttpAcpClient.check_ownership(existing, resource)
            for resource in resources:
                client.apply_resource(resource)
                applied.append({'resource': _resource_label(resource), 'kind': resource['kind'], 'name': resource['metadata']['name'], 'status': 'APPLIED'})
            demo_results.append({'id': demo.demo_id, 'status': 'APPLIED', 'detail': '资源已提交；尚未完成就绪和行为验收'})
        except (ApiError, EngineError) as exc:
            demo_results.append({'id':demo.demo_id, 'status':'FAIL', 'detail':str(exc)})
    status = 'FAIL' if any(x['status']=='FAIL' for x in demo_results) else ('BLOCKED' if any(x['status']=='BLOCKED' for x in demo_results) else ('APPLIED' if any(x['status']=='APPLIED' for x in demo_results) else 'PASS'))
    return {'status':status, 'completion':False, 'run_id':run_id, 'operation':'apply', 'verification_performed':False, 'finished_at':_now(), 'cluster':env.cluster, 'project':env.project, 'namespace':env.namespace, 'demos':[d.demo_id for d in demos], 'demo_results':demo_results, 'preflight':prerequisites, 'resources':applied}


def verify_applications(client, env, selection):
    from .client import HttpAcpClient
    demos = [d for d in selected_demos(selection, env) if apps.enabled(env, d.demo_id)]

    def check(demo):
        app = apps.application(env, demo.demo_id, _resources_for(env, [demo]))
        label = demo.demo_id + "/" + _resource_label(app)
        # Give concurrent readers separate HTTP sessions with the same login.
        reader = client
        if len(demos) > 1 and isinstance(client, HttpAcpClient):
            reader = HttpAcpClient(client.config, token=client.token, timeout=client.timeout)
            reader.session.cookies.update(client.session.cookies)
        try:
            apps.wait_members(reader, env, app)
            return _check(label, "PASS", "Applications 已关联预期组件")
        except ApiError as exc:
            return _check(label, "FAIL", str(exc))
        finally:
            if reader is not client:
                reader.session.close()

    if len(demos) > 1:
        with ThreadPoolExecutor(max_workers=min(5, len(demos))) as pool:
            checks = list(pool.map(check, demos))
    else:
        checks = list(map(check, demos))
    return dict(status="PASS" if checks and all(c["status"] == "PASS" for c in checks) else "BLOCKED",
                operation="verify-applications", checks=checks)


def verify(client: BaseClient, env: Environment, selection: str, exercise: bool = False) -> Dict[str, Any]:
    demos = selected_demos(selection, env)
    prerequisites = preflight(client, env, selection)
    runnable = [d for d in demos if prerequisites['demos'][d.demo_id]['status'] == 'PASS']
    resources = _resources_for(env, runnable)
    checks = verify_applications(client, env, selection)["checks"]
    for demo in demos:
        condition = prerequisites['demos'][demo.demo_id]
        if condition['status'] != 'PASS':
            checks.append(_check(demo.demo_id+'/prerequisites', condition['status'], json.dumps(condition['checks'], ensure_ascii=False)))
    for resource in resources:
        label = _resource_label(resource)
        try:
            actual = client.get_resource(resource)
            deadline = time.monotonic() + float(env.defaults.get('timeout_seconds', 180))
            while actual is not None and not _status_ready(actual) and time.monotonic() < deadline:
                if actual.get('kind') == 'Job' and any(x.get('type') == 'Failed' and x.get('status') == 'True' for x in actual.get('status', {}).get('conditions', [])):
                    break
                client.wait(2)
                actual = client.get_resource(resource)
            if actual is None:
                checks.append(_check(label, "FAIL", "资源不存在"))
                continue
            labels = actual.get("metadata", {}).get("labels", {})
            if labels.get(LABEL_MANAGER) != LABEL_VALUE or labels.get(LABEL_DEMO) != resource.get("metadata", {}).get("labels", {}).get(LABEL_DEMO):
                checks.append(_check(label, "FAIL", "资源标签不符合 ACP Demo 管理范围"))
                continue
            checks.append(_check(resource['metadata']['labels'][LABEL_DEMO] + '/' + label, "PASS" if _status_ready(actual) else "BLOCKED", "资源已存在并达到预期状态" if _status_ready(actual) else "资源存在但尚未就绪"))
            if resource.get('kind') in ('Deployment', 'StatefulSet'):
                selector = (resource.get('spec', {}).get('selector') or {}).get('matchLabels', {})
                try:
                    pods = [pod for pod in client.list_resources('v1', 'Pod', env.namespace) if all(pod.get('metadata', {}).get('labels', {}).get(k) == v for k, v in selector.items())]
                    desired = int(resource.get('spec', {}).get('replicas', 1))
                    ready = sum(1 for pod in pods if _status_ready(pod))
                    pod_status = 'PASS' if ready >= desired else 'BLOCKED'
                    checks.append(_check(f"{resource['metadata']['labels'][LABEL_DEMO]}/{resource['kind']}-pods", pod_status, f"就绪 Pod {ready}/{desired}"))
                except ApiError as exc:
                    checks.append(_check(f"{resource['metadata']['labels'][LABEL_DEMO]}/{resource['kind']}-pods", 'BLOCKED' if exc.status_code == 404 else 'FAIL', str(exc)))
        except Exception as exc:
            checks.append(_check(label, "FAIL", str(exc)))
    endpoint = env.demos.get("web_basic", {}).get("host")
    mode = env.exposure.get("mode")
    if mode == 'nodeport' and any(d.demo_id == 'web-basic' for d in runnable):
        service = client.get_resource({'apiVersion':'v1','kind':'Service','metadata':{'name':'acp-demo-web','namespace':env.namespace}})
        if service and service.get('spec',{}).get('ports',[{}])[0].get('nodePort'):
            endpoint = env.exposure['node_address'] + ':' + str(service['spec']['ports'][0]['nodePort'])
    if any(d.demo_id == "web-basic" for d in runnable) and mode in ("ingress", "httproute", "nodeport") and endpoint:
        scheme = env.exposure.get("scheme", "http")
        url = env.exposure.get("verification_url") or f"{scheme}://{endpoint}/healthz"
        try:
            response = requests.get(url, headers={"Host": endpoint}, verify=bool(env.acp.get("verify_ssl", True)), timeout=10)
            checks.append(_check("web-basic/external-endpoint", "PASS" if response.status_code == 200 and response.text.strip() == "ok" else "FAIL", f"{url} 返回 HTTP {response.status_code}", url=url))
        except requests.RequestException as exc:
            checks.append(_check("web-basic/external-endpoint", "BLOCKED", f"无法从当前主机访问 {url}: {exc}", url=url))
    from .scenarios import run_checks
    checks.extend(run_checks(client, env, [d.demo_id for d in runnable], exercise=exercise))
    status = "FAIL" if any(item["status"] == "FAIL" for item in checks) else ("BLOCKED" if any(item["status"] == "BLOCKED" for item in checks) else "PASS")
    demo_results = []
    for demo in demos:
        relevant = [x for x in checks if x['name'].startswith(demo.demo_id+'/')]
        state = 'FAIL' if any(x['status']=='FAIL' for x in relevant) else ('BLOCKED' if any(x['status']=='BLOCKED' for x in relevant) else 'PASS')
        demo_results.append({'id':demo.demo_id, 'status':state, 'checks':relevant})
    return {"status": status, "operation": "verify", "checked_at": _now(), "cluster": env.cluster, "project": env.project, "namespace": env.namespace, "demos": [demo.demo_id for demo in demos], "demo_results": demo_results, "checks": checks, 'simulated': not hasattr(client,'request_text')}


def destroy(client: BaseClient, env: Environment, selection: str) -> Dict[str, Any]:
    demos = selected_demos(selection, env)
    resources = _resources_for(env, [d for d in demos if not apps.enabled(env, d.demo_id)])
    deleted: List[str] = []
    skipped: List[str] = []
    for demo in demos:
        if not apps.enabled(env, demo.demo_id):
            continue
        app = apps.application(env, demo.demo_id, _resources_for(env, [demo]))
        if not client.get_resource(app):
            skipped.append(_resource_label(app))
            continue
        found = apps.members(client, env, app)
        expected = {apps.identity(obj) for obj in app["spec"]["componentTemplates"]}
        if set(found) - expected - {apps.identity(app)}:
            raise ApiError("应用含其他组件，拒绝级联删除")
        client.request("DELETE", apps.endpoint(env) + "/" + app["metadata"]["name"])
        deleted.append(_resource_label(app))
    for resource in reversed(resources):
        labels = resource.get("metadata", {}).get("labels", {})
        label = _resource_label(resource)
        if labels.get(LABEL_MANAGER) != LABEL_VALUE or not labels.get(LABEL_DEMO):
            skipped.append(label)
            continue
        existing = client.get_resource(resource)
        if existing is None:
            continue
        from .client import HttpAcpClient
        HttpAcpClient.check_ownership(existing, resource)
        client.delete_resource(resource)
        deleted.append(label)
    return {"status": "PASS", "operation": "destroy", "finished_at": _now(), "cluster": env.cluster, "project": env.project, "namespace": env.namespace, "demos": [demo.demo_id for demo in demos], "deleted": deleted, "skipped": skipped}


def write_report(report: Dict[str, Any], directory: str = ".acp-demo/runs") -> Path:
    path = Path(directory)
    path.mkdir(parents=True, exist_ok=True)
    run_id = report.get("run_id") or datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S")
    target = path / f"{run_id}.json"
    target.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return target

