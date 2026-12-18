from __future__ import annotations

import json
import time
from dataclasses import dataclass
from typing import Any, Dict, Iterable, Optional, List, Tuple
from urllib.parse import parse_qs, quote, urljoin, urlparse

import requests
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import padding
import base64


class ApiError(RuntimeError):
    def __init__(self, message: str, status_code: Optional[int] = None, response: Any = None):
        super().__init__(message)
        self.status_code = status_code
        self.response = response


def _plural(kind: str) -> str:
    values = {"Deployment": "deployments", "StatefulSet": "statefulsets", "DaemonSet": "daemonsets", "Service": "services", "ConfigMap": "configmaps", "Secret": "secrets", "Job": "jobs", "CronJob": "cronjobs", "HorizontalPodAutoscaler": "horizontalpodautoscalers", "ServiceAccount": "serviceaccounts", "Role": "roles", "RoleBinding": "rolebindings", "NetworkPolicy": "networkpolicies", "Ingress": "ingresses", "HTTPRoute": "httproutes", "Pod": "pods", "PersistentVolumeClaim": "persistentvolumeclaims", "StorageClass": "storageclasses"}
    if kind in values:
        return values[kind]
    if kind.endswith("s"):
        return kind.lower()
    return kind.lower() + "s"


class BaseClient:
    def resource_path(self, resource: Dict[str, Any]) -> str:
        raise NotImplementedError

    def get_resource(self, resource: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        raise NotImplementedError

    def apply_resource(self, resource: Dict[str, Any]) -> Dict[str, Any]:
        raise NotImplementedError

    def delete_resource(self, resource: Dict[str, Any]) -> None:
        raise NotImplementedError

    def list_resources(self, api_version: str, kind: str, namespace: Optional[str] = None) -> List[Dict[str, Any]]:
        raise NotImplementedError

    def wait(self, seconds: float) -> None:
        time.sleep(seconds)


class HttpAcpClient(BaseClient):
    def __init__(self, config: Dict[str, Any], token: Optional[str] = None, username: Optional[str] = None, password: Optional[str] = None, timeout: int = 20):
        self.config = config
        self.base_url = str(config["endpoint"]).rstrip("/")
        self.cluster = str(config["cluster"])
        self.namespace = str(config["namespace"])
        self.prefix = str(config.get("kube_api_prefix", "/kubernetes")).rstrip("/")
        self.timeout = timeout
        self.session = requests.Session()
        self.session.verify = bool(config.get("verify_ssl", True))
        self.token = token
        if token:
            self.session.headers["Authorization"] = f"Bearer {token}"
        elif username and password:
            self._login(username, password)

    def _url(self, path: str) -> str:
        return urljoin(self.base_url + "/", path.lstrip("/"))

    def _login(self, username: str, password: str) -> None:
        auth = self.config.get("auth", {})
        if auth.get("mode", "oidc") == "legacy":
            path = auth.get("login_path", "/auth/v1/login")
            body = self._request_json("POST", path, json={"username": username, "password": password})
            token = body.get("token") or body.get("access_token") or body.get("data", {}).get("token")
        else:
            token = self._oidc_login(username, password, auth)
        if not token:
            raise ApiError("ACP 登录响应没有 token")
        self.token = token
        self.session.headers["Authorization"] = f"Bearer {token}"

    def _request_json(self, method: str, path: str, **kwargs: Any) -> Dict[str, Any]:
        try:
            response = self.session.request(method, self._url(path), timeout=self.timeout, **kwargs)
        except requests.RequestException as exc:
            raise ApiError(f"ACP 登录请求失败: {exc}") from exc
        if response.status_code >= 400:
            raise ApiError(f"ACP 登录失败: HTTP {response.status_code}", response.status_code)
        try:
            return response.json()
        except ValueError as exc:
            raise ApiError("ACP 登录响应不是 JSON") from exc

    def _oidc_login(self, username: str, password: str, auth: Dict[str, Any]) -> Optional[str]:
        redirect_uri = auth.get("redirect_uri", self.base_url + "/console-portal")
        login = self._request_json("GET", "/console/api/v2/token/login", params={"redirect_uri": redirect_uri})
        auth_url = login.get("auth_url")
        if not auth_url:
            raise ApiError("ACP OIDC 登录没有返回 auth_url")
        parsed = urlparse(auth_url)
        query = parsed.query
        dex_prefix = auth.get("dex_api_prefix", "/dex/api/v1").rstrip("/")
        authorize = self._request_json("GET", f"{dex_prefix}/authorize?{query}")
        request_id = authorize.get("req")
        if not request_id:
            raise ApiError("ACP OIDC 登录没有返回 req")
        pubkey = self._request_json("GET", auth.get("pubkey_path", "/dex/pubkey"))
        try:
            key = serialization.load_pem_public_key(pubkey["pubkey"].encode("utf-8"))
            payload = json.dumps({"ts": pubkey["ts"], "password": password}, separators=(",", ":")).encode("utf-8")
            encrypted = base64.b64encode(key.encrypt(payload, padding.PKCS1v15())).decode("ascii")
        except Exception as exc:
            raise ApiError(f"ACP OIDC 密码加密失败: {exc}") from exc
        connector = auth.get("connector", "local")
        result = self._request_json("POST", f"{dex_prefix}/authorize/{connector}", params={"req": request_id}, json={"account": username, "password": encrypted})
        redirect = result.get("redirect_url")
        if not redirect:
            raise ApiError("ACP OIDC 登录没有返回 redirect_url")
        parsed_redirect = urlparse(redirect)
        query_values = parse_qs(parsed_redirect.query)
        if not query_values.get("code"):
            raise ApiError("ACP OIDC 登录回调没有 code")
        if query_values.get("state", [""])[0] != login.get("state"):
            raise ApiError("ACP OIDC 登录回调 state 不匹配")
        callback = self._request_json("GET", "/console/api/v2/token/callback", params={"code": query_values["code"][0], "state": query_values.get("state", [""])[0]})
        return callback.get("id_token") or callback.get("token")

    def request(self, method: str, path: str, **kwargs: Any) -> Any:
        kwargs.setdefault("timeout", self.timeout)
        try:
            response = self.session.request(method, self._url(path), **kwargs)
        except requests.RequestException as exc:
            raise ApiError(f"ACP 请求失败 {method} {path}: {exc}") from exc
        if response.status_code >= 400:
            raise ApiError(f"ACP 请求失败 {method} {path.split('?')[0]}: HTTP {response.status_code}", response.status_code)
        if not response.content:
            return {}
        try:
            return response.json()
        except ValueError as exc:
            raise ApiError(f"ACP API 返回非 JSON 响应: {method} {path.split('?')[0]}", response.status_code) from exc

    def kube_path(self, api_version: str, kind: str, name: Optional[str] = None, namespace: Optional[str] = None) -> str:
        if api_version == "v1":
            group_path = "/api/v1"
        else:
            group, version = api_version.split("/", 1)
            group_path = f"/apis/{group}/{version}"
        path = f"{self.prefix}/{quote(self.cluster, safe='')}{group_path}"
        if namespace:
            path += f"/namespaces/{quote(namespace, safe='')}"
        path += f"/{_plural(kind)}"
        if name:
            path += f"/{quote(name, safe='')}"
        return path

    def resource_path(self, resource: Dict[str, Any]) -> str:
        metadata = resource.get("metadata", {})
        return self.kube_path(resource["apiVersion"], resource["kind"], metadata.get("name"), metadata.get("namespace"))

    def get_resource(self, resource: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        try:
            return self.request("GET", self.resource_path(resource))
        except ApiError as exc:
            if exc.status_code == 404:
                return None
            raise

    def apply_resource(self, resource: Dict[str, Any]) -> Dict[str, Any]:
        path = self.resource_path(resource)
        existing = self.get_resource(resource)
        if existing:
            self.check_ownership(existing, resource)
        headers = {"Content-Type": "application/apply-patch+yaml"}
        try:
            return self.request("PATCH", path + "?fieldManager=acp-autodemo", json=resource, headers=headers)
        except ApiError as exc:
            if exc.status_code not in (404, 405, 415):
                raise
        if existing:
            return self.request("PATCH", path, json=resource, headers={"Content-Type": "application/merge-patch+json"})
        return self.request("POST", path.rsplit("/", 1)[0], json=resource)

    @staticmethod
    def check_ownership(existing: Dict[str, Any], expected: Dict[str, Any]) -> None:
        actual_labels = existing.get("metadata", {}).get("labels", {})
        desired_labels = expected.get("metadata", {}).get("labels", {})
        for label in ("app.kubernetes.io/managed-by", "acp.autodemo/demo-id"):
            if not desired_labels.get(label) or actual_labels.get(label) != desired_labels[label]:
                raise ApiError(f"拒绝操作已有非受管资源 {expected['kind']}/{expected['metadata']['name']}")

    def delete_resource(self, resource: Dict[str, Any]) -> None:
        existing = self.get_resource(resource)
        if existing is None:
            return
        self.check_ownership(existing, resource)
        try:
            self.request("DELETE", self.resource_path(resource), json={"propagationPolicy": "Foreground", "preconditions": {"uid": existing["metadata"]["uid"], "resourceVersion": existing["metadata"]["resourceVersion"]}})
        except ApiError as exc:
            if exc.status_code != 404:
                raise

    def list_resources(self, api_version: str, kind: str, namespace: Optional[str] = None) -> List[Dict[str, Any]]:
        body = self.request("GET", self.kube_path(api_version, kind, namespace=namespace))
        return body.get("items", []) if isinstance(body, dict) else []

    def probe(self, path: str) -> Dict[str, Any]:
        return self.request("GET", path)

    def request_text(self, path: str) -> str:
        response = self.session.get(self._url(path), timeout=self.timeout)
        if response.status_code != 200:
            raise ApiError(f"ACP 文本 API {path.split('?')[0]} 返回 HTTP {response.status_code}", response.status_code)
        return response.text


class MemoryClient(BaseClient):
    """Deterministic client used by tests and local dry runs."""

    def __init__(self) -> None:
        self.resources: Dict[Tuple[str, str, str], Dict[str, Any]] = {}
        self.operations: List[str] = []

    def _key(self, resource: Dict[str, Any]) -> Tuple[str, str, str]:
        metadata = resource.get("metadata", {})
        return resource["apiVersion"], resource["kind"], f"{metadata.get('namespace', '')}/{metadata.get('name', '')}"

    def resource_path(self, resource: Dict[str, Any]) -> str:
        return "/memory/" + "/".join(self._key(resource))

    def get_resource(self, resource: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        return self.resources.get(self._key(resource))

    def apply_resource(self, resource: Dict[str, Any]) -> Dict[str, Any]:
        key = self._key(resource)
        current = self.resources.get(key, {})
        merged = json.loads(json.dumps(current))
        merged.update(json.loads(json.dumps(resource)))
        if resource["kind"] in {"Deployment", "StatefulSet", "DaemonSet"}:
            merged.setdefault("status", {})["readyReplicas"] = merged.get("spec", {}).get("replicas", 1)
        elif resource["kind"] == "Job":
            merged.setdefault("status", {})["succeeded"] = 1
        elif resource["kind"] == "HorizontalPodAutoscaler":
            merged.setdefault("status", {})["currentReplicas"] = merged.get("spec", {}).get("minReplicas", 1)
            merged['status']['conditions'] = [{'type':'ScalingActive','status':'True'}]
        self.resources[key] = merged
        self.operations.append("apply:" + ":".join(key))
        return merged

    def delete_resource(self, resource: Dict[str, Any]) -> None:
        self.resources.pop(self._key(resource), None)
        self.operations.append("delete:" + ":".join(self._key(resource)))

    def list_resources(self, api_version: str, kind: str, namespace: Optional[str] = None) -> List[Dict[str, Any]]:
        return [item for (version, item_kind, key), item in self.resources.items() if version == api_version and item_kind == kind and (namespace is None or key.startswith(namespace + "/"))]

    def probe(self, path: str) -> Dict[str, Any]:
        return {"status": "ok", "path": path}

    def request(self, method, path, **kwargs):
        """Simulate the Applications facade without sending an HTTP request."""
        parts = path.split("/")
        if len(parts) not in (8, 9) or parts[7] != "applications":
            raise ApiError("Unexpected simulated endpoint")
        if method == "POST":
            app = kwargs["json"]
            self.apply_resource(app)
            for item in app["spec"]["componentTemplates"]:
                self.apply_resource(item)
            return app
        app = self.resources.get(("app.k8s.io/v1beta1", "Application", parts[6] + "/" + parts[8]))
        if not app:
            raise ApiError("Missing application", 404)
        items = [app, *app["spec"]["componentTemplates"]]
        if method == "GET":
            return [self.get_resource(item) for item in items if self.get_resource(item)]
        if method == "DELETE":
            for item in reversed(items):
                self.delete_resource(item)
            return {}
        raise ApiError("Unexpected simulated operation")
