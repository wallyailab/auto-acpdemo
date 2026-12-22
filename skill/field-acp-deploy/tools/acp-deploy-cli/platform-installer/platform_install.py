#!/usr/bin/env python3
"""读取 ACP 平台部署 YAML，生成 installer 配置并提交安装 API。"""

from __future__ import annotations

import argparse
import base64
import json
import re
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

try:
    import yaml
except ImportError as exc:
    raise SystemExit("缺少 PyYAML 依赖，请先执行：python3 -m pip install pyyaml") from exc


BASE_DIR = Path(__file__).resolve().parent
ACP_DEPLOY_DIR = BASE_DIR.parent
if str(ACP_DEPLOY_DIR) not in sys.path:
    sys.path.insert(0, str(ACP_DEPLOY_DIR))

from acp_deploy_common.result import build_result, print_result_json, write_result_file  # noqa: E402
from acp_deploy_common.state import load_state, mark_stage_failed, mark_stage_started, mark_stage_succeeded, save_state, update_stage  # noqa: E402

VALUES_DIR = BASE_DIR / "values"
DEFAULT_VALUES_FILE = VALUES_DIR / "values.yaml"
FALLBACK_VALUES_FILE = VALUES_DIR / "platform-install-values.template.yaml"


def b64_text(value: str) -> str:
    return base64.b64encode(value.encode("utf-8")).decode("ascii")


def file_path(path: str) -> Path:
    return Path(path).expanduser()


def b64_file(path: str) -> str:
    return base64.b64encode(file_path(path).read_bytes()).decode("ascii")


def as_bool(value: Any, default: bool = False) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    return str(value).strip().lower() not in {"", "0", "false", "no", "off"}


def as_int(value: Any, default: int) -> int:
    if value in (None, ""):
        return default
    return int(value)


def as_list(value: Any) -> list[Any]:
    if value is None:
        return []
    if isinstance(value, list):
        return value
    if isinstance(value, str):
        if not value.strip():
            return []
        return [item.strip() for item in value.split(",") if item.strip()]
    raise ValueError(f"期望 list 或逗号分隔字符串，实际为 {type(value).__name__}")


def require(value: Any, message: str) -> Any:
    if value in (None, ""):
        raise ValueError(message)
    return value


def get(data: dict[str, Any], path: str, default: Any = None) -> Any:
    current: Any = data
    for part in path.split("."):
        if not isinstance(current, dict):
            return default
        current = current.get(part, default)
    return current


def redact_config(value: Any) -> Any:
    if isinstance(value, dict):
        redacted = {}
        for key, item in value.items():
            if key in {"password", "privateKey", "privateKeyFile", "secretKey", "accessKey"} and item:
                redacted[key] = "***REDACTED***"
            elif key in {"certificate"} and item:
                redacted[key] = "***REDACTED***"
            else:
                redacted[key] = redact_config(item)
        return redacted
    if isinstance(value, list):
        return [redact_config(item) for item in value]
    return value


def resolve_values_path(path_arg: str | None) -> Path:
    if path_arg:
        path = Path(path_arg).expanduser()
        if path.exists():
            return path
        if not path.is_absolute():
            values_path = VALUES_DIR / path
            if values_path.exists():
                return values_path
        return path

    if DEFAULT_VALUES_FILE.exists():
        return DEFAULT_VALUES_FILE

    generated = sorted(VALUES_DIR.glob("values-*.yaml"))
    if len(generated) == 1:
        return generated[0]

    return FALLBACK_VALUES_FILE


def load_values(path: Path) -> dict[str, Any]:
    with path.open("r", encoding="utf-8") as fh:
        data = yaml.safe_load(fh) or {}
    if not isinstance(data, dict):
        raise ValueError("YAML 顶层必须是对象")
    return data


def normalize_machine_list(value: Any) -> list[dict[str, Any]]:
    machines: list[dict[str, Any]] = []
    for item in as_list(value):
        if isinstance(item, str):
            machines.append({"ip": item, "publicIP": "", "displayName": "", "networkDevice": "", "ipv6": ""})
            continue
        if not isinstance(item, dict):
            raise ValueError("节点列表元素必须是 IP 字符串或包含 ip/ipv6 的对象")
        ip = str(item.get("ip") or "").strip()
        if ip:
            machines.append(
                {
                    "ip": ip,
                    "publicIP": str(item.get("publicIP") or "").strip(),
                    "displayName": str(item.get("displayName") or "").strip(),
                    "networkDevice": str(item.get("networkDevice") or "").strip(),
                    "ipv6": str(item.get("ipv6") or "").strip(),
                    "username": item.get("username"),
                    "port": item.get("port"),
                    "password": item.get("password"),
                    "keyFile": item.get("keyFile") or item.get("privateKeyFile"),
                }
            )
    return machines


def validate_port(name: str, value: int, low: int = 1, high: int = 65535) -> None:
    if value < low or value > high:
        raise ValueError(f"{name} 取值范围必须是 {low}-{high}")


def validate_nodes_exist(name: str, nodes: list[str], all_ips: set[str]) -> None:
    for node in nodes:
        if node not in all_ips:
            raise ValueError(f"{name} 节点不在 controlPlanes/workers 中：{node}")


def wants_latest(value: Any) -> bool:
    return value is None or str(value).strip().lower() in {"", "latest", "auto"}


def tag_sort_key(tag: str) -> tuple[tuple[int, ...], str]:
    return tuple(int(item) for item in re.findall(r"\d+", tag)), tag


def select_latest_tag(tags: list[str], repo: str) -> str:
    if not tags:
        raise ValueError(f"{repo} 没有返回可用 tag")
    return sorted(tags, key=tag_sort_key)[-1]


def registry_tag_retry_config(values: dict[str, Any]) -> tuple[int, int]:
    retries = max(0, as_int(get(values, "version.tagResolveRetries", 3), 3))
    delay = max(1, as_int(get(values, "version.tagResolveRetryIntervalSeconds", 10), 10))
    return retries, delay


def fetch_registry_tags_with_retry(
    registry_endpoint: str,
    repo: str,
    timeout: int,
    retries: int,
    retry_interval_seconds: int,
) -> list[str]:
    """读取 tag；空列表/临时 HTTP 错误时有限重试，绝不提交 installer 配置。"""
    last_error = ""
    for attempt in range(retries + 1):
        try:
            tags = fetch_registry_tags(registry_endpoint, repo, timeout)
            if tags:
                if attempt:
                    print(f"Registry tag 已恢复：{repo}，尝试次数={attempt + 1}")
                return tags
            last_error = f"{repo} 返回空 tag 列表"
        except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, ValueError) as exc:
            last_error = f"{repo} tag 查询失败：{exc}"
        if attempt < retries:
            print(f"Registry tag 暂不可用，将重试：{last_error}；剩余重试={retries - attempt}")
            time.sleep(retry_interval_seconds)
    raise ValueError(
        f"{last_error}；已重试 {retries} 次，未提交 /api/config。"
        "请检查本机 Registry 是否已准备 acp/kube-node 和 acp/cri-containerd tag，"
        "或在 values 中显式指定 version.kubernetes/version.cri。"
    )


def fetch_registry_tags(registry_endpoint: str, repo: str, timeout: int) -> list[str]:
    url = f"{registry_endpoint.rstrip('/')}/v2/{repo}/tags/list"
    with urllib.request.urlopen(url, timeout=timeout) as response:
        text = response.read().decode("utf-8", "replace")
    payload = json.loads(text)
    tags = payload.get("tags") or []
    if not isinstance(tags, list):
        raise ValueError(f"{url} 返回的 tags 不是列表")
    return [str(tag) for tag in tags]


def resolve_latest_tag(registry_endpoint: str, repo: str, timeout: int) -> str:
    return select_latest_tag(fetch_registry_tags(registry_endpoint, repo, timeout), repo)


def fetch_latest_tags_with_wait(
    registry_endpoint: str,
    repos: list[str],
    timeout: int,
    min_wait_seconds: int,
    max_wait_seconds: int,
    poll_interval_seconds: int,
    stable_seconds: int,
    tag_retries: int = 3,
    tag_retry_interval_seconds: int = 10,
) -> dict[str, str]:
    if max_wait_seconds <= 0:
        return {
            repo: select_latest_tag(
                fetch_registry_tags_with_retry(
                    registry_endpoint,
                    repo,
                    timeout,
                    tag_retries,
                    tag_retry_interval_seconds,
                ),
                repo,
            )
            for repo in repos
        }

    min_wait_seconds = max(0, min_wait_seconds)
    max_wait_seconds = max(min_wait_seconds, max_wait_seconds)
    poll_interval_seconds = max(1, poll_interval_seconds)
    stable_seconds = max(0, stable_seconds)

    started_at = time.time()
    last_signature = ""
    last_changed_at = started_at
    latest_by_repo: dict[str, str] = {}

    last_tag_error = ""
    while True:
        try:
            tags_by_repo = {
                repo: fetch_registry_tags_with_retry(
                    registry_endpoint,
                    repo,
                    timeout,
                    tag_retries,
                    tag_retry_interval_seconds,
                )
                for repo in repos
            }
            latest_by_repo = {repo: select_latest_tag(tags, repo) for repo, tags in tags_by_repo.items()}
            last_tag_error = ""
        except ValueError as exc:
            last_tag_error = str(exc)
            tags_by_repo = {}
            latest_by_repo = {}
            print(f"Registry tags 尚未就绪：{last_tag_error}")
        signature = json.dumps({repo: sorted(tags) for repo, tags in tags_by_repo.items()}, ensure_ascii=False, sort_keys=True)
        now = time.time()
        if signature != last_signature:
            last_signature = signature
            last_changed_at = now
            for repo, tags in tags_by_repo.items():
                shown_tags = ", ".join(sorted(tags, key=tag_sort_key)[-8:])
                print(f"Observed {repo} tags: {shown_tags}")

        elapsed = now - started_at
        stable_for = now - last_changed_at
        if elapsed >= min_wait_seconds and stable_for >= stable_seconds:
            return latest_by_repo
        if elapsed >= max_wait_seconds:
            if last_tag_error:
                raise ValueError(
                    f"等待 Registry tag 稳定超时：{last_tag_error}；未提交 /api/config。"
                    "请检查 Registry 内容或显式指定 version.kubernetes/version.cri。"
                )
            print(f"Version tags wait reached {max_wait_seconds}s, using observed latest tags")
            return latest_by_repo
        time.sleep(min(poll_interval_seconds, max_wait_seconds - elapsed))


def normalize_cri_version(value: str) -> str:
    return value if value.startswith("containerd://") else f"containerd://{value}"


def normalize_kubernetes_version(value: str) -> str:
    return value[1:] if re.match(r"^v\d", value) else value


def resolve_versions(values: dict[str, Any], registry_endpoint: str, timeout: int) -> tuple[str, str]:
    kubernetes_value = get(values, "version.kubernetes", "latest")
    cri_value = get(values, "version.cri", "latest")
    kubernetes_repository = str(get(values, "version.kubernetesRepository", "acp/kube-node") or "acp/kube-node").strip()
    cri_repository = str(get(values, "version.criRepository", "acp/cri-containerd") or "acp/cri-containerd").strip()
    latest_repos: list[str] = []
    if wants_latest(kubernetes_value):
        latest_repos.append(kubernetes_repository)
    if wants_latest(cri_value):
        latest_repos.append(cri_repository)

    latest_tags: dict[str, str] = {}
    if latest_repos:
        tag_retries = max(0, as_int(get(values, "execution.platformVersionTagResolveRetries", get(values, "version.tagResolveRetries", 3)), 3))
        tag_retry_interval = max(1, as_int(get(values, "execution.platformVersionTagResolveRetryIntervalSeconds", get(values, "version.tagResolveRetryIntervalSeconds", 10)), 10))
        latest_tags = fetch_latest_tags_with_wait(
            registry_endpoint,
            latest_repos,
            timeout,
            as_int(get(values, "version.latestMinWaitSeconds", 30), 30),
            as_int(get(values, "version.latestMaxWaitSeconds", 120), 120),
            as_int(get(values, "version.latestPollIntervalSeconds", 5), 5),
            as_int(get(values, "version.latestStableSeconds", 10), 10),
            tag_retries,
            tag_retry_interval,
        )
        # 标签列表已经稳定后，仍为空或查询失败时，对每个仓库进行短暂的通用重试。
        # 这一步发生在 /api/config 之前，失败不会触发重复安装提交。
        for repo in latest_repos:
            if repo not in latest_tags:
                tags = fetch_registry_tags_with_retry(
                    registry_endpoint,
                    repo,
                    timeout,
                    tag_retries,
                    tag_retry_interval,
                )
                latest_tags[repo] = select_latest_tag(tags, repo)

    if wants_latest(kubernetes_value):
        kubernetes_version = normalize_kubernetes_version(latest_tags[kubernetes_repository])
        print(f"Resolved Kubernetes Version: {kubernetes_version}")
    else:
        kubernetes_version = normalize_kubernetes_version(str(kubernetes_value).strip())

    if wants_latest(cri_value):
        cri_version = normalize_cri_version(latest_tags[cri_repository])
        print(f"Resolved CRI Version: {cri_version}")
    else:
        cri_version = normalize_cri_version(str(cri_value).strip())

    return kubernetes_version, cri_version


def build_installer_config(values: dict[str, Any], version_registry_endpoint: str, timeout: int) -> dict[str, Any]:
    admin_username = get(values, "admin.username", "admin")
    admin_password = require(get(values, "admin.password", ""), "admin.password 不能为空")

    cluster_version, cri_version = resolve_versions(values, version_registry_endpoint, timeout)

    cluster_ha = str(get(values, "console.clusterHA", "") or "").strip()
    if cluster_ha and ":" in cluster_ha:
        raise ValueError("console.clusterHA 不能包含端口或冒号")

    platform_domain = get(values, "console.platformDomain", "") or ""
    platform_http = as_int(get(values, "console.httpPort", 0), 0)
    platform_https = as_int(get(values, "console.httpsPort", 443), 443)
    validate_port("console.httpPort", platform_http, 0, 65535)
    validate_port("console.httpsPort", platform_https, 1, 65535)

    tls_cert_file = get(values, "console.tls.certFile", "") or ""
    tls_key_file = get(values, "console.tls.keyFile", "") or ""
    if not tls_cert_file and not tls_key_file:
        tls_self_signed = True
    else:
        tls_self_signed = False
        if not tls_cert_file or not tls_key_file:
            raise ValueError("console.tls.certFile 和 console.tls.keyFile 必须同时设置")
        if not file_path(tls_cert_file).is_file():
            raise ValueError(f"TLS 证书文件不存在：{tls_cert_file}")
        if not file_path(tls_key_file).is_file():
            raise ValueError(f"TLS 私钥文件不存在：{tls_key_file}")

    registry_domain = get(values, "registry.domain", "") or ""
    registry_username = get(values, "registry.username", "") or ""
    registry_password_value = get(values, "registry.password", "") or ""
    registry_domain_for_config = ""
    registry_password = b64_text(registry_password_value) if registry_username and registry_password_value else ""

    cni_type = get(values, "network.cniType", "ovn") or "ovn"
    if cni_type not in {"ovn", "calico"}:
        raise ValueError("network.cniType 只能是 ovn 或 calico")
    dual_stack = as_bool(get(values, "network.dualStack", False), False)
    network_device = get(values, "network.device", "") or ""

    cluster_cidr_ipv4 = require(get(values, "network.ipv4.clusterCIDR", "10.3.0.0/16"), "network.ipv4.clusterCIDR 不能为空")
    service_cidr_ipv4 = require(get(values, "network.ipv4.serviceCIDR", "10.4.0.0/16"), "network.ipv4.serviceCIDR 不能为空")
    join_cidr_ipv4 = get(values, "network.ipv4.joinCIDR", "100.64.0.0/16") or ""
    if cni_type == "ovn":
        require(join_cidr_ipv4, "network.ipv4.joinCIDR 不能为空")

    cluster_cidr = cluster_cidr_ipv4
    service_cidr = service_cidr_ipv4
    join_cidr = join_cidr_ipv4
    control_planes = normalize_machine_list(get(values, "nodes.controlPlanes", []))
    workers = normalize_machine_list(get(values, "nodes.workers", []))

    if len(control_planes) not in {1, 3}:
        raise ValueError("nodes.controlPlanes 数量必须为 1 或 3")

    vip_address = str(get(values, "vip.address", "") or get(values, "vip.ip", "") or "").strip()
    if vip_address and ":" in vip_address:
        raise ValueError("vip.address 不能包含端口或冒号")
    if not vip_address:
        if len(control_planes) == 1:
            vip_address = str(control_planes[0].get("ip") or "").strip()
        elif cluster_ha:
            vip_address = cluster_ha
    if not vip_address:
        raise ValueError("多 master 必须配置 vip.address 或 console.clusterHA 作为 Global VIP 地址")
    if not cluster_ha:
        cluster_ha = vip_address
    if str(get(values, "version.acpVersion", "")).lstrip("v").startswith("4.5."):
        registry_domain_for_config = require(registry_domain, "4.5 需要外部仓库地址")
    else:
        registry_domain_for_config = f"{registry_domain or vip_address}:11443"

    if dual_stack:
        cluster_cidr_ipv6 = require(get(values, "network.ipv6.clusterCIDR", ""), "network.ipv6.clusterCIDR 不能为空")
        service_cidr_ipv6 = require(get(values, "network.ipv6.serviceCIDR", ""), "network.ipv6.serviceCIDR 不能为空")
        join_cidr_ipv6 = get(values, "network.ipv6.joinCIDR", "") or ""
        if cni_type == "ovn":
            require(join_cidr_ipv6, "network.ipv6.joinCIDR 不能为空")
        for node in control_planes + workers:
            if not node.get("ipv6"):
                raise ValueError(f"dualStack=true 时节点必须配置 ipv6：{node['ip']}")
        cluster_cidr = f"{cluster_cidr_ipv4},{cluster_cidr_ipv6}"
        service_cidr = f"{service_cidr_ipv4},{service_cidr_ipv6}"
        join_cidr = f"{join_cidr_ipv4},{join_cidr_ipv6}"

    self_vip = as_bool(get(values, "vip.selfVip", False), False)
    vrid: int | None = None
    if self_vip:
        vrid = as_int(get(values, "vip.vrid", 137), 137)
        if vrid < 1 or vrid > 255:
            raise ValueError("vip.vrid 取值范围必须是 1-255")

    hostname_as_node_name = as_bool(get(values, "nodes.hostnameAsNodeName", False), False)
    node_isolate = as_bool(get(values, "nodes.isolate", False), False)
    control_planes_app_deployable = as_bool(get(values, "nodes.controlPlanesAppDeployable", False), False)
    if node_isolate:
        control_planes_app_deployable = False
    node_max_pods = as_int(get(values, "nodes.maxPods", 110), 110)

    ssh_defaults = get(values, "nodes.sshDefaults", None)
    if ssh_defaults is None:
        ssh_defaults = get(values, "nodes.ssh", {}) or {}
    if not isinstance(ssh_defaults, dict):
        raise ValueError("nodes.sshDefaults 必须是对象")
    default_ssh_port = as_int(ssh_defaults.get("port", 22), 22)
    validate_port("nodes.sshDefaults.port", default_ssh_port)
    default_ssh_username = require(ssh_defaults.get("username", "root"), "nodes.sshDefaults.username 不能为空")
    default_ssh_password = ssh_defaults.get("password", "") or ""
    default_ssh_key_file = ssh_defaults.get("keyFile", "") or ssh_defaults.get("privateKeyFile", "") or ""

    installer_config = get(values, "installerConfig", {}) or {}
    if not isinstance(installer_config, dict):
        raise ValueError("installerConfig 必须是对象")
    allowed_installer_config_keys = {"product", "elasticSearch"}
    unsupported_installer_config_keys = sorted(set(installer_config) - allowed_installer_config_keys)
    if unsupported_installer_config_keys:
        raise ValueError(
            "installerConfig 包含不支持的字段：" + ", ".join(unsupported_installer_config_keys)
        )

    product = installer_config.get("product")
    if product is not None:
        if not isinstance(product, list):
            raise ValueError("installerConfig.product 必须是数组")
        product = [str(item).strip() for item in product]
        if not product or any(not item for item in product):
            raise ValueError("installerConfig.product 必须至少包含一个非空产品名")
        if len(product) != len(set(product)):
            raise ValueError("installerConfig.product 不能包含重复产品名")
        missing_required_products = [
            item for item in ("base", "acp") if item not in product
        ]
        if missing_required_products:
            raise ValueError(
                "installerConfig.product 必须包含基础平台和容器平台：base, acp"
            )

    # 即使绕过 global-orchestrator 直接调用 platform-installer，也保持 kind 部署
    # 默认不安装内置 Elasticsearch；需要启用时必须显式覆盖。
    elastic_search = installer_config.get(
        "elasticSearch",
        {"runOnMaster": False, "isUseDefault": False},
    )
    if not isinstance(elastic_search, dict):
        raise ValueError("installerConfig.elasticSearch 必须是对象")
    allowed_elastic_search_keys = {"runOnMaster", "isUseDefault"}
    unsupported_elastic_search_keys = sorted(
        set(elastic_search) - allowed_elastic_search_keys
    )
    if unsupported_elastic_search_keys:
        raise ValueError(
            "installerConfig.elasticSearch 包含不支持的字段："
            + ", ".join(unsupported_elastic_search_keys)
        )
    elastic_search = {
        "runOnMaster": as_bool(elastic_search.get("runOnMaster", False), False),
        "isUseDefault": as_bool(elastic_search.get("isUseDefault", False), False),
    }

    extra_plugins = get(values, "extraPlugins", {}) or {}
    if not isinstance(extra_plugins, dict):
        raise ValueError("extraPlugins 必须是对象")
    if "elasticSearch" in extra_plugins:
        raise ValueError(
            "extraPlugins.elasticSearch 不受支持；关闭内置 Elasticsearch 请使用 "
            "installerConfig.elasticSearch，且不要把关闭配置写入 extraPlugins"
        )

    alternative_hosts = [str(item) for item in as_list(get(values, "console.alternativeHosts", [])) if str(item)]
    public_alternative_names = [str(item) for item in as_list(get(values, "console.publicAlternativeNames", [])) if str(item)]

    if tls_self_signed:
        cert = {"selfSigned": {}}
    else:
        cert = {
            "thirdParty": {
                "certificate": b64_file(tls_cert_file),
                "privateKey": b64_file(tls_key_file),
            }
        }

    deploy_mode = "normal"
    labels = None
    if control_planes_app_deployable:
        master_taints: list[dict[str, str]] = []
    else:
        master_taints = [{"key": "node-role.kubernetes.io/master", "value": "", "effect": "NoSchedule"}]
    if node_isolate:
        deploy_mode = "base"
        labels = {"node-role.kubernetes.io/cpaas-system": "true"}
        master_taints = [
            {"key": "node-role.kubernetes.io/master", "value": "", "effect": "NoSchedule"},
            {"key": "node-role.kubernetes.io/cpaas-system", "value": "", "effect": "NoSchedule"},
        ]

    def machine_entry(role: str, node: dict[str, Any], taints: list[dict[str, str]] | None = None) -> dict[str, Any]:
        machine_port = as_int(node.get("port"), default_ssh_port)
        validate_port(f"nodes.{role}.{node['ip']}.port", machine_port)
        machine_username = require(node.get("username") or default_ssh_username, f"节点 {node['ip']} username 不能为空")
        machine_password_value = node.get("password") if node.get("password") not in (None, "") else default_ssh_password
        machine_key_file = node.get("keyFile") or default_ssh_key_file
        if machine_key_file and not file_path(str(machine_key_file)).is_file():
            raise ValueError(f"节点 {node['ip']} SSH 私钥文件不存在：{machine_key_file}")

        machine: dict[str, Any] = {
            "role": role,
            "ip": node["ip"],
            "publicIP": node.get("publicIP", ""),
            "displayName": node.get("displayName", ""),
            "networkDevice": node.get("networkDevice") or network_device,
            "username": machine_username,
            "port": machine_port,
        }
        if machine_key_file:
            machine["privateKey"] = b64_file(str(machine_key_file))
        if machine_password_value:
            machine["password"] = b64_text(str(machine_password_value))
        if dual_stack or node.get("ipv6"):
            machine["ipv6"] = node.get("ipv6", "")
        if labels:
            machine["labels"] = labels
        if taints is not None:
            machine["taints"] = taints
        return machine

    machines: list[dict[str, Any]] = []
    for node in control_planes:
        machines.append(machine_entry("master", node, master_taints))
    for node in workers:
        machines.append(machine_entry("node", node))

    annotations = {
        "cpaas.io/container-runtime": cri_version,
        "cpaas.io/network-type": cni_type,
    }
    if cni_type == "ovn":
        annotations.update(
            {
                "kube-ovn.cpaas.io/join-cidr": join_cidr,
                "kube-ovn.cpaas.io/transmit-type": "overlay",
            }
        )

    ha = {
        "vip": vip_address,
        "isThirdParty": not self_vip,
    }
    if self_vip:
        ha["vrid"] = vrid

    cluster = {
        "version": cluster_version,
        "hostnameAsNodename": hostname_as_node_name,
        "networkDevice": network_device,
        "clusterCIDR": cluster_cidr,
        "serviceCIDR": service_cidr,
        "properties": {"maxNodePodNum": node_max_pods},
        "features": {
            "ha": ha,
            "machines": machines,
            "ipv6DualStack": dual_stack,
        },
        "annotations": annotations,
        "dockerExtraArgs": {},
        "kubeletExtraArgs": {},
        "controllerManagerExtraArgs": {},
        "schedulerExtraArgs": {},
        "apiServerExtraArgs": {},
        "publicAlternativeNames": public_alternative_names,
    }

    console = {
        "globalHost": platform_domain,
        "cert": cert,
        "host": alternative_hosts,
        "httpsPort": platform_https,
    }
    if platform_http:
        console["httpPort"] = platform_http

    config = {
        "basic": {
            "username": admin_username,
            "password": b64_text(str(admin_password)),
        },
        "registry": {
            "username": registry_username,
            "password": registry_password,
            "domain": registry_domain_for_config,
        },
        "deployMode": deploy_mode,
        "cluster": cluster,
        "console": console,
        "extraPlugins": extra_plugins,
    }
    if str(get(values, "version.acpVersion", "")).lstrip("v").startswith("4.5."):
        config["registry"] = dict(mode="mirror", externalAddress=registry_domain_for_config,
                                  endpoints=[registry_domain_for_config], username=registry_username,
                                  password=registry_password)
    if product is not None:
        config["product"] = product
    config["elasticSearch"] = elastic_search
    return config


def master_ips_from_values(values: dict[str, Any]) -> list[str]:
    ips: list[str] = []
    for item in as_list(get(values, "nodes.controlPlanes", [])):
        if isinstance(item, str):
            ip = item.strip()
        elif isinstance(item, dict):
            ip = str(item.get("ip") or "").strip()
        else:
            ip = ""
        if ip and ip not in ips:
            ips.append(ip)
    return ips


def installer_candidates(values: dict[str, Any], override_ip: str | None) -> list[str]:
    candidates: list[str] = []
    for ip in [override_ip, get(values, "installer.ip", ""), *master_ips_from_values(values), get(values, "console.clusterHA", "")]:
        ip = str(ip or "").strip()
        if ip and ip not in candidates:
            candidates.append(ip)
    return candidates or ["127.0.0.1"]


def can_reach_installer(ip: str, timeout: int) -> bool:
    request = urllib.request.Request(f"http://{ip}:8080/api/progress", method="GET")
    try:
        with urllib.request.urlopen(request, timeout=timeout):
            return True
    except urllib.error.HTTPError:
        return True
    except Exception:
        return False


def endpoint_from_values(
    values: dict[str, Any],
    override_endpoint: str | None,
    override_ip: str | None,
    probe_timeout: int,
) -> str:
    if override_endpoint:
        return override_endpoint.rstrip("/")
    endpoint = get(values, "installer.endpoint", "") or ""
    if endpoint:
        return str(endpoint).rstrip("/")

    candidates = installer_candidates(values, override_ip)
    for ip in candidates:
        if can_reach_installer(ip, probe_timeout):
            print(f"Resolved Installer Endpoint: http://{ip}:8080")
            return f"http://{ip}:8080"

    raise RuntimeError("没有找到可访问的 installer 8080 端口，已尝试：" + ", ".join(candidates))


def version_registry_endpoint_from_values(
    values: dict[str, Any],
    installer_endpoint: str,
    override_ip: str | None,
    override_version_registry: str | None,
) -> str:
    if override_version_registry:
        return override_version_registry.rstrip("/")
    registry_endpoint = get(values, "version.registryEndpoint", "") or ""
    if registry_endpoint:
        return str(registry_endpoint).rstrip("/")
    if override_ip:
        return f"http://{override_ip}:11443"
    parsed = urllib.parse.urlparse(installer_endpoint)
    ip = parsed.hostname or get(values, "installer.ip", "") or "127.0.0.1"
    return f"http://{ip}:11443"


def post_config(endpoint: str, config: dict[str, Any], timeout: int) -> dict[str, Any] | str:
    data = json.dumps(config, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    request = urllib.request.Request(
        f"{endpoint}/api/config",
        data=data,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            text = response.read().decode("utf-8", "replace")
            status = response.status
    except urllib.error.HTTPError as error:
        text = error.read().decode("utf-8", "replace")
        raise RuntimeError(f"Install Failed: response code is {error.code}, output is:\n{text}") from error
    if status != 200:
        raise RuntimeError(f"Install Failed: response code is {status}, output is:\n{text}")
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return text


PROGRESS_VOLATILE_KEYS = {"time", "timestamp", "updatedAt", "startedAt", "finishedAt", "elapsed", "elapsedSeconds", "duration", "durationSeconds", "lastPollAt"}


def compact_text(text: Any, limit: int = 240) -> str:
    compacted = " ".join(str(text or "").split())
    if len(compacted) <= limit:
        return compacted
    return compacted[: max(0, limit - 3)] + "..."


def stable_progress_view(value: Any) -> Any:
    if isinstance(value, dict):
        return {key: stable_progress_view(item) for key, item in sorted(value.items()) if key not in PROGRESS_VOLATILE_KEYS}
    if isinstance(value, list):
        return [stable_progress_view(item) for item in value]
    return value


def progress_summary(payload: dict[str, Any]) -> str:
    status = str(payload.get("status") or "unknown")
    candidates: list[str] = []
    for key in ("phase", "step", "task", "name", "message", "msg", "reason", "error"):
        value = payload.get(key)
        if value not in (None, ""):
            candidates.append(f"{key}={compact_text(value, 120)}")
    if not candidates:
        for key in ("data", "details", "progress", "result"):
            value = payload.get(key)
            if value not in (None, "", [], {}):
                candidates.append(f"{key}={compact_text(json.dumps(stable_progress_view(value), ensure_ascii=False, sort_keys=True, default=str), 180)}")
                break
    detail = " ".join(candidates) if candidates else compact_text(json.dumps(stable_progress_view(payload), ensure_ascii=False, sort_keys=True, default=str), 200)
    return compact_text(f"status={status} {detail}".strip(), 260)


def progress_signature(payload: dict[str, Any]) -> str:
    return json.dumps(stable_progress_view(payload), ensure_ascii=False, sort_keys=True, default=str)


def progress_analysis(payload: dict[str, Any], unchanged_seconds: int, stagnant_warning_seconds: int, failed_times: int, probe_errors: int) -> dict[str, Any]:
    messages: list[str] = []
    status = str(payload.get("status") or "").lower()
    if status == "failed":
        messages.append(f"installer progress 连续返回 Failed：{failed_times} 次")
    if probe_errors:
        messages.append(f"/api/progress 查询连续失败：{probe_errors} 次，继续按心跳重试")
    if stagnant_warning_seconds and unchanged_seconds >= stagnant_warning_seconds:
        messages.append(f"installer progress 已 {unchanged_seconds}s 无变化，继续观察；不要重复 POST /api/config")
    for key in ("error", "message", "msg", "reason"):
        value = payload.get(key)
        if value not in (None, ""):
            text = compact_text(value, 240)
            lowered = text.lower()
            if status == "failed" or any(word in lowered for word in ("error", "failed", "fatal", "timeout", "exception")):
                messages.append(f"{key}: {text}")
    return {"summary": messages[0] if messages else "", "messages": messages[:8]}


def wait_install(
    endpoint: str,
    interval: int,
    timeout: int,
    wait_timeout: int = 0,
    state: dict[str, Any] | None = None,
    state_file: Path | None = None,
    progress_interval: int = 60,
    stagnant_warning_seconds: int = 1800,
) -> dict[str, Any]:
    failed_times = 0
    probe_errors = 0
    started = time.time()
    last_payload: dict[str, Any] = {}
    last_signature = ""
    last_summary = ""
    last_changed_at = started
    next_progress = started
    next_stagnant_warning = started + max(stagnant_warning_seconds, progress_interval)
    interval = max(1, interval)
    progress_interval = max(interval, progress_interval)
    while True:
        resp = ""
        try:
            with urllib.request.urlopen(f"{endpoint}/api/progress", timeout=timeout) as response:
                resp = response.read().decode("utf-8", "replace")
            probe_errors = 0
            if state is not None and state_file is not None:
                update_stage(
                    state,
                    "waitProgress",
                    {
                        "status": "polling",
                        "heartbeatAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                        "pollCount": int(state.get("stages", {}).get("waitProgress", {}).get("pollCount", 0)) + 1,
                    },
                )
                save_state(state_file, state)
            try:
                payload = json.loads(resp)
            except json.JSONDecodeError:
                payload = {"status": "Unknown", "raw": resp[:500]}
            last_payload = payload if isinstance(payload, dict) else {"status": "Unknown", "raw": compact_text(payload, 500)}
        except Exception as exc:
            probe_errors += 1
            last_payload = {"status": "ProbeError", "error": {"type": exc.__class__.__name__, "message": str(exc)}}

        status = str(last_payload.get("status") or "").lower()
        now = time.time()
        elapsed = int(now - started)
        # ACP 4.4 installer intentionally shuts down its temporary HTTP
        # service after the platform has been handed over to Kubernetes.
        # In that case /api/progress changes from a valid response to
        # connection-refused even though the Global is already serving the
        # console.  Do not wait forever or re-POST /api/config: after a
        # conservative grace period, require the node HTTPS endpoint to be
        # reachable and let the normal ACP verify stage perform the complete
        # Kubernetes/AppRelease/ModuleInfo checks.
        if (
            status == "probeerror"
            and probe_errors >= 5
            and elapsed >= 300
            and isinstance(last_payload.get("error"), dict)
            and "connection refused" in str(last_payload["error"].get("message", "")).lower()
        ):
            parsed = urllib.parse.urlparse(endpoint)
            host = parsed.hostname or ""
            if host:
                try:
                    request = urllib.request.Request(f"https://{host}/", method="GET")
                    context = ssl._create_unverified_context()
                    with urllib.request.urlopen(request, timeout=min(timeout, 10), context=context) as response:
                        if 200 <= int(response.status) < 400:
                            inferred = {"status": "Success", "inferredFrom": "installer-shutdown-after-console-ready", "consoleStatus": int(response.status)}
                            print(f"installer progress endpoint closed after console became reachable; continuing to verify Global (elapsed={elapsed}s)", flush=True)
                            return inferred
                except Exception:
                    pass
        signature = progress_signature(last_payload)
        summary = progress_summary(last_payload)
        if signature != last_signature:
            last_signature = signature
            last_changed_at = now
        unchanged_seconds = int(now - last_changed_at)
        remaining_text = f"remaining={max(0, int(wait_timeout - (now - started)))}s" if wait_timeout else "remaining=unlimited"
        analysis = progress_analysis(last_payload, unchanged_seconds, stagnant_warning_seconds, failed_times, probe_errors)
        if state is not None and state_file is not None:
            update_stage(
                state,
                "waitProgress",
                {
                    "status": "running",
                    "heartbeatAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                    "lastProgress": last_payload,
                    "lastSummary": summary,
                    "lastPollAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                    "elapsedSeconds": elapsed,
                    "unchangedSeconds": unchanged_seconds,
                    "probeErrors": probe_errors,
                    "analysis": analysis,
                },
            )
            save_state(state_file, state)
        if status == "success":
            print(f"{time.strftime('%Y-%m-%d %H:%M:%S')}: Global 安装完成 elapsed={elapsed}s", flush=True)
            return last_payload
        if status == "failed":
            failed_times += 1
            if failed_times >= 5:
                raise RuntimeError(f"Install Failed: {analysis.get('summary') or summary}")
        else:
            failed_times = 0
        if summary != last_summary or now >= next_progress:
            print(f"等待 Global 安装 elapsed={elapsed}s {remaining_text} unchanged={unchanged_seconds}s，{summary}", flush=True)
            if analysis.get("summary"):
                print(f"安装状态分析：{analysis['summary']}", flush=True)
            last_summary = summary
            next_progress = now + progress_interval
        if stagnant_warning_seconds and unchanged_seconds >= stagnant_warning_seconds and now >= next_stagnant_warning:
            print(f"安装进度长时间无变化：unchanged={unchanged_seconds}s，继续心跳检查；如需排障优先查看 platform-install-state.json 的 waitProgress.lastProgress。", flush=True)
            next_stagnant_warning = now + stagnant_warning_seconds
        if wait_timeout and now - started >= wait_timeout:
            raise TimeoutError(f"等待 installer progress 超时，lastStatus={last_payload.get('status')}，lastSummary={summary}")
        time.sleep(interval)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="读取 ACP 平台部署 YAML 并调用 installer API")
    parser.add_argument("--values", default=None, help="部署参数 YAML 文件；相对路径会优先在 values/ 下查找")
    parser.add_argument("--endpoint", default=None, help="覆盖 installer.endpoint，例如 http://<installer-ip>:8080")
    parser.add_argument("--installer-ip", default=None, help="覆盖 installer.ip")
    parser.add_argument("--version-registry", default=None, help="覆盖版本发现 registry，例如 http://<installer-ip>:11443")
    parser.add_argument("--dry-run", action="store_true", help="只打印生成的 installer config，不提交 API")
    parser.add_argument("--yes", action="store_true", help="允许真实提交 installer API；不加时不会 POST /api/config")
    parser.add_argument("--no-wait", action="store_true", help="提交安装后不等待 /api/progress")
    parser.add_argument("--output-config", default="", help="可选：把生成的 installer config 同时写到指定 JSON 文件")
    parser.add_argument("--state-file", default="", help="可选：写入 platform-installer 状态 JSON")
    parser.add_argument("--result-file", default="", help="可选：写入 RESULT_JSON 到指定文件")
    parser.add_argument("--timeout", type=int, default=60, help="HTTP 超时时间，单位秒")
    parser.add_argument("--probe-timeout", type=int, default=3, help="自动探测 installer 8080 的超时时间，单位秒")
    parser.add_argument("--poll-interval", type=int, default=30, help="安装进度轮询间隔，单位秒")
    parser.add_argument("--progress-interval", type=int, default=60, help="安装等待心跳输出间隔，单位秒；状态变化时会立即输出")
    parser.add_argument("--stagnant-warning-seconds", type=int, default=1800, help="installer progress 长时间无变化的告警阈值；0 表示不告警")
    parser.add_argument("--wait-timeout", type=int, default=0, help="等待 /api/progress 总超时时间，0 表示不限制")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    state_file = Path(args.state_file).expanduser() if args.state_file else None
    state: dict[str, Any] | None = load_state(state_file, {"schemaVersion": "acp-deploy-state/v1", "tool": "platform-installer", "stages": {}, "events": []}) if state_file else None
    current_stage = "prepare"
    try:
        if args.dry_run and args.yes:
            raise ValueError("--dry-run 和 --yes 不能同时使用")
        values_path = resolve_values_path(args.values)
        values = load_values(values_path)
        if state is not None and state_file is not None:
            state.update({"tool": "platform-installer", "valuesFile": str(values_path)})
            mark_stage_started(
                state,
                state_file,
                current_stage,
                valuesFile=str(values_path),
            )
        endpoint = endpoint_from_values(values, args.endpoint, args.installer_ip, args.probe_timeout)
        version_registry_endpoint = version_registry_endpoint_from_values(
            values,
            endpoint,
            args.installer_ip,
            args.version_registry,
        )
        if (str(get(values, "version.acpVersion", "")).lstrip("v").startswith("4.5.")
                and get(values, "registry.passwordFile", "") and args.yes):
            password_path = values_path.resolve().parent / "registry-password"
            if (password_path.is_symlink() or password_path.stat().st_mode & 0o077 or
                    password_path != Path(values["registry"]["passwordFile"]).resolve()):
                raise ValueError("仓库密码文件路径或权限异常")
            values["registry"]["password"] = password_path.read_text().strip()
        config = build_installer_config(values, version_registry_endpoint, args.timeout)
        if state is not None and state_file is not None:
            mark_stage_succeeded(
                state,
                state_file,
                current_stage,
                endpoint=endpoint,
                versionRegistry=version_registry_endpoint,
            )
        dry_run = args.dry_run or as_bool(get(values, "installer.dryRun", False), False)
        wait = (not args.no_wait) and as_bool(get(values, "installer.wait", True), True)

        print("Values File:", values_path)
        print("Installer Endpoint:", endpoint)
        print("Version Registry:", version_registry_endpoint)
        print("Platform Config:")
        print(json.dumps(redact_config(config), ensure_ascii=False, indent=2))

        if args.output_config:
            output_path = Path(args.output_config).expanduser()
            output_path.parent.mkdir(parents=True, exist_ok=True)
            output_path.write_text(json.dumps(config, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            print("Config 已写入:", output_path)

        if dry_run:
            if state is not None and state_file is not None:
                mark_stage_succeeded(state, state_file, "renderConfig", valuesFile=str(values_path), endpoint=endpoint, dryRun=True)
            result = build_result("platform-installer", "success", "dry-run", valuesFile=str(values_path), endpoint=endpoint, dryRun=True)
            if args.result_file:
                write_result_file(args.result_file, result)
            print("dryRun=true，仅生成配置，不提交安装 API。")
            print_result_json(result)
            return 0
        if not args.yes:
            raise ValueError("提交 installer API 必须显式传入 --yes；如需预览请使用 --dry-run")

        current_stage = "postConfig"
        if state is not None and state_file is not None:
            mark_stage_started(state, state_file, current_stage, endpoint=endpoint)
        response = post_config(endpoint, config, args.timeout)
        if state is not None and state_file is not None:
            mark_stage_succeeded(state, state_file, current_stage, response=redact_config(response))
        print("Install API Response:")
        print(json.dumps(redact_config(response), ensure_ascii=False, indent=2) if isinstance(response, dict) else response)

        progress = None
        if wait:
            current_stage = "waitProgress"
            if state is not None and state_file is not None:
                mark_stage_started(state, state_file, current_stage, endpoint=endpoint, pollInterval=args.poll_interval, progressInterval=args.progress_interval, stagnantWarningSeconds=args.stagnant_warning_seconds, waitTimeout=args.wait_timeout)
            progress = wait_install(endpoint, args.poll_interval, args.timeout, args.wait_timeout, state, state_file, args.progress_interval, args.stagnant_warning_seconds)
            if state is not None and state_file is not None:
                mark_stage_succeeded(state, state_file, current_stage, lastProgress=progress)
        result = build_result("platform-installer", "success", "install", valuesFile=str(values_path), endpoint=endpoint, wait=wait, progress=progress)
        if args.result_file:
            write_result_file(args.result_file, result)
        print_result_json(result)
        return 0
    except Exception as exc:
        if state is not None and state_file is not None:
            mark_stage_failed(state, state_file, current_stage, exc)
        result = build_result("platform-installer", "failed", current_stage, error={"type": exc.__class__.__name__, "message": str(exc)})
        if args.result_file:
            write_result_file(args.result_file, result)
        print(f"错误：{exc}", file=sys.stderr)
        print_result_json(result)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
