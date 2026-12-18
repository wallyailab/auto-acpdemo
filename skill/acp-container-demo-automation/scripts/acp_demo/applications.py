"""ACP Applications owns creation. The Kubernetes proxy is used for inspection."""
import time
from urllib.parse import quote

from .drift import differences
from .catalog import LABEL_MANAGER, LABEL_VALUE, LABEL_DEMO
from .client import ApiError, HttpAcpClient

VERSION = "app.k8s.io/v1beta1"


def enabled(env, demo):
    mode = env.acp.get("deployment_mode", "applications")
    if mode not in ("applications", "workloads"):
        raise ValueError("未知 deployment_mode")
    return mode == "applications" and demo != "rbac"


def application(env, demo, components):
    name = "acp-demo-" + demo
    return {
        "apiVersion": VERSION, "kind": "Application",
        "metadata": {"name": name, "namespace": env.namespace,
                     "labels": {LABEL_MANAGER: LABEL_VALUE, LABEL_DEMO: demo},
                     "annotations": {"app.alauda.io/display-name": name}},
        "spec": {"componentTemplates": components},
    }


def endpoint(env):
    return "/acp/v1/kubernetes/{}/namespaces/{}/applications".format(
        quote(env.cluster, safe=""), quote(env.namespace, safe=""))


def identity(obj):
    return obj["kind"], obj["metadata"]["name"]


class AssociationPending(ApiError):
    """A read after submission may precede the Applications controller."""


def wait_members(client, env, app):
    deadline = time.monotonic() + 60
    for attempt in range(31):
        try:
            return members(client, env, app)
        except ApiError as error:
            if not isinstance(error, AssociationPending) and error.status_code != 404:
                raise
            if attempt == 30 or time.monotonic() + 2 > deadline:
                raise ApiError(f"等待应用关联超时：{error}") from error
            client.wait(2)


def members(client, env, app, *, check_config=True):
    name = app["metadata"]["name"]
    live = client.get_resource(app)
    if not live:
        raise AssociationPending(f"Application/{name} 不存在")
    HttpAcpClient.check_ownership(live, app)
    if live.get("metadata", {}).get("deletionTimestamp") or live.get("status", {}).get("state") == "Failed":
        raise ApiError(f"Application/{name} 删除中或失败")
    objects = client.request("GET", endpoint(env) + "/" + name)
    if not isinstance(objects, list):
        raise ApiError(f"Application/{name} 组件清单格式异常")
    found = {}
    for obj in objects:
        if obj.get("metadata", {}).get("namespace") == env.namespace:
            found[identity(obj)] = obj
    drift = []
    missing = []
    for expected in app["spec"]["componentTemplates"]:
        key = identity(expected)
        if key not in found:
            missing.append(f"{key[0]}/{key[1]}")
            continue
        HttpAcpClient.check_ownership(found[key], expected)
        if check_config:
            drift.extend(differences(expected, found[key], app["metadata"]["labels"][LABEL_DEMO] == "hpa"))
    if drift:
        raise ApiError(f"Application/{name} 配置不一致，禁止复用：" + ", ".join(drift[:10]))
    if missing:
        raise AssociationPending(f"Application/{name} 未关联 " + ", ".join(missing))
    return found


def submit(client, env, app):
    name = app["metadata"]["name"]
    current = client.get_resource(app)
    if current:
        # Resume only an intact application. Never replace an unknown component set.
        wait_members(client, env, app)
        return "REUSED"
    for obj in app["spec"]["componentTemplates"]:
        if client.get_resource(obj) is not None:
            raise ApiError(f"Application/{name} 缺失但已有同名组件 {identity(obj)}，拒绝接管")
    try:
        client.request("POST", endpoint(env), json=app)
    except ApiError as error:
        if error.status_code not in (None, 408, 409, 502, 503, 504):
            raise
        # An ambiguous response must never trigger a second POST.
        wait_members(client, env, app)
        return "RECONCILED"
    wait_members(client, env, app)
    return "APPLIED"
