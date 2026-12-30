#!/usr/bin/env python3
"""ACP Global 自动化编排器。"""

from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from html.parser import HTMLParser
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

from acp_deploy_common.ac_cli import (  # noqa: E402
    DEFAULT_AC_CLI_DOWNLOAD_URL,
    DEFAULT_AC_SESSION,
    DEFAULT_REMOTE_AC_PATH,
    ac_install_remote_script,
    ac_login_remote_script,
    cat_file_remote_script,
)
from acp_deploy_common.notification import (  # noqa: E402
    ACP_DEFAULT_ADMIN_PASSWORD,
    ACP_DEFAULT_ADMIN_PASSWORD_LINE,
    ACP_DEFAULT_ADMIN_USERNAME,
    send_new_global_default_admin_if_configured,
    send_wecom_robot_if_configured,
)
from acp_deploy_common.platform_token import bearer_value, expiration_epoch_from_now, extract_kubeconfig_token, generate_platform_token, read_token_env_file, single_quote_env_value  # noqa: E402
from acp_deploy_common.process import command_summary, run_command as run_recorded_command  # noqa: E402
from acp_deploy_common.redaction import redact_argv, redact_obj, redact_text  # noqa: E402
from acp_deploy_common.secure_write import write_json_0600, write_text_0600, write_yaml_0600  # noqa: E402
from acp_deploy_common.verify import check_productbase_artifacts, global_checks  # noqa: E402
from acp_deploy_common.version_profile import resolve_acp_profile  # noqa: E402

VALUES_DIR = BASE_DIR / "values"
DEFAULT_VALUES_FILE = VALUES_DIR / "values.yaml"
FALLBACK_VALUES_FILE = VALUES_DIR / "global-orchestrator-values.template.yaml"
NODE_INIT_SCRIPT = ACP_DEPLOY_DIR / "node-initializer" / "node_init.py"
PLATFORM_INSTALL_SCRIPT = ACP_DEPLOY_DIR / "platform-installer" / "platform_install.py"
CLUSTER_EXTENSIONS_SCRIPT = ACP_DEPLOY_DIR / "cluster-extensions" / "cluster_extensions.py"
BOOTSTRAP_PACKAGES_SCRIPT = ACP_DEPLOY_DIR / "package-resolver" / "bootstrap_packages.py"
DEFAULT_AC_URL = "https://catalog.invalid"
DEFAULT_VIOLET_DOWNLOAD_URL = "https://packages.invalid/example-bucket/violet/latest/violet_linux_amd64?download=1"
DEFAULT_REMOTE_VIOLET_PATH = "/usr/bin/violet"
DEFAULT_CTYUN_REPOSITORY_LISTING_URL = "https://packages.invalid/?bucket=example-bucket&prefix=acp%2f"
SENSITIVE_KEYS = {"password", "privateKey", "privateKeyFile", "secretKey", "accessKey", "certificate"}


def now_iso() -> str:
    return datetime.utcnow().replace(microsecond=0).isoformat() + "Z"


from acp_deploy_common.value_fields import as_bool, as_int


def get(data: dict[str, Any], path: str, default: Any = None) -> Any:
    current: Any = data
    for part in path.split("."):
        if not isinstance(current, dict):
            return default
        current = current.get(part, default)
    return current


def require(value: Any, message: str) -> Any:
    if value in (None, ""):
        raise ValueError(message)
    return value


def enforce_global_cluster_name(values: dict[str, Any]) -> None:
    cluster = values.setdefault("cluster", {})
    if not isinstance(cluster, dict):
        raise ValueError("cluster 必须是对象")
    if str(cluster.get("type") or "global").strip().lower() == "global":
        cluster["name"] = "global"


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


def load_yaml(path: Path) -> dict[str, Any]:
    with path.open("r", encoding="utf-8") as fh:
        data = yaml.safe_load(fh) or {}
    if not isinstance(data, dict):
        raise ValueError(f"YAML 顶层必须是对象：{path}")
    return data


def write_yaml(path: Path, data: dict[str, Any]) -> None:
    write_yaml_0600(path, data)


def json_dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, indent=2)


def redact(value: Any) -> Any:
    if isinstance(value, dict):
        output = {}
        for key, item in value.items():
            if key in SENSITIVE_KEYS and item:
                output[key] = "***REDACTED***"
            else:
                output[key] = redact(item)
        return output
    if isinstance(value, list):
        return [redact(item) for item in value]
    return value


def command_text(argv: list[str], secrets: list[str] | None = None) -> str:
    return " ".join(shlex.quote(item) for item in redact_argv(argv, secrets))


def remote_join(base: str, relative_path: str) -> str:
    if relative_path.startswith("/"):
        return relative_path
    return base.rstrip("/") + "/" + relative_path.lstrip("./")


def path_from_values(values: dict[str, Any], key: str, default: Path | None = None) -> Path:
    value = get(values, key, "")
    if value:
        return Path(str(value)).expanduser()
    if default is None:
        raise ValueError(f"{key} 不能为空")
    return default


def load_instance_state(path: Path) -> dict[str, Any]:
    if not path.exists():
        raise FileNotFoundError(f"实例状态台账不存在：{path}")
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("实例状态台账顶层必须是对象")
    return data


from acp_deploy_common.global_nodes import (all_cluster_nodes, validate_instances)


def ssh_defaults(values: dict[str, Any]) -> dict[str, Any]:
    return {
        "username": get(values, "ssh.username", "root"),
        "port": as_int(get(values, "ssh.port", 22), 22),
        "keyFile": get(values, "ssh.keyFile", ""),
        "publicKeyFile": get(values, "ssh.publicKeyFile", ""),
        "password": get(values, "ssh.password", ""),
    }


def public_key_identity(text: str) -> tuple[str, str]:
    parts = text.strip().split()
    if len(parts) < 2:
        raise ValueError("SSH 公钥格式无效")
    return parts[0], parts[1]


def derive_public_key(private_key_file: Path) -> str | None:
    try:
        result = subprocess.run(
            ["ssh-keygen", "-y", "-f", str(private_key_file)],
            input="",
            text=True,
            capture_output=True,
            timeout=5,
            check=False,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return None
    if result.returncode != 0:
        return None
    return result.stdout.strip()


def validate_key_file(path_value: Any, name: str) -> Path | None:
    value = str(path_value or "").strip()
    if not value:
        return None
    path = Path(value).expanduser()
    if not path.is_file():
        raise ValueError(f"{name} 不存在：{value}")
    return path


def validate_ssh_auth(values: dict[str, Any]) -> dict[str, Any]:
    defaults = ssh_defaults(values)
    key_file = validate_key_file(defaults.get("keyFile"), "ssh.keyFile")
    public_key_file = validate_key_file(defaults.get("publicKeyFile"), "ssh.publicKeyFile")
    password = str(defaults.get("password") or "")
    if password and not key_file:
        raise ValueError("ssh.password 已配置，但 node-initializer 当前不支持自动密码登录，请配置 ssh.keyFile 或使用 SSH agent")

    result: dict[str, Any] = {
        "username": defaults["username"],
        "port": defaults["port"],
        "keyFile": str(key_file) if key_file else "",
        "publicKeyFile": str(public_key_file) if public_key_file else "",
        "checkedAt": now_iso(),
    }

    machines_to_check: list[tuple[str, dict[str, Any]]] = [("installerHost", get(values, "installerHost", {}) or {})]
    for index, node in enumerate(get(values, "global.nodes.controlPlanes", []) or [], start=1):
        machines_to_check.append((f"global.nodes.controlPlanes[{index}]", node))
    for index, node in enumerate(get(values, "global.nodes.workers", []) or [], start=1):
        machines_to_check.append((f"global.nodes.workers[{index}]", node))
    for name, machine in machines_to_check:
        if not isinstance(machine, dict):
            continue
        effective_key = machine.get("keyFile") or defaults.get("keyFile")
        effective_password = machine.get("password") if machine.get("password") not in (None, "") else password
        if effective_key:
            validate_key_file(effective_key, f"{name}.keyFile")
        elif effective_password:
            raise ValueError(f"{name}.password 已配置，但 node-initializer 当前不支持自动密码登录，请配置 keyFile 或使用 SSH agent")

    if key_file and public_key_file:
        configured_public_key = public_key_identity(public_key_file.read_text(encoding="utf-8"))
        derived = derive_public_key(key_file)
        if derived:
            if public_key_identity(derived) != configured_public_key:
                raise ValueError(f"ssh.keyFile 与 ssh.publicKeyFile 不匹配：{defaults.get('keyFile')} / {defaults.get('publicKeyFile')}")
            result["keyPairMatched"] = True
        else:
            result["keyPairMatched"] = "unknown"
            result["warning"] = "无法通过 ssh-keygen 校验私钥与公钥是否匹配；如果私钥有 passphrase，请确认 SSH agent 已加载"
    elif key_file and not public_key_file:
        result["warning"] = "未配置 ssh.publicKeyFile；创建新云主机时无法显式指定注入的 SSH 公钥"
    elif public_key_file and not key_file:
        result["warning"] = "未配置 ssh.keyFile；后续 SSH 将依赖 SSH agent 或节点级 keyFile"
    else:
        result["warning"] = "未配置 ssh.keyFile/publicKeyFile；后续 SSH 将依赖 SSH agent，创建新云主机前需显式指定公钥"
    return result


def ssh_options(values: dict[str, Any]) -> dict[str, Any]:
    return {
        "connectTimeout": as_int(get(values, "ssh.connectTimeout", 10), 10),
        "strictHostKeyChecking": get(values, "ssh.strictHostKeyChecking", "no"),
        "knownHostsFile": get(values, "ssh.knownHostsFile", "/dev/null"),
        "batchMode": as_bool(get(values, "ssh.batchMode", True), True),
    }


def machine_with_ssh(values: dict[str, Any], node: dict[str, Any]) -> dict[str, Any]:
    defaults = ssh_defaults(values)
    return {
        "ip": node.get("ip"),
        "publicIP": node.get("publicIP", ""),
        "displayName": node.get("displayName", ""),
        "networkDevice": node.get("networkDevice", ""),
        "ipv6": node.get("ipv6", ""),
        "username": node.get("username") or defaults["username"],
        "port": node.get("port") or defaults["port"],
        "keyFile": node.get("keyFile") or defaults["keyFile"],
        "password": node.get("password") if node.get("password") not in (None, "") else defaults["password"],
    }


def node_init_targets(values: dict[str, Any]) -> list[dict[str, Any]]:
    targets: list[dict[str, Any]] = []
    seen_ips: set[str] = set()
    target_roles = set(get(values, "nodeInit.targetRoles", ["control-plane", "worker"]) or ["control-plane", "worker"])
    target_roles.update({"control-plane", "worker"})
    for path, default_role in (("global.nodes.controlPlanes", "control-plane"), ("global.nodes.workers", "worker")):
        for node in get(values, path, []) or []:
            role = node.get("role") or default_role
            if role not in target_roles or not as_bool(node.get("initialize", True), True):
                continue
            target = machine_with_ssh(values, node)
            ip = str(target.get("ip") or "").strip()
            if ip in seen_ips:
                continue
            seen_ips.add(ip)
            targets.append(target)
    return targets


def build_node_init_values(values: dict[str, Any]) -> dict[str, Any]:
    defaults = ssh_defaults(values)
    return {
        "agent": {
            "ip": get(values, "installerHost.ip", ""),
            "username": get(values, "installerHost.username", defaults["username"]),
            "port": get(values, "installerHost.port", defaults["port"]),
            "keyFile": get(values, "installerHost.keyFile", defaults["keyFile"]),
            "password": get(values, "installerHost.password", defaults["password"]),
            "packagePath": get(values, "installerHost.packagePath", ""),
            "extractDir": get(values, "installerHost.extractDir", ""),
            "initScriptRelativePath": get(values, "installerHost.initScriptRelativePath", "installer/res/init.sh"),
            "initScriptPath": get(values, "installerHost.initScriptPath", "/root/installer/res/init.sh"),
        },
        "targets": node_init_targets(values),
        "init": {
            **(get(values, "nodeInit.init", {}) or {}),
            "cleanupKylinRunc": as_bool(get(values, "nodeInit.init.cleanupKylinRunc", True), True),
        },
        "grub": get(values, "nodeInit.grub", {}) or {},
        "ssh": ssh_options(values),
        "execution": {"dryRun": True, "continueOnError": as_bool(get(values, "execution.continueOnError", False), False)},
    }


def build_global_vip_values(values: dict[str, Any], control_planes: list[dict[str, Any]]) -> dict[str, Any]:
    vip = dict(get(values, "global.vip", {}) or {})
    address = str(vip.get("address") or vip.get("ip") or "").strip()
    if not address and len(control_planes) == 1:
        address = str(control_planes[0].get("ip") or "").strip()
    if not address:
        address = str(get(values, "global.console.clusterHA", "") or "").strip()
    if address:
        vip["address"] = address
    return vip


def installer_api_endpoint(values: dict[str, Any]) -> str:
    endpoint = str(get(values, "installerHost.endpoint", "") or "").strip().rstrip("/")
    if endpoint:
        parsed_text = endpoint if "://" in endpoint else f"http://{endpoint}"
        parsed = urllib.parse.urlparse(parsed_text)
        if parsed.port == 9443:
            raise ValueError("installerHost.endpoint 不能使用 9443；kind installer API 固定是 http://<installerHost.ip>:8080，11443 是版本/registry 端口")
        return parsed_text
    ip = str(require(get(values, "installerHost.ip", ""), "installerHost.ip 不能为空")).strip()
    return f"http://{ip}:8080"


def global_extensions_enabled(values: dict[str, Any]) -> bool:
    return as_bool(get(values, "globalExtensions.enabled", False), False)


def required_global_extensions(values: dict[str, Any]) -> list[dict[str, Any]]:
    raw_items = get(values, "globalExtensions.plugins", []) or []
    if not isinstance(raw_items, list):
        raise ValueError("globalExtensions.plugins 必须是列表")
    items: list[dict[str, Any]] = []
    seen: set[str] = set()
    for raw in raw_items:
        if not isinstance(raw, dict):
            raise ValueError("globalExtensions.plugins[] 必须是对象")
        name = str(require(raw.get("name"), "globalExtensions.plugins[].name 不能为空")).strip()
        if name in seen:
            raise ValueError(f"globalExtensions.plugins 包含重复组件：{name}")
        seen.add(name)
        item = dict(raw)
        package = dict(item.get("package") or {})
        package["enabled"] = as_bool(package.get("enabled", True), True)
        package["appID"] = str(package.get("appID") or name)
        item.update(
            {
                "name": name,
                "version": str(item.get("version") or ""),
                "packagePath": str(item.get("packagePath") or ""),
                "package": package,
                "targetCluster": "global",
                "moduleInfoName": str(item.get("moduleInfoName") or f"global-{name}"),
                "config": item.get("config") or {},
                "valuesOverride": item.get("valuesOverride") or {},
                "push": {"enabled": True, **(item.get("push") or {})},
                "wait": {"enabled": True, **(item.get("wait") or {})},
            }
        )
        items.append(item)
    return items


def build_global_extensions_values(
    values: dict[str, Any],
    state_file: Path,
    plugins: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    host = installer_host_with_ssh(values)
    run_name = str(get(values, "run.name", "") or state_file.stem.removesuffix("-state") or "global")
    working_directory = str(
        get(values, "globalExtensions.violet.workingDirectory", "")
        or f"/root/acp-extensions-{run_name}"
    )
    platform_version = str(
        get(values, "globalExtensions.platformVersion", "")
        or get(values, "global.version.platformVersion", "")
        or get(values, "installerHost.ctyunRepository.platformVersion", "")
    ).strip()
    token_spec = ac_token_spec(values, state_file)
    access_host = {key: value for key, value in host.items() if key != "password"}
    access = {
        "name": "global",
        "type": "global",
        "backend": "kubectl",
        "applyMode": "ssh",
        "compression": str(get(values,"global.version.acpVersion","")).startswith("4.5."),
        "kubectl": str(get(values, "verify.kubectl", "kubectl") or "kubectl"),
        "kubeconfig": str(get(values, "verify.kubeconfig", "/etc/kubernetes/admin.conf") or "/etc/kubernetes/admin.conf"),
        "host": access_host,
    }
    return {
        "schemaVersion": 1,
        "run": {
            "name": run_name,
            "timeoutSeconds": as_int(get(values, "execution.globalExtensionsCommandTimeoutSeconds", 600), 600),
            "waitTimeoutSeconds": as_int(get(values, "execution.globalExtensionsWaitTimeoutSeconds", 1800), 1800),
            "pollIntervalSeconds": as_int(get(values, "execution.globalExtensionsPollIntervalSeconds", 15), 15),
            "pushConcurrency": 1,
            "applyConcurrency": 1,
        },
        "global": {
            "clusterName": "global",
            "backend": access["backend"],
            "applyMode": access["applyMode"],
            "kubectl": access["kubectl"],
            "kubeconfig": access["kubeconfig"],
            "host": dict(access["host"]),
        },
        "platform": {
            "url": console_url(values),
            "tokenEnv": token_spec["outputEnvName"],
            "usernameEnv": "ACP_EXTENSION_USERNAME",
            "passwordEnv": "ACP_EXTENSION_PASSWORD",
            "insecureSkipTlsVerify": as_bool(get(values, "globalExtensions.platform.insecureSkipTlsVerify", True), True),
        },
        "registry": get(values, "globalExtensions.registry", {}) or {},
        "violet": {
            "runMode": "global-ssh",
            "binary": str(get(values, "globalExtensions.violet.binary", DEFAULT_REMOTE_VIOLET_PATH) or DEFAULT_REMOTE_VIOLET_PATH),
            "workingDirectory": working_directory,
            "install": {
                "enabled": as_bool(get(values, "globalExtensions.violet.install.enabled", True), True),
                "url": str(get(values, "globalExtensions.violet.install.url", DEFAULT_VIOLET_DOWNLOAD_URL) or DEFAULT_VIOLET_DOWNLOAD_URL),
                "path": str(get(values, "globalExtensions.violet.install.path", DEFAULT_REMOTE_VIOLET_PATH) or DEFAULT_REMOTE_VIOLET_PATH),
                "force": as_bool(get(values, "globalExtensions.violet.install.force", False), False),
            },
            "extraArgs": get(values, "globalExtensions.violet.extraArgs", []) or [],
            "ac": {
                "enabled": True,
                "url": str(get(values, "globalExtensions.violet.ac.url", DEFAULT_AC_URL) or DEFAULT_AC_URL),
                "accessTokenEnv": str(get(values, "globalExtensions.violet.ac.accessTokenEnv", "") or ""),
                "account": str(get(values, "globalExtensions.violet.ac.account", "") or ""),
                "accountEnv": str(get(values, "globalExtensions.violet.ac.accountEnv", "AC_ACCOUNT") or "AC_ACCOUNT"),
                "usernameEnv": str(get(values, "globalExtensions.violet.ac.usernameEnv", "AC_USERNAME") or "AC_USERNAME"),
                "passwordEnv": str(get(values, "globalExtensions.violet.ac.passwordEnv", "AC_PASSWORD") or "AC_PASSWORD"),
                "arch": str(get(values, "globalExtensions.violet.ac.arch", "amd64") or "amd64"),
                "platformVersion": platform_version,
                "packageCommand": "packages",
                "downloadCommand": "download-app",
                "runPackagesBeforeDownload": True,
                "downloadDirectory": working_directory,
                "extraLoginArgs": get(values, "globalExtensions.violet.ac.extraLoginArgs", []) or [],
                "extraPackagesArgs": get(values, "globalExtensions.violet.ac.extraPackagesArgs", []) or [],
                "extraDownloadArgs": get(values, "globalExtensions.violet.ac.extraDownloadArgs", []) or [],
            },
        },
        "targetClusters": [access],
        "storage": {"nfs": {"enabled": False}},
        "extensions": {
            "plugins": plugins if plugins is not None else required_global_extensions(values),
            "operators": [],
        },
        "verify": {"requireReady": True},
        "output": {
            "manifestFile": f"cluster-extensions/output/{run_name}-required-global-manifest.yaml",
            "redactedManifestFile": f"cluster-extensions/output/{run_name}-required-global-manifest.redacted.yaml",
            "stateFile": f"cluster-extensions/state/{run_name}-required-global-state.json",
        },
    }


def profile_version_from_values(values: dict[str, Any]) -> str:
    version = (
        get(values, "global.version.acpVersion", "")
        or get(values, "global.version.platformVersion", "")
        or get(values, "installerHost.ctyunRepository.platformVersion", "")
        or get(values, "installerHost.violetAc.platformVersion", "")
    )
    version = str(version or "").strip()
    if not version:
        raise ValueError(
            "缺少 ACP 完整版本：global.version.acpVersion 或 global.version.platformVersion"
        )
    return version


def profile_version_overrides(values: dict[str, Any]) -> dict[str, Any]:
    """从 ACP 系列 profile 注入安装器需要的版本仓库字段。

    场景 values 只声明完整 ACP 版本；profile 是版本差异的唯一来源。
    仅在 profile 声明对应字段时注入，显式的 global.version 值优先，
    以便保留排障和定制场景的覆盖能力。
    """
    profile = resolve_acp_profile(profile_version_from_values(values))
    global_version = get(values, "global.version", {}) or {}
    if not isinstance(global_version, dict):
        raise ValueError("global.version 必须是对象")

    resolved = dict(global_version)
    profile_global = get(profile, "kubernetes.global", {}) or {}
    if not isinstance(profile_global, dict):
        raise ValueError("ACP profile kubernetes.global 必须是对象")
    for key in ("kubernetes", "cri", "kubernetesRepository", "criRepository"):
        if key not in resolved and key in profile_global:
            resolved[key] = profile_global[key]

    policy = get(profile, "profile.versionRepositoryPolicy", "")
    if policy and "versionRepositoryPolicy" not in resolved:
        resolved["versionRepositoryPolicy"] = policy
    return resolved


def profile_installer_global_config(values: dict[str, Any]) -> dict[str, Any]:
    profile = resolve_acp_profile(profile_version_from_values(values))
    profile_config = get(profile, "installer.globalConfig", {}) or {}
    explicit_config = get(values, "global.installerConfig", {}) or {}
    if not isinstance(profile_config, dict):
        raise ValueError("ACP profile installer.globalConfig 必须是对象")
    if not isinstance(explicit_config, dict):
        raise ValueError("global.installerConfig 必须是对象")

    config = dict(profile_config)
    # kind installer 的统一默认策略是不安装内置 Elasticsearch。profile 仍显式记录该
    # 契约；这里提供兜底，避免新增 ACP 系列 profile 漏配后静默恢复 installer 默认行为。
    config.setdefault(
        "elasticSearch",
        {"runOnMaster": False, "isUseDefault": False},
    )
    for key, explicit_value in explicit_config.items():
        profile_value = config.get(key)
        if isinstance(profile_value, dict) and isinstance(explicit_value, dict):
            config[key] = {**profile_value, **explicit_value}
        else:
            config[key] = explicit_value
    return config


def platform_extra_plugins(
    values: dict[str, Any],
    installer_config: dict[str, Any],
) -> dict[str, Any]:
    extra_plugins = get(values, "global.extraPlugins", {}) or {}
    if not isinstance(extra_plugins, dict):
        raise ValueError("global.extraPlugins 必须是对象")

    normalized = dict(extra_plugins)
    if "elasticSearch" not in normalized:
        return normalized

    # 历史 values 曾把关闭内置 Elasticsearch 的 installer 顶层配置同时写入
    # extraPlugins。installer 只按字段存在判断额外插件，最终会尝试查找一个并不存在的
    # elasticSearch ModulePlugin。只兼容清理与有效 installerConfig 完全一致的关闭配置；
    # 其它写法可能代表不同意图，必须显式修正，不能静默丢弃。
    legacy_value = normalized.pop("elasticSearch")
    disabled_config = {"runOnMaster": False, "isUseDefault": False}
    if legacy_value != disabled_config or installer_config.get("elasticSearch") != disabled_config:
        raise ValueError(
            "global.extraPlugins.elasticSearch 不受支持；"
            "关闭内置 Elasticsearch 只能使用 "
            "global.installerConfig.elasticSearch.runOnMaster=false 和 isUseDefault=false"
        )
    return normalized


def build_platform_install_values(values: dict[str, Any]) -> dict[str, Any]:
    ssh_default = ssh_defaults(values)
    control_planes = [machine_with_ssh(values, item) for item in get(values, "global.nodes.controlPlanes", []) or []]
    workers = [machine_with_ssh(values, item) for item in get(values, "global.nodes.workers", []) or []]
    vip = build_global_vip_values(values, control_planes)
    installer_config = profile_installer_global_config(values)
    extra_plugins = platform_extra_plugins(values, installer_config)

    return {
        "installer": {
            "ip": get(values, "installerHost.ip", ""),
            "endpoint": installer_api_endpoint(values),
            "dryRun": False,
            "wait": as_bool(get(values, "execution.waitInstall", True), True),
        },
        "admin": get(values, "global.admin", {}) or {},
        "registry": get(values, "global.registry", {}) or {},
        "version": profile_version_overrides(values),
        "vip": vip,
        "console": get(values, "global.console", {}) or {},
        "network": get(values, "global.network", {}) or {},
        "nodes": {
            "hostnameAsNodeName": as_bool(get(values, "global.nodes.hostnameAsNodeName", False), False),
            "isolate": as_bool(get(values, "global.nodes.isolate", False), False),
            "controlPlanesAppDeployable": as_bool(get(values, "global.nodes.controlPlanesAppDeployable", False), False),
            "maxPods": as_int(get(values, "global.nodes.maxPods", 110), 110),
            "sshDefaults": ssh_default,
            "controlPlanes": control_planes,
            "workers": workers,
        },
        "installerConfig": installer_config,
        "extraPlugins": extra_plugins,
    }


def load_state(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {"version": 1, "stages": {}}
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"状态文件顶层必须是对象：{path}")
    data.setdefault("version", 1)
    data.setdefault("stages", {})
    return data


def save_state(path: Path, state: dict[str, Any]) -> None:
    state["updatedAt"] = now_iso()
    write_json_0600(path, redact_obj(state))


def update_stage(state: dict[str, Any], stage: str, patch: dict[str, Any]) -> None:
    stages = state.setdefault("stages", {})
    current = stages.get(stage)
    if not isinstance(current, dict):
        current = {}
        stages[stage] = current
    current.update(patch)
    current["updatedAt"] = now_iso()
    if patch.get("status") in {"running", "failed"}:
        state["status"] = patch["status"]
    if patch.get("status") == "success":
        current.pop("error", None)
        state.pop("lastError", None)
        state["status"] = "success"


def run_child(
    argv: list[str],
    timeout: int,
    stage: str,
    state: dict[str, Any],
    state_file: Path,
    secrets: list[str] | None = None,
    env: dict[str, str] | None = None,
) -> int:
    state["currentStage"] = stage
    update_stage(state, stage, {"status": "running", "command": redact_argv(argv, secrets), "startedAt": now_iso(), "lastHeartbeatAt": now_iso()})
    save_state(state_file, state)
    try:
        result = run_recorded_command(argv, timeout, secrets=secrets, env=env)
    except subprocess.TimeoutExpired as exc:
        stdout = redact_text(str(exc.output or ""), secrets)
        stderr = redact_text(str(exc.stderr or ""), secrets)
        update_stage(
            state,
            stage,
            {
                "status": "failed",
                "error": {"type": "TimeoutExpired", "message": f"阶段 {stage} 超时", "timeoutSeconds": timeout},
                "stdoutTail": str(stdout)[-4000:],
                "stderrTail": str(stderr)[-4000:],
                "finishedAt": now_iso(),
            },
        )
        state["status"] = "failed"
        state["lastError"] = {"stage": stage, "type": "TimeoutExpired", "message": f"阶段 {stage} 超时", "failedAt": now_iso()}
        save_state(state_file, state)
        raise RuntimeError(f"阶段 {stage} 超时，timeout={timeout}s") from exc
    summary = command_summary(result, secrets=secrets)
    update_stage(
        state,
        stage,
        {
            "status": "success" if result.returncode == 0 else "failed",
            **summary,
            "finishedAt": now_iso(),
        },
    )
    save_state(state_file, state)
    if result.returncode != 0:
        state["status"] = "failed"
        detail = str(summary.get("stderrTail") or summary.get("stdoutTail") or f"returnCode={result.returncode}").strip()
        state["lastError"] = {"stage": stage, "type": "CommandFailed", "message": detail[-1000:], "failedAt": now_iso()}
        save_state(state_file, state)
        raise RuntimeError(f"阶段 {stage} 执行失败，returnCode={result.returncode}：{detail[-1000:]}")
    return result.returncode


def same_nodes(recorded, current):
    def identities(rows):
        return sorted((str(row.get("instanceID") or ""), str(row.get("ip") or ""),
                       str(row.get("role") or "")) for row in rows)
    return bool(recorded and current and all(row.get("instanceID") and row.get("ip")
                for row in current) and identities(recorded) == identities(current))


def prepare(
    values_path: Path,
    args: argparse.Namespace,
) -> tuple[dict[str, Any], dict[str, Any], Path, Path, Path, Path, list[dict[str, Any]]]:
    values = load_yaml(values_path)
    enforce_global_cluster_name(values)
    sys.path.insert(0, str(ACP_DEPLOY_DIR / "package-resolver"))
    from bootstrap_packages import bootstrap_spec
    bootstrap_spec(values)
    state_file = Path(args.state_file).expanduser() if args.state_file else path_from_values(values, "paths.orchestratorStateFile", BASE_DIR / "state" / "global-state.json")
    instance_state_file = path_from_values(values, "paths.instanceStateFile")
    node_init_values_file = path_from_values(values, "paths.generatedNodeInitValues")
    platform_values_file = path_from_values(values, "paths.generatedPlatformInstallValues")
    global_extensions_values_file = path_from_values(
        values,
        "paths.generatedGlobalExtensionsValues",
        ACP_DEPLOY_DIR / "cluster-extensions" / "values" / f"generated-{state_file.stem.removesuffix('-state')}-required-global.yaml",
    )

    ssh_auth = validate_ssh_auth(values)
    if ssh_auth.get("warning"):
        print("SSH_AUTH_WARNING:", ssh_auth["warning"])
    instance_state = load_instance_state(instance_state_file)
    validated_nodes = validate_instances(values, instance_state)
    state = load_state(state_file)
    if state.get("stages", {}).get("installGlobal", {}).get("status") == "success":
        if (state.get("valuesFile") != str(values_path)
                or state.get("instanceStateFile") != str(instance_state_file)
                or not same_nodes(state.get("nodes"), validated_nodes)):
            raise ValueError("已安装平台的节点或配置路径与当前任务不一致，拒绝复用")

    node_init_values = build_node_init_values(values)
    platform_install_values = build_platform_install_values(values)
    global_extensions_values = build_global_extensions_values(values, state_file)
    write_yaml(node_init_values_file, node_init_values)
    write_yaml(platform_values_file, platform_install_values)
    write_yaml(global_extensions_values_file, global_extensions_values)

    state.update(
        {
            "version": 1,
            "tool": "global-orchestrator",
            "clusterName": get(values, "cluster.name", ""),
            "valuesFile": str(values_path),
            "instanceStateFile": str(instance_state_file),
            "generated": {
                "nodeInitValues": str(node_init_values_file),
                "platformInstallValues": str(platform_values_file),
                "globalExtensionsValues": str(global_extensions_values_file),
                "lastGeneratedAt": now_iso(),
            },
            "sshAuth": ssh_auth,
            "nodes": validated_nodes,
        }
    )
    update_stage(state, "plan", {"status": "success", "dryRun": True, "finishedAt": now_iso()})
    save_state(state_file, state)
    return (
        values,
        state,
        state_file,
        node_init_values_file,
        platform_values_file,
        global_extensions_values_file,
        validated_nodes,
    )


def print_plan(
    values: dict[str, Any],
    state_file: Path,
    node_init_values_file: Path,
    platform_values_file: Path,
    global_extensions_values_file: Path,
    validated_nodes: list[dict[str, Any]],
) -> None:
    print("Cluster:", get(values, "cluster.name", ""))
    print("Nodes:")
    for node in validated_nodes:
        print(f"- {node['role']}: {node['ip']} {node['instanceStatus']} {node['flavorCPU']}C/{node['flavorRAM']}MiB {node.get('displayName') or ''}")
    print("Generated Files:")
    print("- node-init:", node_init_values_file)
    print("- platform-install:", platform_values_file)
    print("- required-global-extensions:", global_extensions_values_file)
    print("- state:", state_file)
    print("Safety:")
    print("- 没有 --yes 不会 SSH 到 Agent 下载安装包")
    print("- 没有 --yes 不会触发节点初始化重启")
    print("- 没有 --yes 不会进入 installer 目录执行 setup.sh")
    print("- 没有 --yes 不会 POST /api/config")


def console_url(values: dict[str, Any]) -> str:
    host = str(get(values, "global.console.platformDomain", "") or get(values, "global.console.clusterHA", "") or get(values, "installerHost.ip", "")).strip()
    if not host:
        return ""
    if "://" in host:
        return host
    https_port = as_int(get(values, "global.console.httpsPort", 443), 443)
    http_port = as_int(get(values, "global.console.httpPort", 0), 0)
    if https_port:
        suffix = "" if https_port == 443 else f":{https_port}"
        return f"https://{host}{suffix}"
    if http_port:
        suffix = "" if http_port == 80 else f":{http_port}"
        return f"http://{host}{suffix}"
    return f"https://{host}"


def platform_access_file(values: dict[str, Any], state_file: Path) -> Path:
    configured = get(values, "paths.platformAccessFile", "")
    if configured:
        return Path(str(configured)).expanduser()
    cluster_name = str(get(values, "cluster.name", "global") or "global")
    return state_file.parent / f"{cluster_name}-access.txt"


def write_platform_access_file(values: dict[str, Any], state_file: Path) -> Path:
    path = platform_access_file(values, state_file)
    username = str(get(values, "global.admin.username", "admin") or "admin")
    password = str(get(values, "global.admin.password", "") or "")
    content = "\n".join(
        [
            "ACP Global 平台访问信息",
            f"Cluster: {get(values, 'cluster.name', 'global')}",
            f"Console: {console_url(values)}",
            f"Username: {username}",
            f"Password: {password}",
            f"GeneratedAt: {now_iso()}",
            "",
            "注意：该文件包含平台管理员密码，不要提交到 git 或发送到公共渠道。",
        ]
    )
    write_text_0600(path, content + "\n")
    return path


def print_platform_access_summary(values: dict[str, Any], access_file: Path) -> None:
    print("PLATFORM_ACCESS:")
    print("- console:", console_url(values))
    print("- username:", get(values, "global.admin.username", "admin") or "admin")
    print("- passwordFile:", access_file)


def notification_acp_version(values: dict[str, Any]) -> str:
    raw_version = (
        get(values, "global.version.acpVersion", "")
        or get(values, "global.version.platformVersion", "")
        or get(values, "installerHost.violetAc.ac.platformVersion", "")
        or get(values, "installerHost.violetAc.platformVersion", "")
    )
    normalized = normalize_platform_version(raw_version)
    return normalized[1:] if normalized.lower().startswith("v") else normalized


def default_admin_notification_credentials(
    values: dict[str, Any],
) -> tuple[str, str]:
    username = str(
        get(values, "global.admin.username", ACP_DEFAULT_ADMIN_USERNAME)
        or ACP_DEFAULT_ADMIN_USERNAME
    )
    password = str(get(values, "global.admin.password", "") or "")
    if username != ACP_DEFAULT_ADMIN_USERNAME:
        raise ValueError("仅新部署 ACP 的默认 admin 账号允许发送登录密码")
    if password != ACP_DEFAULT_ADMIN_PASSWORD:
        raise ValueError("仅新部署 ACP 的默认 admin 密码允许发送通知")
    return username, password


def build_platform_access_notification_markdown(
    values: dict[str, Any],
    status_lines: list[str] | None = None,
) -> str:
    username, _ = default_admin_notification_credentials(values)
    lines = [
        "**ACP Global 集群安装完成**",
        f"- 集群：`{get(values, 'cluster.name', 'global') or 'global'}`",
        f"- ACP 版本：`{notification_acp_version(values) or '未知'}`",
        f"- Console：{console_url(values)}",
    ]
    lines.extend(status_lines or [])
    lines.extend(
        [
            f"- 用户名：`{username}`",
            ACP_DEFAULT_ADMIN_PASSWORD_LINE,
        ]
    )
    return "\n".join(lines)


def notify_platform_access(
    values: dict[str, Any],
    status_lines: list[str] | None = None,
) -> dict[str, Any]:
    username, password = default_admin_notification_credentials(values)
    return send_new_global_default_admin_if_configured(
        build_platform_access_notification_markdown(values, status_lines),
        username=username,
        password=password,
        timeout=5,
    )


def global_notification_outcome(
    state: dict[str, Any],
    blockers: list[str],
) -> str:
    if not install_global_gate_succeeded(state):
        return "failed"
    return "partial" if blockers else "success"


def build_global_status_notification_markdown(
    values: dict[str, Any],
    state: dict[str, Any],
    blockers: list[str],
    *,
    include_default_credentials: bool = False,
) -> str:
    install_status = str(get(state, "stages.installGlobal.status", "unknown") or "unknown")
    extensions_status = str(
        get(state, "stages.installGlobalExtensions.status", "skipped")
        or "skipped"
    )
    verify_status = str(get(state, "stages.verify.status", "unknown") or "unknown")
    outcome = global_notification_outcome(state, blockers)
    lines = [
        "**ACP Global 部署状态通知**",
        f"- 集群：`{get(values, 'cluster.name', 'global') or 'global'}`",
        f"- ACP 版本：`{notification_acp_version(values) or '未知'}`",
        f"- Console：{console_url(values)}",
        f"- 总体状态：`{outcome}`",
        f"- Global 安装：`{install_status}`",
        f"- selected optional Global extensions：`{extensions_status}`",
        f"- verify：`{verify_status}`",
    ]
    if blockers:
        issue_label = "验收提示" if outcome == "partial" else "阻塞原因"
        lines.append(f"- {issue_label}：`{', '.join(blockers)}`")
        last_error = get(state, "lastError", {})
        if isinstance(last_error, dict):
            failure_stage = str(last_error.get("stage") or "").strip()
            failure_message = redact_text(str(last_error.get("message") or "").strip())
            if failure_stage:
                stage_label = "提示阶段" if outcome == "partial" else "失败阶段"
                lines.append(f"- {stage_label}：`{failure_stage}`")
            if failure_message:
                summary_label = "提示摘要" if outcome == "partial" else "失败摘要"
                lines.append(f"- {summary_label}：{failure_message[:500]}")
    if outcome == "partial":
        lines.append("- 安装器已结束，但部署验收未通过，环境尚未完成。")
    if include_default_credentials:
        username, _ = default_admin_notification_credentials(values)
        lines.extend(
            [
                f"- 用户名：`{username}`",
                ACP_DEFAULT_ADMIN_PASSWORD_LINE,
            ]
        )
    elif outcome == "failed":
        lines.append("- Global 尚未安装成功，未发送平台登录凭据。")
    elif "default-admin-credentials-required" in blockers:
        lines.append("- 当前凭据不符合固定默认凭据安全门禁，未发送平台登录凭据。")
    return "\n".join(lines)


def external_webhook_notifications_enabled() -> bool:
    """Webhook notifications are opt-in; the ACP bot watcher is the default channel."""
    raw = os.environ.get("ACP_EXTERNAL_WEBHOOK_NOTIFICATIONS", "false").strip().lower()
    return raw in {"1", "true", "yes", "on"}


def notify_global_status(
    values: dict[str, Any],
    state: dict[str, Any],
    blockers: list[str],
) -> dict[str, Any]:
    outcome = global_notification_outcome(state, blockers)
    if not external_webhook_notifications_enabled():
        return {
            "status": "skipped",
            "channel": "wecom-websocket-watcher",
            "reason": "external webhook notifications disabled",
            "outcome": outcome,
        }
    if outcome == "success":
        return notify_platform_access(values)
    if (
        outcome == "partial"
        and "default-admin-credentials-required" not in blockers
    ):
        username, password = default_admin_notification_credentials(values)
        return send_new_global_default_admin_if_configured(
            build_global_status_notification_markdown(
                values,
                state,
                blockers,
                include_default_credentials=True,
            ),
            username=username,
            password=password,
            timeout=5,
        )
    return send_wecom_robot_if_configured(
        build_global_status_notification_markdown(values, state, blockers),
        msgtype="markdown",
        timeout=5,
    )


def notification_event_key(values: dict[str, Any], state_file: Path) -> str:
    run_id = str(get(values, "run.name", "") or state_file.stem.removesuffix("-state") or "global")
    return f"global-install-status:{run_id}:global"


def install_global_gate_succeeded(state: dict[str, Any]) -> bool:
    install_stage = get(state, "stages.installGlobal", {})
    return (
        isinstance(install_stage, dict)
        and install_stage.get("status") == "success"
    )


def verify_gate_succeeded(state: dict[str, Any]) -> bool:
    verify_stage = get(state, "stages.verify", {})
    return isinstance(verify_stage, dict) and verify_stage.get("status") == "success"


def required_extensions_gate_succeeded(values: dict[str, Any], state: dict[str, Any]) -> bool:
    if not global_extensions_enabled(values):
        return True
    stage = get(state, "stages.installGlobalExtensions", {})
    if not isinstance(stage, dict) or stage.get("status") != "success":
        return False
    # 扩展安装阶段的 allReady/verify 结果优先于 ProductBase artifact 缓存状态。
    result = stage.get("result") or {}
    return bool(result.get("allReady", True))


def run_notify_global(
    values: dict[str, Any],
    state: dict[str, Any],
    state_file: Path,
    args: argparse.Namespace,
) -> dict[str, Any]:
    if not args.yes or args.dry_run:
        raise ValueError("notify-global 是外发动作，必须显式传 --yes")
    event_key = notification_event_key(values, state_file)
    notifications = state.setdefault("notifications", {})
    blockers: list[str] = []
    access_file = platform_access_file(values, state_file)
    if not access_file.is_file():
        blockers.append("platform-access-file-missing")
    elif access_file.stat().st_mode & 0o777 != 0o600:
        blockers.append("platform-access-file-mode-not-0600")
    if not install_global_gate_succeeded(state):
        blockers.append("install-global-not-success")
    if not verify_gate_succeeded(state):
        blockers.append("verify-not-success")
    if not required_extensions_gate_succeeded(values, state):
        blockers.append("selected-extensions-not-success")
    try:
        default_admin_notification_credentials(values)
    except ValueError:
        blockers.append("default-admin-credentials-required")

    # A partial status is explicitly incomplete; only complete acceptance is success.
    notification_outcome = "partial" if install_global_gate_succeeded(state) and blockers else global_notification_outcome(state, blockers)
    if "default-admin-credentials-required" in blockers:
        notification_outcome = f"{notification_outcome}-credentials-blocked"
    event_key = f"{event_key}:{notification_outcome}"
    previous = notifications.get("platformAccess")
    if (
        isinstance(previous, dict)
        and previous.get("status") == "success"
        and previous.get("eventKey") == event_key
    ):
        return previous

    attempt = {
        "eventKey": event_key,
        "status": "attempting",
        "attemptedAt": now_iso(),
        "blockers": blockers,
    }
    notifications["platformAccess"] = attempt
    save_state(state_file, state)

    try:
        result = notify_global_status(values, state, blockers)
    except Exception as exc:
        result = {
            "status": "failed",
            "channel": "wecom",
            "error": {
                "type": exc.__class__.__name__,
                "message": redact_text(str(exc)),
            },
        }
    notification = {
        **result,
        "eventKey": event_key,
        "attemptedAt": attempt["attemptedAt"],
        "blockers": blockers,
        "finishedAt": now_iso(),
    }
    notifications["platformAccess"] = notification
    save_state(state_file, state)
    return notification


def node_init_command(values_file: Path, args: argparse.Namespace, values: dict[str, Any], apply: bool, state_file: Path) -> list[str]:
    command = [
        sys.executable,
        "-u",
        str(NODE_INIT_SCRIPT),
        "--values",
        str(values_file),
        "--timeout",
        str(as_int(get(values, "execution.nodeInitTimeoutSeconds", 120), 120)),
        "--state-file",
        str(state_file.parent / "node-init-state.json"),
        "--result-file",
        str(state_file.parent / "node-init-result.json"),
    ]
    for target in args.target:
        command.extend(["--target", target])
    command.append("--yes" if apply else "--dry-run")
    return command


def installer_host_with_ssh(values: dict[str, Any]) -> dict[str, Any]:
    defaults = ssh_defaults(values)
    return {
        "ip": get(values, "installerHost.ip", ""),
        "username": get(values, "installerHost.username", defaults["username"]),
        "port": get(values, "installerHost.port", defaults["port"]),
        "keyFile": get(values, "installerHost.keyFile", defaults["keyFile"]),
        "password": get(values, "installerHost.password", defaults["password"]),
    }


def remote_host(machine: dict[str, Any]) -> str:
    return f"{machine['username']}@{machine['ip']}"


def ssh_command(machine: dict[str, Any], values: dict[str, Any], remote_command: str) -> list[str]:
    command = [
        "ssh",
        "-p",
        str(machine["port"]),
        "-o",
        f"ConnectTimeout={as_int(get(values, 'ssh.connectTimeout', 10), 10)}",
        "-o",
        f"StrictHostKeyChecking={'no' if get(values, 'ssh.strictHostKeyChecking', 'no') is False else 'yes' if get(values, 'ssh.strictHostKeyChecking', 'no') is True else get(values, 'ssh.strictHostKeyChecking', 'no')}",
        "-o",
        f"UserKnownHostsFile={get(values, 'ssh.knownHostsFile', '/dev/null')}",
    ]
    if as_bool(get(values, "ssh.batchMode", True), True):
        command.extend(["-o", "BatchMode=yes"])
    if machine.get("keyFile"):
        command.extend(["-i", str(Path(str(machine["keyFile"])).expanduser())])
    command.extend([remote_host(machine), remote_command])
    return command


def installer_setup_dir(values: dict[str, Any]) -> str:
    setup_dir = str(get(values, "installerHost.setupDir", "") or "").strip()
    if setup_dir:
        return setup_dir
    extract_dir = str(get(values, "installerHost.extractDir", "/root") or "/root").strip()
    return remote_join(extract_dir, "installer")


def normalize_installer_download_url(raw_value: str) -> str:
    text = raw_value.strip()
    if not text:
        return text
    try:
        parts = shlex.split(text)
    except ValueError as exc:
        raise ValueError(f"installerHost.downloadUrl 解析失败：{exc}") from exc
    if not parts:
        return text
    command = Path(parts[0]).name
    if command not in {"wget", "curl"}:
        return text
    for part in parts[1:]:
        if part.startswith(("http://", "https://")):
            return part
    raise ValueError("installerHost.downloadUrl 是下载命令时必须包含 http/https URL")


def installer_download_remote_script(url: str, package_path: str) -> str:
    package_dir = str(Path(package_path).parent)
    quoted_url = shlex.quote(url)
    quoted_package_path = shlex.quote(package_path)
    quoted_package_dir = shlex.quote(package_dir)
    return "\n".join(
        [
            "set -e",
            f"mkdir -p {quoted_package_dir}",
            "if command -v wget >/dev/null 2>&1; then",
            f"  wget -c {quoted_url} -O {quoted_package_path}",
            "elif command -v curl >/dev/null 2>&1; then",
            f"  curl -fL {quoted_url} -o {quoted_package_path}",
            "else",
            "  if command -v dnf >/dev/null 2>&1; then",
            "    dnf install -y wget",
            "  elif command -v yum >/dev/null 2>&1; then",
            "    yum install -y wget",
            "  elif command -v apt-get >/dev/null 2>&1; then",
            "    DEBIAN_FRONTEND=noninteractive apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y wget",
            "  else",
            "    echo 'missing wget/curl and no supported package manager found' >&2",
            "    exit 127",
            "  fi",
            f"  wget -c {quoted_url} -O {quoted_package_path}",
            "fi",
            f"test -s {quoted_package_path}",
        ]
    )


def installer_download_command(values: dict[str, Any]) -> list[str]:
    raw_url = str(require(get(values, "installerHost.downloadUrl", ""), "installerHost.downloadUrl 不能为空")).strip()
    url = normalize_installer_download_url(raw_url)
    package_path = str(require(get(values, "installerHost.packagePath", ""), "installerHost.packagePath 不能为空")).strip()
    remote_command = installer_download_remote_script(url, package_path)
    return ssh_command(installer_host_with_ssh(values), values, remote_command)


def installer_download_mode(values: dict[str, Any]) -> str:
    mode = str(get(values, "installerHost.downloadMode", "auto") or "auto").strip().lower()
    if mode not in {"auto", "url", "ctyun-repository", "violet-ac", "skip"}:
        raise ValueError("installerHost.downloadMode 只能是 auto/url/ctyun-repository/violet-ac/skip")
    download_url = str(get(values, "installerHost.downloadUrl", "") or "").strip()
    if mode == "skip":
        return mode
    if download_url:
        return "url"
    if mode == "auto":
        return "ctyun-repository"
    if mode == "url":
        raise ValueError("installerHost.downloadMode=url 时 installerHost.downloadUrl 不能为空")
    return mode


def normalize_platform_version(value: Any) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    match = re.search(r"(?i)v?\d+(?:\.\d+)+", text)
    if match:
        text = match.group(0)
    if text.lower().startswith("v"):
        return "v" + text[1:]
    return "v" + text


def normalize_installer_violet_arch(value: Any) -> str:
    text = str(value or "x86").strip().lower()
    if text in {"", "amd64", "x86_64", "x64"}:
        return "x86"
    return text


class RepositoryLinkParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.hrefs: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() != "a":
            return
        for name, value in attrs:
            if name.lower() == "href" and value:
                self.hrefs.append(value)


def ctyun_repository_archive_name(platform_version: str, arch: str) -> str:
    if arch != "x86":
        raise ValueError("ctyun repository 仅支持 x86 installer/core 包")
    normalized = normalize_platform_version(platform_version)
    if not re.fullmatch(r"v\d+\.\d+\.\d+", normalized):
        raise ValueError(f"ctyun repository 需要完整 ACP 小版本号（例如 v4.3.1）：{platform_version}")
    return f"installer-core-{normalized}-{arch}.tar"


def ctyun_repository_spec(values: dict[str, Any]) -> dict[str, Any]:
    repository = get(values, "installerHost.ctyunRepository", {}) or {}
    if not isinstance(repository, dict):
        raise ValueError("installerHost.ctyunRepository 必须是 object")
    listing_root_url = str(repository.get("listingUrl") or DEFAULT_CTYUN_REPOSITORY_LISTING_URL).strip()
    parsed = urllib.parse.urlparse(listing_root_url)
    if parsed.scheme != "https" or not parsed.netloc:
        raise ValueError("installerHost.ctyunRepository.listingUrl 必须是有效 HTTPS URL")
    query = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
    bucket = str((query.get("bucket") or [""])[0]).strip()
    root_prefix = str((query.get("prefix") or ["acp/"])[0]).strip().lstrip("/")
    if not bucket:
        raise ValueError("installerHost.ctyunRepository.listingUrl 必须包含 bucket 参数")
    if not root_prefix:
        raise ValueError("installerHost.ctyunRepository.listingUrl 必须包含 prefix 参数")
    root_prefix = root_prefix.rstrip("/") + "/"
    platform_version = normalize_platform_version(
        repository.get("platformVersion")
        or get(values, "installerHost.violetAc.ac.platformVersion", "")
        or get(values, "installerHost.violetAc.platformVersion", "")
        or get(values, "global.version.platformVersion", "")
        or get(values, "global.version.acpVersion", "")
    )
    arch = normalize_installer_violet_arch(
        repository.get("arch")
        or get(values, "installerHost.violetAc.ac.arch", "")
        or get(values, "installerHost.violetAc.arch", "")
        or get(values, "global.version.arch", "x86")
    )
    archive_name = ctyun_repository_archive_name(platform_version, arch)
    version_parts = platform_version.removeprefix("v").split(".")
    version_directory = f"v{version_parts[0]}.{version_parts[1]}"
    directory_prefix = f"{root_prefix}{version_directory}/"
    if archive_name == "installer-core-v4.5.2-x86.tar":
        directory_prefix += "intl/"
    directory_query = urllib.parse.urlencode({"bucket": bucket, "prefix": directory_prefix})
    listing_url = urllib.parse.urlunparse((parsed.scheme, parsed.netloc, parsed.path or "/", "", directory_query, ""))
    package_path = str(require(get(values, "installerHost.packagePath", ""), "installerHost.packagePath 不能为空")).strip()
    if Path(package_path).name != archive_name:
        raise ValueError(f"installerHost.packagePath 文件名必须与目标包一致：{archive_name}")
    return {
        "listingRootUrl": listing_root_url,
        "listingUrl": listing_url,
        "origin": f"{parsed.scheme}://{parsed.netloc}",
        "bucket": bucket,
        "rootPrefix": root_prefix,
        "directoryPrefix": directory_prefix,
        "versionDirectory": version_directory,
        "platformVersion": platform_version,
        "arch": arch,
        "archiveName": archive_name,
        "packagePath": package_path,
    }


def parse_ctyun_repository_html(html: str, spec: dict[str, Any]) -> str:
    parser = RepositoryLinkParser()
    parser.feed(html)
    expected_path = "/" + "/".join(
        urllib.parse.quote(part, safe="")
        for part in [spec["bucket"], *spec["directoryPrefix"].strip("/").split("/"), spec["archiveName"]]
    )
    expected_decoded_path = urllib.parse.unquote(expected_path)
    origin = urllib.parse.urlparse(spec["origin"])
    matches: set[str] = set()
    for href in parser.hrefs:
        resolved = urllib.parse.urlparse(urllib.parse.urljoin(spec["listingUrl"], href))
        if resolved.scheme != origin.scheme or resolved.netloc != origin.netloc:
            continue
        decoded_path = urllib.parse.unquote(resolved.path)
        if decoded_path == expected_decoded_path:
            matches.add(resolved.path)
    if not matches:
        raise ValueError(
            f"ctyun repository 未找到精确文件 {spec['archiveName']}，目录：{spec['directoryPrefix']}"
        )
    if len(matches) != 1:
        raise ValueError(
            f"ctyun repository 找到多个精确文件 {spec['archiveName']}，目录：{spec['directoryPrefix']}"
        )
    return next(iter(matches))


def ctyun_repository_object_url(spec: dict[str, Any], object_path: str) -> str:
    expected_prefix = f"/{spec['bucket']}/{spec['directoryPrefix']}"
    decoded_path = urllib.parse.unquote(object_path)
    if not decoded_path.startswith(expected_prefix) or Path(decoded_path).name != spec["archiveName"]:
        raise ValueError("ctyun repository 对象路径不符合目标目录或文件名")
    return urllib.parse.urljoin(spec["origin"] + "/", object_path.lstrip("/")) + "?download=1"


def ctyun_repository_listing_command(values: dict[str, Any], spec: dict[str, Any]) -> list[str]:
    remote_command = "\n".join(["set -e", *ensure_remote_wget_script(), f"wget -qO- {shlex.quote(spec['listingUrl'])}"])
    return ssh_command(installer_host_with_ssh(values), values, remote_command)


def ctyun_repository_download_command(values: dict[str, Any], spec: dict[str, Any], object_url: str) -> list[str]:
    package_path = shlex.quote(spec["packagePath"])
    package_dir = shlex.quote(str(Path(spec["packagePath"]).parent))
    remote_command = "\n".join(
        [
            "set -e",
            *ensure_remote_wget_script(),
            f"mkdir -p {package_dir}",
            f"wget -q -c {shlex.quote(object_url)} -O {package_path}",
            f"test -s {package_path}",
        ]
    )
    return ssh_command(installer_host_with_ssh(values), values, remote_command)


def installer_violet_spec(values: dict[str, Any]) -> dict[str, Any]:
    package_path = str(require(get(values, "installerHost.packagePath", ""), "installerHost.packagePath 不能为空")).strip()
    violet = get(values, "installerHost.violetAc", {}) or {}
    if not isinstance(violet, dict):
        raise ValueError("installerHost.violetAc 必须是 object")
    install = violet.get("install") or {}
    if not isinstance(install, dict):
        raise ValueError("installerHost.violetAc.install 必须是 object")
    ac = violet.get("ac") or {}
    if not isinstance(ac, dict):
        raise ValueError("installerHost.violetAc.ac 必须是 object")
    platform_version = normalize_platform_version(
        ac.get("platformVersion")
        or violet.get("platformVersion")
        or get(values, "global.version.platformVersion", "")
        or get(values, "global.version.acpVersion", "")
    )
    require(platform_version, "installerHost.violetAc.ac.platformVersion 不能为空")
    arch = normalize_installer_violet_arch(ac.get("arch") or violet.get("arch") or get(values, "global.version.arch", "x86"))
    return {
        "packagePath": package_path,
        "packageDir": str(Path(package_path).parent),
        "binary": str(ac.get("binary") or violet.get("binary") or install.get("path") or DEFAULT_REMOTE_VIOLET_PATH),
        "installEnabled": as_bool(install.get("enabled", True), True),
        "installForce": as_bool(install.get("force", False), False),
        "installUrl": str(install.get("url") or DEFAULT_VIOLET_DOWNLOAD_URL),
        "acUrl": str(ac.get("url") or DEFAULT_AC_URL),
        "accessTokenEnv": str(ac.get("accessTokenEnv") or "").strip(),
        "account": str(ac.get("account") or "").strip(),
        "accountEnv": str(ac.get("accountEnv") or "AC_ACCOUNT").strip(),
        "usernameEnv": str(ac.get("usernameEnv") or "AC_USERNAME").strip(),
        "passwordEnv": str(ac.get("passwordEnv") or "AC_PASSWORD").strip(),
        "downloadDirectory": str(ac.get("downloadDirectory") or violet.get("downloadDirectory") or str(Path(package_path).parent)),
        "packageCommand": str(ac.get("packageCommand") or violet.get("packageCommand") or "packages"),
        "downloadCommand": str(ac.get("downloadCommand") or violet.get("downloadCommand") or "download-pkg"),
        "runPackagesBeforeDownload": as_bool(ac.get("runPackagesBeforeDownload", violet.get("runPackagesBeforeDownload", False)), False),
        "arch": arch,
        "platformVersion": platform_version,
        "extraLoginArgs": [str(item) for item in ac.get("extraLoginArgs") or []],
        "extraPackagesArgs": [str(item) for item in ac.get("extraPackagesArgs") or []],
        "extraDownloadArgs": [str(item) for item in ac.get("extraDownloadArgs") or []],
    }


def env_or_value(value: str, env_name: str, message: str) -> str:
    if value:
        return value
    if env_name:
        return str(require(os.environ.get(env_name), message))
    raise ValueError(message)


def installer_violet_login_args(spec: dict[str, Any]) -> tuple[list[str], list[str]]:
    args = [spec["binary"], "ac", "login", "--ac-url", spec["acUrl"]]
    secrets: list[str] = []
    token_env = str(spec.get("accessTokenEnv") or "").strip()
    if token_env:
        token = str(require(os.environ.get(token_env), f"环境变量 {token_env} 未设置"))
        args.extend(["--access-token", token])
        secrets.append(token)
    else:
        account_env = str(spec.get("accountEnv") or "").strip()
        account = env_or_value(str(spec.get("account") or "").strip(), account_env, f"环境变量 {account_env} 未设置")
        username_env = str(require(spec.get("usernameEnv"), "installerHost.violetAc.ac.usernameEnv 不能为空"))
        password_env = str(require(spec.get("passwordEnv"), "installerHost.violetAc.ac.passwordEnv 不能为空"))
        username = str(require(os.environ.get(username_env), f"环境变量 {username_env} 未设置"))
        password = str(require(os.environ.get(password_env), f"环境变量 {password_env} 未设置"))
        args.extend(["--account", account, "--username", username, "--password", password])
        secrets.extend([account, username, password])
    args.extend(spec["extraLoginArgs"])
    return args, secrets


def installer_violet_packages_args(spec: dict[str, Any]) -> list[str]:
    args = [spec["binary"], "ac", spec["packageCommand"]]
    if spec["arch"]:
        args.append(f"--arch={spec['arch']}")
    if spec["platformVersion"]:
        args.append(f"--platformVersion={spec['platformVersion']}")
    args.extend(spec["extraPackagesArgs"])
    return args


def installer_violet_download_args(spec: dict[str, Any]) -> list[str]:
    args = [spec["binary"], "ac", spec["downloadCommand"], f"--arch={spec['arch']}", f"--platformVersion={spec['platformVersion']}"]
    args.extend(spec["extraDownloadArgs"])
    return args


def ensure_remote_wget_script() -> list[str]:
    return [
        "if ! command -v wget >/dev/null 2>&1; then",
        "  if command -v dnf >/dev/null 2>&1; then",
        "    dnf install -y wget",
        "  elif command -v yum >/dev/null 2>&1; then",
        "    yum install -y wget",
        "  elif command -v apt-get >/dev/null 2>&1; then",
        "    DEBIAN_FRONTEND=noninteractive apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y wget",
        "  elif command -v zypper >/dev/null 2>&1; then",
        "    zypper --non-interactive install wget",
        "  else",
        "    echo 'missing wget and no supported package manager found' >&2",
        "    exit 127",
        "  fi",
        "fi",
        "command -v wget >/dev/null 2>&1",
    ]


def installer_violet_download_remote_script(spec: dict[str, Any], login_args: list[str], packages_args: list[str], download_args: list[str]) -> str:
    binary = shlex.quote(spec["binary"])
    tmp_path = f"/tmp/violet-{int(time.time())}"
    install_script = [
        f"if [ {shlex.quote('1' if spec['installForce'] else '0')} = '1' ] || [ ! -x {binary} ]; then",
        *([f"  tmp={shlex.quote(tmp_path)}", "  rm -f \"$tmp\"", f"  wget -O \"$tmp\" {shlex.quote(spec['installUrl'])}", "  chmod +x \"$tmp\"", f"  mv -f \"$tmp\" {binary}", f"  chmod +x {binary}"] if spec["installEnabled"] else [f"  echo 'Global 节点未找到可执行 violet：{spec['binary']}' >&2", "  exit 127"]),
        "fi",
        f"{binary} --help >/dev/null",
    ]
    package_path = shlex.quote(spec["packagePath"])
    package_dir = shlex.quote(spec["packageDir"])
    download_dir = shlex.quote(spec["downloadDirectory"])
    parts = ["set -e", *ensure_remote_wget_script(), *install_script, f"mkdir -p {package_dir} {download_dir}", shlex.join(login_args)]
    if spec["runPackagesBeforeDownload"]:
        parts.append(f"cd {download_dir} && {shlex.join(packages_args)}")
    parts.extend(
        [
            f"cd {download_dir}",
            "before=$(mktemp); after=$(mktemp)",
            "find . -maxdepth 1 -type f -printf '%f\\n' 2>/dev/null | sort > \"$before\"",
            shlex.join(download_args),
            "find . -maxdepth 1 -type f -printf '%f\\n' 2>/dev/null | sort > \"$after\"",
            "pkg=$(comm -13 \"$before\" \"$after\" | grep -E '\\.(tgz|tar|tar\\.gz|zip)$' | grep -vE '\\.sig$' | tail -n 1 || true)",
            "if [ -z \"$pkg\" ]; then pkg=$(find . -maxdepth 1 -type f \\( -name '*.tgz' -o -name '*.tar' -o -name '*.tar.gz' -o -name '*.zip' \\) -printf '%T@ %f\\n' 2>/dev/null | sort -n | tail -n 1 | cut -d' ' -f2-); fi",
            "rm -f \"$before\" \"$after\"",
            "test -n \"$pkg\"",
            "case \"$pkg\" in /*) src=\"$pkg\" ;; *) src=\"$(pwd)/$pkg\" ;; esac",
            f"if [ \"$src\" != {package_path} ]; then mv -f \"$src\" {package_path}; fi",
            f"test -s {package_path}",
            f"printf '\\nACP_INSTALLER_PACKAGE=%s\\n' {package_path}",
        ]
    )
    return "\n".join(parts)


def installer_violet_download_command(values: dict[str, Any]) -> tuple[list[str], list[str], dict[str, Any]]:
    spec = installer_violet_spec(values)
    login_args, secrets = installer_violet_login_args(spec)
    packages_args = installer_violet_packages_args(spec)
    download_args = installer_violet_download_args(spec)
    remote_command = installer_violet_download_remote_script(spec, login_args, packages_args, download_args)
    summary = {
        "downloadMode": "violet-ac",
        "installerIP": get(values, "installerHost.ip", ""),
        "packagePath": spec["packagePath"],
        "violet": {"path": spec["binary"]},
        "ac": {"arch": spec["arch"], "platformVersion": spec["platformVersion"], "downloadCommand": spec["downloadCommand"]},
    }
    return ssh_command(installer_host_with_ssh(values), values, remote_command), secrets, summary


def ac_cli_enabled(values: dict[str, Any]) -> bool:
    return as_bool(get(values, "acCli.enabled", False), False)


def ac_install_spec(values: dict[str, Any]) -> dict[str, Any]:
    install = get(values, "acCli.install", {}) or {}
    return {
        "enabled": ac_cli_enabled(values) and as_bool(install.get("enabled", True), True),
        "force": as_bool(install.get("force", False), False),
        "url": str(install.get("url") or DEFAULT_AC_CLI_DOWNLOAD_URL),
        "path": str(install.get("path") or get(values, "acCli.path", "") or DEFAULT_REMOTE_AC_PATH),
    }


def ac_login_value(value: Any, env_name: str, message: str) -> str:
    if env_name:
        return str(require(os.environ.get(env_name), message))
    return str(require(value, message))


def ac_login_spec(values: dict[str, Any]) -> dict[str, Any]:
    login = get(values, "acCli.login", {}) or {}
    install = ac_install_spec(values)
    username_env = str(login.get("usernameEnv") or "").strip()
    password_env = str(login.get("passwordEnv") or "").strip()
    username = ac_login_value(login.get("username") or get(values, "global.admin.username", "admin") or "admin", username_env, f"环境变量 {username_env} 未设置")
    password = ac_login_value(login.get("password") or get(values, "global.admin.password", ""), password_env, f"环境变量 {password_env} 未设置")
    platform_url = str(login.get("platformUrl") or console_url(values) or "").strip()
    return {
        "enabled": ac_cli_enabled(values) and as_bool(login.get("enabled", True), True),
        "binary": install["path"],
        "platformUrl": str(require(platform_url, "acCli.login.platformUrl 不能为空，且无法从 global.console 推导")),
        "session": str(login.get("session") or DEFAULT_AC_SESSION),
        "username": username,
        "password": password,
    }


def ac_token_output_file(values: dict[str, Any], state_file: Path) -> Path:
    configured = str(get(values, "acCli.token.outputFile", "") or "").strip()
    if configured:
        return Path(configured).expanduser()
    state_stem = state_file.stem
    run_stem = state_stem.removesuffix("-state") or "global"
    return state_file.parent / f"{run_stem}-platform-token.env"


def ac_token_spec(values: dict[str, Any], state_file: Path) -> dict[str, Any]:
    token = get(values, "acCli.token", {}) or {}
    login = get(values, "acCli.login", {}) or {}
    platform_url = str(token.get("platformUrl") or login.get("platformUrl") or console_url(values) or "").strip()
    expiration_epoch = as_int(token.get("expirationEpoch", 0), 0)
    if not expiration_epoch:
        expiration_seconds = as_int(token.get("expirationSeconds", 0), 0)
        expiration_years = as_int(token.get("expirationYears", 10), 10)
        expiration_epoch = expiration_epoch_from_now(expiration_seconds, expiration_years)
    return {
        "enabled": ac_cli_enabled(values) and as_bool(token.get("enabled", True), True),
        "platformUrl": str(require(platform_url, "acCli.token.platformUrl 不能为空，且无法从 global.console 推导")),
        "kubeconfig": str(token.get("kubeconfig") or "/root/.kube/config"),
        "context": str(token.get("context") or ""),
        "description": str(token.get("description") or f"acp-deploy-{get(values, 'cluster.name', 'global') or 'global'}"),
        "expirationEpoch": expiration_epoch,
        "insecureSkipTlsVerify": as_bool(token.get("insecureSkipTlsVerify", True), True),
        "timeoutSeconds": as_int(token.get("timeoutSeconds", get(values, "execution.platformTokenTimeoutSeconds", 120)), 120),
        "outputEnvName": str(token.get("outputEnvName") or "ACP_PLATFORM_TOKEN"),
        "outputFile": ac_token_output_file(values, state_file),
    }


def ac_install_command(values: dict[str, Any]) -> tuple[list[str], dict[str, Any]]:
    spec = ac_install_spec(values)
    remote_command = ac_install_remote_script(spec["url"], spec["path"], spec["force"])
    detail = {"installerIP": get(values, "installerHost.ip", ""), "installPath": spec["path"], "downloadUrl": spec["url"]}
    return ssh_command(installer_host_with_ssh(values), values, remote_command), detail


def ac_login_command(values: dict[str, Any]) -> tuple[list[str], list[str], dict[str, Any]]:
    spec = ac_login_spec(values)
    remote_command = ac_login_remote_script(spec["binary"], spec["platformUrl"], spec["session"], spec["username"], spec["password"])
    detail = {"installerIP": get(values, "installerHost.ip", ""), "platformUrl": spec["platformUrl"], "session": spec["session"], "username": spec["username"]}
    return ssh_command(installer_host_with_ssh(values), values, remote_command), [spec["username"], spec["password"]], detail


def write_platform_token_file(path: Path, env_name: str, token: str) -> None:
    write_text_0600(path, f"{env_name}={single_quote_env_value(token)}\n")


def installer_setup_command(values: dict[str, Any]) -> list[str]:
    setup_dir = installer_setup_dir(values)
    setup_script = str(get(values, "installerHost.setupScript", "setup.sh") or "setup.sh").strip()
    remote_command = f"cd {shlex.quote(setup_dir)} && bash {shlex.quote(setup_script)}"
    if str(get(values, "global.version.acpVersion", "")).startswith("4.5."):
        if not get(values, "installerHost.mirror.privateIP", ""):
            raise ValueError("4.5 缺少外部 Registry")
        remote_command = f"cd {shlex.quote(setup_dir)} && bash /root/acp45/setup.sh"
    elif (get(values, "installerHost.demoMinioMasterID", "") and
          get(values, "global.version.acpVersion", "") in ("4.4.1", "4.4.2")):
        remote_command += " --skip-check-artifacts"
    return ssh_command(installer_host_with_ssh(values), values, remote_command)


def platform_install_command(values_file: Path, args: argparse.Namespace, values: dict[str, Any], apply: bool, state_file: Path) -> list[str]:
    command = [
        sys.executable,
        "-u",
        str(PLATFORM_INSTALL_SCRIPT),
        "--values",
        str(values_file),
        "--timeout",
        str(as_int(get(values, "execution.platformInstallTimeoutSeconds", 60), 60)),
        "--probe-timeout",
        str(as_int(get(values, "execution.probeTimeoutSeconds", 3), 3)),
        "--poll-interval",
        str(as_int(get(values, "execution.platformInstallPollIntervalSeconds", get(values, "execution.pollIntervalSeconds", 30)), 30)),
        "--progress-interval",
        str(as_int(get(values, "execution.platformInstallProgressIntervalSeconds", 60), 60)),
        "--stagnant-warning-seconds",
        str(as_int(get(values, "execution.platformInstallStagnantWarningSeconds", 1800), 1800)),
        "--state-file",
        str(state_file.parent / "platform-install-state.json"),
        "--result-file",
        str(state_file.parent / "platform-install-result.json"),
    ]
    wait_timeout = as_int(get(values, "execution.platformInstallWaitTimeoutSeconds", 0), 0)
    if wait_timeout:
        command.extend(["--wait-timeout", str(wait_timeout)])
    if apply:
        command.append("--yes")
    else:
        command.append("--dry-run")
    if args.no_wait or not as_bool(get(values, "execution.waitInstall", True), True):
        command.append("--no-wait")
    return command


def global_extensions_command(values_file: Path) -> list[str]:
    return [
        sys.executable,
        "-u",
        str(CLUSTER_EXTENSIONS_SCRIPT),
        "--values",
        str(values_file),
        "--step",
        "all",
        "--yes",
    ]


def wait_for_ssh_recovery(values: dict[str, Any], targets: list[dict[str, Any]]) -> list[dict[str, Any]]:
    timeout = as_int(get(values, "execution.nodeInitSshRecoveryTimeoutSeconds", 600), 600)
    interval = max(1, as_int(get(values, "execution.nodeInitSshRecoveryPollIntervalSeconds", 10), 10))
    started = time.monotonic()
    pending = {str(item["ip"]): item for item in targets}
    recovered: list[dict[str, Any]] = []

    while pending:
        for ip, target in list(pending.items()):
            command = ssh_command(target, values, "true")
            try:
                result = run_recorded_command(
                    command, as_int(get(values, "ssh.connectTimeout", 10), 10) + 5,
                    print_output=False)
            except subprocess.TimeoutExpired:
                continue
            if result.returncode == 0:
                recovered.append({"ip": ip, "recoveredAt": now_iso()})
                pending.pop(ip)
                print(f"SSH_RECOVERED: {ip}")
        if not pending:
            return recovered
        elapsed = int(time.monotonic() - started)
        if timeout and elapsed >= timeout:
            raise TimeoutError(
                "节点初始化后等待 SSH 恢复超时："
                + ", ".join(sorted(pending))
                + f"，timeout={timeout}s"
            )
        print(
            "WAIT_SSH_RECOVERY: "
            + ", ".join(sorted(pending))
            + f" elapsed={elapsed}s timeout={timeout}s"
        )
        time.sleep(interval)
    return recovered


def run_init_nodes(values: dict[str, Any], state: dict[str, Any], state_file: Path, node_init_values_file: Path, args: argparse.Namespace) -> None:
    apply = args.yes and not args.dry_run
    targets = node_init_targets(values)
    command = node_init_command(node_init_values_file, args, values, apply, state_file)
    update_stage(state, "initNodes", {"dryRun": not apply, "targets": [item["ip"] for item in targets]})
    save_state(state_file, state)
    total_timeout = as_int(get(values, "execution.nodeInitTotalTimeoutSeconds", 0), 0)
    if not total_timeout:
        total_timeout = as_int(get(values, "execution.nodeInitTimeoutSeconds", 120), 120) * (len(targets) + 1) + 600
    def check_nodes(mode):
        if apply and profile_version_from_values(values).lstrip("v").startswith("4.5."):
            script = (ACP_DEPLOY_DIR / "series/4.5/node.sh").read_text()
            for node in targets:
                cmd = ssh_command(node, values, "bash -c " + shlex.quote(script) + " -- " + mode)
                run_child(cmd, 120, "node45-" + mode + "-" + node["ip"], state, state_file)
    check_nodes("prepare")
    run_child(command, total_timeout, "initNodes", state, state_file)
    if apply and as_bool(get(values, "nodeInit.init.updateCmdline", True), True):
        # init.sh 会重启节点；重启后再次写入唯一 DNS，覆盖镜像/cloud-init
        # 恢复的旧 nameserver，确保 kind/installer 容器解析稳定。
        dns = str(get(values, "nodeInit.init.nameserver", "223.5.5.5") or "223.5.5.5")
        dns_command = [
            "ssh", "-p", str(get(values, "ssh.port", 22)),
            "-o", "ConnectTimeout=10", "-o", "StrictHostKeyChecking=no",
            "-o", "UserKnownHostsFile=/dev/null", "-o", "BatchMode=yes",
            "-i", str(Path(str(get(values, "ssh.keyFile", "~/.ssh/id_rsa"))).expanduser()),
            f"root@{get(values, 'installerHost.ip', '')}",
            "set -e; command -v chattr >/dev/null 2>&1 && chattr -i /etc/resolv.conf 2>/dev/null || true; "
            + f"printf '%s\\n' 'nameserver {shlex.quote(dns)}' > /etc/resolv.conf",
        ]
        recovered = wait_for_ssh_recovery(values, targets)
        # 用户已确认：临时 ACP 节点重启后只做一次性 DNS 修复，不创建持久化服务。
        dns = str(get(values, "nodeInit.init.nameserver", "223.5.5.5") or "223.5.5.5")
        dns_command_tail = (
            "set -e; command -v chattr >/dev/null 2>&1 && chattr -i /etc/resolv.conf 2>/dev/null || true; "
            + f"printf '%s\\n' 'nameserver {shlex.quote(dns)}' > /etc/resolv.conf"
        )
        for target in targets:
            dns_command = [
                "ssh", "-p", str(get(values, "ssh.port", 22)),
                "-o", "ConnectTimeout=10", "-o", "StrictHostKeyChecking=no",
                "-o", "UserKnownHostsFile=/dev/null", "-o", "BatchMode=yes",
                "-i", str(Path(str(target.get("keyFile") or get(values, "ssh.keyFile", "~/.ssh/id_rsa"))).expanduser()),
                f"{target.get('username', get(values, 'ssh.username', 'root'))}@{target['ip']}",
                dns_command_tail,
            ]
            run_recorded_command(dns_command, 30, print_output=False)
        update_stage(state, "initNodes", {"sshRecovery": recovered, "resolvConfPostReboot": {"nameserver": dns, "targets": [target["ip"] for target in targets]}})
        save_state(state_file, state)

    check_nodes("check")


def run_download_installer(values: dict[str, Any], state: dict[str, Any], state_file: Path, args: argparse.Namespace) -> None:
    mode = installer_download_mode(values)
    if mode == "skip":
        update_stage(state, "downloadInstaller", {"status": "skipped", "downloadMode": mode, "reason": "installerHost.downloadMode=skip", "finishedAt": now_iso()})
        save_state(state_file, state)
        return
    apply = args.yes and not args.dry_run
    secrets: list[str] = []
    if mode == "violet-ac":
        command, secrets, detail = installer_violet_download_command(values)
    elif mode == "ctyun-repository":
        spec = ctyun_repository_spec(values)
        command = ctyun_repository_listing_command(values, spec)
        detail = {
            "downloadMode": mode,
            "installerIP": get(values, "installerHost.ip", ""),
            "platformVersion": spec["platformVersion"],
            "arch": spec["arch"],
            "repositoryDirectory": spec["directoryPrefix"],
            "archiveName": spec["archiveName"],
            "packagePath": spec["packagePath"],
        }
    else:
        command = installer_download_command(values)
        detail = {"downloadMode": "url", "installerIP": get(values, "installerHost.ip", ""), "packagePath": get(values, "installerHost.packagePath", "")}
    update_stage(state, "downloadInstaller", {"dryRun": not apply, **detail})
    save_state(state_file, state)
    if not apply:
        print("DRY_RUN downloadInstaller:", command_text(command, secrets))
        update_stage(state, "downloadInstaller", {"status": "success", "finishedAt": now_iso()})
        save_state(state_file, state)
        return
    timeout = as_int(get(values, "execution.installerDownloadTimeoutSeconds", 1800), 1800)
    if mode != "ctyun-repository":
        run_child(command, timeout, "downloadInstaller", state, state_file, secrets=secrets)
        return

    state["currentStage"] = "downloadInstaller"
    update_stage(state, "downloadInstaller", {"status": "running", "startedAt": now_iso()})
    save_state(state_file, state)
    listing_attempts = max(1, as_int(get(values, "execution.repositoryListingRetries", 3), 3))
    listing_interval = max(0, as_int(get(values, "execution.repositoryListingRetryIntervalSeconds", 10), 10))
    listing_result = None
    for attempt in range(1, listing_attempts + 1):
        listing_result = run_recorded_command(command, min(timeout, 120), print_output=False)
        if listing_result.returncode == 0:
            break
        print(f"REPOSITORY_LISTING_RETRY: attempt={attempt}/{listing_attempts} returnCode={listing_result.returncode}")
        if listing_result.stderr:
            print(redact_text(listing_result.stderr)[-500:])
        if attempt < listing_attempts and listing_interval:
            time.sleep(listing_interval)
    if listing_result is None or listing_result.returncode != 0:
        update_stage(
            state,
            "downloadInstaller",
            {
                "status": "failed",
                "error": {"type": "RepositoryListingFailed", "message": f"returnCode={listing_result.returncode}"},
                "finishedAt": now_iso(),
            },
        )
        state["status"] = "failed"
        state["lastError"] = {"stage": "downloadInstaller", "type": "RepositoryListingFailed", "message": f"returnCode={listing_result.returncode}", "failedAt": now_iso()}
        save_state(state_file, state)
        raise RuntimeError(f"ctyun repository 目录读取失败，returnCode={listing_result.returncode}")
    object_path = parse_ctyun_repository_html(listing_result.stdout, spec)
    object_url = ctyun_repository_object_url(spec, object_path)
    update_stage(state, "downloadInstaller", {"objectPath": urllib.parse.unquote(object_path)})
    save_state(state_file, state)
    download_command = ctyun_repository_download_command(values, spec, object_url)
    run_child(download_command, timeout, "downloadInstaller", state, state_file)



def run_install_ac_cli(values: dict[str, Any], state: dict[str, Any], state_file: Path, args: argparse.Namespace) -> None:
    spec = ac_install_spec(values)
    if not spec["enabled"]:
        update_stage(state, "installAcCli", {"status": "skipped", "reason": "acCli.install.enabled=false 或 acCli.enabled=false", "finishedAt": now_iso()})
        save_state(state_file, state)
        return
    apply = args.yes and not args.dry_run
    command, detail = ac_install_command(values)
    update_stage(state, "installAcCli", {"dryRun": not apply, **detail})
    save_state(state_file, state)
    if not apply:
        print("DRY_RUN installAcCli:", command_text(command))
        update_stage(state, "installAcCli", {"status": "success", "finishedAt": now_iso()})
        save_state(state_file, state)
        return
    run_child(command, as_int(get(values, "execution.acCliInstallTimeoutSeconds", 600), 600), "installAcCli", state, state_file)



def run_ac_login(values: dict[str, Any], state: dict[str, Any], state_file: Path, args: argparse.Namespace) -> None:
    login = get(values, "acCli.login", {}) or {}
    if not ac_cli_enabled(values) or not as_bool(login.get("enabled", True), True):
        update_stage(state, "acLogin", {"status": "skipped", "reason": "acCli.login.enabled=false 或 acCli.enabled=false", "finishedAt": now_iso()})
        save_state(state_file, state)
        return
    apply = args.yes and not args.dry_run
    command, secrets, detail = ac_login_command(values)
    update_stage(state, "acLogin", {"dryRun": not apply, **detail})
    save_state(state_file, state)
    if not apply:
        print("DRY_RUN acLogin:", command_text(command, secrets))
        update_stage(state, "acLogin", {"status": "success", "finishedAt": now_iso()})
        save_state(state_file, state)
        return
    run_child(command, as_int(get(values, "execution.acLoginTimeoutSeconds", 300), 300), "acLogin", state, state_file, secrets=secrets)



def run_generate_platform_token(values: dict[str, Any], state: dict[str, Any], state_file: Path, args: argparse.Namespace) -> None:
    token = get(values, "acCli.token", {}) or {}
    if not ac_cli_enabled(values) or not as_bool(token.get("enabled", True), True):
        update_stage(state, "generatePlatformToken", {"status": "skipped", "reason": "acCli.token.enabled=false 或 acCli.enabled=false", "finishedAt": now_iso()})
        save_state(state_file, state)
        return
    spec = ac_token_spec(values, state_file)
    apply = args.yes and not args.dry_run
    command = ssh_command(installer_host_with_ssh(values), values, cat_file_remote_script(spec["kubeconfig"]))
    detail = {
        "installerIP": get(values, "installerHost.ip", ""),
        "platformUrl": spec["platformUrl"],
        "kubeconfig": spec["kubeconfig"],
        "context": spec["context"],
        "expirationEpoch": spec["expirationEpoch"],
        "outputEnvName": spec["outputEnvName"],
        "outputFile": str(spec["outputFile"]),
    }
    update_stage(state, "generatePlatformToken", {"dryRun": not apply, **detail})
    save_state(state_file, state)
    if not apply:
        print("DRY_RUN generatePlatformToken:", command_text(command), "=>", str(spec["outputFile"]))
        update_stage(state, "generatePlatformToken", {"status": "success", "finishedAt": now_iso()})
        save_state(state_file, state)
        return

    state["currentStage"] = "generatePlatformToken"
    update_stage(state, "generatePlatformToken", {"status": "running", "command": redact_argv(command), "startedAt": now_iso()})
    save_state(state_file, state)
    secrets: list[str] = []
    try:
        result = run_recorded_command(command, as_int(get(values, "execution.acTokenReadTimeoutSeconds", 60), 60), print_output=False, redact_capture=False)
        if result.returncode != 0:
            message = redact_text(result.stderr.strip() or "读取远端 kubeconfig 失败", secrets)
            raise RuntimeError(f"读取远端 kubeconfig 失败：returnCode={result.returncode} {message}")
        short_token = extract_kubeconfig_token(result.stdout, spec["context"])
        authorization = bearer_value(short_token)
        secrets = [short_token, authorization]
        platform_token = generate_platform_token(
            spec["platformUrl"],
            authorization,
            spec["description"],
            spec["expirationEpoch"],
            insecure_skip_tls_verify=spec["insecureSkipTlsVerify"],
            timeout=spec["timeoutSeconds"],
        )
        secrets.append(platform_token)
        write_platform_token_file(spec["outputFile"], spec["outputEnvName"], platform_token)
    except subprocess.TimeoutExpired as exc:
        message = f"生成平台 TOKEN 超时，timeout={exc.timeout}s"
        update_stage(state, "generatePlatformToken", {"status": "failed", "error": {"type": "TimeoutExpired", "message": message}, "finishedAt": now_iso()})
        state["status"] = "failed"
        state["lastError"] = {"stage": "generatePlatformToken", "type": "TimeoutExpired", "message": message, "failedAt": now_iso()}
        save_state(state_file, state)
        raise RuntimeError(message) from exc
    except Exception as exc:
        message = redact_text(str(exc), secrets)
        update_stage(state, "generatePlatformToken", {"status": "failed", "error": {"type": exc.__class__.__name__, "message": message}, "finishedAt": now_iso()})
        state["status"] = "failed"
        state["lastError"] = {"stage": "generatePlatformToken", "type": exc.__class__.__name__, "message": message, "failedAt": now_iso()}
        save_state(state_file, state)
        raise RuntimeError(message) from exc

    update_stage(
        state,
        "generatePlatformToken",
        {
            "status": "success",
            "platformTokenFile": str(spec["outputFile"]),
            "outputEnvName": spec["outputEnvName"],
            "expirationEpoch": spec["expirationEpoch"],
            "generatedAt": now_iso(),
            "finishedAt": now_iso(),
        },
    )
    save_state(state_file, state)
    print("PLATFORM_TOKEN_FILE:", str(spec["outputFile"]))



def prepare_demo_disk(values, nodes, state, state_file, args, verify=False):
    master = get(values, "installerHost.demoMinioMasterID", None)
    if master is None:
        return
    host = installer_host_with_ssh(values)
    controllers = get(values, "global.nodes.controlPlanes", [])
    if (not master or get(values, "global.version.acpVersion", "") not in ("4.4.1", "4.4.2")
            or len(controllers) != 1 or controllers[0]["ip"] != host["ip"]
            or not any(str(n.get("instanceID")) == master and n["ip"] == host["ip"]
                       and n["role"] == "control-plane" for n in nodes)):
        raise ValueError("MinIO 数据盘目标与已核验的管理节点不一致")
    if args.dry_run or not args.yes:
        print("DRY_RUN: 管理节点 /dev/vdb 70 GiB → /cpaas，未操作磁盘")
        return
    script = Path(__file__).with_name("minio_disk.py").read_text()
    command = "python3 -c " + shlex.quote(script) + (" --verify" if verify else "")
    stage = "verifyMinioDisk" if verify else "prepareMinioDisk"
    print(stage, "管理节点 /dev/vdb → /cpaas", flush=True)
    run_child(ssh_command(host, values, command), 1800, stage, state, state_file)


def with_mesh_packages(values, state, state_file, args, publish=False):
    from concurrent.futures import ThreadPoolExecutor
    sys.path.insert(0, str(ACP_DEPLOY_DIR / "demo-kit"))
    from servicemesh.packages import stage_packages
    with ThreadPoolExecutor(max_workers=1) as pool:
        task = pool.submit(stage_packages, values, state_file.parent, publish)
        action = run_bootstrap_packages if publish else run_download_installer
        action(values, state, state_file, args)
        try:
            task.result()
        except Exception:
            stage = "bootstrapPackages" if publish else "downloadInstaller"
            state["status"] = "failed"
            update_stage(state, stage, {"status": "failed", "reason": "Mesh 包准备失败"})
            save_state(state_file, state)
            raise


def parallel_demo_prepare(values, nodes, state, state_file, args):
    """Separate journals keep bootstrap writes out of the disk check's state."""
    from concurrent.futures import ThreadPoolExecutor
    child = {"valuesFile": state["valuesFile"], "stages": {}}
    journal = state_file.with_name("bootstrap-progress.json")
    with ThreadPoolExecutor(max_workers=1) as pool:
        if get(values, "installerHost.demoMesh", False):
            task = pool.submit(with_mesh_packages, values, child, journal, args, True)
        else:
            task = pool.submit(run_bootstrap_packages, values, child, journal, args)
        try:
            prepare_demo_disk(values, nodes, state, state_file, args)
        finally:
            task.exception()  # join even on disk failure; retain the primary error
            state.setdefault("stages", {}).update(child["stages"])
            if task.exception() is not None and state.get("status") != "failed":
                state.update(status="failed", currentStage="bootstrapPackages",
                             lastError=child.get("lastError", {"stage":"bootstrapPackages"}))
            save_state(state_file, state)
        task.result()


def run_setup_installer(values: dict[str, Any], state: dict[str, Any], state_file: Path, args: argparse.Namespace) -> None:
    apply = args.yes and not args.dry_run
    command = installer_setup_command(values)
    update_stage(state, "setupInstaller", {"dryRun": not apply, "installerIP": get(values, "installerHost.ip", ""), "setupDir": installer_setup_dir(values)})
    save_state(state_file, state)
    if not apply:
        print("DRY_RUN setupInstaller:", command_text(command))
        update_stage(state, "setupInstaller", {"status": "success", "finishedAt": now_iso()})
        save_state(state_file, state)
        return
    if str(get(values, "global.version.acpVersion", "")).startswith("4.5."):
        run_child([sys.executable, str(ACP_DEPLOY_DIR / "series/4.5/registry.py"),
                   str(resolve_values_path(args.values).resolve())], 5400, "prepareExternalRegistry", state, state_file)
    run_child(command, as_int(get(values, "execution.installerSetupTimeoutSeconds", 600), 600), "setupInstaller", state, state_file)


def run_bootstrap_packages(values: dict[str, Any], state: dict[str, Any], state_file: Path, args: argparse.Namespace) -> None:
    """Stage only official 4.4 Required Aligned Extensions into plugins/."""
    stage = "bootstrapPackages"
    output = state_file.parent / "bootstrap-packages.json"
    command = [sys.executable, "-u", str(BOOTSTRAP_PACKAGES_SCRIPT), "--values", str(state.get("valuesFile")), "--output", str(output)]
    apply = args.yes and not args.dry_run
    if apply:
        command.append("--yes")
    update_stage(state, stage, {"status": "running", "dryRun": not apply, "output": str(output), "startedAt": now_iso()})
    save_state(state_file, state)
    run_child(command, as_int(get(values, "execution.bootstrapPackagesTimeoutSeconds", 2400), 2400), stage, state, state_file)


def run_configure_console(values: dict[str, Any], state: dict[str, Any], state_file: Path, args: argparse.Namespace) -> None:
    """Optional measured transport mitigation; no protocol or cache-policy changes."""
    if not as_bool(get(values, "global.ingress.staticCompression.enabled", False), False):
        update_stage(state, "configureConsole", {"status": "skipped", "reason": "static compression not requested", "finishedAt": now_iso()})
        save_state(state_file, state)
        return
    run_name = re.sub(r"[^a-zA-Z0-9_.-]", "_", str(get(values, "run.name", state_file.stem)))
    backup = f"/root/acp-deploy-backups/{run_name}/alb-before-static-gzip.yaml"
    patch = json.dumps({"data": {"use-gzip": "true", "gzip-level": "5", "gzip-min-length": "1024", "gzip-types": "application/javascript application/x-javascript text/javascript text/css image/svg+xml application/wasm"}})
    command_text_remote = (
        f"set -eu; install -d -m 700 {shlex.quote(str(Path(backup).parent))}; "
        f"test -e {shlex.quote(backup)} || kubectl -n cpaas-system get cm alauda-alb2-controller -o yaml > {shlex.quote(backup)}; "
        f"kubectl -n cpaas-system patch cm alauda-alb2-controller --type merge -p {shlex.quote(patch)}"
    )
    if not args.yes or args.dry_run:
        update_stage(state, "configureConsole", {"status": "skipped", "reason": "dry run", "backup": backup})
        save_state(state_file, state)
        return
    run_child(ssh_command(installer_host_with_ssh(values), values, command_text_remote), 120, "configureConsole", state, state_file)



def run_install_global(values: dict[str, Any], state: dict[str, Any], state_file: Path, platform_values_file: Path, args: argparse.Namespace) -> None:
    apply = args.yes and not args.dry_run
    command = platform_install_command(platform_values_file, args, values, apply, state_file)
    update_stage(state, "installGlobal", {"dryRun": not apply, "installerIP": get(values, "installerHost.ip", "")})
    save_state(state_file, state)
    api_timeout = as_int(get(values, "execution.platformInstallTimeoutSeconds", 60), 60)
    child_timeout = api_timeout + 600
    wait_timeout = as_int(get(values, "execution.platformInstallWaitTimeoutSeconds", 0), 0)
    wait_enabled = apply and not args.no_wait and as_bool(get(values, "execution.waitInstall", True), True)
    if wait_enabled:
        child_timeout = max(child_timeout, wait_timeout + api_timeout + 60) if wait_timeout else 0
    run_child(command, child_timeout, "installGlobal", state, state_file)


def run_install_global_extensions(
    values: dict[str, Any],
    state: dict[str, Any],
    state_file: Path,
    global_extensions_values_file: Path,
    args: argparse.Namespace,
) -> None:
    stage = "installGlobalExtensions"
    if not global_extensions_enabled(values):
        update_stage(
            state,
            stage,
            {
                "status": "skipped",
                "reason": "globalExtensions.enabled=false",
                "finishedAt": now_iso(),
            },
        )
        save_state(state_file, state)
        return
    plugins = required_global_extensions(values)
    if not plugins:
        raise ValueError("globalExtensions.enabled=true 时 plugins 不能为空")
    artifact_check = check_productbase_artifacts(
        verify_access(values),
        as_int(
            get(
                values,
                "verify.timeoutSeconds",
                get(values, "execution.platformInstallTimeoutSeconds", 60),
            ),
            60,
        ),
        [item["name"] for item in plugins],
    )
    # ProductBase describes package availability, not installation on Global.
    missing = set(artifact_check.get("missing") or [])
    plugins_to_install = plugins
    generated_values = build_global_extensions_values(
        values,
        state_file,
        plugins=plugins_to_install,
    )
    write_yaml(global_extensions_values_file, generated_values)
    if not args.yes or args.dry_run:
        update_stage(
            state,
            stage,
            {
                "status": "skipped",
                "reason": "需要 --yes 才执行扩展下载、push 和 apply",
                "generatedValues": str(global_extensions_values_file),
                "finishedAt": now_iso(),
            },
        )
        save_state(state_file, state)
        return

    token_spec = ac_token_spec(values, state_file)
    token_file = Path(token_spec["outputFile"])
    child_env = os.environ.copy()
    secrets = []
    if missing and token_file.exists():
        if token_file.stat().st_mode & 0o777 != 0o600:
            raise PermissionError(f"平台 TOKEN 文件权限必须是 0600：{token_file}")
        token = read_token_env_file(str(token_file), token_spec["outputEnvName"])
        child_env[token_spec["outputEnvName"]] = token
        secrets.append(token)
    elif missing:
        # Violet can authenticate directly with the existing platform account;
        # optional package upload must not force installing ac or a long-lived token.
        username = str(get(values, "global.admin.username", ACP_DEFAULT_ADMIN_USERNAME))
        password = str(get(values, "global.admin.password", ACP_DEFAULT_ADMIN_PASSWORD))
        child_env["ACP_EXTENSION_USERNAME"] = username
        child_env["ACP_EXTENSION_PASSWORD"] = password
        generated_values["platform"]["tokenEnv"] = ""
        write_yaml(global_extensions_values_file, generated_values)
        secrets.extend([username, password])
    command = global_extensions_command(global_extensions_values_file)
    update_stage(
        state,
        stage,
        {
            "plugins": [item["name"] for item in plugins_to_install],
            "alreadyPresent": [
                item["name"]
                for item in plugins
                if item["name"] not in missing
            ],
            "artifactCheck": artifact_check,
            "generatedValues": str(global_extensions_values_file),
            "platformTokenEnv": token_spec["outputEnvName"],
        },
    )
    save_state(state_file, state)
    run_child(
        command,
        as_int(get(values, "execution.globalExtensionsTotalTimeoutSeconds", 7200), 7200),
        stage,
        state,
        state_file,
        secrets=secrets,
        env=child_env,
    )


def verify_access(values: dict[str, Any]) -> dict[str, Any]:
    host = installer_host_with_ssh(values)
    return {
        "applyMode": "ssh",
        "compression": str(get(values,"global.version.acpVersion","")).startswith("4.5."),
        "kubectl": str(get(values, "verify.kubectl", "kubectl") or "kubectl"),
        "kubeconfig": str(get(values, "verify.kubeconfig", "") or ""),
        "context": str(get(values, "verify.context", "") or ""),
        "host": {
            "ip": host["ip"],
            "username": host["username"],
            "port": host["port"],
            "keyFile": host.get("keyFile", ""),
            "connectTimeout": as_int(get(values, "ssh.connectTimeout", 10), 10),
            "strictHostKeyChecking": get(values, "ssh.strictHostKeyChecking", "no"),
        "knownHostsFile": get(values, "ssh.knownHostsFile", "/dev/null"),
            "batchMode": as_bool(get(values, "ssh.batchMode", True), True),
        },
    }


def run_verify(values: dict[str, Any], state: dict[str, Any], state_file: Path) -> None:
    if not as_bool(get(values, "verify.enabled", True), True):
        update_stage(state, "verify", {"status": "skipped", "finishedAt": now_iso()})
        save_state(state_file, state)
        return
    endpoint = get(values, "installerHost.endpoint", "") or f"http://{get(values, 'installerHost.ip', '127.0.0.1')}:8080"
    check_installer_progress = as_bool(get(values, "verify.installerProgress", True), True)
    installer_endpoint = str(endpoint) if check_installer_progress else ""
    timeout = as_int(get(values, "verify.timeoutSeconds", get(values, "execution.platformInstallTimeoutSeconds", 60)), 60)
    require_ready = as_bool(get(values, "verify.requireReady", get(values, "verify.requireProgressSuccess", True)), True)
    include_kubernetes_checks = True
    required_modules: dict[str, str] = {}
    bootstrap_file = state_file.parent / "bootstrap-packages.json"
    if bootstrap_file.exists():
        try:
            bootstrap = json.loads(bootstrap_file.read_text(encoding="utf-8"))
            required_modules = {
                str(item["name"]): str(item["version"])
                for item in bootstrap.get("packages", [])
                if item.get("name") and item.get("version")
            }
        except (OSError, json.JSONDecodeError, TypeError, KeyError):
            required_modules = {}
    required_names = get(resolve_acp_profile(profile_version_from_values(values)), "installer.bootstrap.requiredComponents", [])
    if required_names and set(required_modules) != set(required_names):
        raise RuntimeError("必需的 bootstrap 包记录缺失或不完整；拒绝把 Core-only 安装报告为完成")
    state["currentStage"] = "verify"
    update_stage(state, "verify", {"status": "running", "installerEndpoint": installer_endpoint or "skipped", "consoleUrl": console_url(values), "startedAt": now_iso()})
    save_state(state_file, state)
    installer_result_file = state_file.parent / "platform-install-result.json"
    installer_values_file = str(get(state, "generated.platformInstallValues", "") or "")
    summary = global_checks(
        verify_access(values),
        timeout,
        installer_endpoint=installer_endpoint,
        console_url=console_url(values),
        require_ready=require_ready,
        installer_result_file=installer_result_file,
        installer_values_file=installer_values_file,
        include_kubernetes_checks=include_kubernetes_checks,
        # ProductBase artifacts 只用于 installGlobalExtensions 阶段的安装前
        # 判定；扩展已安装后的最终验收以扩展 state 的 allReady 和 ModulePlugin
        # 实际 Ready 状态为准，避免把 web-cli 等已 Running 扩展误判为 Absent。
        required_artifacts=None,
        required_modules=required_modules or None,
    )
    expected_ips = {str(v["ip"]) for v in all_cluster_nodes(values)}
    node_check = next((v for v in summary.get("checks", []) if v.get("name") == "nodes"), {})
    actual_ips = {str(ip) for node in node_check.get("nodes", []) for ip in node.get("internalIPs", [])}
    if expected_ips != actual_ips:
        summary.setdefault("checks", []).append({"name": "node-membership", "status": "failed", "ready": False, "expectedIPs": sorted(expected_ips), "actualIPs": sorted(actual_ips)})
        summary.update(status="failed", allReady=False)
    status = str(summary.get("status") or "failed")
    final_status = "success" if status == "success" else status
    update_stage(state, "verify", {"status": final_status, "result": summary, "finishedAt": now_iso()})
    save_state(state_file, state)
    print("VERIFY:", status)
    print(json_dumps(summary))
    if status == "failed" or (require_ready and status != "success"):
        raise RuntimeError(f"verify 未成功：{status}")


RESUME_STAGE_ORDER = [
    "downloadInstaller",
    "installAcCli",
    "initNodes",
    "bootstrapPackages",
    "setupInstaller",
    "installGlobal",
    "acLogin",
    "generatePlatformToken",
    "installGlobalExtensions",
    "configureConsole",
    "verify",
    "notifyGlobal",
]


def resume_stage_from_state(
    state: dict[str, Any],
    retry_install_global: bool,
) -> str | None:
    """返回恢复时第一个未完成阶段；已完成阶段由调用方跳过。"""
    stages = state.get("stages") or {}
    installed = (stages.get("installGlobal") or {}).get("status") == "success"
    for stage in RESUME_STAGE_ORDER:
        if installed and RESUME_STAGE_ORDER.index(stage) <= RESUME_STAGE_ORDER.index("installGlobal"):
            continue
        status = str((stages.get(stage) or {}).get("status") or "unknown")
        if status not in {"success", "skipped"}:
            if stage == "installGlobal" and not retry_install_global:
                raise ValueError(
                    "恢复 installGlobal 前必须由 Job Manager 确认 installer 可接收新任务；"
                    "无 postConfig 记录时需确认 /health=200，有 postConfig 记录时需确认 /api/progress=Failed"
                )
            return stage
    return None


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="编排 ACP Global 节点初始化和平台安装")
    parser.add_argument("--values", default=None, help="global-orchestrator 总 values；相对路径优先在 values/ 下查找")
    parser.add_argument(
        "--step",
        choices=["plan-only", "download-installer", "install-ac-cli", "init-nodes", "bootstrap-packages", "setup-installer", "install-global", "ac-login", "generate-platform-token", "install-global-extensions", "configure-console", "verify", "notify-global", "all"],
        default="plan-only",
    )
    parser.add_argument("--dry-run", action="store_true", help="只执行安全预览和下游 dry-run，不触发真实初始化或安装")
    parser.add_argument("--yes", action="store_true", help="允许真实执行会修改环境的阶段：下载安装包、安装 ac、节点初始化、启动 installer、POST /api/config、ac 登录、TOKEN 生成和 Global 必需扩展安装")
    parser.add_argument("--target", action="append", default=[], help="仅初始化指定目标 IP，可重复传入；只影响 init-nodes")
    parser.add_argument("--no-wait", action="store_true", help="透传给 platform-installer，提交安装后不等待 progress")
    parser.add_argument("--resume", action="store_true", help="恢复模式：按已有 state 跳过成功/跳过阶段，连续执行剩余阶段")
    parser.add_argument("--from-stage", default="", choices=[""] + RESUME_STAGE_ORDER, help="从指定小阶段开始，并连续执行后续阶段")
    parser.add_argument("--retry-install-global", action="store_true", help="仅在 Job Manager 已确认 installer Failed 后允许重试 installGlobal")
    parser.add_argument("--state-file", default="", help="覆盖 orchestrator 状态文件路径")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    state: dict[str, Any] | None = None
    state_file: Path | None = None
    values: dict[str, Any] | None = None
    try:
        if args.dry_run and args.yes:
            raise ValueError("--dry-run 和 --yes 不能同时使用")

        values_path = resolve_values_path(args.values)
        (
            values,
            state,
            state_file,
            node_init_values_file,
            platform_values_file,
            global_extensions_values_file,
            validated_nodes,
        ) = prepare(values_path, args)
        print_plan(
            values,
            state_file,
            node_init_values_file,
            platform_values_file,
            global_extensions_values_file,
            validated_nodes,
        )

        if args.retry_install_global and not args.resume:
            raise ValueError("--retry-install-global 只能与 --resume 一起使用")
        if args.resume and args.step != "all":
            raise ValueError("--resume 只能与 --step all 一起使用")
        if args.from_stage and args.step != "all":
            raise ValueError("--from-stage 只能与 --step all 一起使用")

        resume_start_index: int | None = None
        if args.from_stage:
            resume_start_index = RESUME_STAGE_ORDER.index(args.from_stage)
            print(f"RESUME_FROM: {args.from_stage}")
        elif args.resume:
            resume_stage = resume_stage_from_state(state, args.retry_install_global)
            if resume_stage is None:
                print("RESUME_NOOP：所有编排阶段已经成功或跳过。")
                return 0
            resume_start_index = RESUME_STAGE_ORDER.index(resume_stage)
            print(f"RESUME_FROM: {resume_stage}")

        def should_run(stage: str) -> bool:
            if resume_start_index is None:
                return True
            assert resume_start_index is not None
            return RESUME_STAGE_ORDER.index(stage) >= resume_start_index

        if args.step == "plan-only":
            print("PLAN_ONLY 完成。")
            return 0

        access_file = None
        platform_access_notification = None

        if args.step in {"download-installer", "all"} and should_run("downloadInstaller"):
            if args.yes and not args.dry_run and get(values, "installerHost.demoMesh", False):
                with_mesh_packages(values, state, state_file, args)
            else:
                run_download_installer(values, state, state_file, args)

        if args.step in {"install-ac-cli", "all"} and should_run("installAcCli"):
            run_install_ac_cli(values, state, state_file, args)

        if args.step in {"init-nodes", "all"} and should_run("initNodes"):
            run_init_nodes(values, state, state_file, node_init_values_file, args)

        needs_prepare = args.step in {"bootstrap-packages", "setup-installer", "all"}
        if (needs_prepare and args.yes and not args.dry_run and get(values, "installerHost.demoMinioMasterID", None)
                and should_run("setupInstaller") and should_run("bootstrapPackages")):
            parallel_demo_prepare(values, validated_nodes, state, state_file, args)
        elif needs_prepare:
            if should_run("setupInstaller"):
                prepare_demo_disk(values, validated_nodes, state, state_file, args)
            if should_run("bootstrapPackages"):
                run_bootstrap_packages(values, state, state_file, args)

        if args.step in {"setup-installer", "all"} and should_run("setupInstaller"):
            run_setup_installer(values, state, state_file, args)

        if args.step in {"install-global", "all"} and should_run("installGlobal"):
            run_install_global(values, state, state_file, platform_values_file, args)
            if args.yes and not args.dry_run:
                access_file = write_platform_access_file(values, state_file)
                print_platform_access_summary(values, access_file)

        if args.step in {"ac-login", "all"} and should_run("acLogin"):
            run_ac_login(values, state, state_file, args)

        if args.step in {"generate-platform-token", "all"} and should_run("generatePlatformToken"):
            run_generate_platform_token(values, state, state_file, args)

        if args.step in {"install-global-extensions", "all"} and should_run("installGlobalExtensions"):
            run_install_global_extensions(
                values,
                state,
                state_file,
                global_extensions_values_file,
                args,
            )

        if args.step in {"configure-console", "all"} and should_run("configureConsole"):
            run_configure_console(values, state, state_file, args)

        if args.step in {"verify", "all"} and should_run("verify"):
            if args.step == "all" and not args.yes:
                update_stage(state, "verify", {"status": "skipped", "reason": "all dry-run 不执行 verify", "finishedAt": now_iso()})
                save_state(state_file, state)
            else:
                run_verify(values, state, state_file)

        if args.step in {"notify-global", "all"} and should_run("notifyGlobal") and args.yes and not args.dry_run:
            try:
                platform_access_notification = run_notify_global(
                    values,
                    state,
                    state_file,
                    args,
                )
            except Exception as exc:
                platform_access_notification = {
                    "status": "failed",
                    "eventKey": notification_event_key(values, state_file),
                    "error": {
                        "type": exc.__class__.__name__,
                        "message": redact_text(str(exc)),
                    },
                    "finishedAt": now_iso(),
                }
                state.setdefault("notifications", {})["platformAccess"] = platform_access_notification
                save_state(state_file, state)

        result = {"stateFile": str(state_file), "step": args.step, "dryRun": args.dry_run or not args.yes}
        if access_file:
            result["platformAccessFile"] = str(access_file)
        if platform_access_notification:
            result["platformAccessNotification"] = platform_access_notification
        print("RESULT_JSON:")
        print(json_dumps(result))
        return 0
    except Exception as exc:
        if state is not None and state_file is not None:
            stage = str(state.get("currentStage") or args.step or "main")
            update_stage(
                state,
                stage,
                {
                    "status": "failed",
                    "error": {"type": exc.__class__.__name__, "message": str(exc)},
                    "finishedAt": now_iso(),
                },
            )
            state["status"] = "failed"
            state["lastError"] = {
                "stage": stage,
                "type": exc.__class__.__name__,
                "message": redact_text(str(exc))[-2000:],
                "installationSubmitted": bool(get(state, "stages.postConfig.status", "") == "success"),
                "installationContinuing": False,
                "failedAt": now_iso(),
            }
            save_state(state_file, state)
            if args.yes and not args.dry_run and args.step != "notify-global":
                try:
                    failure_notification = run_notify_global(values, state, state_file, args)
                    print("NOTIFICATION_FAILURE_STATUS:")
                    print(json_dumps(failure_notification))
                except Exception as notification_exc:
                    failure_notification = {
                        "status": "failed",
                        "error": {
                            "type": notification_exc.__class__.__name__,
                            "message": redact_text(str(notification_exc)),
                        },
                    }
                    state.setdefault("notifications", {})["platformAccess"] = failure_notification
                    save_state(state_file, state)
                    print("通知尝试失败：" + str(notification_exc), file=sys.stderr)
        print(f"错误：{exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
