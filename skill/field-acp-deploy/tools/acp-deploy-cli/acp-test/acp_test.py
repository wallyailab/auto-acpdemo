#!/usr/bin/env python3
"""ACP API 自动化测试工具。"""

from __future__ import annotations

import argparse
import base64
import io
import json
import os
import re
import shlex
import shutil
import ssl
import sys
import tarfile
import time
import urllib.error
import urllib.request
from datetime import datetime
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

from acp_deploy_common.ac_cli import DEFAULT_AC_SESSION, DEFAULT_REMOTE_AC_PATH, ac_command_shell  # noqa: E402
from acp_deploy_common.notification import DEFAULT_WECOM_TOKEN_ENV, send_wecom_robot_if_configured, wecom_token_env_candidates  # noqa: E402
from acp_deploy_common.platform_token import generate_platform_token as request_platform_token, read_token_env_file  # noqa: E402
from acp_deploy_common.process import command_summary, run_command, run_checked  # noqa: E402
from acp_deploy_common.redaction import (  # noqa: E402
    ASSIGN_SECRET_PATTERN,
    AUTH_PATTERN,
    BEARER_PATTERN,
    JSON_SECRET_PATTERN,
    JWT_PATTERN,
    PEM_PATTERN,
    PY_SECRET_PATTERN,
    REDACTED,
    command_text,
    redact_obj,
    redact_text,
    tail_text,
)
from acp_deploy_common.result import build_result, print_result_json, write_result_file  # noqa: E402
from acp_deploy_common.state import (  # noqa: E402
    append_event,
    load_state,
    mark_stage_failed,
    mark_stage_started,
    mark_stage_succeeded,
    save_state,
    update_stage,
)

VALUES_DIR = BASE_DIR / "values"
DEFAULT_VALUES_FILE = VALUES_DIR / "values.yaml"
FALLBACK_VALUES_FILE = VALUES_DIR / "acp-test-values.template.yaml"
SIDE_EFFECT_STEPS = {"sync-images", "run", "cleanup", "rerun-failed", "notify", "all", "all-with-retry"}
SENSITIVE_ENV_NAMES = {
    "PASSWORD",
    "PASSWD",
    "PWD",
    "TOKEN",
    "SECRET",
    "AUTHORIZATION",
    "COOKIE",
}
SENSITIVE_ENV_FRAGMENTS = (
    "PASSWORD",
    "PASSWD",
    "_PWD",
    "TOKEN",
    "SECRET",
    "AUTHORIZATION",
    "COOKIE",
    "ACCESSKEY",
    "ACCESS_KEY",
    "SECRETKEY",
    "SECRET_KEY",
)
AUTH_FAILURE_HINTS = ("unauthorized", "authentication", "denied", "forbidden", "401", "403")
TLS_FAILURE_HINTS = ("x509", "certificate", "tls: failed to verify", "certificate signed by unknown authority")
TRANSIENT_COPY_FAILURE_HINTS = (
    "unexpected eof",
    "connection reset by peer",
    "tls handshake timeout",
    "i/o timeout",
    "timeout awaiting response headers",
    "temporary failure",
)
REPORT_TEXT_SUFFIXES = {".css", ".csv", ".html", ".js", ".json", ".log", ".md", ".txt", ".xml", ".yaml", ".yml"}
DEFAULT_REGISTRY_SECRET_NAMESPACE = "cpaas-system"
DEFAULT_REGISTRY_SECRET_NAME = "registry-admin"


def now_iso() -> str:
    return datetime.utcnow().replace(microsecond=0).isoformat() + "Z"


def json_dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, indent=2)


from acp_deploy_common.value_fields import (as_bool, as_int, get, require)


def resolve_values_path(path_arg: str | None) -> Path:
    if path_arg:
        path = Path(path_arg).expanduser()
        if path.exists():
            return path
        if not path.is_absolute():
            values_path = VALUES_DIR / path_arg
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
    if not path.exists():
        raise FileNotFoundError(f"values 文件不存在：{path}")
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if not isinstance(data, dict):
        raise ValueError(f"YAML 顶层必须是对象：{path}")
    return data


def sanitize_name(value: str, fallback: str = "api-test") -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9_.-]+", "-", value).strip("-.")
    cleaned = re.sub(r"-+", "-", cleaned)
    return cleaned or fallback


def path_from_value(value: Any, default: Path) -> Path:
    text = str(value or "").strip()
    return Path(text).expanduser() if text else default


def write_text_0600(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    try:
        path.chmod(0o600)
    except OSError:
        pass


def command_exists(binary: str) -> bool:
    if "/" in binary:
        return Path(binary).expanduser().exists()
    return shutil.which(binary) is not None


def remote_enabled(values: dict[str, Any]) -> bool:
    return as_bool(get(values, "runner.remote.enabled", False), False)


def image_sync_remote_enabled(values: dict[str, Any]) -> bool:
    return as_bool(get(values, "images.sync.remote.enabled", remote_enabled(values)), remote_enabled(values))


def first_non_empty(*values: Any) -> str:
    for value in values:
        text = str(value or "").strip()
        if text:
            return text
    return ""


def remote_endpoint(values: dict[str, Any]) -> tuple[str, str, str, str]:
    host = first_non_empty(get(values, "runner.remote.host", ""), get(values, "images.sync.remote.host", ""))
    if not host:
        vm_ips = get(values, "nodeAccess.vmIps", []) or []
        if isinstance(vm_ips, list) and vm_ips:
            host = str(vm_ips[0]).strip()
    require(host, "runner.remote.host、images.sync.remote.host 或 nodeAccess.vmIps[0] 不能为空")
    username = first_non_empty(get(values, "runner.remote.username", ""), get(values, "images.sync.remote.username", ""), get(values, "nodeAccess.username", "root")) or "root"
    port = first_non_empty(get(values, "runner.remote.port", ""), get(values, "images.sync.remote.port", ""), get(values, "nodeAccess.port", 22)) or "22"
    key_file = first_non_empty(get(values, "runner.remote.sshKeyFile", ""), get(values, "images.sync.remote.sshKeyFile", ""))
    return host, username, port, key_file


def remote_ssh_base(values: dict[str, Any]) -> list[str]:
    host, username, port, key_file = remote_endpoint(values)
    argv = ["ssh", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=no", "-p", port]
    if key_file:
        argv.extend(["-i", str(Path(key_file).expanduser())])
    argv.append(f"{username}@{host}")
    return argv


def remote_command(values: dict[str, Any], argv: list[str]) -> list[str]:
    return remote_ssh_base(values) + [shlex.join(argv)]


def remote_shell_command(values: dict[str, Any], command: str) -> list[str]:
    return remote_ssh_base(values) + [command]


def destination_no_auth(values: dict[str, Any]) -> bool:
    return as_bool(get(values, "registry.destination.noAuth", False), False)


def destination_from_global_secret_enabled(values: dict[str, Any]) -> bool:
    return as_bool(get(values, "registry.destination.fromGlobalSecret.enabled", False), False) and not destination_no_auth(values)


def destination_secret_setting(values: dict[str, Any], field: str, default: str) -> str:
    return str(get(values, f"registry.destination.fromGlobalSecret.{field}", default) or default).strip()


def destination_secret_kubectl_command(values: dict[str, Any], args: list[str]) -> list[str]:
    kubectl = destination_secret_setting(values, "kubectl", "kubectl")
    kubeconfig_default = "/root/.kube/config" if remote_enabled(values) else ""
    kubeconfig = destination_secret_setting(values, "kubeconfig", kubeconfig_default)
    command = [kubectl]
    if kubeconfig:
        command.extend(["--kubeconfig", kubeconfig])
    command.extend(args)
    return remote_command(values, command) if remote_enabled(values) else command


def destination_secret_ac_command(values: dict[str, Any], args: list[str]) -> list[str]:
    binary_default = DEFAULT_REMOTE_AC_PATH if remote_enabled(values) else "ac"
    binary = destination_secret_setting(values, "acBinary", binary_default)
    session = destination_secret_setting(values, "acSession", DEFAULT_AC_SESSION)
    cluster = destination_secret_setting(values, "acCluster", "global")
    command = ac_command_shell(binary, session, cluster, args)
    return remote_shell_command(values, command) if remote_enabled(values) else ["bash", "-lc", command]


def destination_secret_command(values: dict[str, Any], args: list[str]) -> list[str]:
    backend = destination_secret_setting(values, "backend", "ac")
    if backend == "ac":
        return destination_secret_ac_command(values, args)
    if backend == "kubectl":
        return destination_secret_kubectl_command(values, args)
    raise ValueError("registry.destination.fromGlobalSecret.backend 只能是 ac 或 kubectl")


def decode_secret_value(secret: dict[str, Any], key: str, label: str) -> str:
    data = secret.get("data") or {}
    if not isinstance(data, dict):
        raise ValueError(f"{label} data 不是对象")
    raw = str(require(data.get(key), f"{label} 缺少 data.{key}"))
    return base64.b64decode(raw).decode("utf-8")


def destination_registry_credentials(values: dict[str, Any], spec: dict[str, Any], timeout: int) -> tuple[str, str, list[str]]:
    if destination_no_auth(values):
        return "", "", []
    if not destination_from_global_secret_enabled(values):
        user = env_value(spec["destinationUserEnv"])
        password = env_value(spec["destinationPasswordEnv"])
        return user, password, [user, password]
    namespace = destination_secret_setting(values, "namespace", DEFAULT_REGISTRY_SECRET_NAMESPACE)
    name = destination_secret_setting(values, "name", DEFAULT_REGISTRY_SECRET_NAME)
    username_key = destination_secret_setting(values, "usernameKey", "username")
    password_key = destination_secret_setting(values, "passwordKey", "password")
    argv = destination_secret_command(values, ["-n", namespace, "get", "secret", name, "-o", "json"])
    result = run_checked(argv, timeout=timeout, secrets=collect_secret_values(values), print_output=False, redact_capture=False)
    secret = json.loads(result.stdout)
    if not isinstance(secret, dict):
        raise ValueError(f"secret/{namespace}/{name} 返回值不是对象")
    user = decode_secret_value(secret, username_key, f"secret/{namespace}/{name}")
    password = decode_secret_value(secret, password_key, f"secret/{namespace}/{name}")
    return user, password, [user, password]


def remote_scp_base(values: dict[str, Any]) -> tuple[list[str], str, str]:
    host, username, port, key_file = remote_endpoint(values)
    argv = ["scp", "-P", port, "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=no"]
    if key_file:
        argv.extend(["-i", str(Path(key_file).expanduser())])
    return argv, username, host


def scp_to_remote(values: dict[str, Any], local_path: Path, remote_path: str, timeout: int, secrets: list[str]) -> None:
    remote_dir = str(Path(remote_path).parent)
    run_checked(remote_command(values, ["mkdir", "-p", remote_dir]), timeout=timeout, secrets=secrets, print_output=False)
    argv, username, host = remote_scp_base(values)
    argv.extend([str(local_path), f"{username}@{host}:{remote_path}"])
    run_checked(argv, timeout=timeout, secrets=secrets, print_output=False)
    run_checked(remote_command(values, ["chmod", "600", remote_path]), timeout=timeout, secrets=secrets, print_output=False)


def scp_from_remote(values: dict[str, Any], remote_path: str, local_path: Path, timeout: int, secrets: list[str]) -> None:
    local_path.parent.mkdir(parents=True, exist_ok=True)
    argv, username, host = remote_scp_base(values)
    argv.extend([f"{username}@{host}:{remote_path}", str(local_path)])
    run_checked(argv, timeout=timeout, secrets=secrets, print_output=False)
    try:
        local_path.chmod(0o600)
    except OSError:
        pass


def docker_global_args(values: dict[str, Any]) -> list[str]:
    raw = get(values, "runner.dockerGlobalArgs", []) or []
    if not isinstance(raw, list):
        raise ValueError("runner.dockerGlobalArgs 必须是 list")
    return [str(item) for item in raw]


def docker_argv(values: dict[str, Any], spec: dict[str, Any], *args: str) -> list[str]:
    return [spec["docker"], *docker_global_args(values), *args]


def docker_command(values: dict[str, Any], argv: list[str]) -> list[str]:
    return remote_command(values, argv) if remote_enabled(values) else argv


def output_paths(values: dict[str, Any], run_name: str) -> dict[str, Path]:
    return {
        "envFile": path_from_value(get(values, "output.envFile"), BASE_DIR / "output" / f"{run_name}.env"),
        "redactedEnvFile": path_from_value(get(values, "output.redactedEnvFile"), BASE_DIR / "output" / f"{run_name}.env.redacted"),
        "imagesFile": path_from_value(get(values, "output.imagesFile"), BASE_DIR / "output" / f"{run_name}-images.json"),
        "dockerCommandFile": path_from_value(get(values, "output.dockerCommandFile"), BASE_DIR / "output" / f"{run_name}-docker-command.txt"),
        "summaryFile": path_from_value(get(values, "output.summaryFile"), BASE_DIR / "output" / f"{run_name}-summary.md"),
        "reportArchiveFile": path_from_value(get(values, "output.reportArchiveFile"), BASE_DIR / "output" / f"{run_name}-allure-report.tgz"),
        "stateFile": path_from_value(get(values, "output.stateFile"), BASE_DIR / "state" / f"{run_name}-state.json"),
        "resultFile": path_from_value(get(values, "output.resultFile"), BASE_DIR / "state" / f"{run_name}-result.json"),
    }


def state_file_from_values(values: dict[str, Any], run_name: str) -> Path:
    return output_paths(values, run_name)["stateFile"]


def result_file_from_values(values: dict[str, Any], run_name: str) -> Path:
    return output_paths(values, run_name)["resultFile"]


def env_name(path: str, value: Any) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    if not re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", text):
        raise ValueError(f"{path} 必须是合法环境变量名")
    return text


def env_value(name: str, required: bool = True) -> str:
    value = os.environ.get(name, "")
    if required and value == "":
        raise ValueError(f"环境变量 {name} 未设置")
    return value


def is_sensitive_env_key(key: str) -> bool:
    upper = key.upper()
    return upper in SENSITIVE_ENV_NAMES or any(fragment in upper for fragment in SENSITIVE_ENV_FRAGMENTS)


def collect_secret_values(values: dict[str, Any]) -> list[str]:
    names: list[str] = []
    for path in [
        "platform.usernameEnv",
        "platform.passwordEnv",
        "platform.tokenEnv",
        "platform.tokenGenerate.idTokenEnv",
        "platform.tokenGenerate.authorizationEnv",
        "nodeAccess.passwordEnv",
        "registry.destination.usernameEnv",
        "registry.destination.passwordEnv",
        "registry.source.usernameEnv",
        "registry.source.passwordEnv",
    ]:
        name = str(get(values, path, "") or "").strip()
        if name:
            names.append(name)
    notify_env = str(get(values, "notify.wecomTokenEnv", DEFAULT_WECOM_TOKEN_ENV) or DEFAULT_WECOM_TOKEN_ENV).strip()
    if notify_env:
        try:
            names.extend(wecom_token_env_candidates(notify_env, allow_alias=True))
        except ValueError:
            if as_bool(get(values, "notify.enabled", False), False):
                names.append(notify_env)
    extra_env_from_env = get(values, "test.extraEnvFromEnv", {}) or {}
    if isinstance(extra_env_from_env, dict):
        for source_name in extra_env_from_env.values():
            if isinstance(source_name, str) and source_name.strip():
                names.append(source_name.strip())
    secrets = [os.environ.get(name, "") for name in names]
    token_file = str(get(values, "platform.tokenFile", "") or "").strip()
    if token_file:
        token_file_env_name = str(get(values, "platform.tokenFileEnvName", get(values, "platform.tokenEnv", "") or "ACP_PLATFORM_TOKEN") or "ACP_PLATFORM_TOKEN").strip()
        try:
            secrets.append(read_token_env_file(token_file, token_file_env_name))
        except Exception:
            pass
    env_file = str(get(values, "output.envFile", "") or "").strip()
    if env_file:
        env_path = Path(env_file).expanduser()
        if not env_path.is_absolute():
            env_path = ACP_DEPLOY_DIR / env_path
        if env_path.exists():
            for line in env_path.read_text(encoding="utf-8", errors="replace").splitlines():
                if "=" not in line or line.lstrip().startswith("#"):
                    continue
                key, value = line.split("=", 1)
                if is_sensitive_env_key(key.strip()) and value.strip():
                    secrets.append(value.strip().strip("'").strip('"'))
    return [item for item in secrets if item]


def ensure_yes(step: str, yes: bool) -> None:
    if step in SIDE_EFFECT_STEPS and not yes:
        raise ValueError(f"--step {step} 会修改 registry、容器或本地运行状态，必须显式传入 --yes")


from acp_deploy_common.acp_test_images import (DEFAULT_SOURCE_REGISTRY, DEFAULT_ARES_IMAGE, DEFAULT_QA_IMAGE, normalize_image_ref, docker_ref, image_basename, default_destination_image, default_images, build_image_plan)


def validate_values(values: dict[str, Any]) -> dict[str, Any]:
    if str(values.get("schemaVersion", "1")) != "1":
        raise ValueError("schemaVersion 目前只支持 1")
    run_name = sanitize_name(str(get(values, "run.name", "api-test") or "api-test"), "api-test")
    platform_url = str(require(get(values, "platform.url", ""), "platform.url 不能为空")).strip()
    token_env = env_name("platform.tokenEnv", get(values, "platform.tokenEnv", ""))
    token_file = str(get(values, "platform.tokenFile", "") or "").strip()
    token_file_env_name = env_name("platform.tokenFileEnvName", get(values, "platform.tokenFileEnvName", token_env or "ACP_PLATFORM_TOKEN") if token_file else get(values, "platform.tokenFileEnvName", ""))
    token_generate_raw = get(values, "platform.tokenGenerate", {}) or {}
    if not isinstance(token_generate_raw, dict):
        raise ValueError("platform.tokenGenerate 必须是 object")
    token_generate_enabled = as_bool(token_generate_raw.get("enabled", False), False)
    token_generate_id_token_env = env_name("platform.tokenGenerate.idTokenEnv", token_generate_raw.get("idTokenEnv", "ACP_PLATFORM_ID_TOKEN") if token_generate_enabled else token_generate_raw.get("idTokenEnv", ""))
    token_generate_authorization_env = env_name("platform.tokenGenerate.authorizationEnv", token_generate_raw.get("authorizationEnv", ""))
    token_generate_description = str(token_generate_raw.get("description", "ares-api-test") or "ares-api-test").strip()
    token_generate_expiration_seconds = as_int(token_generate_raw.get("expirationSeconds", 604800), 604800)
    token_generate_expiration_epoch = as_int(token_generate_raw.get("expirationEpoch", 0), 0)
    if token_generate_enabled and not (token_generate_id_token_env or token_generate_authorization_env):
        raise ValueError("platform.tokenGenerate.idTokenEnv 或 authorizationEnv 至少配置一个")
    username_env = env_name("platform.usernameEnv", get(values, "platform.usernameEnv", ""))
    password_env = env_name("platform.passwordEnv", get(values, "platform.passwordEnv", ""))
    if not (username_env and password_env):
        raise ValueError("platform.usernameEnv/passwordEnv 必须配置")
    if not token_env and not token_file and not token_generate_enabled:
        raise ValueError("TOKEN 必填：请配置 platform.tokenEnv/platform.tokenFile，或启用 platform.tokenGenerate")

    region_name = str(require(get(values, "test.regionName", ""), "test.regionName 不能为空")).strip()
    resource_prefix = str(require(get(values, "test.resourcePrefix", "actest"), "test.resourcePrefix 不能为空")).strip()
    if not re.match(r"^[A-Za-z][A-Za-z0-9_.-]*$", resource_prefix):
        raise ValueError("test.resourcePrefix 必须以字母开头，只能包含字母、数字、下划线、点和短横线")
    worker_num = as_int(get(values, "test.workerNum", 2), 2)
    if worker_num < 1:
        raise ValueError("test.workerNum 必须大于 0")

    vm_ips_raw = get(values, "nodeAccess.vmIps", []) or []
    if isinstance(vm_ips_raw, str):
        vm_ips = [item.strip() for item in vm_ips_raw.split(",") if item.strip()]
    elif isinstance(vm_ips_raw, list):
        vm_ips = [str(item).strip() for item in vm_ips_raw if str(item).strip()]
    else:
        raise ValueError("nodeAccess.vmIps 必须是 list 或逗号分隔字符串")
    if not vm_ips:
        raise ValueError("nodeAccess.vmIps 至少需要一个节点 IP")
    node_password_env = env_name("nodeAccess.passwordEnv", get(values, "nodeAccess.passwordEnv", ""))
    key_file = str(get(values, "nodeAccess.keyFile", "") or "").strip()
    if not node_password_env and not key_file:
        raise ValueError("nodeAccess.passwordEnv 和 nodeAccess.keyFile 至少配置一个")
    if key_file and not remote_enabled(values) and not Path(key_file).expanduser().exists():
        raise FileNotFoundError(f"nodeAccess.keyFile 不存在：{Path(key_file).expanduser()}")
    port = as_int(get(values, "nodeAccess.port", 22), 22)
    if port < 1 or port > 65535:
        raise ValueError("nodeAccess.port 必须是 1-65535")

    destination_user_env = env_name("registry.destination.usernameEnv", get(values, "registry.destination.usernameEnv", ""))
    destination_pass_env = env_name("registry.destination.passwordEnv", get(values, "registry.destination.passwordEnv", ""))
    require(get(values, "registry.destination.address", ""), "registry.destination.address 不能为空")
    if destination_from_global_secret_enabled(values):
        destination_secret_setting(values, "namespace", DEFAULT_REGISTRY_SECRET_NAMESPACE)
        destination_secret_setting(values, "name", DEFAULT_REGISTRY_SECRET_NAME)
        destination_secret_setting(values, "usernameKey", "username")
        destination_secret_setting(values, "passwordKey", "password")
    elif not destination_no_auth(values) and (not destination_user_env or not destination_pass_env):
        raise ValueError("registry.destination.usernameEnv/passwordEnv 不能为空；或启用 registry.destination.fromGlobalSecret.enabled 或 registry.destination.noAuth")
    env_name("registry.source.usernameEnv", get(values, "registry.source.usernameEnv", ""))
    env_name("registry.source.passwordEnv", get(values, "registry.source.passwordEnv", ""))

    if as_bool(get(values, "notify.enabled", False), False):
        env_name("notify.wecomTokenEnv", get(values, "notify.wecomTokenEnv", DEFAULT_WECOM_TOKEN_ENV) or DEFAULT_WECOM_TOKEN_ENV)

    docker = str(get(values, "runner.docker", "docker") or "docker").strip()
    skopeo = str(get(values, "images.skopeo", "skopeo") or "skopeo").strip()
    image_plan = build_image_plan(values)
    outputs = output_paths(values, run_name)
    return {
        "runName": run_name,
        "platformUrl": platform_url,
        "tokenEnv": token_env,
        "tokenFile": token_file,
        "tokenFileEnvName": token_file_env_name,
        "tokenGenerate": {
            "enabled": token_generate_enabled,
            "idTokenEnv": token_generate_id_token_env,
            "authorizationEnv": token_generate_authorization_env,
            "description": token_generate_description,
            "expirationSeconds": token_generate_expiration_seconds,
            "expirationEpoch": token_generate_expiration_epoch,
        },
        "usernameEnv": username_env,
        "passwordEnv": password_env,
        "regionName": region_name,
        "resourcePrefix": resource_prefix,
        "workerNum": worker_num,
        "vmIps": vm_ips,
        "nodePasswordEnv": node_password_env,
        "keyFile": str(Path(key_file).expanduser()) if key_file else "",
        "keyMountPath": str(get(values, "nodeAccess.keyMountPath", "/app/key") or "/app/key"),
        "nodeUsername": str(get(values, "nodeAccess.username", "root") or "root"),
        "nodePort": port,
        "destinationUserEnv": destination_user_env,
        "destinationPasswordEnv": destination_pass_env,
        "docker": docker,
        "skopeo": skopeo,
        "imagePlan": image_plan,
        "outputs": outputs,
    }


def runtime_checks(values: dict[str, Any], spec: dict[str, Any], *, check_skopeo: bool, check_docker: bool, check_platform_env: bool, check_registry_env: bool) -> dict[str, Any]:
    checks: dict[str, Any] = {"missingEnv": [], "missingCommands": [], "missingFiles": []}
    if check_platform_env:
        for name in [spec["usernameEnv"], spec["passwordEnv"]]:
            if name and not os.environ.get(name):
                checks["missingEnv"].append(name)
        token_name = spec["tokenEnv"]
        token_file = str(spec.get("tokenFile") or "").strip()
        token_generate = spec.get("tokenGenerate") or {}
        if token_name and os.environ.get(token_name):
            pass
        elif token_file:
            try:
                read_token_env_file(token_file, str(spec.get("tokenFileEnvName") or token_name or "ACP_PLATFORM_TOKEN"))
            except Exception:
                checks["missingFiles"].append(token_file)
        elif as_bool(token_generate.get("enabled", False), False):
            id_token_env = str(token_generate.get("idTokenEnv") or "").strip()
            authorization_env = str(token_generate.get("authorizationEnv") or "").strip()
            if authorization_env:
                if not os.environ.get(authorization_env):
                    checks["missingEnv"].append(authorization_env)
            elif id_token_env and not os.environ.get(id_token_env):
                checks["missingEnv"].append(id_token_env)
        elif token_name:
            checks["missingEnv"].append(token_name)
    if check_registry_env and not destination_no_auth(values):
        if destination_from_global_secret_enabled(values):
            if remote_enabled(values):
                if not command_exists("ssh"):
                    checks["missingCommands"].append("ssh")
            else:
                backend = destination_secret_setting(values, "backend", "ac")
                binary = destination_secret_setting(values, "acBinary" if backend == "ac" else "kubectl", "ac" if backend == "ac" else "kubectl")
                if not command_exists(binary):
                    checks["missingCommands"].append(binary)
        else:
            for name in [spec["destinationUserEnv"], spec["destinationPasswordEnv"]]:
                if name and not os.environ.get(name):
                    checks["missingEnv"].append(name)
    if spec["nodePasswordEnv"] and not os.environ.get(spec["nodePasswordEnv"]):
        checks["missingEnv"].append(spec["nodePasswordEnv"])
    if check_skopeo:
        if image_sync_remote_enabled(values):
            if not command_exists("ssh"):
                checks["missingCommands"].append("ssh")
        elif not command_exists(spec["skopeo"]):
            checks["missingCommands"].append(spec["skopeo"])
    if check_docker and remote_enabled(values):
        if not command_exists("ssh"):
            checks["missingCommands"].append("ssh")
        if not command_exists("scp"):
            checks["missingCommands"].append("scp")
    elif check_docker and not command_exists(spec["docker"]):
        checks["missingCommands"].append(spec["docker"])
    checks["ok"] = not checks["missingEnv"] and not checks["missingCommands"] and not checks["missingFiles"]
    return checks


def source_credentials(values: dict[str, Any]) -> tuple[str, str]:
    if not as_bool(get(values, "registry.source.useCredentialsIfPresent", True), True):
        return "", ""
    user_env = str(get(values, "registry.source.usernameEnv", "") or "").strip()
    pass_env = str(get(values, "registry.source.passwordEnv", "") or "").strip()
    if not user_env or not pass_env:
        return "", ""
    user = os.environ.get(user_env, "")
    password = os.environ.get(pass_env, "")
    if user and password:
        return user, password
    return "", ""


def build_skopeo_command(values: dict[str, Any], spec: dict[str, Any], item: dict[str, Any], timeout: int) -> tuple[list[str], list[str]]:
    dest_user, dest_password, fetched_secrets = destination_registry_credentials(values, spec, timeout)
    src_user, src_password = source_credentials(values)
    os_name = str(get(values, "images.architecture.os", "linux") or "linux")
    arch = str(get(values, "images.architecture.arch", "amd64") or "amd64")
    tls_verify = "true" if as_bool(get(values, "registry.destination.tlsVerify", False), False) else "false"
    argv = [
        spec["skopeo"],
        f"--override-os={os_name}",
        f"--override-arch={arch}",
        "copy",
        docker_ref(item["source"]),
        docker_ref(item["destination"]),
        f"--dest-tls-verify={tls_verify}",
    ]
    secrets = collect_secret_values(values) + fetched_secrets
    if not destination_no_auth(values):
        argv.append(f"--dest-creds={dest_user}:{dest_password}")
    if src_user and src_password:
        argv.append(f"--src-creds={src_user}:{src_password}")
        secrets.extend([src_user, src_password])
    source_raw = get(values, "registry.source", {}) or {}
    if isinstance(source_raw, dict) and "tlsVerify" in source_raw:
        src_tls_verify = "true" if as_bool(source_raw.get("tlsVerify"), True) else "false"
        argv.append(f"--src-tls-verify={src_tls_verify}")
    if image_sync_remote_enabled(values):
        argv = remote_command(values, argv)
    return argv, secrets


def sync_failure_hint(values: dict[str, Any], spec: dict[str, Any], combined: str) -> str:
    if any(hint in combined for hint in AUTH_FAILURE_HINTS):
        if "at destination" in combined:
            if destination_no_auth(values):
                return "目标 registry 返回认证失败；当前配置 noAuth=true，请确认目标 11443 仓库是否真的无需认证；默认应关闭 noAuth 并启用 fromGlobalSecret 或 registry env"
            if destination_from_global_secret_enabled(values):
                return "目标 registry 认证失败，请检查当前 Global 集群 cpaas-system/registry-admin Secret 是否有效，且 automation 项目可写"
            dest_user_env = spec["destinationUserEnv"]
            dest_pass_env = spec["destinationPasswordEnv"]
            return f"目标 registry 认证失败，请检查 {dest_user_env}/{dest_pass_env} 是否来自 Global 集群 registry-admin secret，且 automation 项目可写"
        source_user_env = str(get(values, "registry.source.usernameEnv", "") or "")
        source_pass_env = str(get(values, "registry.source.passwordEnv", "") or "")
        if source_user_env and source_pass_env and as_bool(get(values, "registry.source.useCredentialsIfPresent", False), False):
            return f"源仓库可能需要认证，请 export {source_user_env} 和 {source_pass_env} 后重试"
        return "源仓库可能需要认证；如当前源仓库确实要求认证，请在 values 中配置 registry.source.usernameEnv/passwordEnv 并启用 useCredentialsIfPresent"
    if any(hint in combined for hint in TLS_FAILURE_HINTS):
        return "源仓库出现 TLS/x509 证书错误；确认后在 values 中显式设置 registry.source.tlsVerify=false 再重试"
    if any(hint in combined for hint in TRANSIENT_COPY_FAILURE_HINTS):
        return "镜像同步遇到临时网络异常，工具已按 images.sync.maxAttempts 重试；如仍失败，可稍后重跑 sync-images/all-with-retry"
    return ""


def sync_images(values: dict[str, Any], spec: dict[str, Any], timeout: int) -> dict[str, Any]:
    if not as_bool(get(values, "images.sync.enabled", True), True):
        return {"status": "skipped", "summary": "images.sync.enabled=false，跳过镜像同步", "items": []}
    items = []
    all_success = True
    max_attempts = max(1, as_int(get(values, "images.sync.maxAttempts", 3), 3))
    for item in spec["imagePlan"]:
        attempts: list[dict[str, Any]] = []
        status = "failed"
        hint = ""
        argv: list[str] = []
        secrets: list[str] = []
        result = None
        for attempt in range(1, max_attempts + 1):
            argv, secrets = build_skopeo_command(values, spec, item, timeout)
            result = run_command(argv, timeout=timeout, secrets=secrets)
            combined = f"{result.stdout}\n{result.stderr}".lower()
            hint = sync_failure_hint(values, spec, combined) if result.returncode != 0 else ""
            attempts.append({"attempt": attempt, "status": "success" if result.returncode == 0 else "failed", "result": command_summary(result, secrets=secrets)})
            if result.returncode == 0:
                status = "success"
                break
            if attempt >= max_attempts or not any(transient in combined for transient in TRANSIENT_COPY_FAILURE_HINTS):
                break
        if status != "success" and item["required"]:
            all_success = False
        items.append(
            {
                "name": item["name"],
                "source": item["source"],
                "destination": item["destination"],
                "status": status,
                "required": item["required"],
                "hint": hint,
                "command": command_text(argv, secrets),
                "attempts": attempts,
                "result": command_summary(result, secrets=secrets) if result else {},
            }
        )
        if status != "success" and item["required"]:
            break
    payload = {"status": "success" if all_success else "failed", "items": items}
    images_file = spec["outputs"]["imagesFile"]
    write_text_0600(images_file, json_dumps(redact_obj(payload, collect_secret_values(values))) + "\n")
    return payload


def env_line_value(value: Any) -> str:
    text = "" if value is None else str(value)
    if "\n" in text or "\r" in text:
        raise ValueError("env 文件变量值不能包含换行")
    return text


def add_env(env: dict[str, str], key: str, value: Any, include_empty: bool = False) -> None:
    if not key:
        return
    text = env_line_value(value)
    if text or include_empty:
        env[key] = text


def bearer_value(value: str) -> str:
    text = value.strip()
    if text.lower().startswith("bearer "):
        return text
    return f"Bearer {text}"


def extract_generated_token(payload: Any) -> str:
    if isinstance(payload, str):
        return payload.strip()
    if not isinstance(payload, dict):
        return ""
    for key in ("token", "accessToken", "access_token", "value"):
        value = payload.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    for key in ("data", "result", "status"):
        value = payload.get(key)
        token = extract_generated_token(value)
        if token:
            return token
    return ""


def generate_platform_token(values: dict[str, Any], spec: dict[str, Any]) -> str:
    token_generate = spec.get("tokenGenerate") or {}
    if not as_bool(token_generate.get("enabled", False), False):
        return ""
    authorization_env = str(token_generate.get("authorizationEnv") or "").strip()
    id_token_env = str(token_generate.get("idTokenEnv") or "").strip()
    authorization = env_value(authorization_env) if authorization_env else bearer_value(env_value(id_token_env))
    expiration_epoch = as_int(token_generate.get("expirationEpoch", 0), 0)
    if not expiration_epoch:
        expiration_epoch = int(time.time()) + as_int(token_generate.get("expirationSeconds", 604800), 604800)
    return request_platform_token(
        spec["platformUrl"],
        authorization,
        str(token_generate.get("description") or "ares-api-test"),
        expiration_epoch,
        insecure_skip_tls_verify=as_bool(get(values, "platform.insecureSkipTlsVerify", False), False),
        timeout=as_int(get(values, "run.timeoutSeconds", 1200), 1200),
    )


def platform_auth_env(values: dict[str, Any], spec: dict[str, Any]) -> dict[str, str]:
    output: dict[str, str] = {}
    output["USERNAME"] = env_value(spec["usernameEnv"])
    output["PASSWORD"] = env_value(spec["passwordEnv"])
    if spec["tokenEnv"] and os.environ.get(spec["tokenEnv"]):
        output["TOKEN"] = env_value(spec["tokenEnv"])
    elif spec.get("tokenFile"):
        output["TOKEN"] = read_token_env_file(str(spec["tokenFile"]), str(spec.get("tokenFileEnvName") or spec["tokenEnv"] or "ACP_PLATFORM_TOKEN"))
    else:
        output["TOKEN"] = generate_platform_token(values, spec)
    if not output["TOKEN"]:
        raise ValueError("TOKEN 必填：请设置 platform.tokenEnv 对应环境变量、platform.tokenFile，或启用 platform.tokenGenerate")
    return output


def image_env(values: dict[str, Any], spec: dict[str, Any]) -> dict[str, str]:
    output: dict[str, str] = {}
    for item in spec["imagePlan"]:
        env_name_value = item.get("envName") or ""
        if env_name_value:
            output[env_name_value] = item["destination"]
    return output


def extra_env(values: dict[str, Any]) -> dict[str, str]:
    output: dict[str, str] = {}
    raw = get(values, "test.extraEnv", {}) or {}
    if not isinstance(raw, dict):
        raise ValueError("test.extraEnv 必须是 object")
    for key, value in raw.items():
        key_text = str(key).strip()
        if not re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", key_text):
            raise ValueError(f"test.extraEnv 包含非法环境变量名：{key_text}")
        output[key_text] = env_line_value(value)
    raw_from_env = get(values, "test.extraEnvFromEnv", {}) or {}
    if not isinstance(raw_from_env, dict):
        raise ValueError("test.extraEnvFromEnv 必须是 object")
    for key, source_name in raw_from_env.items():
        key_text = str(key).strip()
        if not re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", key_text):
            raise ValueError(f"test.extraEnvFromEnv 包含非法环境变量名：{key_text}")
        source_env = env_name(f"test.extraEnvFromEnv.{key_text}", source_name)
        output[key_text] = env_value(source_env)
    return output


def build_ares_env(values: dict[str, Any], spec: dict[str, Any]) -> dict[str, str]:
    env: dict[str, str] = {}
    env["API_URL"] = spec["platformUrl"]
    env.update(platform_auth_env(values, spec))
    env["REGION_NAME"] = spec["regionName"]
    add_env(env, "CASE_TYPE", get(values, "test.caseType", "smoke"), include_empty=True)
    add_env(env, "TESTCASES", get(values, "test.testcases", ""))
    add_env(env, "PY_KEY_EXPRESSION", get(values, "test.pyKeyExpression", ""))
    add_env(env, "PY_IGNORE", get(values, "test.pyIgnore", ""))
    add_env(env, "PY_IGNORE_GLOB", get(values, "test.pyIgnoreGlob", ""))
    env["RESOURCE_PREFIX"] = spec["resourcePrefix"]
    env["WORKER_NUM"] = str(spec["workerNum"])
    env["CLEAR_PROJECT"] = "true" if as_bool(get(values, "test.clearProject", False), False) else "false"
    env["VM_IPS"] = ",".join(spec["vmIps"])
    env["VM_USERNAME"] = spec["nodeUsername"]
    env["VM_PORT"] = str(spec["nodePort"])
    if spec["nodePasswordEnv"]:
        env["VM_PASSWORD"] = env_value(spec["nodePasswordEnv"])
    elif spec["keyFile"]:
        env["VM_KEY"] = spec["keyMountPath"]
    env.update(image_env(values, spec))
    env.update(extra_env(values))
    return env


def single_quote_env_value(value: str) -> str:
    return "'" + value.replace("'", "'\"'\"'") + "'"


def render_env_content(env: dict[str, str], secrets: list[str], redacted: bool) -> str:
    lines: list[str] = []
    for key in sorted(env):
        value = env[key]
        if redacted and (is_sensitive_env_key(key) or value in secrets):
            shown = REDACTED if value else ""
        elif redacted:
            shown = redact_text(value, secrets)
        else:
            shown = value
        lines.append(f"{key}={single_quote_env_value(shown)}")
    return "\n".join(lines) + "\n"


def render_env_files(values: dict[str, Any], spec: dict[str, Any], print_redacted: bool, env_overrides: dict[str, str] | None = None) -> dict[str, Any]:
    env = build_ares_env(values, spec)
    if env_overrides:
        env.update({key: env_line_value(value) for key, value in env_overrides.items()})
    secrets = collect_secret_values(values)
    env_file = spec["outputs"]["envFile"]
    redacted_env_file = spec["outputs"]["redactedEnvFile"]
    write_text_0600(env_file, render_env_content(env, secrets, redacted=False))
    write_text_0600(redacted_env_file, render_env_content(env, secrets, redacted=True))
    if print_redacted:
        print(redacted_env_file.read_text(encoding="utf-8"), end="")
    return {
        "envFile": str(env_file),
        "redactedEnvFile": str(redacted_env_file),
        "keys": sorted(env.keys()),
        "overrides": sorted((env_overrides or {}).keys()),
    }


def load_tool_state(spec: dict[str, Any]) -> dict[str, Any]:
    return load_state(
        spec["outputs"]["stateFile"],
        {"schemaVersion": "acp-deploy-state/v1", "tool": "acp-test", "runName": spec["runName"], "stages": {}, "events": []},
    )


def save_tool_state(spec: dict[str, Any], state: dict[str, Any], secrets: list[str]) -> None:
    save_state(spec["outputs"]["stateFile"], state, secrets)


def timestamp_suffix() -> str:
    return datetime.utcnow().strftime("%Y-%m-%d_%H-%M-%S")


def container_name(
    values: dict[str, Any],
    spec: dict[str, Any],
    state: dict[str, Any] | None = None,
    create: bool = False,
    *,
    force_new: bool = False,
    suffix: str = "",
) -> str:
    configured = str(get(values, "runner.containerName", "") or "").strip()
    if configured and not force_new:
        return sanitize_name(configured, "ares")
    if state and not force_new:
        existing = str(get(state, "container.name", "") or "").strip()
        if existing:
            return existing
    if create:
        base = configured or f"ares-{spec['runName']}"
        if suffix:
            base = f"{base}-{suffix}"
        return sanitize_name(f"{base}-{timestamp_suffix()}", "ares")
    return ""


def report_dir(values: dict[str, Any], container: str) -> Path:
    configured = str(get(values, "runner.reportDir", "") or "").strip()
    if configured:
        return Path(configured).expanduser()
    root = Path(str(get(values, "runner.reportRoot", "/ares-report") or "/ares-report")).expanduser()
    return root / container


def container_exists(values: dict[str, Any], spec: dict[str, Any], name: str, timeout: int) -> bool:
    result = run_command(docker_command(values, docker_argv(values, spec, "inspect", name)), timeout=timeout, print_output=False)
    return result.returncode == 0


def volume_args(values: dict[str, Any], spec: dict[str, Any], report_path: Path) -> list[str]:
    args = ["-v", f"{report_path}:/app/report/"]
    if as_bool(get(values, "runner.chainToolVolume.enabled", False), False):
        chain_tool_dir = report_path / "chain_tool"
        if not remote_enabled(values):
            chain_tool_dir.mkdir(parents=True, exist_ok=True)
        args.extend(["-v", f"{chain_tool_dir}:/app/chain_tool/"])
    if spec["keyFile"] and not spec["nodePasswordEnv"]:
        args.extend(["-v", f"{spec['keyFile']}:{spec['keyMountPath']}:ro"])
    raw_volumes = get(values, "runner.volumes", []) or []
    if not isinstance(raw_volumes, list):
        raise ValueError("runner.volumes 必须是 list")
    for index, item in enumerate(raw_volumes):
        if isinstance(item, str):
            args.extend(["-v", item])
        elif isinstance(item, dict):
            host = str(require(item.get("host"), f"runner.volumes[{index}].host 不能为空"))
            container = str(require(item.get("container"), f"runner.volumes[{index}].container 不能为空"))
            suffix = ":ro" if as_bool(item.get("readOnly"), False) else ""
            args.extend(["-v", f"{host}:{container}{suffix}"])
        else:
            raise ValueError(f"runner.volumes[{index}] 必须是字符串或对象")
    return args


def login_container_registry(values: dict[str, Any], spec: dict[str, Any], timeout: int, secrets: list[str]) -> dict[str, Any]:
    login_enabled = as_bool(get(values, "runner.registryLogin.enabled", None), not destination_no_auth(values))
    if not login_enabled or destination_no_auth(values):
        return {"status": "skipped"}
    registry = str(get(values, "runner.registryLogin.registry", get(values, "registry.destination.address", "")) or "").strip()
    require(registry, "runner.registryLogin.registry 或 registry.destination.address 不能为空")
    if destination_from_global_secret_enabled(values):
        user, password, fetched_secrets = destination_registry_credentials(values, spec, timeout)
    else:
        user = env_value(str(get(values, "runner.registryLogin.usernameEnv", spec["destinationUserEnv"]) or spec["destinationUserEnv"]))
        password = env_value(str(get(values, "runner.registryLogin.passwordEnv", spec["destinationPasswordEnv"]) or spec["destinationPasswordEnv"]))
        fetched_secrets = [user, password]
    argv = docker_argv(values, spec, "login", registry, "-u", user, "--password-stdin")
    result = run_checked(docker_command(values, argv), timeout=timeout, input_text=password + "\n", secrets=secrets + fetched_secrets)
    return {"status": "success", "registry": registry, "result": command_summary(result, secrets=secrets + fetched_secrets)}


def docker_env_file(values: dict[str, Any], spec: dict[str, Any]) -> str:
    if remote_enabled(values):
        return str(get(values, "runner.remote.envFile", f"/tmp/acp-test/{spec['runName']}.env") or f"/tmp/acp-test/{spec['runName']}.env")
    return str(spec["outputs"]["envFile"])


def build_docker_run_command(values: dict[str, Any], spec: dict[str, Any], name: str, report_path: Path) -> list[str]:
    env_file = spec["outputs"]["envFile"]
    if not env_file.exists():
        raise FileNotFoundError(f"Ares env 文件不存在，请先执行 --step render-env：{env_file}")
    container_env_file = docker_env_file(values, spec)
    image = str(get(values, "runner.image", "") or "").strip()
    if not image:
        for item in spec["imagePlan"]:
            if item["name"] == "ares":
                image = item["destination"]
                break
    if not image:
        image = default_destination_image(values, DEFAULT_ARES_IMAGE)
    network = str(get(values, "runner.network", "host") or "host")
    argv = docker_argv(values, spec, "run", "-d", f"--name={name}", f"--network={network}")
    argv.extend(volume_args(values, spec, report_path))
    extra_args = get(values, "runner.extraDockerArgs", []) or []
    if not isinstance(extra_args, list):
        raise ValueError("runner.extraDockerArgs 必须是 list")
    argv.extend(str(item) for item in extra_args)
    argv.extend([f"--env-file={container_env_file}", image])
    return argv


def run_container(
    values: dict[str, Any],
    spec: dict[str, Any],
    state: dict[str, Any],
    timeout: int,
    *,
    env_overrides: dict[str, str] | None = None,
    name_suffix: str = "",
    force_new: bool = False,
) -> dict[str, Any]:
    if env_overrides:
        render_env_files(values, spec, False, env_overrides)
    name = container_name(values, spec, state, create=True, force_new=force_new or bool(name_suffix), suffix=name_suffix)
    report_path = report_dir(values, name)
    secrets = collect_secret_values(values)
    if remote_enabled(values):
        remote_dirs = [str(report_path)]
        if as_bool(get(values, "runner.chainToolVolume.enabled", False), False):
            remote_dirs.append(str(report_path / "chain_tool"))
        run_checked(remote_command(values, ["mkdir", "-p", *remote_dirs]), timeout=timeout, secrets=secrets, print_output=False)
        scp_to_remote(values, spec["outputs"]["envFile"], docker_env_file(values, spec), timeout, secrets)
    else:
        report_path.mkdir(parents=True, exist_ok=True)
    login_container_registry(values, spec, timeout, secrets)
    if container_exists(values, spec, name, timeout):
        if as_bool(get(values, "runner.removeExistingContainer", False), False):
            run_checked(docker_command(values, docker_argv(values, spec, "rm", "-f", name)), timeout=timeout, secrets=secrets)
        else:
            raise RuntimeError(f"容器已存在：{name}。请换 run.name/containerName，或先执行 cleanup --yes")
    argv = build_docker_run_command(values, spec, name, report_path)
    actual_argv = docker_command(values, argv)
    docker_command_file = spec["outputs"]["dockerCommandFile"]
    write_text_0600(docker_command_file, command_text(actual_argv, secrets) + "\n")
    result = run_checked(actual_argv, timeout=timeout, secrets=secrets)
    container_id = result.stdout.strip().splitlines()[-1] if result.stdout.strip() else ""
    previous_container = state.get("container")
    if previous_container:
        history = state.setdefault("containerHistory", [])
        if isinstance(history, list):
            history.append(previous_container)
    state["container"] = {
        "name": name,
        "id": container_id,
        "reportDir": str(report_path),
        "envFile": str(spec["outputs"]["envFile"]),
        "dockerCommandFile": str(docker_command_file),
        "startedAt": now_iso(),
        "envOverrideKeys": sorted((env_overrides or {}).keys()),
    }
    save_tool_state(spec, state, secrets)
    return {
        "containerName": name,
        "containerId": container_id,
        "reportDir": str(report_path),
        "dockerCommandFile": str(docker_command_file),
        "command": command_text(argv, secrets),
        "envOverrideKeys": sorted((env_overrides or {}).keys()),
    }


def inspect_container(values: dict[str, Any], spec: dict[str, Any], name: str, timeout: int) -> dict[str, Any]:
    if not name:
        return {"exists": False, "status": "missing", "summary": "state 中没有容器名称"}
    result = run_command(docker_command(values, docker_argv(values, spec, "inspect", name)), timeout=timeout, print_output=False)
    if result.returncode != 0:
        return {"exists": False, "status": "missing", "summary": result.stderr.strip() or result.stdout.strip() or f"容器不存在：{name}"}
    try:
        objects = json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        state_result = run_command(
            docker_command(values, docker_argv(values, spec, "inspect", "--format", "{{json .State}}", name)),
            timeout=timeout,
            print_output=False,
        )
        if state_result.returncode == 0:
            try:
                state = json.loads(state_result.stdout.strip())
            except json.JSONDecodeError:
                pass
            else:
                if isinstance(state, dict):
                    return {
                        "exists": True,
                        "id": "",
                        "name": name,
                        "status": state.get("Status", "unknown"),
                        "running": bool(state.get("Running", False)),
                        "exitCode": state.get("ExitCode"),
                        "error": state.get("Error", ""),
                        "oomKilled": state.get("OOMKilled", False),
                        "startedAt": state.get("StartedAt", ""),
                        "finishedAt": state.get("FinishedAt", ""),
                    }
        return {"exists": False, "status": "failed", "summary": f"docker inspect 输出不是 JSON：{exc}"}
    if not objects:
        return {"exists": False, "status": "missing", "summary": f"容器不存在：{name}"}
    obj = objects[0]
    state = obj.get("State", {}) if isinstance(obj, dict) else {}
    return {
        "exists": True,
        "id": obj.get("Id", ""),
        "name": str(obj.get("Name", "")).lstrip("/"),
        "status": state.get("Status", "unknown"),
        "running": bool(state.get("Running", False)),
        "exitCode": state.get("ExitCode"),
        "error": state.get("Error", ""),
        "oomKilled": state.get("OOMKilled", False),
        "startedAt": state.get("StartedAt", ""),
        "finishedAt": state.get("FinishedAt", ""),
    }


def report_archive_path_for_dir(report_path: Path) -> Path:
    return report_path.parent / f"{report_path.name}-allure-report.tgz"


def local_report_archive_path(spec: dict[str, Any]) -> Path:
    return spec["outputs"]["reportArchiveFile"]


def report_paths_for_dir(values: dict[str, Any], report_path: Path, timeout: int) -> dict[str, Any]:
    allure = report_path / "allure-report"
    report_archive = report_archive_path_for_dir(report_path)
    if remote_enabled(values):
        script = "\n".join(
            [
                f"test -d {shlex.quote(str(report_path))} && report_dir=1 || report_dir=0",
                f"test -d {shlex.quote(str(allure))} && allure=1 || allure=0",
                f"test -f {shlex.quote(str(report_archive))} && archive=1 || archive=0",
                'printf "%s %s %s\\n" "$report_dir" "$allure" "$archive"',
            ]
        )
        result = run_command(remote_shell_command(values, script), timeout=timeout, print_output=False)
        fields = (result.stdout or "").strip().split()
        report_dir_exists = allure_exists = archive_exists = False
        if len(fields) == 3:
            report_dir_exists, allure_exists, archive_exists = [field == "1" for field in fields]
    else:
        report_dir_exists = report_path.exists()
        allure_exists = allure.exists()
        archive_exists = report_archive.exists()
    return {
        "reportDir": str(report_path),
        "reportDirExists": report_dir_exists,
        "allureReport": str(allure),
        "allureReportExists": allure_exists,
        "reportArchive": str(report_archive),
        "reportArchiveExists": archive_exists,
    }


def report_paths(values: dict[str, Any], spec: dict[str, Any], state: dict[str, Any], container: str, timeout: int) -> dict[str, Any]:
    configured = str(get(state, "container.reportDir", "") or "").strip()
    report_path = Path(configured).expanduser() if configured else report_dir(values, container)
    return report_paths_for_dir(values, report_path, timeout)


def redacted_archive_member_data(path: Path) -> bytes:
    data = path.read_bytes()
    if path.suffix.lower() not in REPORT_TEXT_SUFFIXES:
        return data
    text = data.decode("utf-8", "replace")
    return redact_text(text).encode("utf-8")


def create_local_report_archive(report_dir: Path, archive_path: Path) -> dict[str, Any]:
    root = report_dir / "allure-report"
    if not root.is_dir():
        return {"status": "skipped", "summary": f"报告目录中未发现 allure-report：{root}"}
    archive_path.parent.mkdir(parents=True, exist_ok=True)
    archive_resolved = archive_path.resolve(strict=False)
    temp_archive = archive_path.with_name(f".{archive_path.name}.tmp-{os.getpid()}")
    count = 0
    root_resolved = root.resolve()
    try:
        with tarfile.open(temp_archive, "w:gz") as archive:
            candidates = sorted(path for path in root.rglob("*") if path.is_file() and not path.is_symlink())
            for path in candidates:
                resolved = path.resolve(strict=False)
                if path.resolve(strict=False) == archive_resolved or root_resolved not in resolved.parents:
                    continue
                data = redacted_archive_member_data(path)
                info = tarfile.TarInfo(str(path.relative_to(report_dir)))
                stat = path.stat()
                info.size = len(data)
                info.mtime = int(stat.st_mtime)
                info.mode = 0o600
                archive.addfile(info, io.BytesIO(data))
                count += 1
        temp_archive.replace(archive_path)
    finally:
        temp_archive.unlink(missing_ok=True)
    try:
        archive_path.chmod(0o600)
    except OSError:
        pass
    return {"status": "created", "path": str(archive_path), "fileCount": count, "redacted": True}


def remote_create_report_archive(values: dict[str, Any], report_dir: str, archive_path: str, timeout: int) -> dict[str, Any]:
    script = f'''
import io
import json
import os
import re
import sys
import tarfile
from pathlib import Path

REDACTED = {REDACTED!r}
TEXT_SUFFIXES = {set(REPORT_TEXT_SUFFIXES)!r}
PEM_PATTERN = re.compile({PEM_PATTERN.pattern!r}, {PEM_PATTERN.flags})
AUTH_PATTERN = re.compile({AUTH_PATTERN.pattern!r}, {AUTH_PATTERN.flags})
JSON_SECRET_PATTERN = re.compile({JSON_SECRET_PATTERN.pattern!r}, {JSON_SECRET_PATTERN.flags})
PY_SECRET_PATTERN = re.compile({PY_SECRET_PATTERN.pattern!r}, {PY_SECRET_PATTERN.flags})
ASSIGN_SECRET_PATTERN = re.compile({ASSIGN_SECRET_PATTERN.pattern!r}, {ASSIGN_SECRET_PATTERN.flags})
BEARER_PATTERN = re.compile({BEARER_PATTERN.pattern!r}, {BEARER_PATTERN.flags})
JWT_PATTERN = re.compile({JWT_PATTERN.pattern!r}, {JWT_PATTERN.flags})

def redact(text):
    output = PEM_PATTERN.sub(REDACTED, text)
    output = AUTH_PATTERN.sub(lambda match: f"{{match.group(1)}}: {{REDACTED}}", output)
    output = JSON_SECRET_PATTERN.sub(lambda match: match.group(1) + REDACTED + match.group(3), output)
    output = PY_SECRET_PATTERN.sub(lambda match: match.group(1) + REDACTED + match.group(3), output)
    output = ASSIGN_SECRET_PATTERN.sub(lambda match: match.group(1) + match.group(2) + REDACTED + (match.group(4) if match.group(2) else ""), output)
    output = BEARER_PATTERN.sub(lambda match: match.group(1) + REDACTED, output)
    return JWT_PATTERN.sub(REDACTED, output)

report_dir = Path(sys.argv[1])
root = report_dir / "allure-report"
archive_path = Path(sys.argv[2])
archive_path.parent.mkdir(parents=True, exist_ok=True)
temp_archive = archive_path.with_name(f".{archive_path.name}.tmp-{{os.getpid()}}")
root_resolved = root.resolve()
count = 0
try:
    with tarfile.open(temp_archive, "w:gz") as archive:
        for path in sorted(candidate for candidate in root.rglob("*") if candidate.is_file() and not candidate.is_symlink()):
            resolved = path.resolve(strict=False)
            if root_resolved not in resolved.parents:
                continue
            data = path.read_bytes()
            if path.suffix.lower() in TEXT_SUFFIXES:
                data = redact(data.decode("utf-8", "replace")).encode("utf-8")
            info = tarfile.TarInfo(str(path.relative_to(report_dir)))
            stat = path.stat()
            info.size = len(data)
            info.mtime = int(stat.st_mtime)
            info.mode = 0o600
            archive.addfile(info, io.BytesIO(data))
            count += 1
    temp_archive.replace(archive_path)
finally:
    temp_archive.unlink(missing_ok=True)
archive_path.chmod(0o600)
print(json.dumps({{"status": "created", "path": str(archive_path), "fileCount": count, "redacted": True}}))
'''
    result = run_checked(remote_command(values, ["python3", "-c", script, report_dir, archive_path]), timeout=timeout, secrets=collect_secret_values(values), print_output=False)
    payload = json.loads(result.stdout or "{}")
    return payload if isinstance(payload, dict) else {"status": "created", "path": archive_path, "redacted": True}


def ensure_report_archive(values: dict[str, Any], spec: dict[str, Any], reports: dict[str, Any], timeout: int) -> dict[str, Any]:
    local_archive = local_report_archive_path(spec)
    if not reports.get("reportDirExists"):
        return {"status": "skipped", "summary": "报告目录不存在"}
    if not reports.get("allureReportExists"):
        return {"status": "skipped", "summary": f"报告目录中未发现 allure-report：{reports.get('allureReport')}"}
    report_dir = str(reports.get("reportDir") or "")
    report_path = Path(report_dir)
    archive_path = report_archive_path_for_dir(report_path)
    if remote_enabled(values):
        archive = remote_create_report_archive(values, report_dir, str(archive_path), timeout)
        temp_local = local_archive.with_name(f".{local_archive.name}.tmp-{os.getpid()}")
        try:
            scp_from_remote(values, str(archive_path), temp_local, timeout, collect_secret_values(values))
            temp_local.replace(local_archive)
        finally:
            temp_local.unlink(missing_ok=True)
        archive["localPath"] = str(local_archive)
        return archive
    archive = create_local_report_archive(report_path, archive_path)
    if archive.get("status") == "created" and archive_path != local_archive:
        local_archive.parent.mkdir(parents=True, exist_ok=True)
        temp_local = local_archive.with_name(f".{local_archive.name}.tmp-{os.getpid()}")
        try:
            shutil.copy2(archive_path, temp_local)
            temp_local.replace(local_archive)
        finally:
            temp_local.unlink(missing_ok=True)
        try:
            local_archive.chmod(0o600)
        except OSError:
            pass
    if local_archive.exists():
        archive["localPath"] = str(local_archive)
    return archive


def load_json_file(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def allure_statistics(report_path: Path) -> dict[str, Any]:
    summary = load_json_file(report_path / "allure-report" / "widgets" / "summary.json")
    if isinstance(summary, dict) and isinstance(summary.get("statistic"), dict):
        return summary["statistic"]
    status_chart = load_json_file(report_path / "allure-report" / "widgets" / "status-chart.json")
    if isinstance(status_chart, dict) and isinstance(status_chart.get("statistic"), dict):
        return status_chart["statistic"]
    return {}


def label_value(labels: Any, *names: str) -> str:
    if not isinstance(labels, list):
        return ""
    wanted = set(names)
    for item in labels:
        if isinstance(item, dict) and item.get("name") in wanted:
            return str(item.get("value") or "")
    return ""


def failed_cases_from_allure(report_path: Path, limit: int = 100) -> list[dict[str, Any]]:
    candidates = list((report_path / "allure-report" / "data" / "test-cases").glob("*.json"))
    if not candidates:
        candidates = list((report_path / "allure-results").glob("*-result.json"))
    failed: list[dict[str, Any]] = []
    seen: set[str] = set()
    for path in candidates:
        data = load_json_file(path)
        if not isinstance(data, dict):
            continue
        status = str(data.get("status") or "").lower()
        if status not in {"failed", "broken"}:
            continue
        uid = str(data.get("uid") or data.get("uuid") or path.stem)
        full_name = str(data.get("fullName") or data.get("historyId") or "")
        name = str(data.get("name") or "")
        key = uid or full_name or name
        if key in seen:
            continue
        seen.add(key)
        labels = data.get("labels", [])
        failed.append(
            {
                "status": status,
                "name": name,
                "fullName": full_name,
                "suite": label_value(labels, "suite", "parentSuite"),
                "package": label_value(labels, "package"),
                "file": label_value(labels, "testClass", "host"),
            }
        )
        if len(failed) >= limit:
            break
    return failed


def pytest_key_expression(cases: list[dict[str, Any]], max_terms: int = 20) -> str:
    terms: list[str] = []
    for case in cases:
        haystack = " ".join(str(case.get(key) or "") for key in ["name", "fullName"])
        term = ""
        for match in re.findall(r"\btest_[A-Za-z0-9_]+\b", haystack):
            term = match
            break
        if not term:
            name = str(case.get("name") or "").strip()
            if name and not re.search(r"\s|[()]", name):
                term = name
        if term and term not in terms:
            terms.append(term)
        if len(terms) >= max_terms:
            break
    return " or ".join(terms)


def remote_report_details(values: dict[str, Any], report_dir: str, timeout: int) -> dict[str, Any]:
    script = r'''
import json
import sys
from pathlib import Path

report = Path(sys.argv[1])

def load(path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None

def label(labels, *names):
    if not isinstance(labels, list):
        return ""
    wanted = set(names)
    for item in labels:
        if isinstance(item, dict) and item.get("name") in wanted:
            return str(item.get("value") or "")
    return ""

summary = load(report / "allure-report" / "widgets" / "summary.json")
statistics = summary.get("statistic", {}) if isinstance(summary, dict) and isinstance(summary.get("statistic"), dict) else {}
if not statistics:
    chart = load(report / "allure-report" / "widgets" / "status-chart.json")
    statistics = chart.get("statistic", {}) if isinstance(chart, dict) and isinstance(chart.get("statistic"), dict) else {}
failed = []
seen = set()
report_cases = list((report / "allure-report" / "data" / "test-cases").glob("*.json"))
paths = report_cases or list((report / "allure-results").glob("*-result.json"))
for path in paths:
    data = load(path)
    if not isinstance(data, dict):
        continue
    status = str(data.get("status") or "").lower()
    if status not in {"failed", "broken"}:
        continue
    uid = str(data.get("uid") or data.get("uuid") or path.stem)
    name = str(data.get("name") or "")
    full_name = str(data.get("fullName") or data.get("historyId") or "")
    key = uid or full_name or name
    if key in seen:
        continue
    seen.add(key)
    labels = data.get("labels", [])
    failed.append({"status": status, "name": name, "fullName": full_name, "suite": label(labels, "suite", "parentSuite"), "package": label(labels, "package"), "file": label(labels, "testClass", "host")})
    if len(failed) >= 100:
        break
print(json.dumps({"statistics": statistics, "failedCases": failed}, ensure_ascii=False))
'''
    result = run_command(remote_command(values, ["python3", "-c", script, report_dir]), timeout=timeout, print_output=False)
    if result.returncode != 0:
        return {"statistics": {}, "failedCases": [], "error": result.stderr or result.stdout}
    data = json.loads(result.stdout or "{}")
    return data if isinstance(data, dict) else {"statistics": {}, "failedCases": []}


def report_details(values: dict[str, Any], spec: dict[str, Any], reports: dict[str, Any], timeout: int) -> dict[str, Any]:
    if not reports.get("reportDirExists"):
        return {"statistics": {}, "failedCases": []}
    report_dir = str(reports.get("reportDir") or "")
    if remote_enabled(values):
        return remote_report_details(values, report_dir, timeout)
    report_path = Path(report_dir)
    return {"statistics": allure_statistics(report_path), "failedCases": failed_cases_from_allure(report_path)}


def container_status(values: dict[str, Any], spec: dict[str, Any], state: dict[str, Any], timeout: int) -> dict[str, Any]:
    name = container_name(values, spec, state)
    inspect = inspect_container(values, spec, name, timeout)
    reports = report_paths(values, spec, state, name, timeout) if name else {}
    if inspect.get("exists"):
        status = "running" if inspect.get("running") else "exited"
    else:
        status = "missing"
    return {"status": status, "container": inspect, "reports": reports}


def docker_logs(values: dict[str, Any], spec: dict[str, Any], state: dict[str, Any], timeout: int, tail: int, follow: bool) -> dict[str, Any]:
    name = container_name(values, spec, state)
    if not name:
        raise RuntimeError("state 中没有容器名称，无法查看日志")
    argv = docker_argv(values, spec, "logs", "--tail", str(tail))
    if follow:
        argv.append("-f")
    argv.append(name)
    result = run_command(docker_command(values, argv), timeout=timeout, secrets=collect_secret_values(values))
    return {"containerName": name, "returnCode": result.returncode, "stdoutTail": tail_text(result.stdout), "stderrTail": tail_text(result.stderr)}


def wait_container(values: dict[str, Any], spec: dict[str, Any], state: dict[str, Any], wait_timeout: int, poll_interval: int, command_timeout: int) -> dict[str, Any]:
    started = time.monotonic()
    unlimited = wait_timeout <= 0
    deadline = None if unlimited else started + wait_timeout
    poll_interval = max(1, poll_interval)
    progress_interval = max(30, min(60, poll_interval))
    next_progress = started
    last_status: dict[str, Any] = {}
    last_summary = ""
    secrets = collect_secret_values(values)
    while True:
        last_status = container_status(values, spec, state, command_timeout)
        container = last_status.get("container", {}) if isinstance(last_status.get("container"), dict) else {}
        reports = last_status.get("reports", {}) if isinstance(last_status.get("reports"), dict) else {}
        summary = (
            f"status={last_status.get('status')} "
            f"container={container.get('status', 'unknown')} "
            f"exitCode={container.get('exitCode')} "
            f"reportDirExists={reports.get('reportDirExists', False)}"
        )
        now = time.monotonic()
        elapsed = int(now - started)
        wait_detail = {
            "stage": "wait",
            "observedAt": now_iso(),
            "elapsedSeconds": elapsed,
            "waitTimeoutSeconds": wait_timeout,
            "unlimited": unlimited,
            "pollIntervalSeconds": poll_interval,
            "summary": summary,
            "status": last_status.get("status"),
            "container": {
                "name": container.get("name", ""),
                "status": container.get("status", "unknown"),
                "running": container.get("running", False),
                "exitCode": container.get("exitCode"),
                "finishedAt": container.get("finishedAt", ""),
            },
            "reports": {
                "reportDir": reports.get("reportDir", ""),
                "reportDirExists": reports.get("reportDirExists", False),
                "allureReportExists": reports.get("allureReportExists", False),
            },
        }
        state["lastObservation"] = wait_detail
        save_tool_state(spec, state, secrets)
        if summary != last_summary or now >= next_progress:
            remaining = "unlimited" if unlimited else f"{max(0, int((deadline or now) - now))}s"
            print(f"等待 Ares 容器结束 elapsed={elapsed}s remaining={remaining}，{summary}", flush=True)
            last_summary = summary
            next_progress = now + progress_interval
        if last_status.get("status") in {"exited", "missing"}:
            last_status["wait"] = wait_detail
            return last_status
        if not unlimited and deadline is not None and now >= deadline:
            raise TimeoutError(f"等待 Ares 容器结束超时：{wait_timeout}s，最后状态：{summary}")
        time.sleep(poll_interval)


def report_is_complete(reports: dict[str, Any], statistics: dict[str, Any]) -> bool:
    if not reports.get("reportDirExists"):
        return False
    return bool(reports.get("allureReportExists") and statistics)


def verify_run(
    values: dict[str, Any],
    spec: dict[str, Any],
    state: dict[str, Any],
    timeout: int,
    *,
    status_payload: dict[str, Any] | None = None,
    details: dict[str, Any] | None = None,
) -> dict[str, Any]:
    status_payload = status_payload or container_status(values, spec, state, timeout)
    failures: list[str] = []
    warnings: list[str] = []
    container = status_payload.get("container", {})
    reports = status_payload.get("reports", {})
    details = details if details is not None else report_details(values, spec, reports, timeout)
    statistics = details.get("statistics", {}) if isinstance(details.get("statistics"), dict) else {}
    report_complete = report_is_complete(reports, statistics)
    if not container.get("exists"):
        failures.append(str(container.get("summary") or "容器不存在"))
    elif container.get("running"):
        failures.append("Ares 容器仍在运行")
    elif as_bool(get(values, "verify.requireSuccessExitCode", True), True) and container.get("exitCode") != 0:
        message = f"Ares 容器退出码不是 0：{container.get('exitCode')}"
        if report_complete and as_bool(get(values, "verify.acceptNonZeroExitCodeWithCompleteReport", True), True):
            warnings.append(f"{message}；报告已完整生成，继续导出报告")
        else:
            failures.append(message)
    if as_bool(get(values, "verify.requireReport", True), True):
        if not reports.get("reportDirExists"):
            failures.append(f"报告目录不存在：{reports.get('reportDir')}")
        elif not reports.get("allureReportExists"):
            failures.append("报告目录中未发现 allure-report")
        elif not statistics:
            failures.append("Allure 报告统计缺失或不可解析")
    if as_bool(get(values, "verify.requireAllurePassed", True), True) and statistics:
        failed = as_int(statistics.get("failed", 0), 0)
        broken = as_int(statistics.get("broken", 0), 0)
        if failed or broken:
            message = f"Allure 报告存在失败用例：failed={failed}, broken={broken}"
            if report_complete and as_bool(get(values, "verify.treatAllureFailuresAsReportResult", True), True):
                warnings.append(f"{message}；按报告结果记录，不触发自动重跑")
            else:
                failures.append(message)
    result_status = "success" if not failures else "failed"
    return {**status_payload, "status": result_status, "failures": failures, "warnings": warnings, "statistics": statistics, "reportComplete": report_complete, "shouldRetry": bool(failures and not report_complete)}


def report_status_for_dir(values: dict[str, Any], report_dir: str, container: dict[str, Any], timeout: int) -> dict[str, Any]:
    reports = report_paths_for_dir(values, Path(report_dir).expanduser(), timeout)
    status = "exited" if container else "unknown"
    return {"status": status, "container": container, "reports": reports}


def report_candidates_from_state(state: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    candidates: list[tuple[str, dict[str, Any]]] = []
    stages = state.get("stages", {})
    if isinstance(stages, dict):
        for stage in ["report", "verify", "wait", "status"]:
            result = get(stages, f"{stage}.result", {})
            if not isinstance(result, dict):
                continue
            reports = result.get("reports", {}) if isinstance(result.get("reports"), dict) else {}
            report_dir = str(reports.get("reportDir") or "").strip()
            if report_dir:
                container = result.get("container", {}) if isinstance(result.get("container"), dict) else {}
                candidates.append((report_dir, container))
    history = state.get("containerHistory", [])
    if isinstance(history, list):
        for item in reversed(history):
            if not isinstance(item, dict):
                continue
            report_dir = str(item.get("reportDir") or "").strip()
            if report_dir:
                candidates.append((report_dir, item))
    return candidates


def fallback_allure_report_status(values: dict[str, Any], state: dict[str, Any], timeout: int) -> dict[str, Any] | None:
    seen: set[str] = set()
    for report_dir, container in report_candidates_from_state(state):
        if report_dir in seen:
            continue
        seen.add(report_dir)
        payload = report_status_for_dir(values, report_dir, container, timeout)
        reports = payload.get("reports", {}) if isinstance(payload.get("reports"), dict) else {}
        if reports.get("allureReportExists"):
            return payload
    return None


def select_report_status(values: dict[str, Any], spec: dict[str, Any], state: dict[str, Any], timeout: int) -> dict[str, Any]:
    status_payload = container_status(values, spec, state, timeout)
    reports = status_payload.get("reports", {}) if isinstance(status_payload.get("reports"), dict) else {}
    if reports.get("allureReportExists"):
        return status_payload
    fallback = fallback_allure_report_status(values, state, timeout)
    return fallback or status_payload


def report_server_url(values: dict[str, Any], port: int) -> str:
    host = first_non_empty(get(values, "runner.reportServer.host", ""))
    if not host:
        host, _, _, _ = remote_endpoint(values)
    return f"http://{host}:{port}" if host else ""


def start_report_web_server(values: dict[str, Any], reports: dict[str, Any], run_name: str, timeout: int) -> dict[str, Any]:
    if not remote_enabled(values):
        return {"status": "skipped", "summary": "本地运行不启动远端 Allure Web 服务"}
    if not as_bool(get(values, "runner.reportServer.enabled", False), False):
        return {"status": "skipped", "summary": "runner.reportServer.enabled=false"}
    if not reports.get("allureReportExists"):
        return {"status": "skipped", "summary": "报告目录中未发现 allure-report"}
    port = as_int(get(values, "runner.reportServer.port", 8000), 8000)
    bind_address = str(get(values, "runner.reportServer.bindAddress", "127.0.0.1") or "127.0.0.1").strip()
    if bind_address not in {"127.0.0.1", "::1"}:
        raise ValueError("runner.reportServer.bindAddress 只允许回环地址")
    allure_report = str(reports.get("allureReport") or "").strip()
    url = report_server_url(values, port)
    run_name = re.sub(r"[^A-Za-z0-9_.-]+", "-", run_name.strip()) or "report"
    log_file = f"/tmp/acp-test-allure-http-{run_name}-{port}.log"
    pid_file = f"/tmp/acp-test-allure-http-{run_name}-{port}.pid"
    script = "\n".join(
        [
            "set -e",
            f"if [ -f {shlex.quote(pid_file)} ]; then old_pid=$(cat {shlex.quote(pid_file)}); if kill -0 \"$old_pid\" 2>/dev/null && ps -p \"$old_pid\" -o command= | grep -F -- 'http.server {port}' >/dev/null; then if ps -p \"$old_pid\" -o command= | grep -F -- {shlex.quote(allure_report)} >/dev/null; then echo existing \"$old_pid\"; exit 0; fi; echo \"port {port} is already used by another Allure Web server\" >&2; exit 1; fi; rm -f {shlex.quote(pid_file)}; fi",
            f"nohup python3 -m http.server {port} --bind {shlex.quote(bind_address)} --directory {shlex.quote(allure_report)} > {shlex.quote(log_file)} 2>&1 &",
            "pid=$!",
            f"echo \"$pid\" > {shlex.quote(pid_file)}",
            "sleep 1",
            f"if kill -0 \"$pid\" 2>/dev/null; then echo started \"$pid\"; else echo failed; test -f {shlex.quote(log_file)} && tail -n 20 {shlex.quote(log_file)}; exit 1; fi",
        ]
    )
    result = run_command(remote_shell_command(values, script), timeout=timeout, secrets=collect_secret_values(values), print_output=False)
    status = "success" if result.returncode == 0 else "failed"
    return {
        "status": status,
        "url": url if status == "success" else "",
        "port": port,
        "root": allure_report,
        "pidFile": pid_file,
        "logFile": log_file,
        "result": command_summary(result, secrets=collect_secret_values(values)),
    }


def report_summary(values: dict[str, Any], spec: dict[str, Any], state: dict[str, Any], timeout: int) -> dict[str, Any]:
    status_payload = select_report_status(values, spec, state, timeout)
    reports = status_payload.get("reports", {})
    report_dir = reports.get("reportDir", "")
    details = report_details(values, spec, reports, timeout)
    statistics = details.get("statistics", {}) if isinstance(details.get("statistics"), dict) else {}
    failed_cases = details.get("failedCases", []) if isinstance(details.get("failedCases"), list) else []
    archive = ensure_report_archive(values, spec, reports, timeout) if reports.get("reportDirExists") else {"status": "skipped", "summary": "报告目录不存在"}
    if archive.get("path"):
        reports["reportArchive"] = archive["path"]
    if archive.get("status") in {"created", "exists"}:
        reports["reportArchiveExists"] = True
    reports["archive"] = archive
    if archive.get("localPath"):
        reports["localReportArchive"] = archive["localPath"]
    report_dir = reports.get("reportDir", report_dir)
    report_server = start_report_web_server(values, reports, spec["runName"], timeout)
    verify = verify_run(values, spec, state, timeout, status_payload=status_payload, details=details)
    payload = {
        "status": verify.get("status") if reports.get("reportDirExists") else "missing",
        "container": status_payload.get("container", {}),
        "reports": reports,
        "statistics": statistics,
        "failedCases": failed_cases,
        "failedCaseCount": len(failed_cases),
        "failures": verify.get("failures", []),
        "warnings": verify.get("warnings", []),
        "reportComplete": verify.get("reportComplete", False),
        "reportServer": report_server,
        "hints": [
            f"Allure Web：{report_server.get('url')}" if report_server.get("url") else "Allure Web 未启动",
            f"报告包已落地：{archive.get('localPath') or archive.get('path') or '未生成'}",
        ],
    }
    write_text_0600(spec["outputs"]["summaryFile"], summary_markdown(values, spec, payload, verify))
    payload["summaryFile"] = str(spec["outputs"]["summaryFile"])
    return payload


def summary_markdown(values: dict[str, Any], spec: dict[str, Any], report: dict[str, Any], verify: dict[str, Any] | None = None) -> str:
    container = report.get("container", {}) if isinstance(report.get("container"), dict) else {}
    reports = report.get("reports", {}) if isinstance(report.get("reports"), dict) else {}
    stats = report.get("statistics", {}) if isinstance(report.get("statistics"), dict) else {}
    failed_cases = report.get("failedCases", []) if isinstance(report.get("failedCases"), list) else []
    report_server = report.get("reportServer", {}) if isinstance(report.get("reportServer"), dict) else {}
    status = (verify or {}).get("status") or report.get("status") or "unknown"
    lines = [
        f"# ACP 平台 API 自动化测试报告",
        "",
        f"- 运行名称：{spec['runName']}",
        f"- 状态：{status}",
        f"- 测试范围：CASE_TYPE={get(values, 'test.caseType', '')} TESTCASES={get(values, 'test.testcases', '')}",
        f"- 目标集群：{spec['regionName']}",
        f"- 容器：{container.get('name', '')}",
        f"- 容器状态：{container.get('status', '')} exitCode={container.get('exitCode', '')}",
        f"- 报告状态：{'已生成' if reports.get('reportArchiveExists') or reports.get('localReportArchive') else '未生成'}",
        f"- Allure Web：{report_server.get('url') or '未启动'}",
    ]
    if stats:
        lines.append(
            "- Allure 统计："
            f"total={stats.get('total', 0)}, passed={stats.get('passed', 0)}, "
            f"failed={stats.get('failed', 0)}, broken={stats.get('broken', 0)}, "
            f"skipped={stats.get('skipped', 0)}, unknown={stats.get('unknown', 0)}"
        )
    if report_server and report_server.get("status") != "success":
        lines.append(f"- Allure Web 状态：{report_server.get('status')} {report_server.get('result', {}).get('stderrTail', '')}")
    failures = (verify or {}).get("failures") or []
    if failures:
        lines.append("- 验证失败原因：" + "; ".join(str(item) for item in failures))
    warnings = (verify or {}).get("warnings") or report.get("warnings") or []
    if warnings:
        lines.append("- 验证提示：" + "; ".join(str(item) for item in warnings))
    if failed_cases:
        lines.append("")
        lines.append("## 失败用例（前 20 条）")
        for index, case in enumerate(failed_cases[:20], 1):
            name = case.get("name") or case.get("fullName") or "unknown"
            lines.append(f"{index}. [{case.get('status')}] {name}")
    return "\n".join(lines).rstrip() + "\n"


def send_api_test_summary_notification(values: dict[str, Any], spec: dict[str, Any], report: dict[str, Any], verify: dict[str, Any] | None, timeout: int) -> dict[str, Any]:
    token_env = env_name("notify.wecomTokenEnv", get(values, "notify.wecomTokenEnv", DEFAULT_WECOM_TOKEN_ENV) or DEFAULT_WECOM_TOKEN_ENV)
    content = summary_markdown(values, spec, report, verify)
    write_text_0600(spec["outputs"]["summaryFile"], content)
    payload = send_wecom_robot_if_configured(content, msgtype="markdown", token_env=token_env, timeout=timeout)
    payload["summaryFile"] = str(spec["outputs"]["summaryFile"])
    reports = report.get("reports", {}) if isinstance(report.get("reports"), dict) else {}
    if reports.get("localReportArchive"):
        payload["localReportArchive"] = reports["localReportArchive"]
    report_server = report.get("reportServer", {}) if isinstance(report.get("reportServer"), dict) else {}
    if report_server.get("url"):
        payload["reportWebUrl"] = report_server["url"]
    return payload


def notify_wecom(values: dict[str, Any], spec: dict[str, Any], state: dict[str, Any], timeout: int) -> dict[str, Any]:
    report = report_summary(values, spec, state, timeout)
    verify = {
        "status": report.get("status"),
        "failures": report.get("failures", []),
        "warnings": report.get("warnings", []),
        "reportComplete": report.get("reportComplete", False),
    }
    return send_api_test_summary_notification(values, spec, report, verify, timeout)


def rerun_failed(values: dict[str, Any], spec: dict[str, Any], state: dict[str, Any], args: argparse.Namespace) -> dict[str, Any]:
    timeout = args.timeout or as_int(get(values, "run.timeoutSeconds", 1200), 1200)
    wait_timeout = args.wait_timeout if args.wait_timeout is not None else as_int(get(values, "run.waitTimeoutSeconds", 0), 0)
    poll_interval = args.poll_interval or as_int(get(values, "run.pollIntervalSeconds", 30), 30)
    max_rounds = as_int(get(values, "retry.maxRounds", 3), 3)
    history: list[dict[str, Any]] = []
    final_verify = verify_run(values, spec, state, timeout)
    if final_verify.get("status") == "success":
        return {"status": "success", "summary": "当前结果已通过，无需重跑", "rounds": history, "verify": final_verify}
    for round_index in range(1, max_rounds + 1):
        report = report_summary(values, spec, state, timeout)
        failed_cases = report.get("failedCases", []) if isinstance(report.get("failedCases"), list) else []
        expression = pytest_key_expression(failed_cases)
        overrides = {"RESOURCE_PREFIX": f"{spec['resourcePrefix']}r{round_index}"}
        if expression and as_bool(get(values, "retry.usePyKeyExpression", True), True):
            overrides["PY_KEY_EXPRESSION"] = expression
        run_payload = run_container(values, spec, state, timeout, env_overrides=overrides, name_suffix=f"retry{round_index}", force_new=True)
        wait_payload = wait_container(values, spec, state, wait_timeout, poll_interval, timeout)
        final_verify = verify_run(values, spec, state, timeout)
        round_report = report_summary(values, spec, state, timeout)
        history.append(
            {
                "round": round_index,
                "rerunExpression": expression,
                "envOverrideKeys": sorted(overrides.keys()),
                "run": run_payload,
                "wait": wait_payload,
                "verify": final_verify,
                "failedCaseCount": round_report.get("failedCaseCount", 0),
            }
        )
        if final_verify.get("status") == "success":
            return {"status": "success", "rounds": history, "verify": final_verify}
    return {"status": "failed", "rounds": history, "verify": final_verify, "summary": f"失败用例重跑 {max_rounds} 轮后仍未通过"}


def cleanup_container(values: dict[str, Any], spec: dict[str, Any], state: dict[str, Any], timeout: int) -> dict[str, Any]:
    name = container_name(values, spec, state)
    if not name:
        return {"status": "skipped", "summary": "state 中没有容器名称"}
    secrets = collect_secret_values(values)
    result = run_command(docker_command(values, docker_argv(values, spec, "rm", "-f", name)), timeout=timeout, secrets=secrets)
    return {"status": "success" if result.returncode == 0 else "failed", "containerName": name, "result": command_summary(result, secrets=secrets)}


def write_and_print_result(values: dict[str, Any], spec: dict[str, Any], stage: str, status: str, **details: Any) -> None:
    payload = build_result("acp-test", status, stage, **details)
    secrets = collect_secret_values(values)
    write_result_file(spec["outputs"]["resultFile"], payload, secrets)
    print_result_json(payload, secrets)


def command_validate(values: dict[str, Any], spec: dict[str, Any], args: argparse.Namespace) -> dict[str, Any]:
    checks = runtime_checks(values, spec, check_skopeo=True, check_docker=True, check_platform_env=True, check_registry_env=True)
    return {"status": "success" if checks["ok"] else "failed", "checks": checks, "imagePlan": spec["imagePlan"], "outputs": {key: str(value) for key, value in spec["outputs"].items()}}


def run_stage(values: dict[str, Any], spec: dict[str, Any], args: argparse.Namespace, state: dict[str, Any], stage: str) -> tuple[str, dict[str, Any]]:
    timeout = args.timeout or as_int(get(values, "run.timeoutSeconds", 1200), 1200)
    wait_timeout = args.wait_timeout if args.wait_timeout is not None else as_int(get(values, "run.waitTimeoutSeconds", 0), 0)
    poll_interval = args.poll_interval or as_int(get(values, "run.pollIntervalSeconds", 30), 30)
    if stage == "validate":
        payload = command_validate(values, spec, args)
        return payload["status"], payload
    if stage == "sync-images":
        payload = sync_images(values, spec, timeout)
        return payload["status"], payload
    if stage == "render-env":
        payload = render_env_files(values, spec, args.print_redacted)
        return "success", payload
    if stage == "run":
        if not spec["outputs"]["envFile"].exists():
            render_env_files(values, spec, False)
        existing = str(get(state, "container.name", "") or "").strip()
        force_new = False
        if existing:
            existing_status = inspect_container(values, spec, existing, timeout)
            force_new = existing_status.get("exists") and not existing_status.get("running")
        payload = run_container(values, spec, state, timeout, force_new=force_new)
        return "success", payload
    if stage == "status":
        payload = container_status(values, spec, state, timeout)
        return "success" if payload["status"] != "missing" else "failed", payload
    if stage == "logs":
        payload = docker_logs(values, spec, state, timeout, args.tail, args.follow)
        return "success" if payload["returnCode"] == 0 else "failed", payload
    if stage == "wait":
        payload = wait_container(values, spec, state, wait_timeout, poll_interval, timeout)
        return "success" if payload.get("status") == "exited" else "failed", payload
    if stage == "verify":
        payload = verify_run(values, spec, state, timeout)
        return payload["status"], payload
    if stage == "report":
        payload = report_summary(values, spec, state, timeout)
        return "success" if payload["status"] != "missing" else "failed", payload
    if stage == "rerun-failed":
        payload = rerun_failed(values, spec, state, args)
        return payload["status"], payload
    if stage == "notify":
        payload = notify_wecom(values, spec, state, timeout)
        return payload["status"], payload
    if stage == "cleanup":
        payload = cleanup_container(values, spec, state, timeout)
        return payload["status"], payload
    raise ValueError(f"未知 step：{stage}")


def execute_single_stage(values: dict[str, Any], spec: dict[str, Any], args: argparse.Namespace, stage: str) -> int:
    ensure_yes(stage, args.yes)
    secrets = collect_secret_values(values)
    state = load_tool_state(spec)
    mark_stage_started(state, spec["outputs"]["stateFile"], stage, secrets, startedBy="acp-test")
    try:
        status, payload = run_stage(values, spec, args, state, stage)
        if status == "failed":
            mark_stage_failed(state, spec["outputs"]["stateFile"], stage, payload.get("summary") or payload.get("failures") or "阶段失败", secrets, result=payload)
        else:
            mark_stage_succeeded(state, spec["outputs"]["stateFile"], stage, secrets, result=payload)
        write_and_print_result(values, spec, stage, status, result=payload)
        return 1 if status == "failed" else 0
    except Exception as exc:
        mark_stage_failed(state, spec["outputs"]["stateFile"], stage, exc, secrets)
        write_and_print_result(values, spec, stage, "failed", error={"type": exc.__class__.__name__, "message": str(exc)})
        print(f"错误：{exc}", file=sys.stderr)
        return 1


def execute_all(values: dict[str, Any], spec: dict[str, Any], args: argparse.Namespace) -> int:
    ensure_yes("all", args.yes)
    secrets = collect_secret_values(values)
    state = load_tool_state(spec)
    stages = ["validate"]
    if as_bool(get(values, "images.sync.enabled", True), True):
        stages.append("sync-images")
    stages.extend(["render-env", "run", "wait", "verify", "report"])
    results: dict[str, Any] = {}
    for stage in stages:
        mark_stage_started(state, spec["outputs"]["stateFile"], stage, secrets, startedBy="acp-test")
        try:
            status, payload = run_stage(values, spec, args, state, stage)
            results[stage] = payload
            if status == "failed":
                mark_stage_failed(state, spec["outputs"]["stateFile"], stage, payload.get("summary") or payload.get("failures") or "阶段失败", secrets, result=payload)
                if stage == "verify":
                    mark_stage_started(state, spec["outputs"]["stateFile"], "report", secrets, startedBy="acp-test")
                    try:
                        report_status, report_payload = run_stage(values, spec, args, state, "report")
                        results["report"] = report_payload
                        if report_status == "failed":
                            mark_stage_failed(state, spec["outputs"]["stateFile"], "report", report_payload.get("summary") or "阶段失败", secrets, result=report_payload)
                        else:
                            mark_stage_succeeded(state, spec["outputs"]["stateFile"], "report", secrets, result=report_payload)
                    except Exception as exc:
                        mark_stage_failed(state, spec["outputs"]["stateFile"], "report", exc, secrets)
                        results["report"] = {"status": "failed", "error": {"type": exc.__class__.__name__, "message": str(exc)}}
                write_and_print_result(values, spec, "all", "failed", failedStage=stage, stages=results)
                return 1
            mark_stage_succeeded(state, spec["outputs"]["stateFile"], stage, secrets, result=payload)
        except Exception as exc:
            mark_stage_failed(state, spec["outputs"]["stateFile"], stage, exc, secrets)
            write_and_print_result(values, spec, "all", "failed", failedStage=stage, error={"type": exc.__class__.__name__, "message": str(exc)}, stages=results)
            print(f"错误：{exc}", file=sys.stderr)
            return 1
    append_event(state, spec["outputs"]["stateFile"], {"type": "all-completed", "stages": stages}, secrets)
    write_and_print_result(values, spec, "all", "success", stages=results)
    return 0


def execute_all_with_retry(values: dict[str, Any], spec: dict[str, Any], args: argparse.Namespace) -> int:
    ensure_yes("all-with-retry", args.yes)
    secrets = collect_secret_values(values)
    state = load_tool_state(spec)
    stages = ["validate"]
    if as_bool(get(values, "images.sync.enabled", True), True):
        stages.append("sync-images")
    stages.extend(["render-env", "run", "wait", "verify"])
    results: dict[str, Any] = {}
    final_status = "success"
    for stage in stages:
        mark_stage_started(state, spec["outputs"]["stateFile"], stage, secrets, startedBy="acp-test")
        try:
            status, payload = run_stage(values, spec, args, state, stage)
            results[stage] = payload
            if status == "failed" and stage == "verify" and as_bool(get(values, "retry.enabled", True), True):
                mark_stage_failed(state, spec["outputs"]["stateFile"], stage, payload.get("summary") or payload.get("failures") or "阶段失败", secrets, result=payload)
                if not payload.get("shouldRetry", True):
                    final_status = status
                    break
                mark_stage_started(state, spec["outputs"]["stateFile"], "rerun-failed", secrets, startedBy="acp-test")
                try:
                    retry_status, retry_payload = run_stage(values, spec, args, state, "rerun-failed")
                    results["rerun-failed"] = retry_payload
                    if retry_status == "failed":
                        mark_stage_failed(state, spec["outputs"]["stateFile"], "rerun-failed", retry_payload.get("summary") or "阶段失败", secrets, result=retry_payload)
                    else:
                        mark_stage_succeeded(state, spec["outputs"]["stateFile"], "rerun-failed", secrets, result=retry_payload)
                    final_status = retry_status
                    break
                except Exception as exc:
                    mark_stage_failed(state, spec["outputs"]["stateFile"], "rerun-failed", exc, secrets)
                    write_and_print_result(values, spec, "all-with-retry", "failed", failedStage="rerun-failed", error={"type": exc.__class__.__name__, "message": str(exc)}, stages=results)
                    print(f"错误：{exc}", file=sys.stderr)
                    return 1
            if status == "failed":
                mark_stage_failed(state, spec["outputs"]["stateFile"], stage, payload.get("summary") or payload.get("failures") or "阶段失败", secrets, result=payload)
                write_and_print_result(values, spec, "all-with-retry", "failed", failedStage=stage, stages=results)
                return 1
            mark_stage_succeeded(state, spec["outputs"]["stateFile"], stage, secrets, result=payload)
        except Exception as exc:
            mark_stage_failed(state, spec["outputs"]["stateFile"], stage, exc, secrets)
            write_and_print_result(values, spec, "all-with-retry", "failed", failedStage=stage, error={"type": exc.__class__.__name__, "message": str(exc)}, stages=results)
            print(f"错误：{exc}", file=sys.stderr)
            return 1
    mark_stage_started(state, spec["outputs"]["stateFile"], "report", secrets, startedBy="acp-test")
    try:
        report_status, report_payload = run_stage(values, spec, args, state, "report")
        results["report"] = report_payload
        if report_status == "failed":
            mark_stage_failed(state, spec["outputs"]["stateFile"], "report", report_payload.get("summary") or "阶段失败", secrets, result=report_payload)
        else:
            mark_stage_succeeded(state, spec["outputs"]["stateFile"], "report", secrets, result=report_payload)
    except Exception as exc:
        report_status = "failed"
        results["report"] = {"status": "failed", "error": {"type": exc.__class__.__name__, "message": str(exc)}}
        mark_stage_failed(state, spec["outputs"]["stateFile"], "report", exc, secrets)
    append_event(state, spec["outputs"]["stateFile"], {"type": "all-with-retry-completed", "status": final_status}, secrets)
    write_and_print_result(values, spec, "all-with-retry", final_status, stages=results)
    return 0 if final_status == "success" and report_status != "failed" else 1


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="ACP API 自动化测试工具")
    parser.add_argument("--values", help="values YAML 文件路径；默认读取 acp-test/values/values.yaml 或唯一 values-*.yaml")
    parser.add_argument(
        "--step",
        choices=["validate", "sync-images", "render-env", "run", "status", "logs", "wait", "verify", "report", "rerun-failed", "notify", "cleanup", "all", "all-with-retry"],
        default="validate",
        help="执行阶段",
    )
    parser.add_argument("--yes", action="store_true", help="允许执行有副作用的阶段")
    parser.add_argument("--timeout", type=int, default=0, help="单个命令超时时间，单位秒；默认使用 values.run.timeoutSeconds")
    parser.add_argument("--wait-timeout", type=int, default=None, help="等待测试容器完成的总超时时间，单位秒；0 表示不限制")
    parser.add_argument("--poll-interval", type=int, default=0, help="等待轮询间隔，单位秒")
    parser.add_argument("--follow", action="store_true", help="logs 阶段跟随输出 docker logs -f")
    parser.add_argument("--tail", type=int, default=200, help="logs 阶段输出尾部行数")
    parser.add_argument("--print-redacted", action="store_true", help="render-env 阶段打印脱敏 env")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    try:
        values_path = resolve_values_path(args.values)
        values = load_values(values_path)
        spec = validate_values(values)
        state = load_tool_state(spec)
        state.update({"tool": "acp-test", "runName": spec["runName"], "valuesFile": str(values_path), "updatedAt": now_iso()})
        save_tool_state(spec, state, collect_secret_values(values))
        if args.step == "all":
            return execute_all(values, spec, args)
        if args.step == "all-with-retry":
            return execute_all_with_retry(values, spec, args)
        return execute_single_stage(values, spec, args, args.step)
    except Exception as exc:
        run_name = "api-test"
        try:
            run_name = sanitize_name(str(get(values, "run.name", "api-test") or "api-test"))  # type: ignore[name-defined]
            result_file = result_file_from_values(values, run_name)  # type: ignore[name-defined]
            secrets = collect_secret_values(values)  # type: ignore[name-defined]
        except Exception:
            result_file = BASE_DIR / "state" / "api-test-result.json"
            secrets = []
        payload = build_result("acp-test", "failed", args.step, error={"type": exc.__class__.__name__, "message": str(exc)})
        write_result_file(result_file, payload, secrets)
        print(f"错误：{exc}", file=sys.stderr)
        print_result_json(payload, secrets)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
