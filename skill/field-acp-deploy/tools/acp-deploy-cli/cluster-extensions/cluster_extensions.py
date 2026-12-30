#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml

BASE_DIR = Path(__file__).resolve().parent
ACP_DEPLOY_DIR = BASE_DIR.parent
if str(ACP_DEPLOY_DIR) not in sys.path:
    sys.path.insert(0, str(ACP_DEPLOY_DIR))

from acp_deploy_common.ac_cli import DEFAULT_AC_SESSION, DEFAULT_REMOTE_AC_PATH, ac_apply_shell, ac_command_shell, ac_config_sync_shell  # noqa: E402
from acp_deploy_common.process import run_command as run_streaming_command  # noqa: E402

VALUES_DIR = BASE_DIR / "values"
DEFAULT_VALUES_FILE = VALUES_DIR / "values.yaml"
FALLBACK_VALUES_FILE = VALUES_DIR / "cluster-extensions-values.template.yaml"
DEFAULT_VIOLET_DOWNLOAD_URL = "https://packages.invalid/example-bucket/violet/latest/violet_linux_amd64?download=1"
DEFAULT_REMOTE_VIOLET_PATH = "/usr/bin/violet"
READY_PHASES = {"ready", "running", "provisioned", "completed", "available", "succeeded", "complete", "atlestknown", "atlatestknown"}
FAILURE_PHASES = {"failed", "error", "degraded"}
NFS_PLUGIN_NAMES = {"nfs", "nfs-csi", "csi-driver-nfs", "chart-csi-driver-nfs"}
PACKAGE_ONLY_OPERATORS = {"clickhouse-operator"}
SENSITIVE_KEYS = {
    "password",
    "passwordEnv",
    "token",
    "tokenEnv",
    "accessToken",
    "accessTokenEnv",
    "refreshToken",
    "registryPassword",
    "registryUsername",
    "accountEnv",
    "usernameEnv",
    "passwordEnv",
    "privateKey",
    "privateKeyFile",
    "clientKeyData",
    "clientCertificateData",
    "caData",
    "license",
    "pullSecret",
    ".dockerconfigjson",
}


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def json_dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, indent=2)


from acp_deploy_common.value_fields import as_bool, as_int, get, require


def expand_path(path: str) -> Path:
    return Path(path).expanduser()


def sanitize_name(value: str, fallback: str = "extension") -> str:
    cleaned = re.sub(r"[^a-z0-9.-]+", "-", value.lower()).strip("-.")
    cleaned = re.sub(r"-+", "-", cleaned)
    return cleaned or fallback


def resolve_values_path(path_arg: str | None) -> Path:
    if path_arg:
        candidate = Path(path_arg).expanduser()
        if candidate.exists():
            return candidate
        values_candidate = VALUES_DIR / path_arg
        if values_candidate.exists():
            return values_candidate
        return candidate
    if DEFAULT_VALUES_FILE.exists():
        return DEFAULT_VALUES_FILE
    value_files = sorted(VALUES_DIR.glob("values-*.yaml"))
    if len(value_files) == 1:
        return value_files[0]
    return FALLBACK_VALUES_FILE


def load_values(path: Path) -> dict[str, Any]:
    if not path.exists():
        raise FileNotFoundError(f"values 文件不存在：{path}")
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if not isinstance(data, dict):
        raise ValueError("values 顶层必须是 YAML object")
    return data


def dump_manifest(resources: list[dict[str, Any]]) -> str:
    return yaml.safe_dump_all(resources, allow_unicode=True, sort_keys=False, explicit_start=True)


def redact(value: Any) -> Any:
    if isinstance(value, dict):
        output: dict[Any, Any] = {}
        for key, item in value.items():
            key_text = str(key)
            if key_text in SENSITIVE_KEYS or key_text.lower() in {item.lower() for item in SENSITIVE_KEYS}:
                output[key] = "<redacted>"
            elif key_text in {"data", "stringData"} and isinstance(item, dict):
                output[key] = {data_key: "<redacted>" for data_key in item}
            else:
                output[key] = redact(item)
        return output
    if isinstance(value, list):
        return [redact(item) for item in value]
    return value


def collect_secret_values(values: dict[str, Any]) -> list[str]:
    secret_values: list[str] = []
    for env_path in [
        "platform.tokenEnv",
        "platform.passwordEnv",
        "registry.usernameEnv",
        "registry.passwordEnv",
        "violet.ac.accessTokenEnv",
        "violet.ac.accountEnv",
        "violet.ac.usernameEnv",
        "violet.ac.passwordEnv",
    ]:
        env_name = get(values, env_path, "")
        if isinstance(env_name, str) and env_name.strip():
            env_value = os.environ.get(env_name.strip())
            if env_value:
                secret_values.append(env_value)
    return secret_values


def redact_text(text: str, secrets: list[str]) -> str:
    redacted = text
    for secret in sorted(set(secrets), key=len, reverse=True):
        if secret:
            redacted = redacted.replace(secret, "<redacted>")
    return redacted


def tail_text(text: str, limit: int = 4000) -> str:
    if len(text) <= limit:
        return text
    return text[-limit:]


def compact_text(text: str, limit: int = 240) -> str:
    compacted = " ".join(str(text or "").split())
    if len(compacted) <= limit:
        return compacted
    return compacted[: max(0, limit - 3)] + "..."


def placeholder_text(value: Any) -> bool:
    text = str(value or "").strip()
    return text.startswith("<") and text.endswith(">")


def optional_text(value: Any) -> str:
    text = str(value or "").strip()
    return "" if placeholder_text(text) else text


def command_text(argv: list[str], secrets: list[str] | None = None) -> str:
    text = shlex.join(argv)
    return redact_text(text, secrets or [])


def run_command(
    argv: list[str],
    timeout: int,
    input_text: str | None = None,
    env: dict[str, str] | None = None,
    secrets: list[str] | None = None,
    print_output: bool = True,
    cwd: Path | None = None,
    json_read: bool = False,
) -> subprocess.CompletedProcess[str]:
    result = run_streaming_command(
        argv,
        timeout=timeout,
        input_text=input_text,
        env=env,
        cwd=cwd,
        secrets=secrets,
        print_output=print_output,
        redact_capture=not json_read,
    )
    return result.as_completed_process()


def run_checked(
    argv: list[str],
    timeout: int,
    input_text: str | None = None,
    env: dict[str, str] | None = None,
    secrets: list[str] | None = None,
    print_output: bool = True,
    cwd: Path | None = None,
    json_read: bool = False,
) -> subprocess.CompletedProcess[str]:
    if json_read and print_output:
        raise ValueError("JSON reads must be private")
    result = run_command(argv, timeout, input_text=input_text, env=env, secrets=secrets, print_output=print_output, cwd=cwd, json_read=json_read)
    if result.returncode != 0:
        raise RuntimeError(f"命令执行失败({result.returncode})：{command_text(argv, secrets)}\n{redact_text(result.stderr, secrets or [])}")
    return result


def load_state(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return {}
    return data if isinstance(data, dict) else {}


def save_state(path: Path, state: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json_dumps(redact(state)) + "\n", encoding="utf-8")
    try:
        path.chmod(0o600)
    except OSError:
        pass


def update_stage(state: dict[str, Any], state_file: Path, stage: str, patch: dict[str, Any]) -> None:
    stages = state.setdefault("stages", {})
    stage_state = stages.setdefault(stage, {})
    stage_state.update(patch)
    stage_state["updatedAt"] = now_iso()
    save_state(state_file, state)


def validate_port(path: str, value: int) -> None:
    if value < 1 or value > 65535:
        raise ValueError(f"{path} 必须是 1-65535")


def validate_key_file(value: Any, path: str, required: bool = True) -> str:
    text = str(value or "").strip()
    if not text:
        if required:
            raise ValueError(f"{path} 不能为空")
        return ""
    key_path = expand_path(text)
    if not key_path.exists():
        raise FileNotFoundError(f"{path} 不存在：{key_path}")
    return str(key_path)


def validate_access(raw: dict[str, Any], name: str, needs_kubectl: bool) -> dict[str, Any]:
    backend = str(raw.get("backend") or "kubectl").strip().lower()
    if backend not in {"kubectl", "ac"}:
        raise ValueError(f"{name}.backend 只能是 kubectl 或 ac")
    apply_mode = str(raw.get("applyMode") or ("ssh" if backend == "ac" else "local")).strip()
    if apply_mode not in {"local", "ssh"}:
        raise ValueError(f"{name}.applyMode 只能是 local 或 ssh")
    if backend == "ac" and apply_mode != "ssh":
        raise ValueError(f"{name}.backend=ac 只能通过 ssh 在 Global 节点执行")
    access_name = str(raw.get("name") or raw.get("clusterName") or name).strip()
    ac_raw = raw.get("ac") or {}
    if not isinstance(ac_raw, dict):
        raise ValueError(f"{name}.ac 必须是 object")
    access = {
        "name": access_name,
        "type": str(raw.get("type") or "").strip(),
        "backend": backend,
        "applyMode": apply_mode,
        "kubectl": str(raw.get("kubectl") or "kubectl").strip(),
        "kubeconfig": str(raw.get("kubeconfig") or "").strip(),
        "context": str(raw.get("context") or "").strip(),
        "host": raw.get("host") or {},
        "ac": {
            "binary": str(ac_raw.get("binary") or ac_raw.get("path") or raw.get("acPath") or DEFAULT_REMOTE_AC_PATH).strip(),
            "session": str(ac_raw.get("session") or raw.get("acSession") or DEFAULT_AC_SESSION).strip(),
            "cluster": str(ac_raw.get("cluster") or raw.get("acCluster") or access_name).strip(),
            "syncBeforeUseCluster": as_bool(ac_raw.get("syncBeforeUseCluster", raw.get("acSyncBeforeUseCluster", True)), True),
        },
    }
    if needs_kubectl:
        if backend == "kubectl":
            require(access["kubectl"], f"{name}.kubectl 不能为空")
            require(access["kubeconfig"], f"{name}.kubeconfig 不能为空")
        if apply_mode == "ssh":
            host = access["host"] if isinstance(access["host"], dict) else {}
            address = str(host.get("ip") or host.get("address") or "").strip()
            require(address, f"{name}.host.ip 不能为空")
            validate_port(f"{name}.host.port", as_int(host.get("port"), 22))
            validate_key_file(host.get("keyFile", "~/.ssh/id_rsa"), f"{name}.host.keyFile")
            access["host"] = {
                "ip": address,
                "username": str(host.get("username") or "root").strip(),
                "port": as_int(host.get("port"), 22),
                "keyFile": str(expand_path(str(host.get("keyFile") or "~/.ssh/id_rsa"))),
                "connectTimeout": as_int(host.get("connectTimeout"), 10),
                "strictHostKeyChecking": str(host.get("strictHostKeyChecking") or "no"),
                "knownHostsFile": str(host.get("knownHostsFile") or "/dev/null"),
                "batchMode": as_bool(host.get("batchMode"), True),
            }
        elif access["kubeconfig"]:
            access["kubeconfig"] = str(expand_path(access["kubeconfig"]))
    return access


def validate_violet_ac(raw: dict[str, Any], needs_push: bool) -> dict[str, Any]:
    ac_raw = raw.get("ac") or {}
    if not isinstance(ac_raw, dict):
        raise ValueError("violet.ac 必须是 object")
    spec = {
        "enabled": as_bool(ac_raw.get("enabled"), False),
        "url": optional_text(ac_raw.get("url") or ac_raw.get("acUrl") or ac_raw.get("address")),
        "accessTokenEnv": optional_text(ac_raw.get("accessTokenEnv")),
        "account": optional_text(ac_raw.get("account")),
        "accountEnv": optional_text(ac_raw.get("accountEnv") or "AC_ACCOUNT"),
        "usernameEnv": optional_text(ac_raw.get("usernameEnv") or "AC_USERNAME"),
        "passwordEnv": optional_text(ac_raw.get("passwordEnv") or "AC_PASSWORD"),
        "arch": optional_text(ac_raw.get("arch") or "amd64"),
        "platformVersion": optional_text(ac_raw.get("platformVersion")),
        "downloadDirectory": optional_text(ac_raw.get("downloadDirectory")),
        "packageCommand": optional_text(ac_raw.get("packageCommand") or "packages"),
        "downloadCommand": optional_text(ac_raw.get("downloadCommand") or "download-app"),
        "runPackagesBeforeDownload": as_bool(ac_raw.get("runPackagesBeforeDownload"), True),
        "extraLoginArgs": ac_raw.get("extraLoginArgs") or [],
        "extraPackagesArgs": ac_raw.get("extraPackagesArgs") or [],
        "extraDownloadArgs": ac_raw.get("extraDownloadArgs") or [],
    }
    if spec["packageCommand"] not in {"packages", "package"}:
        raise ValueError("violet.ac.packageCommand 只能是 packages 或 package")
    if spec["downloadCommand"] != "download-app":
        raise ValueError("violet.ac.downloadCommand 当前只支持 download-app")
    for key in ("extraLoginArgs", "extraPackagesArgs", "extraDownloadArgs"):
        if not isinstance(spec[key], list):
            raise ValueError(f"violet.ac.{key} 必须是 list")
    return spec


def validate_violet(values: dict[str, Any], needs_push: bool, global_access: dict[str, Any]) -> dict[str, Any]:
    raw = get(values, "violet", {}) or {}
    if not isinstance(raw, dict):
        raise ValueError("violet 必须是 object")
    run_mode = str(raw.get("runMode") or raw.get("executionMode") or "global-ssh").strip()
    if run_mode not in {"global-ssh", "local"}:
        raise ValueError("violet.runMode 只能是 global-ssh 或 local")
    install_raw = raw.get("install") or {}
    if not isinstance(install_raw, dict):
        raise ValueError("violet.install 必须是 object")
    install_path = str(install_raw.get("path") or DEFAULT_REMOTE_VIOLET_PATH).strip()
    binary_default = install_path if run_mode == "global-ssh" else "violet"
    binary = str(raw.get("binary") or binary_default).strip()
    if run_mode == "global-ssh" and binary == "violet":
        binary = install_path
    spec = {
        "runMode": run_mode,
        "binary": binary,
        "workingDirectory": optional_text(raw.get("workingDirectory")),
        "extraArgs": raw.get("extraArgs") or [],
        "ac": validate_violet_ac(raw, needs_push),
        "install": {
            "enabled": as_bool(install_raw.get("enabled"), run_mode == "global-ssh"),
            "url": str(install_raw.get("url") or raw.get("downloadUrl") or DEFAULT_VIOLET_DOWNLOAD_URL).strip(),
            "path": install_path,
            "force": as_bool(install_raw.get("force"), False),
        },
    }
    if not isinstance(spec["extraArgs"], list):
        raise ValueError("violet.extraArgs 必须是 list")
    if needs_push:
        if run_mode == "local":
            if spec["workingDirectory"] and not expand_path(spec["workingDirectory"]).is_dir():
                raise FileNotFoundError(f"violet.workingDirectory 不存在：{spec['workingDirectory']}")
            if "/" in binary:
                if not expand_path(binary).exists():
                    raise FileNotFoundError(f"violet.binary 不存在：{binary}")
            elif not shutil.which(binary):
                raise FileNotFoundError(f"未找到 violet 命令：{binary}")
        else:
            if global_access["applyMode"] != "ssh":
                raise ValueError("violet.runMode=global-ssh 时 global.applyMode 必须是 ssh")
            require(spec["binary"], "violet.binary 不能为空")
            if not str(spec["binary"]).startswith("/"):
                raise ValueError("violet.runMode=global-ssh 时 violet.binary 必须是 Global 节点上的绝对路径")
            if spec["install"]["enabled"]:
                require(spec["install"]["url"], "violet.install.url 不能为空")
                require(spec["install"]["path"], "violet.install.path 不能为空")
        require(get(values, "platform.url", ""), "platform.url 不能为空")
        token_env = str(get(values, "platform.tokenEnv", "") or "").strip()
        username_env = str(get(values, "platform.usernameEnv", "") or "").strip()
        password_env = str(get(values, "platform.passwordEnv", "") or "").strip()
        if token_env:
            require(os.environ.get(token_env), f"环境变量 {token_env} 未设置")
        else:
            require(username_env, "platform.tokenEnv 为空时，platform.usernameEnv 不能为空")
            require(password_env, "platform.tokenEnv 为空时，platform.passwordEnv 不能为空")
            require(os.environ.get(username_env), f"环境变量 {username_env} 未设置")
            require(os.environ.get(password_env), f"环境变量 {password_env} 未设置")
        registry_address = str(get(values, "registry.address", "") or "").strip()
        if registry_address and get(values, "registry.noAuth", False) is not True:
            user_env = str(get(values, "registry.usernameEnv", "") or "").strip()
            pass_env = str(get(values, "registry.passwordEnv", "") or "").strip()
            require(user_env, "registry.usernameEnv 不能为空")
            require(pass_env, "registry.passwordEnv 不能为空")
            require(os.environ.get(user_env), f"环境变量 {user_env} 未设置")
            require(os.environ.get(pass_env), f"环境变量 {pass_env} 未设置")
    return spec


def validate_package_path(value: Any, path: str, needs_push: bool, check_local: bool) -> str:
    text = optional_text(value)
    if not text:
        return ""
    if needs_push and check_local and not expand_path(text).exists():
        raise FileNotFoundError(f"{path} 不存在：{expand_path(text)}")
    return text


def validate_ac_package_config(raw: dict[str, Any], kind: str, name: str, index: int) -> dict[str, Any]:
    package_raw = raw.get("package") or {}
    if not isinstance(package_raw, dict):
        raise ValueError(f"extensions.{kind}s[{index}].package 必须是 object")
    has_config = bool(package_raw)
    package_path = optional_text(raw.get("packagePath"))
    spec = {
        "enabled": as_bool(package_raw.get("enabled"), has_config or not package_path),
        "appID": optional_text(package_raw.get("appID") or raw.get("appID") or raw.get("packageName") or name),
        "appVersion": optional_text(package_raw.get("appVersion") or raw.get("appVersion")),
        "scenario": optional_text(package_raw.get("scenario") or raw.get("scenario")),
        "arch": optional_text(package_raw.get("arch")),
        "platformVersion": optional_text(package_raw.get("platformVersion")),
        "extraDownloadArgs": package_raw.get("extraDownloadArgs") or [],
    }
    if not isinstance(spec["extraDownloadArgs"], list):
        raise ValueError(f"extensions.{kind}s[{index}].package.extraDownloadArgs 必须是 list")
    return spec


def is_package_only_operator(name: str) -> bool:
    return name.strip().lower() in PACKAGE_ONLY_OPERATORS


def operator_apply_enabled(operator: dict[str, Any]) -> bool:
    return as_bool(get(operator, "apply.enabled", True), True)


def validate_plugin(raw: dict[str, Any], index: int, target_clusters: dict[str, dict[str, Any]], needs_push: bool, check_local_package: bool) -> dict[str, Any] | None:
    if not as_bool(raw.get("enabled"), True):
        return None
    name = str(require(raw.get("name"), f"extensions.plugins[{index}].name 不能为空")).strip()
    package = validate_ac_package_config(raw, "plugin", name, index)
    package_identifiers = [name, raw.get("packageName"), raw.get("appID"), package.get("appID")]
    matched_package_only = next((str(item).strip() for item in package_identifiers if item and is_package_only_operator(str(item))), "")
    if matched_package_only:
        raise ValueError(f"extensions.plugins[{index}] 不能配置 {matched_package_only}：它是 operator/upload-prerequisite，不会创建 ModuleInfo；请放到 extensions.operators[] 并设置 apply.enabled=false，或只保留依赖它的 cluster plugin（如 logclickhouse）并确保包已先上传")
    target = str(require(raw.get("targetCluster"), f"extensions.plugins[{index}].targetCluster 不能为空")).strip()
    if target not in target_clusters:
        raise ValueError(f"插件 {name} 的 targetCluster 不存在：{target}")
    version = optional_text(raw.get("version")) or str(package.get("appVersion") or "").strip()
    push_enabled = as_bool(get(raw, "push.enabled", True), True)
    can_resolve_version = needs_push and push_enabled and bool(package.get("enabled"))
    if not version and not can_resolve_version:
        require(version, f"extensions.plugins[{index}].version 不能为空；未显式配置时需通过 --step push/all 由 violet ac packages/download-app 解析")
    module_info_name = str(raw.get("moduleInfoName") or sanitize_name(f"{target}-{name}-{version}" if version else f"{target}-{name}")).strip()
    config = raw.get("config") if raw.get("config") is not None else {}
    if not isinstance(config, dict):
        raise ValueError(f"extensions.plugins[{index}].config 必须是 object")
    labels = raw.get("labels") or {}
    if not isinstance(labels, dict):
        raise ValueError(f"extensions.plugins[{index}].labels 必须是 object")
    annotations = raw.get("annotations") or {}
    if not isinstance(annotations, dict):
        raise ValueError(f"extensions.plugins[{index}].annotations 必须是 object")
    values_override = raw.get("valuesOverride") or {}
    if not isinstance(values_override, dict):
        raise ValueError(f"extensions.plugins[{index}].valuesOverride 必须是 object")
    package_path = validate_package_path(raw.get("packagePath"), f"extensions.plugins[{index}].packagePath", needs_push and as_bool(get(raw, "push.enabled", True), True), check_local_package)
    return {
        "kind": "plugin",
        "name": name,
        "version": version,
        "targetCluster": target,
        "applyCluster": "global",
        "moduleInfoName": module_info_name,
        "labels": labels,
        "annotations": annotations,
        "config": config,
        "valuesOverride": values_override,
        "packagePath": package_path,
        "package": package,
        "push": {"enabled": as_bool(get(raw, "push.enabled", True), True)},
        "wait": {"enabled": as_bool(get(raw, "wait.enabled", True), True)},
    }


def validate_operator(raw: dict[str, Any], index: int, target_clusters: dict[str, dict[str, Any]], needs_push: bool, check_local_package: bool) -> dict[str, Any] | None:
    if not as_bool(raw.get("enabled"), True):
        return None
    name = str(require(raw.get("name"), f"extensions.operators[{index}].name 不能为空")).strip()
    target = str(require(raw.get("targetCluster"), f"extensions.operators[{index}].targetCluster 不能为空")).strip()
    if target not in target_clusters:
        raise ValueError(f"Operator {name} 的 targetCluster 不存在：{target}")
    package_name = str(raw.get("packageName") or name).strip()
    apply_enabled = as_bool(get(raw, "apply.enabled", not is_package_only_operator(name)), not is_package_only_operator(name))
    namespace = str(raw.get("namespace") or "").strip()
    channel = str(raw.get("channel") or "").strip()
    if apply_enabled:
        namespace = str(require(namespace, f"extensions.operators[{index}].namespace 不能为空")).strip()
        channel = str(require(channel, f"extensions.operators[{index}].channel 不能为空")).strip()
    essentials = package_name == "acp-storage-operator"
    canonical = package_name in {"acp-storage-operator", "topolvm-operator"}
    default_name = package_name if canonical else f"{name}-subs"
    subscription = str(raw.get("subscriptionName") or (default_name if apply_enabled else "")).strip()
    if apply_enabled and canonical and subscription != package_name:
        raise ValueError(f"Local Storage 控制台要求订阅名为 {package_name}")
    if apply_enabled and essentials and (namespace != "acp-storage" or channel != "stable" or raw.get("targetNamespaces")):
        raise ValueError("Storage Essentials 要求 stable、acp-storage 和集群范围")
    approval = str(raw.get("installPlanApproval") or ("Manual" if essentials else "Automatic")).strip()
    if approval not in {"Manual", "Automatic"}:
        raise ValueError(f"Operator {name} installPlanApproval 只能是 Manual 或 Automatic")
    source = str(raw.get("source") or "platform").strip()
    source_namespace = str(raw.get("sourceNamespace") or "cpaas-system").strip()
    package_path = validate_package_path(raw.get("packagePath"), f"extensions.operators[{index}].packagePath", needs_push and as_bool(get(raw, "push.enabled", True), True), check_local_package)
    package = validate_ac_package_config(raw, "operator", name, index)
    verify_pods = raw.get("verifyPods") or {}
    if not isinstance(verify_pods, dict):
        raise ValueError(f"extensions.operators[{index}].verifyPods 必须是 object")
    verify_pod_namespaces = verify_pods.get("namespaces") or ([namespace] if namespace else [])
    return {
        "kind": "operator",
        "name": name,
        "packageName": package_name,
        "packagePath": package_path,
        "package": package,
        "targetCluster": target,
        "applyCluster": target,
        "namespace": namespace,
        "subscriptionName": subscription,
        "channel": channel,
        "installPlanApproval": approval,
        "approveInstallPlan": as_bool(raw.get("approveInstallPlan"), approval == "Manual"),
        "startingCSV": str(raw.get("startingCSV") or "").strip(),
        "source": source,
        "sourceNamespace": source_namespace,
        "targetNamespaces": str(raw.get("targetNamespaces") if raw.get("targetNamespaces") is not None else ""),
        "createNamespace": as_bool(raw.get("createNamespace"), apply_enabled),
        "apply": {"enabled": apply_enabled},
        "push": {"enabled": as_bool(get(raw, "push.enabled", True), True)},
        "wait": {"enabled": as_bool(get(raw, "wait.enabled", apply_enabled), apply_enabled)},
        "subscriptionManagedBy": str(raw.get("subscriptionManagedBy") or ("logclickhouse" if name == "clickhouse-operator" else "")).strip(),
        "verifyPods": {
            "enabled": as_bool(verify_pods.get("enabled"), False),
            "namespaces": verify_pod_namespaces,
            "labelSelector": str(verify_pods.get("labelSelector") or "").strip(),
            "required": as_bool(verify_pods.get("required"), False),
        },
    }


def is_nfs_plugin(plugin: dict[str, Any]) -> bool:
    name = str(plugin.get("name") or "").strip().lower()
    app_id = str((plugin.get("package") or {}).get("appID") or "").strip().lower()
    return name in NFS_PLUGIN_NAMES or app_id in NFS_PLUGIN_NAMES


def validate_string_list(value: Any, path: str) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, list):
        raise ValueError(f"{path} 必须是 list")
    return [str(item) for item in value if str(item).strip()]


def validate_nfs_storage(values: dict[str, Any], plugins: list[dict[str, Any]], target_clusters: dict[str, dict[str, Any]]) -> dict[str, Any]:
    raw = get(values, "storage.nfs", {}) or {}
    if not isinstance(raw, dict):
        raise ValueError("storage.nfs 必须是 object")
    nfs_plugins = [plugin for plugin in plugins if is_nfs_plugin(plugin)]
    enabled = as_bool(raw.get("enabled"), bool(nfs_plugins))
    if not enabled:
        return {"type": "nfs", "enabled": False, "plugins": [plugin["name"] for plugin in nfs_plugins]}

    preflight_raw = raw.get("preflight") or {}
    if not isinstance(preflight_raw, dict):
        raise ValueError("storage.nfs.preflight 必须是 object")
    required = as_bool(preflight_raw.get("required"), bool(nfs_plugins))

    target = optional_text(raw.get("targetCluster"))
    if not target and len(nfs_plugins) == 1:
        target = nfs_plugins[0]["targetCluster"]
    if target and target not in target_clusters:
        raise ValueError(f"storage.nfs.targetCluster 不存在：{target}")

    server_raw = raw.get("server") or {}
    if not isinstance(server_raw, dict):
        raise ValueError("storage.nfs.server 必须是 object")
    server_mode = optional_text(server_raw.get("mode") or "existing")
    if server_mode not in {"existing", "node"}:
        raise ValueError("storage.nfs.server.mode 只能是 existing 或 node")
    server_address = optional_text(server_raw.get("address") or server_raw.get("ip") or server_raw.get("server"))
    server_path = optional_text(server_raw.get("path") or server_raw.get("exportPath") or server_raw.get("share"))
    if server_path and not server_path.startswith("/"):
        raise ValueError("storage.nfs.server.path 必须是绝对路径")

    storage_class_raw = raw.get("storageClass") or {}
    if not isinstance(storage_class_raw, dict):
        raise ValueError("storage.nfs.storageClass 必须是 object")
    provisioner = optional_text(storage_class_raw.get("provisioner") or "nfs.csi.k8s.io")
    protocol_version = optional_text(storage_class_raw.get("protocolVersion") or raw.get("protocolVersion") or "4.1")
    mount_options = storage_class_raw.get("mountOptions")
    if mount_options is None:
        mount_options = [f"nfsvers={protocol_version}"] if protocol_version else []
    mount_options = validate_string_list(mount_options, "storage.nfs.storageClass.mountOptions")
    parameters = storage_class_raw.get("parameters") or {}
    if not isinstance(parameters, dict):
        raise ValueError("storage.nfs.storageClass.parameters 必须是 object")
    labels = storage_class_raw.get("labels") or {}
    if not isinstance(labels, dict):
        raise ValueError("storage.nfs.storageClass.labels 必须是 object")
    annotations = storage_class_raw.get("annotations") or {}
    if not isinstance(annotations, dict):
        raise ValueError("storage.nfs.storageClass.annotations 必须是 object")

    storage_class = {
        "name": optional_text(storage_class_raw.get("name") or "nfs-csi"),
        "create": as_bool(storage_class_raw.get("create"), False),
        "provisioner": provisioner,
        "parameters": parameters,
        "mountOptions": mount_options,
        "reclaimPolicy": optional_text(storage_class_raw.get("reclaimPolicy") or "Delete"),
        "volumeBindingMode": optional_text(storage_class_raw.get("volumeBindingMode") or "Immediate"),
        "allowVolumeExpansion": as_bool(storage_class_raw.get("allowVolumeExpansion"), True),
        "labels": labels,
        "annotations": annotations,
    }

    errors: list[str] = []
    if required:
        if not nfs_plugins:
            errors.append("extensions.plugins[] 未配置 nfs 插件")
        if not target:
            errors.append("storage.nfs.targetCluster 不能为空")
        if not server_address:
            errors.append("storage.nfs.server.address 不能为空")
        if not server_path:
            errors.append("storage.nfs.server.path 不能为空")
        if not storage_class["name"]:
            errors.append("storage.nfs.storageClass.name 不能为空")
    if storage_class["create"] and (not server_address or not server_path):
        errors.append("storage.nfs.storageClass.create=true 时必须配置 server.address 和 server.path")
    if errors:
        raise ValueError("NFS CSI 前置配置不完整：" + "；".join(errors))

    return {
        "type": "nfs",
        "enabled": True,
        "targetCluster": target,
        "plugins": [{"name": plugin["name"], "targetCluster": plugin["targetCluster"]} for plugin in nfs_plugins],
        "server": {"mode": server_mode, "address": server_address, "path": server_path},
        "storageClass": storage_class,
        "driverName": optional_text(preflight_raw.get("driverName") or provisioner),
        "preflight": {
            "required": required,
            "blockReady": as_bool(preflight_raw.get("blockReady"), False),
            "verifyDriver": as_bool(preflight_raw.get("verifyDriver"), required),
            "verifyStorageClass": as_bool(preflight_raw.get("verifyStorageClass"), required),
        },
    }


def route_extensions(values, targets, step):
    """Decide before validating upload credentials or touching a package."""
    sys.path.insert(0, str(ACP_DEPLOY_DIR / "demo-kit"))
    from package_guard import Inventory, package_actions, product_version, read_inventory

    timeout = int(get(values, "run.timeoutSeconds", 1200))
    sync_ac_configs(dict(targetClusters=targets, timeout=timeout))
    def query(target, *args):
        return kubectl_get_json(targets[target], ["get", *args], timeout)

    names = {name for section in ("plugins", "operators")
             for item in get(values, "extensions." + section, []) or []
             if as_bool(item.get("enabled"), True)
             for name in (item.get("name"), item.get("appID")) if name}
    base = read_inventory(lambda: query("global", "productbase", "base"), names)
    version = values.get("acpVersion") or get(values, "violet.ac.platformVersion", "")
    live = product_version(base) if get(base, "spec.productVersion", "") or get(base, "spec.version", "") else ""
    if live and version and live.lstrip("v") != version.lstrip("v"):
        raise ValueError("目标平台与指定 ACP 版本不匹配")
    inventory = Inventory(version or live or "")
    modules = None
    csvs = {}
    uploads = set()
    for section in ("plugins", "operators"):
        plugin = section == "plugins"
        for item in get(values, "extensions." + section, []) or []:
            if not as_bool(item.get("enabled"), True):
                continue
            target = item["targetCluster"]
            name = item["name"] if plugin else (item.get("packageName") or item["name"])
            if (inventory.version.startswith("4.4.") or inventory.version.startswith('4.5.')) and plugin and not values.get("legacyUpgrade"):
                if name in ("logclickhouse", "logcenter"):
                    raise ValueError(f"{inventory.version} 新装日志使用 log-storage-operator")
                # A package-only upload creates no collector. Keep the PLF gate on apply/all.
                if name == "logagent" and step != "push":
                    storage = get(item, "config.crossClusterDependency.logstorage", "")
                    if storage not in targets or get(item, "config.storage.type", "") != "Standard":
                        raise ValueError("logagent 必须配置 Standard 和可查询的 logstorage 集群")
                    forward = query(storage, "platformlogforward", "platform-default")
                    if not any(c.get("type") == "Ready" and c.get("status") == "True"
                               for c in get(forward,"status.conditions",[])):
                        raise ValueError("需要 PlatformLogForward/platform-default Ready")
            package = item.get("package") or {}
            app = package.get("appID") or item.get("appID") or name
            if plugin and modules is None:
                modules = query("global", "moduleinfo")["items"]
            if not plugin and target not in csvs:
                csvs[target] = query(target, "csv", "-A")["items"]
            spec = dict(appID=app, plugin=plugin, version=package.get("appVersion") or item.get("version"))
            if name == "clickhouse-operator" and step == "push" and item.get("trialCK452") is True:
                spec["trialCK452"] = True
            selected = {}
            action = package_actions([name], base, modules or [], csvs.get(target, []), target,
                                     inventory=inventory, specs={name: spec}, selections=selected,
                                     catalog_query=lambda *args: query(target, *args))[name]
            tag, archive = selected[name]
            if (name in ("servicemesh-operator2", "kiali-operator") and inventory.version in ("4.4.1", "4.4.2", "4.5.2")
                    and target == "global" and action == "ready" and item.get("channel") == "stable"):
                from servicemesh.packages import catalog_ready
                if not catalog_ready(lambda *args: query(target, *args), tag, name):
                    if not archive or archive != inventory.select(name, name, [])[1]:
                        raise ValueError("Mesh 缺少精确包")
                    print("Mesh 包 Ready 但 OLM 目录缺失，使用匹配的 Violet 包注册", flush=True)
                    action = "upload"
            print("ACP", inventory.version, target, name, tag, action, flush=True)
            if action == "catalog" or (not plugin and action == "ready" and not is_package_only_operator(name)):
                if plugin:
                    obj = query("global", "moduleplugin", name)
                    found = any(c["version"] == tag for release in obj["spec"]["appReleases"]
                                for c in release["chartVersions"])
                else:
                    obj = query(target, "packagemanifest", name, "-n", item["namespace"])
                    candidates = {csv for c in obj["status"]["channels"] if c.get("name") == item["channel"]
                                  for csv in [c.get("currentCSV", ""), *(e["name"] for e in c.get("entries", []))]
                                  if csv.endswith("." + tag)}
                    found = len(candidates) == 1
                    if found:
                        item["startingCSV"] = candidates.pop()
                if not found:
                    raise ValueError(name + " 平台目录未确认版本 " + tag)
            if plugin:
                item["version"] = tag
                if name == "logagent" and step != "push" and action in ("ready","catalog"):
                    query("global","moduleconfig",name + "-" + tag)
            item["_reuse"] = action == "installed"
            push = item.setdefault("push", {})
            if action != "upload" or archive in uploads:
                push["enabled"] = False
                item["packagePath"] = ""
                continue
            if step == "apply" or not as_bool(push.get("enabled"), True):
                raise ValueError(name + " 仍为 Absent，禁止提前创建实例")
            if item.get("packagePath") and Path(item["packagePath"]).name != archive:
                raise ValueError(name + " packagePath 与版本清单不符")
            item.setdefault("package", {}).update(appID=app, appVersion=tag)
            item["_archive"] = archive
            uploads.add(archive)
    return bool(uploads)


def build_plan(values: dict[str, Any], needs_kubectl: bool, needs_push: bool, live_step="") -> dict[str, Any]:
    run_name = str(get(values, "run.name", "cluster-extensions") or "cluster-extensions").strip()
    global_raw = get(values, "global", {}) or {}
    if not isinstance(global_raw, dict):
        raise ValueError("global 必须是 object")
    global_access = validate_access({**global_raw, "name": str(global_raw.get("clusterName") or "global"), "type": "global"}, "global", needs_kubectl)

    target_clusters: dict[str, dict[str, Any]] = {global_access["name"]: global_access, "global": global_access}
    raw_targets = get(values, "targetClusters", []) or []
    if not isinstance(raw_targets, list):
        raise ValueError("targetClusters 必须是 list")
    for index, raw in enumerate(raw_targets):
        if not isinstance(raw, dict):
            raise ValueError(f"targetClusters[{index}] 必须是 object")
        target_name = str(require(raw.get("name"), f"targetClusters[{index}].name 不能为空")).strip()
        target_raw = dict(raw)
        if not target_raw.get("backend"):
            target_raw["backend"] = global_access["backend"]
        if str(target_raw.get("backend") or "kubectl").strip().lower() == "ac":
            target_raw.setdefault("host", global_access.get("host") or {})
            global_ac = global_access.get("ac") or {}
            raw_ac = target_raw.get("ac") or {}
            if not isinstance(raw_ac, dict):
                raise ValueError(f"targetClusters[{index}].ac 必须是 object")
            target_raw["ac"] = {
                "binary": raw_ac.get("binary") or raw_ac.get("path") or global_ac.get("binary"),
                "session": raw_ac.get("session") or global_ac.get("session"),
                "cluster": raw_ac.get("cluster") or raw.get("acCluster") or target_name,
                "syncBeforeUseCluster": raw_ac.get("syncBeforeUseCluster", global_ac.get("syncBeforeUseCluster", True)),
            }
        access = validate_access(target_raw, f"targetClusters[{index}]", needs_kubectl)
        access["name"] = target_name
        if not access["type"]:
            access["type"] = "global" if target_name == global_access["name"] else "workload"
        target_clusters[target_name] = access

    if live_step:
        needs_push = route_extensions(values, target_clusters, live_step)
    violet_spec = validate_violet(values, needs_push, global_access)
    check_local_package = violet_spec["runMode"] == "local"

    plugins_raw = get(values, "extensions.plugins", []) or []
    operators_raw = get(values, "extensions.operators", []) or []
    if not isinstance(plugins_raw, list):
        raise ValueError("extensions.plugins 必须是 list")
    if not isinstance(operators_raw, list):
        raise ValueError("extensions.operators 必须是 list")

    plugins = [item for index, raw in enumerate(plugins_raw) if isinstance(raw, dict) for item in [validate_plugin(raw, index, target_clusters, needs_push, check_local_package)] if item]
    operators = [item for index, raw in enumerate(operators_raw) if isinstance(raw, dict) for item in [validate_operator(raw, index, target_clusters, needs_push, check_local_package)] if item]
    if not plugins and not operators:
        raise ValueError("extensions.plugins 和 extensions.operators 至少需要配置一项")
    if live_step:
        for raw_items, items in ((plugins_raw, plugins), (operators_raw, operators)):
            active = [r for r in raw_items if as_bool(r.get("enabled"), True)]
            for raw, item in zip(active, items):
                if (item["name"] in ("servicemesh-operator2", "kiali-operator") and values.get("acpVersion") in ("4.4.1","4.4.2", "4.5.2")):
                    item["catalogLabel"] = "platform"
                item["_reuse"] = raw.get("_reuse", False)
                item["_archive"] = raw.get("_archive", "")
    nfs_storage = validate_nfs_storage(values, plugins, target_clusters)
    storage_preflights = [nfs_storage] if nfs_storage.get("enabled") else []

    apply_concurrency = 1
    return {
        "runName": run_name,
        "acpVersion": values.get("acpVersion"),
        "global": global_access,
        "targetClusters": target_clusters,
        "violet": violet_spec,
        "plugins": plugins,
        "operators": operators,
        "storagePreflights": storage_preflights,
        "timeout": as_int(get(values, "run.timeoutSeconds", get(values, "timeout", 300)), 300),
        "waitTimeout": as_int(get(values, "run.waitTimeoutSeconds", get(values, "waitTimeout", 1800)), 1800),
        "pollInterval": as_int(get(values, "run.pollIntervalSeconds", get(values, "pollInterval", 15)), 15),
        "pushConcurrency": 1,
        "applyConcurrency": apply_concurrency,
        "requireReady": as_bool(get(values, "verify.requireReady", True), True),
    }


def module_info_resource(plugin: dict[str, Any]) -> dict[str, Any]:
    version = str(require(plugin.get("version"), f"插件 {plugin['name']} version 未解析；先执行 push/all 让 violet 查询下载，或显式配置 version")).strip()
    labels = dict(plugin.get("labels") or {})
    labels.update({
        "cpaas.io/cluster-name": plugin["targetCluster"],
        "cpaas.io/module-name": plugin["name"],
        "cpaas.io/module-type": "plugin",
    })
    metadata: dict[str, Any] = {"name": plugin["moduleInfoName"], "labels": labels}
    annotations = plugin.get("annotations") or {}
    if annotations:
        metadata["annotations"] = annotations
    spec: dict[str, Any] = {"version": version}
    if plugin.get("config"):
        spec["config"] = plugin["config"]
    if plugin.get("valuesOverride"):
        spec["valuesOverride"] = plugin["valuesOverride"]
    return {
        "apiVersion": "cluster.alauda.io/v1alpha1",
        "kind": "ModuleInfo",
        "metadata": metadata,
        "spec": spec,
    }


def operator_namespace_resource(operator: dict[str, Any]) -> dict[str, Any] | None:
    if not operator["createNamespace"]:
        return None
    return {"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": operator["namespace"]}}


def operator_subscription_resource(operator: dict[str, Any]) -> dict[str, Any]:
    spec = {
        "channel": operator["channel"],
        "installPlanApproval": operator["installPlanApproval"],
        "name": operator["packageName"],
        "source": operator["source"],
        "sourceNamespace": operator["sourceNamespace"],
    }
    if operator["startingCSV"]:
        spec["startingCSV"] = operator["startingCSV"]
    return {
        "apiVersion": "operators.coreos.com/v1alpha1",
        "kind": "Subscription",
        "metadata": {
            **({"labels": {"catalog": operator["catalogLabel"]}} if operator.get("catalogLabel") else {}),
            "annotations": {"cpaas.io/target-namespaces": operator["targetNamespaces"]},
            "name": operator["subscriptionName"],
            "namespace": operator["namespace"],
        },
        "spec": spec,
    }


def nfs_storage_class_resource(spec: dict[str, Any]) -> dict[str, Any] | None:
    storage_class = spec["storageClass"]
    if not storage_class["create"]:
        return None
    parameters = dict(storage_class.get("parameters") or {})
    parameters.setdefault("server", spec["server"]["address"])
    parameters.setdefault("share", spec["server"]["path"])
    metadata: dict[str, Any] = {"name": storage_class["name"]}
    if storage_class.get("labels"):
        metadata["labels"] = storage_class["labels"]
    if storage_class.get("annotations"):
        metadata["annotations"] = storage_class["annotations"]
    resource: dict[str, Any] = {
        "apiVersion": "storage.k8s.io/v1",
        "kind": "StorageClass",
        "metadata": metadata,
        "provisioner": storage_class["provisioner"],
        "parameters": parameters,
        "reclaimPolicy": storage_class["reclaimPolicy"],
        "volumeBindingMode": storage_class["volumeBindingMode"],
        "allowVolumeExpansion": storage_class["allowVolumeExpansion"],
    }
    if storage_class.get("mountOptions"):
        resource["mountOptions"] = storage_class["mountOptions"]
    return resource


def resources_by_apply_target(plan: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    grouped: dict[str, list[dict[str, Any]]] = {}
    for plugin in plan["plugins"]:
        grouped.setdefault("global", []).append(module_info_resource(plugin))
    for operator in plan["operators"]:
        if not operator_apply_enabled(operator):
            continue
        target = operator["applyCluster"]
        namespace = operator_namespace_resource(operator)
        if namespace:
            grouped.setdefault(target, []).append(namespace)
        grouped.setdefault(target, []).append(operator_subscription_resource(operator))
    for preflight in plan.get("storagePreflights", []):
        if preflight.get("type") == "nfs":
            storage_class = nfs_storage_class_resource(preflight)
            if storage_class:
                grouped.setdefault(preflight["targetCluster"], []).append(storage_class)
    return grouped


def all_resources(plan: dict[str, Any]) -> list[dict[str, Any]]:
    resources: list[dict[str, Any]] = []
    for items in resources_by_apply_target(plan).values():
        resources.extend(items)
    return resources


def output_paths(values: dict[str, Any], plan: dict[str, Any]) -> tuple[Path, Path, Path]:
    run_name = sanitize_name(plan["runName"])
    manifest = Path(str(get(values, "output.manifestFile", f"cluster-extensions/output/{run_name}-manifest.yaml"))).expanduser()
    redacted = Path(str(get(values, "output.redactedManifestFile", f"cluster-extensions/output/{run_name}-manifest.redacted.yaml"))).expanduser()
    state = Path(str(get(values, "output.stateFile", f"cluster-extensions/state/{run_name}-state.json"))).expanduser()
    return manifest, redacted, state


def write_outputs(values: dict[str, Any], plan: dict[str, Any], resources: list[dict[str, Any]]) -> tuple[Path, Path, Path]:
    manifest_file, redacted_file, state_file = output_paths(values, plan)
    for path in [manifest_file, redacted_file, state_file]:
        path.parent.mkdir(parents=True, exist_ok=True)
    manifest_file.write_text(dump_manifest(resources), encoding="utf-8")
    redacted_file.write_text(dump_manifest(redact(resources)), encoding="utf-8")
    for path in [manifest_file, redacted_file]:
        try:
            path.chmod(0o600)
        except OSError:
            pass
    return manifest_file, redacted_file, state_file


def ssh_options(host: dict[str, Any]) -> list[str]:
    options = [
        "-p",
        str(host["port"]),
        "-o",
        f"ConnectTimeout={host.get('connectTimeout', 10)}",
        "-o",
        "StrictHostKeyChecking=no",
        "-o",
        f"UserKnownHostsFile={host.get('knownHostsFile', '/dev/null')}",
    ]
    if as_bool(host.get("batchMode"), True):
        options.extend(["-o", "BatchMode=yes"])
    if host.get("keyFile"):
        options.extend(["-i", str(host["keyFile"])])
    return options


def kubectl_base_args(access: dict[str, Any]) -> list[str]:
    args = [access["kubectl"]]
    if access.get("kubeconfig"):
        args.extend(["--kubeconfig", str(access["kubeconfig"])])
    if access.get("context"):
        args.extend(["--context", str(access["context"])])
    return args


def ssh_command(access: dict[str, Any], remote_command: str) -> list[str]:
    host = access["host"]
    return ["ssh", *ssh_options(host), f"{host['username']}@{host['ip']}", remote_command]


def ac_sync_key(access: dict[str, Any]) -> tuple[str, str, str, str, str]:
    host = access["host"]
    ac = access["ac"]
    return (str(host["ip"]), str(host["port"]), str(host["username"]), str(ac["binary"]), str(ac["session"]))


def ac_sync_accesses(plan: dict[str, Any]) -> list[dict[str, Any]]:
    seen: set[tuple[str, str, str, str, str]] = set()
    accesses: list[dict[str, Any]] = []
    for access in plan["targetClusters"].values():
        if access.get("backend") != "ac":
            continue
        ac = access.get("ac") or {}
        if not as_bool(ac.get("syncBeforeUseCluster"), True):
            continue
        key = ac_sync_key(access)
        if key in seen:
            continue
        seen.add(key)
        accesses.append(access)
    return accesses


def sync_ac_configs(plan: dict[str, Any]) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    for access in ac_sync_accesses(plan):
        ac = access["ac"]
        run_checked(ssh_command(access, ac_config_sync_shell(ac["binary"], ac["session"], quiet=True)), plan["timeout"], print_output=False)
        results.append({"host": access["host"]["ip"], "session": ac["session"], "status": "success", "syncedAt": now_iso()})
    return results


def kubectl_command(access: dict[str, Any], kubectl_args: list[str]) -> list[str]:
    base = kubectl_base_args(access) + kubectl_args
    if access["applyMode"] == "local":
        return base
    return ssh_command(access, shlex.join(base))


def ac_resource_command(access: dict[str, Any], args: list[str]) -> list[str]:
    ac = access["ac"]
    return ssh_command(access, ac_command_shell(ac["binary"], ac["session"], ac["cluster"], args))


def resource_command(access: dict[str, Any], args: list[str]) -> list[str]:
    if access.get("backend") == "ac":
        return ac_resource_command(access, args)
    return kubectl_command(access, args)


def kubectl_apply(access: dict[str, Any], resources: list[dict[str, Any]], timeout: int, server_dry_run: bool) -> None:
    if access.get("backend") == "ac":
        ac = access["ac"]
        run_checked(ssh_command(access, ac_apply_shell(ac["binary"], ac["session"], ac["cluster"], server_dry_run)), timeout, input_text=dump_manifest(resources))
        return
    args = ["apply"]
    if server_dry_run:
        args.append("--dry-run=server")
    args.extend(["-f", "-"])
    run_checked(kubectl_command(access, args), timeout, input_text=dump_manifest(resources))


def kubectl_get_json(access: dict[str, Any], kubectl_args: list[str], timeout: int) -> dict[str, Any]:
    # Retry only a malformed read. Never replay apply/push or hide API errors.
    command = resource_command(access, kubectl_args + ["-o", "json"])
    for attempt in range(3):
        result = run_checked(command, timeout, print_output=False, json_read=True)
        try:
            data = json.loads(result.stdout)
            break
        except json.JSONDecodeError as exc:
            if attempt == 2:
                raise ValueError(f"资源查询连续三次返回无效 JSON，位置 {exc.pos}") from exc
            print(f"资源查询 JSON 不完整，重读 {attempt + 1}/2", flush=True)
            time.sleep(attempt + 1)
    if not isinstance(data, dict):
        raise ValueError("资源查询返回值不是 JSON object")
    return data


def violet_compatible(output):
    match = re.search(r"(?<![.0-9])v?(\d+)\.(\d+)\.(\d+)(?![.0-9])", output)
    return bool(match and tuple(map(int, match.groups())) >= (4, 2, 13))


def transfer_slot(name, kind):
    from contextlib import nullcontext
    folder=os.environ.get("ACP_TRANSFER_DIR")
    if not folder:
        return nullcontext()
    import sys
    sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"demo-kit"))
    from transfer import slot
    return slot(folder,name,kind,1 if kind=="init" else int(os.environ.get("ACP_TRANSFER_LIMIT","1")))

def ensure_remote_violet(plan,state,state_file):
    with transfer_slot("violet","init"):
        return _ensure_remote_violet(plan,state,state_file)

def _ensure_remote_violet(plan: dict[str, Any], state: dict[str, Any], state_file: Path) -> dict[str, Any]:
    spec = plan["violet"]
    access = plan["global"]
    binary = str(spec["binary"] or spec["install"]["path"])
    install = spec["install"]
    if not install["force"]:
        check = run_command(ssh_command(access, f"{shlex.quote(binary)} version"), plan["timeout"], print_output=False)
        if check.returncode == 0 and violet_compatible(check.stdout or ""):
            result = {"status": "present", "path": binary, "updatedAt": now_iso()}
            update_stage(state, state_file, "violet", result)
            return result
    if not install["enabled"]:
        raise FileNotFoundError(f"Global 节点未找到可执行 violet：{binary}")
    tmp_path = f"/tmp/violet-{int(time.time())}"
    url = DEFAULT_VIOLET_DOWNLOAD_URL
    command = " ".join([
        "set -e;",
        f"tmp={shlex.quote(tmp_path)};",
        "rm -f \"$tmp\";",
        "if command -v curl >/dev/null 2>&1; then",
        f"curl -fL --retry 3 --connect-timeout 20 -o \"$tmp\" {shlex.quote(url)};",
        "elif command -v wget >/dev/null 2>&1; then",
        f"wget -O \"$tmp\" {shlex.quote(url)};",
        "else echo 'curl or wget is required to download violet' >&2; exit 1; fi;",
        "chmod +x \"$tmp\";",
        """v=$("$tmp" version | grep -Eo '[0-9]+[.][0-9]+[.][0-9]+' | head -1);""",
        """test -n "$v" && test "$(printf '%s\\n' 4.2.13 "$v" | sort -V | head -1)" = 4.2.13 || { rm -f "$tmp"; exit 1; };""",
        f"mv -f \"$tmp\" {shlex.quote(binary)};",
        f"chmod +x {shlex.quote(binary)};",
        f"{shlex.quote(binary)} --help >/dev/null",
    ])
    started = now_iso()
    run_checked(ssh_command(access, command), plan["timeout"])
    result = {"status": "installed", "path": binary, "url": url, "startedAt": started, "finishedAt": now_iso()}
    update_stage(state, state_file, "violet", result)
    return result


def validate_remote_package(plan: dict[str, Any], item: dict[str, Any]) -> None:
    package_path = str(item.get("packagePath") or "")
    command = f"test -r {shlex.quote(package_path)}"
    working_directory = str(plan["violet"].get("workingDirectory") or "").strip()
    if working_directory and not package_path.startswith("/"):
        command = f"cd {shlex.quote(working_directory)} && {command}"
    result = run_command(ssh_command(plan["global"], command), plan["timeout"], print_output=False)
    if result.returncode != 0:
        raise FileNotFoundError(f"{item['kind']} {item['name']} 的 packagePath 在 Global 节点不存在或不可读：{package_path}")


def ac_working_directory(plan: dict[str, Any]) -> str:
    ac = plan["violet"]["ac"]
    return str(ac.get("downloadDirectory") or plan["violet"].get("workingDirectory") or "").strip()


def ac_account_value(ac: dict[str, Any]) -> str:
    account = str(ac.get("account") or "").strip()
    if account:
        return account
    if ac.get("accountEnv"):
        return str(require(os.environ.get(str(ac["accountEnv"])), f"环境变量 {ac['accountEnv']} 未设置"))
    return ""


def build_ac_login_args(plan: dict[str, Any]) -> tuple[list[str], list[str]]:
    ac = plan["violet"]["ac"]
    ac_url = str(require(ac.get("url"), "violet.ac.url 不能为空"))
    args = [str(plan["violet"]["binary"]), "ac", "login", "--ac-url", ac_url]
    secrets: list[str] = []
    token_env = str(ac.get("accessTokenEnv") or "").strip()
    if token_env:
        token = str(require(os.environ.get(token_env), f"环境变量 {token_env} 未设置"))
        args.extend(["--access-token", token])
        secrets.append(token)
    else:
        account = str(require(ac_account_value(ac), "violet.ac.account 或 violet.ac.accountEnv 不能为空"))
        username_env = str(require(ac.get("usernameEnv"), "violet.ac.usernameEnv 不能为空"))
        password_env = str(require(ac.get("passwordEnv"), "violet.ac.passwordEnv 不能为空"))
        username = str(require(os.environ.get(username_env), f"环境变量 {username_env} 未设置"))
        password = str(require(os.environ.get(password_env), f"环境变量 {password_env} 未设置"))
        args.extend(["--account", account, "--username", username, "--password", password])
        secrets.extend([account, username, password])
    args.extend(str(arg) for arg in ac.get("extraLoginArgs") or [])
    return args, secrets


def build_ac_packages_args(plan: dict[str, Any]) -> list[str]:
    ac = plan["violet"]["ac"]
    args = [str(plan["violet"]["binary"]), "ac", str(ac["packageCommand"])]
    if ac.get("arch"):
        args.append(f"--arch={ac['arch']}")
    if ac.get("platformVersion"):
        args.append(f"--platformVersion={ac['platformVersion']}")
    args.extend(str(arg) for arg in ac.get("extraPackagesArgs") or [])
    return args


def build_ac_download_args(plan: dict[str, Any], item: dict[str, Any]) -> list[str]:
    ac = plan["violet"]["ac"]
    package = item.get("package") or {}
    args = [str(plan["violet"]["binary"]), "ac", str(ac["downloadCommand"])]
    arch = package.get("arch") or ac.get("arch")
    platform_version = package.get("platformVersion") or ac.get("platformVersion")
    scenario = str(package.get("scenario") or "").strip()
    if arch:
        args.append(f"--arch={arch}")
    if platform_version:
        args.append(f"--platformVersion={platform_version}")
    if scenario:
        args.append(f"--scenario={scenario}")
    else:
        app_id = str(require(package.get("appID"), f"{item['kind']} {item['name']} package.appID 不能为空"))
        app_version = str(package.get("appVersion") or "").strip()
        require(app_version, f"{item['kind']} {item['name']} package.appVersion 不能为空；未显式配置时需先通过 violet ac packages 解析，不能默认使用 platformVersion")
        args.extend([f"--appID={app_id}", f"--appVersion={app_version}"])
    args.extend(str(arg) for arg in ac.get("extraDownloadArgs") or [])
    args.extend(str(arg) for arg in package.get("extraDownloadArgs") or [])
    return args


def remote_violet_args(plan: dict[str, Any], violet_args: list[str], *, use_working_directory: bool) -> list[str]:
    remote_command = shlex.join(violet_args)
    working_directory = ac_working_directory(plan) if use_working_directory else ""
    if working_directory:
        remote_command = f"mkdir -p {shlex.quote(working_directory)} && cd {shlex.quote(working_directory)} && {remote_command}"
    return ssh_command(plan["global"], remote_command)


def run_ac_login(plan: dict[str, Any], state: dict[str, Any], state_file: Path) -> dict[str, Any]:
    stage = "ac-login"
    update_stage(state, state_file, stage, {"status": "running", "startedAt": now_iso()})
    try:
        login_args, secrets = build_ac_login_args(plan)
        argv = remote_violet_args(plan, login_args, use_working_directory=False)
        started = now_iso()
        result = run_checked(argv, plan["timeout"], secrets=secrets)
        payload = {"status": "success", "command": command_text(argv, secrets), "returnCode": result.returncode, "startedAt": started, "finishedAt": now_iso()}
        update_stage(state, state_file, stage, payload)
        return payload
    except Exception as exc:
        update_stage(state, state_file, stage, {"status": "failed", "error": {"type": exc.__class__.__name__, "message": str(exc)}, "finishedAt": now_iso()})
        raise


def run_ac_packages(plan: dict[str, Any], state: dict[str, Any], state_file: Path) -> dict[str, Any]:
    stage = "ac-packages"
    update_stage(state, state_file, stage, {"status": "running", "startedAt": now_iso()})
    try:
        packages_args = build_ac_packages_args(plan)
        argv = remote_violet_args(plan, packages_args, use_working_directory=True)
        started = now_iso()
        result = run_checked(argv, plan["timeout"])
        payload = {
            "status": "success",
            "command": command_text(argv),
            "returnCode": result.returncode,
            "stdoutTail": tail_text(result.stdout),
            "stderrTail": tail_text(result.stderr),
            "startedAt": started,
            "finishedAt": now_iso(),
        }
        update_stage(state, state_file, stage, payload)
        return {**payload, "_stdout": result.stdout}
    except Exception as exc:
        update_stage(state, state_file, stage, {"status": "failed", "error": {"type": exc.__class__.__name__, "message": str(exc)}, "finishedAt": now_iso()})
        raise


VERSION_PATTERN = re.compile(r"\bv?\d+(?:\.\d+){1,4}(?:[-+][0-9A-Za-z._-]+)?\b")


def iter_json_records(value: Any) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    if isinstance(value, dict):
        records.append(value)
        for item in value.values():
            records.extend(iter_json_records(item))
    elif isinstance(value, list):
        for item in value:
            records.extend(iter_json_records(item))
    return records


def value_text(value: Any) -> str:
    return str(value or "").strip()


def candidate_versions_from_record(record: dict[str, Any], app_id: str) -> list[str]:
    id_values = [
        record.get("appID"),
        record.get("appId"),
        record.get("appid"),
        record.get("id"),
        record.get("name"),
        record.get("packageName"),
        record.get("appName"),
    ]
    # Only accept an exact identifier match.  A substring fallback is unsafe here:
    # ``console`` is also a prefix of ``console-central`` and would otherwise
    # resolve to the latter's (different) version.
    if not any(value_text(item).casefold() == app_id.casefold() for item in id_values):
        return []
    versions: list[str] = []
    for key in ["appVersion", "app_version", "version", "versionName", "packageVersion"]:
        version = value_text(record.get(key))
        if version:
            versions.append(version)
    return versions


def version_sort_key(version: str) -> tuple[Any, ...]:
    numbers = [int(item) for item in re.findall(r"\d+", version)]
    return (*numbers, version)


def best_version(versions: list[str]) -> str:
    unique = sorted({item for item in versions if item}, key=version_sort_key, reverse=True)
    return unique[0] if unique else ""


def resolve_app_version_from_packages(stdout: str, app_id: str) -> str:
    app_id = app_id.strip()
    if not app_id:
        return ""
    versions: list[str] = []
    try:
        parsed = json.loads(stdout)
        for record in iter_json_records(parsed):
            versions.extend(candidate_versions_from_record(record, app_id))
    except json.JSONDecodeError:
        pass
    if versions:
        return best_version(versions)
    package_file_pattern = re.compile(
        rf"(?<![A-Za-z0-9_-]){re.escape(app_id)}\.(?:amd64|arm64|ALL)\.",
        flags=re.IGNORECASE,
    )
    for line in stdout.splitlines():
        # Prefer the table's first column, an explicit appID field, or the
        # package filename.  A whole-line substring match is unsafe because
        # the description column may contain another app name (for example,
        # ``console`` in the description of ``console-central``).
        cells = [cell.strip() for cell in line.split("|") if cell.strip()]
        table_match = bool(cells and cells[0].casefold() == app_id.casefold())
        field_match = bool(re.search(
            rf"(?:appID|appId|appid|packageName|name)\s*[:=]\s*[\"']?{re.escape(app_id)}[\"']?(?:\s|,|}}|$)",
            line,
            flags=re.IGNORECASE,
        ))
        if not (table_match or field_match or package_file_pattern.search(line)):
            continue
        explicit = re.findall(r"appVersion\s*[:=]\s*([0-9A-Za-z._+-]+)", line, flags=re.IGNORECASE)
        versions.extend(explicit)
        if not explicit:
            versions.extend(VERSION_PATTERN.findall(line))
    return best_version(versions)


def infer_version_from_package_path(package_path: str) -> str:
    filename = Path(package_path).name
    versions = VERSION_PATTERN.findall(filename)
    return versions[-1] if versions else ""


def item_needs_app_version_resolution(item: dict[str, Any]) -> bool:
    package = item.get("package") or {}
    return bool(item_needs_ac_download(item)) and not package.get("scenario") and bool(package.get("appID")) and not package.get("appVersion")


def apply_resolved_app_version(item: dict[str, Any], version: str) -> None:
    if not version:
        return
    package = item.setdefault("package", {})
    package["appVersion"] = version
    if item.get("kind") == "plugin" and not item.get("version"):
        item["version"] = version


def resolve_ac_download_versions(items: list[dict[str, Any]], packages_stdout: str) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    for item in items:
        if not item_needs_app_version_resolution(item):
            package = item.get("package") or {}
            if item.get("kind") == "plugin" and not item.get("version") and package.get("appVersion"):
                item["version"] = str(package["appVersion"])
            continue
        package = item.get("package") or {}
        app_id = str(package.get("appID") or "").strip()
        version = resolve_app_version_from_packages(packages_stdout, app_id)
        require(version, f"{item['kind']} {item['name']} 未配置 package.appVersion，且无法从 violet ac packages 输出解析 appID={app_id} 的版本")
        apply_resolved_app_version(item, version)
        results.append({"kind": item["kind"], "name": item["name"], "appID": app_id, "appVersion": version})
    return results


def remote_ac_download_command(plan: dict[str, Any], download_args: list[str], expected_package: str = "") -> list[str]:
    command = shlex.join(download_args)
    working_directory = ac_working_directory(plan)
    parts = ["set -e;"]
    if working_directory:
        parts.extend([f"mkdir -p {shlex.quote(working_directory)};", f"cd {shlex.quote(working_directory)};"])
    parts.extend([
        "before=$(mktemp); after=$(mktemp);",
        "find . -maxdepth 1 -type f -printf '%f\\n' 2>/dev/null | sort > \"$before\";",
        f"{command};",
        "find . -maxdepth 1 -type f -printf '%f\\n' 2>/dev/null | sort > \"$after\";",
    ])
    parts.extend([
        "pkg=$(comm -13 \"$before\" \"$after\" | grep -E '\\.(tgz|tar|tar\\.gz|zip)$' | grep -vE '\\.sig$' | tail -n 1 || true);",
        "if [ -z \"$pkg\" ]; then pkg=$(find . -maxdepth 1 -type f \\( -name '*.tgz' -o -name '*.tar' -o -name '*.tar.gz' -o -name '*.zip' \\) ! -name '*.sig' -printf '%T@ %f\\n' 2>/dev/null | sort -n | tail -n 1 | cut -d' ' -f2-); fi;",
    ])
    parts.extend([
        "rm -f \"$before\" \"$after\";",
        "test -n \"$pkg\";",
        "printf '\\nACP_DOWNLOAD_APP_PACKAGE=%s\\n' \"$pkg\";",
    ])
    return ssh_command(plan["global"], " ".join(parts))


def downloaded_package_from_stdout(stdout: str) -> str:
    for line in reversed(stdout.splitlines()):
        if line.startswith("ACP_DOWNLOAD_APP_PACKAGE="):
            return line.split("=", 1)[1].strip()
    return ""


def item_needs_ac_download(item: dict[str, Any]) -> bool:
    return bool(item.get("push", {}).get("enabled", True)) and not item.get("packagePath") and bool((item.get("package") or {}).get("enabled"))


def expected_download_package(plan: dict[str, Any], item: dict[str, Any]) -> str:
    package = item.get("package") or {}
    app_id = str(package.get("appID") or "").strip()
    app_version = str(package.get("appVersion") or "").strip()
    if not app_id or not app_version:
        return ""
    arch = str(package.get("arch") or (plan["violet"].get("ac") or {}).get("arch") or "amd64").strip()
    return item.get("_archive") or f"{app_id}.{arch}.{app_version}.tgz"


def run_ac_download_app(plan: dict[str, Any], item: dict[str, Any], downloads: list[dict[str, Any]], state: dict[str, Any], state_file: Path) -> dict[str, Any]:
    stage = "ac-download"
    update_stage(state, state_file, stage, {"status": "running", "item": {"kind": item["kind"], "name": item["name"]}, "results": downloads, "startedAt": now_iso()})
    try:
        download_args = build_ac_download_args(plan, item)
        expected_package = Path(str(item.get("packagePath") or "")).name or expected_download_package(plan, item)
        argv = remote_ac_download_command(plan, download_args, expected_package)
        started = now_iso()
        result = run_checked(argv, plan["timeout"])
        package_path = downloaded_package_from_stdout(result.stdout)
        require(package_path, f"{item['kind']} {item['name']} 下载完成但未识别到包路径")
        download_dir = ac_working_directory(plan)
        push_dir = str(plan["violet"].get("workingDirectory") or "").strip()
        if download_dir and download_dir != push_dir and not package_path.startswith("/"):
            package_path = f"{download_dir.rstrip('/')}/{package_path}"
        if item.get("_archive") and Path(package_path).name != item["_archive"]:
            raise ValueError("下载结果与版本清单不符")
        item["packagePath"] = package_path
        package = item.setdefault("package", {})
        resolved_version = str(package.get("appVersion") or "").strip() or infer_version_from_package_path(package_path)
        if resolved_version:
            apply_resolved_app_version(item, resolved_version)
        entry = {
            "kind": item["kind"],
            "name": item["name"],
            "targetCluster": item["targetCluster"],
            "packagePath": package_path,
            "appVersion": str((item.get("package") or {}).get("appVersion") or ""),
            "command": command_text(argv),
            "returnCode": result.returncode,
            "stdoutTail": tail_text(result.stdout),
            "stderrTail": tail_text(result.stderr),
            "startedAt": started,
            "finishedAt": now_iso(),
        }
        downloads.append(entry)
        update_stage(state, state_file, stage, {"status": "success", "results": downloads, "finishedAt": now_iso()})
        return entry
    except Exception as exc:
        update_stage(state, state_file, stage, {"status": "failed", "item": {"kind": item["kind"], "name": item["name"]}, "results": downloads, "error": {"type": exc.__class__.__name__, "message": str(exc)}, "finishedAt": now_iso()})
        raise


def build_violet_command(values: dict[str, Any], plan: dict[str, Any], item: dict[str, Any]) -> tuple[list[str], dict[str, str], list[str], Path | None]:
    violet = plan["violet"]
    run_mode = violet["runMode"]
    package_path = item.get("packagePath") or ""
    package_arg = str(expand_path(package_path)) if run_mode == "local" else str(package_path)
    violet_args = [str(violet["binary"]), "push", package_arg]
    platform_url = str(require(get(values, "platform.url", ""), "platform.url 不能为空"))
    violet_args.extend(["--platform-address", platform_url])

    env = os.environ.copy()
    secrets: list[str] = []
    token_env = str(get(values, "platform.tokenEnv", "") or "").strip()
    if token_env:
        token = require(os.environ.get(token_env), f"环境变量 {token_env} 未设置")
        violet_args.extend(["--platform-token", str(token)])
        secrets.append(str(token))
    else:
        username_env = str(require(get(values, "platform.usernameEnv", ""), "platform.usernameEnv 不能为空"))
        password_env = str(require(get(values, "platform.passwordEnv", ""), "platform.passwordEnv 不能为空"))
        username = str(require(os.environ.get(username_env), f"环境变量 {username_env} 未设置"))
        password = str(require(os.environ.get(password_env), f"环境变量 {password_env} 未设置"))
        violet_args.extend(["--platform-username", username, "--platform-password", password])
        secrets.extend([username, password])

    registry_address = str(get(values, "registry.address", "") or "").strip()
    if registry_address:
        violet_args.extend(["--dest-repo", registry_address])
        if as_bool(get(values, "registry.noAuth", False), False):
            violet_args.append("--no-auth")
        else:
            registry_username_env = str(require(get(values, "registry.usernameEnv", ""), "registry.usernameEnv 不能为空"))
            registry_password_env = str(require(get(values, "registry.passwordEnv", ""), "registry.passwordEnv 不能为空"))
            registry_username = str(require(os.environ.get(registry_username_env), f"环境变量 {registry_username_env} 未设置"))
            registry_password = str(require(os.environ.get(registry_password_env), f"环境变量 {registry_password_env} 未设置"))
            violet_args.extend(["--username", registry_username, "--password", registry_password])
            secrets.extend([registry_username, registry_password])
        if as_bool(get(values, "registry.plain", False), False):
            violet_args.append("--plain")

    if item["kind"] == "operator":
        source = str(item.get("source") or "platform").strip()
        if source:
            violet_args.extend(["--target-catalog-source", source])
        target_cluster = item["targetCluster"]
        global_names = {"global", str(plan["global"].get("name") or "global")}
        if target_cluster not in global_names:
            violet_args.extend(["--clusters", target_cluster])

    extra_args = violet["extraArgs"] or []
    if extra_args:
        violet_args.extend(str(arg) for arg in extra_args)
    if run_mode == "local":
        cwd_text = str(violet.get("workingDirectory") or "").strip()
        cwd = expand_path(cwd_text) if cwd_text else None
        return violet_args, env, secrets, cwd
    remote_command = shlex.join(violet_args)
    working_directory = str(violet.get("workingDirectory") or "").strip()
    if working_directory:
        remote_command = f"cd {shlex.quote(working_directory)} && {remote_command}"
    return ssh_command(plan["global"], remote_command), env, secrets, None


def push_one_extension(values: dict[str, Any], plan: dict[str, Any], item: dict[str, Any], index: int) -> dict[str, Any]:
    if not item.get("packagePath"):
        raise ValueError(f"{item['kind']} {item['name']} 启用 push 时 packagePath 不能为空")
    # 4.4 使用实际 push 的退出状态，不单独 SSH 预览制品。
    if plan.get("acpVersion") not in ("4.4.1","4.4.2"):
        if plan["violet"]["runMode"] == "global-ssh":
            validate_remote_package(plan, item)
        binary = plan["violet"]["binary"]
        def preview(args):
            if plan["violet"]["runMode"] == "global-ssh":
                args = remote_violet_args(plan, args, use_working_directory=False)
            return run_checked(args, plan["timeout"], print_output=False).stdout or ""
        if not violet_compatible(preview([binary, "version"])):
            raise ValueError("Violet 必须为 v4.2.13 或以上")
        report = preview([binary, "show", item["packagePath"], "--all"])
        if not report.strip():
            raise ValueError("violet show 未返回包信息")
        if item.get("_archive") and item["name"] in {
            "log-api", "logagent", "log-storage-operator", "strimzi-kafka-operator", "clickhouse-operator"
        }:
            version = re.escape(item["package"]["appVersion"].lstrip("v"))
            if not (re.search(r"\bVersion:\s*v?" + version + r"(?=\s|$)", report)
                    and re.search(r"\blinux/amd64\b", report)):
                raise ValueError(item["name"] + " Violet 版本或架构不符")
    if {"--skip-push", "--skip-crs"}.intersection(plan["violet"].get("extraArgs") or []):
        raise ValueError("安装必须完整上传镜像和平台资源")
    argv, env, secrets, cwd = build_violet_command(values, plan, item)
    started = now_iso()
    with transfer_slot(item["name"],"push"):
        result = run_checked(argv, plan["timeout"], env=env, secrets=secrets, cwd=cwd)
    return {
        "index": index,
        "kind": item["kind"],
        "name": item["name"],
        "targetCluster": item["targetCluster"],
        "packagePath": item.get("packagePath", ""),
        "command": command_text(argv, secrets),
        "startedAt": started,
        "finishedAt": now_iso(),
        "returnCode": result.returncode,
        "runMode": plan["violet"]["runMode"],
    }


def wait_uploaded(plan, items):
    from package_guard import LOGGING_APPS, logging_catalog
    pending = {item["name"]: item for item in items if item.get("_archive")}
    deadline = time.monotonic() + plan["waitTimeout"]
    while pending:
        base = kubectl_get_json(plan["global"], ["get","productbase","base"], plan["timeout"])
        for artifact in base.get("status", {}).get("artifacts", []):
            for name, item in list(pending.items()):
                package = item["package"]
                if artifact["name"] not in (name, package["appID"], item.get("packageName")):
                    continue
                if name in ("servicemesh-operator2", "kiali-operator") and plan.get("acpVersion") in ("4.4.1", "4.4.2", "4.5.2"):
                    from servicemesh.packages import catalog_ready
                    if not catalog_ready(lambda *args: kubectl_get_json(
                            plan["global"], ["get", *args], plan["timeout"]), package["appVersion"], name):
                        continue
                if any(c.get("artifactStatus","").lower() == "ready" and
                       str(c.get("tag","")).lstrip("v") == package["appVersion"].lstrip("v")
                       for c in artifact.get("channels", [])):
                    del pending[name]
        for name, item in list(pending.items()):
            if name not in LOGGING_APPS or item.get("targetCluster") != "global":
                continue
            def lookup(*args):
                return kubectl_get_json(plan["global"], ["get", *args], plan["timeout"])
            if logging_catalog(lookup, name, item["package"]["appVersion"]) == "ready":
                del pending[name]
        if pending:
            if time.monotonic() >= deadline:
                raise ValueError("已推送，平台未确认目标版本 Ready " + ", ".join(pending))
            time.sleep(plan["pollInterval"])


def push_extensions(values: dict[str, Any], plan: dict[str, Any], state: dict[str, Any], state_file: Path) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    downloads: list[dict[str, Any]] = []
    items = [*plan["plugins"], *plan["operators"]]
    download_items = [item for item in items if item_needs_ac_download(item)]
    if download_items:
        if plan["violet"]["runMode"] != "global-ssh":
            raise ValueError("自动下载扩展包只支持 violet.runMode=global-ssh，必须在 Global 节点执行")
        if not plan["violet"]["ac"].get("enabled"):
            names = ", ".join(f"{item['kind']}/{item['name']}" for item in download_items)
            raise ValueError(f"{names} 未配置 packagePath，需启用 violet.ac.enabled 并配置 package.appID 或 scenario；package.appVersion 可由 violet ac packages 解析")
        ensure_remote_violet(plan, state, state_file)
        run_ac_login(plan, state, state_file)
        packages_result: dict[str, Any] | None = None
        if plan["violet"]["ac"].get("runPackagesBeforeDownload", True) or any(item_needs_app_version_resolution(item) for item in download_items):
            packages_result = run_ac_packages(plan, state, state_file)
        if packages_result:
            resolved = resolve_ac_download_versions(download_items, str(packages_result.get("_stdout") or ""))
            if resolved:
                update_stage(state, state_file, "ac-package-version", {"status": "success", "results": resolved, "finishedAt": now_iso()})
        for item in download_items:
            run_ac_download_app(plan, item, downloads, state, state_file)
    push_items: list[tuple[int, dict[str, Any]]] = []
    for index, item in enumerate(items):
        if not item.get("push", {}).get("enabled", True):
            results.append({"index": index, "kind": item["kind"], "name": item["name"], "skipped": True})
            continue
        push_items.append((index, item))
    if push_items and plan["violet"]["runMode"] == "global-ssh":
        ensure_remote_violet(plan, state, state_file)
    if push_items:
        workers = min(plan["pushConcurrency"], len(push_items))
        print(f"串行推送扩展包 workers={workers} items={len(push_items)}", flush=True)
        with ThreadPoolExecutor(max_workers=workers) as executor:
            futures = {executor.submit(push_one_extension, values, plan, item, index): index for index, item in push_items}
            for future in as_completed(futures):
                entry = future.result()
                results.append(entry)
                update_stage(state, state_file, "push", {"results": sorted(results, key=lambda item: item.get("index", 0)), "downloads": downloads, "updatedAt": now_iso()})
    ordered_results = sorted(results, key=lambda item: item.get("index", 0))
    for entry in ordered_results:
        entry.pop("index", None)
    return ordered_results


def resources_by_apply_item(plan: dict[str, Any]) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for plugin in plan["plugins"]:
        if plugin.get("_reuse"):
            continue
        items.append({
            "kind": "plugin",
            "name": plugin["name"],
            "targetCluster": "global",
            "resources": [module_info_resource(plugin)],
        })
    for operator in plan["operators"]:
        if operator.get("_reuse") or not operator_apply_enabled(operator):
            continue
        resources: list[dict[str, Any]] = []
        namespace = operator_namespace_resource(operator)
        if namespace:
            resources.append(namespace)
        resources.append(operator_subscription_resource(operator))
        items.append({
            "kind": "operator",
            "name": operator["name"],
            "targetCluster": operator["applyCluster"],
            "resources": resources,
        })
    for preflight in plan.get("storagePreflights", []):
        if preflight.get("type") != "nfs":
            continue
        storage_class = nfs_storage_class_resource(preflight)
        if storage_class:
            items.append({
                "kind": "storagePreflight",
                "name": "nfs-storageclass",
                "targetCluster": preflight["targetCluster"],
                "resources": [storage_class],
            })
    return items


def apply_target_item(plan: dict[str, Any], item: dict[str, Any], server_dry_run: bool) -> dict[str, Any]:
    target_name = item["targetCluster"]
    access = plan["global"] if target_name == "global" else plan["targetClusters"][target_name]
    resources = item["resources"]
    # An OLM restart can invalidate an earlier successful catalog read.
    for attempt in range(6):
        try:
            kubectl_apply(access, resources, plan["timeout"], server_dry_run)
            break
        except RuntimeError as error:
            name = item["name"]
            if (attempt == 5 or plan.get("acpVersion") != "4.5.2" or
                    name not in ("kiali-operator", "servicemesh-operator2") or
                    'check-subscription.cpaas.io' not in str(error) or
                    f"could not find the requested resource (get packagemanifests.packages.operators.coreos.com {name})" not in str(error)):
                raise
            sub = resources[-1]
            ns = sub["metadata"]["namespace"]
            time.sleep(10)
            current = kubectl_get_json(access, ["get", "subscriptions.operators.coreos.com", "-n", ns], plan["timeout"])
            if any(row["metadata"]["name"] == sub["metadata"]["name"] for row in current["items"]):
                raise
            from servicemesh.packages import catalog_ready
            tag = sub["spec"]["startingCSV"].removeprefix(name + ".")
            if not catalog_ready(lambda *args: kubectl_get_json(access, ["get", *args], plan["timeout"]), tag, name):
                raise
            print("OLM 已恢复，重试未创建的订阅", name, flush=True)
    return {"kind": item["kind"], "name": item["name"], "targetCluster": target_name, "resourceCount": len(resources), "dryRun": server_dry_run}


def matching_module_info(plan: dict[str, Any], plugin: dict[str, Any]) -> dict[str, Any] | None:
    selector = ",".join([
        f"cpaas.io/cluster-name={plugin['targetCluster']}",
        f"cpaas.io/module-name={plugin['name']}",
        "cpaas.io/module-type=plugin",
    ])
    data = kubectl_get_json(plan["global"], ["get", "moduleinfo", "-l", selector], plan["timeout"])
    items = [
        item
        for item in (data.get("items") or [])
        if isinstance(item, dict)
    ]
    expected_version = str(plugin.get("version") or "")
    exact = next(
        (
            item
            for item in items
            if str(get(item, "spec.version", "") or "") == expected_version
        ),
        None,
    )
    if exact:
        return exact
    return next((item for item in items if object_ready(item)), None)


def apply_grouped(plan: dict[str, Any], server_dry_run: bool) -> list[dict[str, Any]]:
    items = resources_by_apply_item(plan)
    if not items:
        return []
    print(f"串行 apply 扩展资源 items={len(items)} dryRun={server_dry_run}", flush=True)
    results: list[dict[str, Any]] = []
    for item in items:
        if item["kind"] == "plugin":
            plugin = next(
                (
                    candidate
                    for candidate in plan["plugins"]
                    if candidate["name"] == item["name"]
                    and candidate["targetCluster"] == item["targetCluster"]
                ),
                None,
            )
            if plugin and matching_module_info(plan, plugin):
                results.append({
                    "kind": item["kind"],
                    "name": item["name"],
                    "targetCluster": item["targetCluster"],
                    "resourceCount": 0,
                    "dryRun": server_dry_run,
                    "skipped": True,
                    "reason": "matching ModuleInfo already exists",
                })
                continue
        results.append(apply_target_item(plan, item, server_dry_run))
    return results


def condition_true(obj: dict[str, Any], names: set[str]) -> bool:
    for condition in get(obj, "status.conditions", []) or []:
        if not isinstance(condition, dict):
            continue
        if str(condition.get("type") or "").lower() in {name.lower() for name in names} and str(condition.get("status") or "").lower() == "true":
            return True
    return False


def failure_message(obj: dict[str, Any]) -> str:
    failure_types = {"failed", "degraded", "resolutionfailed", "installplanfailed", "catalogsourcesunhealthy"}
    for condition in get(obj, "status.conditions", []) or []:
        if not isinstance(condition, dict):
            continue
        ctype = str(condition.get("type") or "").lower()
        if ctype in failure_types and str(condition.get("status") or "").lower() == "true":
            reason = condition.get("reason") or ctype
            message = condition.get("message") or ""
            return f"{reason}: {message}".strip()
    phase = str(get(obj, "status.phase", get(obj, "status.status", "")) or "").replace(" ", "").lower()
    if phase in FAILURE_PHASES:
        return str(get(obj, "status.message", phase) or phase)
    return ""


def object_ready(obj: dict[str, Any]) -> bool:
    if condition_true(obj, {"Ready", "Installed", "Completed", "Available"}):
        return True
    phase = str(get(obj, "status.phase", get(obj, "status.status", get(obj, "status.state", ""))) or "").replace(" ", "").lower()
    return phase in READY_PHASES


def verify_plugin(plan: dict[str, Any], plugin: dict[str, Any]) -> dict[str, Any]:
    access = plan["global"]
    selector = ",".join([
        f"cpaas.io/cluster-name={plugin['targetCluster']}",
        f"cpaas.io/module-name={plugin['name']}",
        "cpaas.io/module-type=plugin",
    ])
    data = kubectl_get_json(access, ["get", "moduleinfo", "-l", selector], plan["timeout"])
    items = data.get("items") or []
    if not isinstance(items, list):
        items = []
    expected_version = str(plugin.get("version") or "")
    matching = [item for item in items if get(item, "spec.version", "") == expected_version]
    selected = matching[0] if matching else (items[0] if items else None)
    if not selected:
        return {"kind": "plugin", "name": plugin["name"], "targetCluster": plugin["targetCluster"], "ready": False, "reason": "ModuleInfo not found"}
    failure = failure_message(selected)
    ready = object_ready(selected)
    actual_version = str(get(selected, "spec.version", "") or "")
    result = {
        "kind": "plugin",
        "name": plugin["name"],
        "targetCluster": plugin["targetCluster"],
        "resourceName": get(selected, "metadata.name", ""),
        "version": actual_version,
        "expectedVersion": expected_version,
        "ready": ready,
        "phase": get(selected, "status.phase", get(selected, "status.status", get(selected, "status.state", ""))),
        "failure": failure,
    }
    if ready and expected_version and actual_version != expected_version:
        result["warning"] = (
            f"{plugin['name']} 期望 {expected_version}，实际 {actual_version}；"
            "插件已 Ready，版本差异不阻塞验收"
        )
    return result


def subscription_failure(data: dict[str, Any]) -> str:
    return failure_message(data)


def list_install_plans(access: dict[str, Any], namespace: str, timeout: int) -> list[dict[str, Any]]:
    data = kubectl_get_json(access, ["-n", namespace, "get", "installplans.operators.coreos.com"], timeout)
    items = data.get("items") or []
    return items if isinstance(items, list) else []


from acp_deploy_common.operator_plans import (require_pinned_plan, find_install_plan)


def approve_install_plan(access: dict[str, Any], namespace: str, name: str, timeout: int) -> None:
    patch = json.dumps({"spec": {"approved": True}})
    run_checked(resource_command(access, ["-n", namespace, "patch", "installplan.operators.coreos.com", name, "--type", "merge", "-p", patch]), timeout)


def approve_operator_install_plan(plan: dict[str, Any], operator: dict[str, Any]) -> dict[str, Any] | None:
    if operator["installPlanApproval"] != "Manual" or not operator["approveInstallPlan"]:
        return None
    access = plan["targetClusters"][operator["targetCluster"]]
    namespace = operator["namespace"]
    try:
        subscription = kubectl_get_json(access, ["-n", namespace, "get", "subscription.operators.coreos.com", operator["subscriptionName"]], plan["timeout"])
        plans = list_install_plans(access, namespace, plan["timeout"])
    except Exception as exc:
        return {"name": operator["name"], "namespace": namespace, "status": "pending", "reason": "subscription-or-installplan-not-ready", "error": str(exc)}
    install_plan = find_install_plan(plans, subscription, operator)
    if not install_plan:
        return {"name": operator["name"], "namespace": namespace, "status": "pending", "reason": "installplan-not-created"}
    plan_name = get(install_plan, "metadata.name", "")
    if bool(get(install_plan, "spec.approved", False)):
        return {"name": operator["name"], "namespace": namespace, "installPlan": plan_name, "status": "already-approved"}
    require_pinned_plan(operator, install_plan)
    approve_install_plan(access, namespace, plan_name, plan["timeout"])
    print(f"已自动审批 InstallPlan operator={operator['name']} namespace={namespace} installPlan={plan_name}", flush=True)
    return {"name": operator["name"], "namespace": namespace, "installPlan": plan_name, "status": "approved"}


def approve_manual_install_plans(plan: dict[str, Any]) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    for operator in plan["operators"]:
        if not operator_apply_enabled(operator):
            continue
        result = approve_operator_install_plan(plan, operator)
        if result:
            results.append(result)
    return results


def verify_pods(access: dict[str, Any], operator: dict[str, Any], timeout: int) -> dict[str, Any]:
    spec = operator["verifyPods"]
    if not spec["enabled"]:
        return {"enabled": False, "ready": True}
    pod_results: list[dict[str, Any]] = []
    all_ready = True
    for namespace in spec["namespaces"]:
        args = ["-n", namespace, "get", "pods"]
        if spec["labelSelector"]:
            args.extend(["-l", spec["labelSelector"]])
        data = kubectl_get_json(access, args, timeout)
        pods = data.get("items") or []
        if not pods:
            ready = not spec["required"]
            all_ready = all_ready and ready
            pod_results.append({"namespace": namespace, "ready": ready, "pods": []})
            continue
        namespace_ready = True
        summaries: list[dict[str, Any]] = []
        for pod in pods:
            phase = get(pod, "status.phase", "")
            container_statuses = get(pod, "status.containerStatuses", []) or []
            containers_ready = all(bool(item.get("ready")) for item in container_statuses) if container_statuses else phase == "Succeeded"
            pod_ready = phase == "Succeeded" or (phase == "Running" and containers_ready)
            if not pod_ready:
                namespace_ready = False
            summaries.append({"name": get(pod, "metadata.name", ""), "phase": phase, "ready": pod_ready})
        all_ready = all_ready and namespace_ready
        pod_results.append({"namespace": namespace, "ready": namespace_ready, "pods": summaries})
    return {"enabled": True, "ready": all_ready, "namespaces": pod_results}


def recheck_subscription(plan, operator, subscription):
    """Nudge a stale resolver after package registration without changing its spec."""
    spec = subscription["spec"]
    name = operator["packageName"]
    if (plan.get("acpVersion") not in ("4.4.1","4.4.2","4.5.2") or spec.get("source") != "platform"
            or not operator["startingCSV"] or spec.get("startingCSV") != operator["startingCSV"]
            or spec.get("name") != name or spec.get("channel") != operator["channel"]
            or spec.get("sourceNamespace") != operator["sourceNamespace"]):
        return
    if not any(c.get("reason") == "ConstraintsNotSatisfiable" and c.get("status") == "True"
               and "no operators found in package " + name + " " in c.get("message", "")
               for c in subscription.get("status", {}).get("conditions", [])):
        return
    stamp = time.monotonic()
    if stamp - operator.setdefault("_lastRecheck",stamp) < 30:
        return
    access = plan["targetClusters"][operator["targetCluster"]]
    try:
        run_checked(resource_command(access, ["-n",operator["namespace"],"annotate",
            "subscription.operators.coreos.com",operator["subscriptionName"],
            "demo.acp/recheck="+str(time.time_ns()),"--overwrite"]),plan["timeout"])
    except RuntimeError as exc:
        if not any(msg + " (get packagemanifests.packages.operators.coreos.com" in str(exc) for msg in ("unable to handle the request", "could not find the requested resource")):
            raise
        print("OLM 目录 API 暂不可用，保留订阅并在原超时内重试", flush=True)
    operator["_lastRecheck"] = stamp


def verify_operator(plan: dict[str, Any], operator: dict[str, Any], allow_approve: bool = False) -> dict[str, Any]:
    if not operator_apply_enabled(operator):
        return {
            "kind": "operator",
            "name": operator["name"],
            "targetCluster": operator["targetCluster"],
            "ready": True,
            "apply": {"enabled": False},
            "note": f"仅上传扩展包，不创建 Subscription；Subscription 由 {operator.get('subscriptionManagedBy') or '其它组件'} 管理",
        }
    access = plan["targetClusters"][operator["targetCluster"]]
    namespace = operator["namespace"]
    if access.get("applyMode")=="ssh" and access.get("backend")=="kubectl":
        resources="subscription.operators.coreos.com,installplans.operators.coreos.com"
        batch=kubectl_get_json(access,["-n",namespace,"get",resources],plan["timeout"])["items"]
        subscription,=[o for o in batch if o["kind"]=="Subscription" and o["metadata"]["name"]==operator["subscriptionName"]]
        plans=[o for o in batch if o["kind"]=="InstallPlan"]
    else:
        subscription = kubectl_get_json(access, ["-n", namespace, "get", "subscription.operators.coreos.com", operator["subscriptionName"]], plan["timeout"])
        plans = list_install_plans(access, namespace, plan["timeout"])
    failure = subscription_failure(subscription)
    install_plan = find_install_plan(plans, subscription, operator)
    if not install_plan and allow_approve and plan.get("acpVersion") in ("4.4.1","4.4.2","4.5.2"):
        recheck_subscription(plan, operator, subscription)
    install_plan_summary: dict[str, Any] | None = None
    if install_plan:
        plan_name = get(install_plan, "metadata.name", "")
        approved = bool(get(install_plan, "spec.approved", False))
        if operator["installPlanApproval"] == "Manual" and operator["approveInstallPlan"] and allow_approve and not approved:
            require_pinned_plan(operator, install_plan)
            approve_install_plan(access, namespace, plan_name, plan["timeout"])
            install_plan = kubectl_get_json(access, ["-n", namespace, "get", "installplan.operators.coreos.com", plan_name], plan["timeout"])
            approved = bool(get(install_plan, "spec.approved", False))
        install_plan_summary = {
            "name": plan_name,
            "approved": approved,
            "phase": get(install_plan, "status.phase", ""),
            "ready": str(get(install_plan, "status.phase", "") or "").lower() == "complete",
        }
        if str(get(install_plan, "status.phase", "") or "").lower() == "failed":
            failure = failure or str(get(install_plan, "status.message", "InstallPlan failed"))

    csv_name = operator["startingCSV"] or get(subscription, "status.installedCSV", "") or get(subscription, "status.currentCSV", "")
    if not csv_name and install_plan:
        names = get(install_plan, "spec.clusterServiceVersionNames", []) or []
        csv_name = names[0] if names else ""
    csv_summary: dict[str, Any] | None = None
    csv_ready = False
    if csv_name:
        try:
            csv = kubectl_get_json(access, ["-n", namespace, "get", "clusterserviceversion.operators.coreos.com", csv_name], plan["timeout"])
            csv_phase = str(get(csv, "status.phase", "") or "")
            csv_ready = csv_phase == "Succeeded"
            csv_summary = {
                "name": csv_name,
                "phase": csv_phase,
                "reason": get(csv, "status.reason", ""),
                "message": get(csv, "status.message", ""),
                "ready": csv_ready,
            }
            if csv_phase == "Failed":
                failure = failure or str(get(csv, "status.message", "CSV failed"))
        except Exception as exc:
            csv_summary = {"name": csv_name, "ready": False, "error": str(exc)}
    pod_summary = verify_pods(access, operator, plan["timeout"])
    ready = csv_ready and bool(pod_summary.get("ready", True)) and not failure
    return {
        "kind": "operator",
        "name": operator["name"],
        "targetCluster": operator["targetCluster"],
        "namespace": namespace,
        "subscriptionName": operator["subscriptionName"],
        "ready": ready,
        "failure": failure,
        "subscription": {
            "installedCSV": get(subscription, "status.installedCSV", ""),
            "currentCSV": get(subscription, "status.currentCSV", ""),
            "state": get(subscription, "status.state", ""),
        },
        "installPlan": install_plan_summary,
        "csv": csv_summary,
        "pods": pod_summary,
    }


def first_failed_check_message(checks: dict[str, Any]) -> str:
    for name, check in checks.items():
        if not isinstance(check, dict) or check.get("ready", True):
            continue
        if check.get("error"):
            return f"{name}: {compact_text(str(check['error']))}"
        if check.get("name"):
            return f"{name}/{check['name']} NotReady"
        return f"{name} NotReady"
    return ""


def verify_item_blocks_ready(item: dict[str, Any]) -> bool:
    if item.get("kind") == "storagePreflight":
        return as_bool(item.get("blocking"), False)
    return True


def format_verify_item_status(item: dict[str, Any]) -> str:
    prefix = f"{item.get('kind')}/{item.get('name')}"
    if item.get("ready"):
        return f"{prefix}=Ready"
    detail = item.get("failure") or item.get("warning") or first_failed_check_message(item.get("checks") or {}) or "NotReady"
    detail = compact_text(str(detail))
    if not verify_item_blocks_ready(item):
        return f"{prefix}=Warning({detail})"
    return f"{prefix}={detail}"


def verify_nfs_storage(plan: dict[str, Any], spec: dict[str, Any]) -> dict[str, Any]:
    preflight = spec.get("preflight") or {}
    required = as_bool(preflight.get("required"), False)
    blocking = as_bool(preflight.get("blockReady"), False)
    if not spec.get("enabled"):
        return {"kind": "storagePreflight", "name": "nfs", "ready": True, "enabled": False, "required": required, "blocking": False}
    if not spec.get("targetCluster"):
        result = {"kind": "storagePreflight", "name": "nfs", "ready": False, "required": required, "blocking": blocking, "failure": "storage.nfs.targetCluster 不能为空"}
        if not blocking:
            result["warning"] = result["failure"]
        return result
    access = plan["targetClusters"][spec["targetCluster"]]
    ready = True
    checks: dict[str, Any] = {}

    server = spec["server"]
    server_ready = bool(server.get("address") and server.get("path"))
    checks["server"] = {
        "ready": server_ready,
        "mode": server.get("mode"),
        "address": server.get("address"),
        "path": server.get("path"),
        "note": "cluster-extensions 只校验 NFS server 参数，不自动安装或修改 NFS server",
    }
    ready = ready and server_ready

    if preflight.get("verifyDriver"):
        driver_name = spec["driverName"]
        try:
            driver = kubectl_get_json(access, ["get", "csidriver", driver_name], plan["timeout"])
            checks["driver"] = {"ready": True, "name": get(driver, "metadata.name", driver_name)}
        except Exception as exc:
            checks["driver"] = {"ready": False, "name": driver_name, "error": str(exc)}
            ready = False

    storage_class = spec["storageClass"]
    if preflight.get("verifyStorageClass"):
        try:
            data = kubectl_get_json(access, ["get", "storageclass", storage_class["name"]], plan["timeout"])
            observed_provisioner = str(data.get("provisioner") or "")
            storage_class_ready = observed_provisioner == storage_class["provisioner"]
            checks["storageClass"] = {
                "ready": storage_class_ready,
                "name": storage_class["name"],
                "create": storage_class["create"],
                "provisioner": observed_provisioner,
                "expectedProvisioner": storage_class["provisioner"],
                "parameters": data.get("parameters") or {},
            }
            ready = ready and storage_class_ready
        except Exception as exc:
            checks["storageClass"] = {"ready": False, "name": storage_class["name"], "create": storage_class["create"], "error": str(exc)}
            ready = False

    result: dict[str, Any] = {
        "kind": "storagePreflight",
        "name": "nfs",
        "targetCluster": spec["targetCluster"],
        "ready": ready,
        "required": required,
        "blocking": blocking,
        "checks": checks,
    }
    if not ready and not blocking:
        result["warning"] = first_failed_check_message(checks) or "NFS storage preflight 未通过，但不阻塞扩展 Ready"
    return result


def verify_extensions(plan: dict[str, Any], allow_approve: bool = False) -> dict[str, Any]:
    results: list[dict[str, Any]] = []
    all_ready = True
    warnings: list[dict[str, str]] = []
    for plugin in plan["plugins"]:
        result = verify_plugin(plan, plugin)
        results.append(result)
        if not result.get("ready"):
            all_ready = False
        elif result.get("warning"):
            warnings.append({
                "kind": result["kind"],
                "name": result["name"],
                "warning": str(result["warning"]),
            })
    for operator in plan["operators"]:
        result = verify_operator(plan, operator, allow_approve=allow_approve)
        results.append(result)
        if not result.get("ready"):
            all_ready = False
    for preflight in plan.get("storagePreflights", []):
        if preflight.get("type") == "nfs":
            result = verify_nfs_storage(plan, preflight)
            results.append(result)
            if not result.get("ready"):
                if verify_item_blocks_ready(result):
                    all_ready = False
                else:
                    warnings.append({"kind": result["kind"], "name": result["name"], "warning": str(result.get("warning") or "NotReady")})
    summary = {"runName": plan["runName"], "allReady": all_ready, "warnings": warnings, "items": results, "checkedAt": now_iso()}
    print("VERIFY_RESULT:")
    print(json_dumps(summary))
    return summary


def wait_extensions(plan: dict[str, Any], allow_approve: bool = False) -> dict[str, Any]:
    started = time.time()
    deadline = started + plan["waitTimeout"]
    poll_interval = plan["pollInterval"]
    progress_interval = max(30, min(60, poll_interval))
    next_progress = started
    last_status = ""
    while True:
        cycle=time.time()
        if allow_approve:
            approve_manual_install_plans(plan)
        summary = verify_extensions(plan, allow_approve=allow_approve)
        if summary["allReady"]:
            warning_text = "; ".join(compact_text(item.get("warning", "")) for item in summary.get("warnings", []) if item.get("warning"))
            suffix = f"，非阻塞检查告警：{warning_text}" if warning_text else ""
            print(f"集群扩展 {plan['runName']} Ready，elapsed={int(time.time() - started)}s{suffix}", flush=True)
            return summary
        ordered_items = sorted(summary["items"], key=lambda item: (bool(item.get("ready")), not verify_item_blocks_ready(item)))
        status = ", ".join(format_verify_item_status(item) for item in ordered_items)
        now = time.time()
        if status != last_status or now >= next_progress:
            remaining = max(0, int(deadline - now))
            print(f"集群扩展 {plan['runName']} 等待 Ready elapsed={int(now - started)}s remaining={remaining}s，{status}", flush=True)
            last_status = status
            next_progress = now + progress_interval
        if now >= deadline:
            raise TimeoutError(f"等待集群扩展 {plan['runName']} Ready 超时：{status}")
        time.sleep(max(0.1,poll_interval-(time.time()-cycle)))


def print_result(step: str, manifest_file: Path, redacted_file: Path, state_file: Path, verify_result: dict[str, Any] | None = None) -> None:
    result: dict[str, Any] = {
        "step": step,
        "manifestFile": str(manifest_file),
        "redactedManifestFile": str(redacted_file),
        "stateFile": str(state_file),
    }
    if verify_result is not None:
        result["verify"] = verify_result
    print("RESULT_JSON:")
    print(json_dumps(result))


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="推送扩展包并安装 ACP Cluster Plugin / Operator")
    parser.add_argument("--values", default=None, help="cluster-extensions values；相对路径优先在 cluster-extensions/values/ 下查找")
    parser.add_argument("--step", choices=["render", "push", "dry-run", "apply", "wait", "verify", "all"], default="render")
    parser.add_argument("--yes", action="store_true", help="允许执行 push/apply/all 这类有副作用动作")
    parser.add_argument("--timeout", type=int, default=None, help="单次命令超时时间，单位秒")
    parser.add_argument("--poll-interval", type=int, default=None, help="等待扩展 Ready 的轮询间隔，单位秒")
    parser.add_argument("--wait-timeout", type=int, default=None, help="等待扩展 Ready 的总超时时间，单位秒")
    parser.add_argument("--print-redacted", action="store_true", help="打印脱敏 manifest 到 stdout")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    try:
        if args.step in {"push", "apply", "all"} and not args.yes:
            raise ValueError("push/apply/all 会修改平台或集群，必须显式传 --yes")
        values_path = resolve_values_path(args.values)
        values = load_values(values_path)
        needs_kubectl = args.step in {"dry-run", "apply", "wait", "verify", "all"}
        needs_push = args.step in {"push", "all"}
        plan = build_plan(values, needs_kubectl=needs_kubectl or needs_push, needs_push=needs_push,
                          live_step=args.step if args.step in {"push","all","apply"} else "")
        if args.timeout is not None:
            plan["timeout"] = args.timeout
        if args.poll_interval is not None:
            plan["pollInterval"] = args.poll_interval
        if args.wait_timeout is not None:
            plan["waitTimeout"] = args.wait_timeout

        manifest_file, redacted_file, state_file = output_paths(values, plan)
        for path in [manifest_file, redacted_file, state_file]:
            path.parent.mkdir(parents=True, exist_ok=True)
        state = load_state(state_file)
        state.update({
            "tool": "cluster-extensions",
            "runName": plan["runName"],
            "valuesFile": str(values_path),
            "manifestFile": str(manifest_file),
            "redactedManifestFile": str(redacted_file),
            "storagePreflights": plan.get("storagePreflights", []),
            "updatedAt": now_iso(),
        })
        save_state(state_file, state)

        resources: list[dict[str, Any]] = []
        resources_rendered = False
        if args.step not in {"push", "all"}:
            resources = all_resources(plan)
            manifest_file, redacted_file, state_file = write_outputs(values, plan, resources)
            resources_rendered = True

        print("Values File:", values_path)
        print("Run:", plan["runName"])
        print("Manifest File:", manifest_file)
        print("Redacted Manifest File:", redacted_file)
        print("State File:", state_file)
        if resources_rendered and (args.print_redacted or args.step == "render"):
            print("REDACTED_MANIFEST:")
            print(dump_manifest(redact(resources)))

        verify_result = None
        if args.step == "render":
            print_result(args.step, manifest_file, redacted_file, state_file)
            return 0

        if args.step in {"dry-run", "apply", "wait", "verify", "all"}:
            sync_results = sync_ac_configs(plan)
            if sync_results:
                update_stage(state, state_file, "ac-config-sync", {"status": "success", "results": sync_results, "finishedAt": now_iso()})

        if args.step in {"push", "all"}:
            push_results = push_extensions(values, plan, state, state_file)
            wait_uploaded(plan, plan["plugins"] + plan["operators"])
            if args.step == "all" and any(i.get("_archive") for i in plan["operators"] + plan["plugins"]):
                route_extensions(values, plan["targetClusters"], "apply")
                active = [r for r in get(values, "extensions.operators", []) if as_bool(r.get("enabled"), True)]
                for raw, item in zip(active, plan["operators"]):
                    if raw.get("startingCSV"):
                        item["startingCSV"] = raw["startingCSV"]
            update_stage(state, state_file, "push", {"status": "success", "results": push_results, "finishedAt": now_iso()})
            resources = all_resources(plan)
            manifest_file, redacted_file, state_file = write_outputs(values, plan, resources)
            resources_rendered = True
            if args.print_redacted:
                print("REDACTED_MANIFEST:")
                print(dump_manifest(redact(resources)))

        if args.step == "dry-run" or (args.step == "all" and plan.get("acpVersion") not in ("4.4.1","4.4.2")):
            results = apply_grouped(plan, server_dry_run=True)
            update_stage(state, state_file, "dry-run", {"status": "success", "results": results, "finishedAt": now_iso()})

        if args.step in {"apply", "all"}:
            results = apply_grouped(plan, server_dry_run=False)
            update_stage(state, state_file, "apply", {"status": "success", "results": results, "finishedAt": now_iso()})
            approval_results = approve_manual_install_plans(plan)
            if approval_results:
                update_stage(state, state_file, "installplan-approval", {"status": "success", "results": approval_results, "finishedAt": now_iso()})

        if args.step in {"wait", "all"}:
            verify_result = wait_extensions(plan, allow_approve=args.yes or args.step == "all")
            update_stage(state, state_file, "wait", {"status": "success", "result": verify_result, "finishedAt": now_iso()})

        if args.step in {"verify", "all"}:
            if args.step == "verify" or verify_result is None:
                verify_result = verify_extensions(plan, allow_approve=False)
            if plan["requireReady"] and not verify_result.get("allReady"):
                raise RuntimeError(f"集群扩展 {plan['runName']} 尚未 Ready")
            update_stage(state, state_file, "verify", {"status": "success", "result": verify_result, "finishedAt": now_iso()})

        print_result(args.step, manifest_file, redacted_file, state_file, verify_result)
        return 0
    except Exception as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
