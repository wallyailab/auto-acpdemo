#!/usr/bin/env python3
"""生成并创建 ACP Workload/Region 业务集群。"""

from __future__ import annotations

import argparse
import base64
import json
import re
import shlex
import subprocess
import sys
import time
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

from acp_deploy_common.ac_cli import DEFAULT_AC_SESSION, DEFAULT_REMOTE_AC_PATH, ac_apply_shell, ac_config_sync_shell, ac_get_json_shell  # noqa: E402
from acp_deploy_common.process import run_command as run_streaming_command  # noqa: E402
from acp_deploy_common.result import build_result, write_result_file  # noqa: E402
from acp_deploy_common.state import load_state, mark_stage_failed, mark_stage_started, mark_stage_succeeded, save_state, update_stage  # noqa: E402
from acp_deploy_common.verify import failure_message as common_failure_message  # noqa: E402

VALUES_DIR = BASE_DIR / "values"
DEFAULT_VALUES_FILE = VALUES_DIR / "values.yaml"
FALLBACK_VALUES_FILE = VALUES_DIR / "workload-cluster-values.template.yaml"
SENSITIVE_KEYS = {"password", "privateKey", "registryPassword", "registryUsername"}
READY_PHASES = {"ready", "running", "provisioned", "provisionedready", "completed", "available"}
DEFAULT_REGISTRY_SECRET_NAMESPACE = "cpaas-system"
DEFAULT_REGISTRY_SECRET_NAME = "registry-admin"


def now_iso() -> str:
    return datetime.utcnow().replace(microsecond=0).isoformat() + "Z"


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


def b64_text(value: str) -> str:
    return base64.b64encode(value.encode("utf-8")).decode("ascii")


def b64_file(path: str) -> str:
    return base64.b64encode(Path(path).expanduser().read_bytes()).decode("ascii")


def json_dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, indent=2)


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
        raise ValueError(f"YAML 顶层必须是对象：{path}")
    return data


def dump_manifest(resources: list[dict[str, Any]]) -> str:
    return yaml.safe_dump_all(resources, allow_unicode=True, sort_keys=False, explicit_start=True)


def redact(value: Any) -> Any:
    if isinstance(value, dict):
        output: dict[str, Any] = {}
        for key, item in value.items():
            if key in SENSITIVE_KEYS and item:
                output[key] = "***REDACTED***"
            else:
                output[key] = redact(item)
        return output
    if isinstance(value, list):
        return [redact(item) for item in value]
    return value


def command_text(argv: list[str]) -> str:
    return " ".join(shlex.quote(item) for item in argv)


def validate_port(name: str, value: int) -> None:
    if value < 1 or value > 65535:
        raise ValueError(f"{name} 取值范围必须是 1-65535")


def validate_key_file(path_value: Any, name: str) -> Path:
    value = str(path_value or "").strip()
    if not value:
        raise ValueError(f"{name} 不能为空")
    path = Path(value).expanduser()
    if not path.is_file():
        raise ValueError(f"{name} 不存在：{value}")
    return path


def normalize_nodes(values: dict[str, Any], path: str, role: str) -> list[dict[str, Any]]:
    nodes = get(values, path, []) or []
    if not isinstance(nodes, list):
        raise ValueError(f"{path} 必须是列表")
    output: list[dict[str, Any]] = []
    default_port = as_int(get(values, "ssh.port", 22), 22)
    validate_port("ssh.port", default_port)
    for index, item in enumerate(nodes, start=1):
        if isinstance(item, str):
            node = {"ip": item}
        elif isinstance(item, dict):
            node = dict(item)
        else:
            raise ValueError(f"{path}[{index}] 必须是 IP 字符串或对象")
        ip = str(require(node.get("ip"), f"{path}[{index}].ip 不能为空")).strip()
        port = as_int(node.get("port", default_port), default_port)
        validate_port(f"{path}[{index}].port", port)
        output.append({"ip": ip, "port": port, "role": role})
    return output


def validate_required_token(value: str, name: str) -> str:
    token = value.strip()
    if not token:
        raise ValueError(f"{name} 不能为空")
    if not re.fullmatch(r"[A-Za-z0-9_.:+-]+", token):
        raise ValueError(f"{name} 包含不支持的字符：{token}")
    return token


def normalize_required_commands(value: Any, default: list[Any], field_name: str) -> list[dict[str, str]]:
    raw = default if value is None else value
    if isinstance(raw, str):
        raw = [raw]
    if not isinstance(raw, list):
        raise ValueError(f"{field_name} 必须是 list")
    commands: list[dict[str, str]] = []
    seen: set[str] = set()
    for item in raw:
        if isinstance(item, str):
            command = validate_required_token(item, f"{field_name}.command")
            package = command
        elif isinstance(item, dict):
            command = validate_required_token(str(item.get("command") or ""), f"{field_name}.command")
            package = validate_required_token(str(item.get("package") or command), f"{field_name}.package")
        else:
            raise ValueError(f"{field_name} 中的每一项必须是字符串或对象")
        key = f"{command}:{package}"
        if key in seen:
            continue
        seen.add(key)
        commands.append({"command": command, "package": package})
    return commands


def ensure_required_command(commands: list[dict[str, str]], command: str, package: str | None = None) -> list[dict[str, str]]:
    if not any(item["command"] == command for item in commands):
        commands.append({"command": command, "package": package or command})
    return commands


def node_preflight_enabled(values: dict[str, Any]) -> bool:
    return as_bool(get(values, "nodePreflight.enabled", True), True)


def node_preflight_required_commands(values: dict[str, Any]) -> list[dict[str, str]]:
    commands = normalize_required_commands(get(values, "nodePreflight.requiredCommands", None), ["iptables", "tar"], "nodePreflight.requiredCommands")
    ensure_required_command(commands, "iptables")
    return ensure_required_command(commands, "tar")


def validate_values(values: dict[str, Any], needs_kubectl: bool) -> dict[str, Any]:
    name = str(require(get(values, "cluster.name", ""), "cluster.name 不能为空")).strip()
    if name == "global":
        raise ValueError("业务集群名称不能是 global")
    namespace = str(get(values, "cluster.namespace", "cpaas-system") or "cpaas-system").strip()
    display_name = str(get(values, "cluster.displayName", name) or name).strip()

    network_type = str(get(values, "network.type", "kube-ovn") or "kube-ovn").strip()
    if network_type != "kube-ovn":
        raise ValueError("首版 workload-cluster 仅支持 network.type=kube-ovn")
    stack = str(get(values, "network.stack", "Ipv4") or "Ipv4").strip()
    if stack != "Ipv4":
        raise ValueError("首版 workload-cluster 仅支持 network.stack=Ipv4")
    transmit_type = str(get(values, "network.transmitType", "overlay") or "overlay").strip()
    if transmit_type != "overlay":
        raise ValueError("首版 workload-cluster 仅支持 kube-ovn overlay")

    control_planes = normalize_nodes(values, "nodes.controlPlanes", "master")
    workers = normalize_nodes(values, "nodes.workers", "node")
    if len(control_planes) not in {1, 3}:
        raise ValueError("nodes.controlPlanes 数量必须为 1 或 3")

    ssh_key_file = validate_key_file(get(values, "ssh.keyFile", "~/.ssh/id_rsa"), "ssh.keyFile")
    ssh_username = str(require(get(values, "ssh.username", "root"), "ssh.username 不能为空")).strip()

    api_port = as_int(get(values, "apiServer.port", 6443), 6443)
    validate_port("apiServer.port", api_port)
    keepalived_enabled = as_bool(get(values, "apiServer.keepalived.enabled", True), True)
    keepalived_vport = as_int(get(values, "apiServer.keepalived.vport", api_port), api_port)
    validate_port("apiServer.keepalived.vport", keepalived_vport)
    if keepalived_enabled:
        vrid = as_int(get(values, "apiServer.keepalived.vrid", 136), 136)
        ha_type = str(get(values, "apiServer.keepalived.type", "internal") or "internal")
        if vrid < 1 or vrid > 255:
            raise ValueError("apiServer.keepalived.vrid 取值范围必须是 1-255")
    else:
        vrid = as_int(get(values, "apiServer.keepalived.vrid", 0), 0)
        ha_type = str(get(values, "apiServer.keepalived.type", "external") or "external")
        if vrid < 0 or vrid > 255:
            raise ValueError("apiServer.keepalived.vrid 取值范围必须是 0-255")
    if ha_type not in {"internal", "external"}:
        raise ValueError("apiServer.keepalived.type 只能是 internal 或 external")

    if needs_kubectl and (str(get(values, "global.backend", "kubectl") or "kubectl").strip().lower() == "ac" or str(get(values, "global.applyMode", "ssh") or "ssh").strip() == "ssh"):
        validate_key_file(get(values, "global.host.keyFile", get(values, "ssh.keyFile", "")), "global.host.keyFile")
        validate_port("global.host.port", as_int(get(values, "global.host.port", 22), 22))
        require(get(values, "global.host.ip", ""), "global.host.ip 不能为空")
        require(get(values, "global.host.username", "root"), "global.host.username 不能为空")

    return {
        "name": name,
        "namespace": namespace,
        "displayName": display_name,
        "controlPlanes": control_planes,
        "workers": workers,
        "sshKeyFile": str(ssh_key_file),
        "sshUsername": ssh_username,
        "apiPort": api_port,
        "keepalivedVport": keepalived_vport,
        "vrid": vrid,
        "haType": ha_type,
    }


def registry_from_global_secret_enabled(values: dict[str, Any]) -> bool:
    return as_bool(get(values, "registry.fromGlobalSecret.enabled", False), False)


def registry_secret_key(values: dict[str, Any], field: str, default: str) -> str:
    return str(get(values, f"registry.fromGlobalSecret.{field}", default) or default).strip()


def run_secret_command(argv: list[str], timeout: int) -> subprocess.CompletedProcess[str]:
    result = run_streaming_command(argv, timeout=timeout, print_output=False, redact_capture=False).as_completed_process()
    if result.returncode != 0:
        detail = result.stderr.strip() or "命令执行失败"
        raise RuntimeError(f"命令失败：{command_text(argv)}\n{detail}")
    return result


def kubectl_get_secret_json(values: dict[str, Any], namespace: str, name: str, timeout: int) -> dict[str, Any]:
    result = run_secret_command(resource_get_command(values, namespace, "secret", name), timeout)
    data = json.loads(result.stdout)
    if not isinstance(data, dict):
        raise ValueError(f"secret/{name} 返回值不是对象")
    return data


def registry_secret_data(values: dict[str, Any], timeout: int) -> dict[str, str]:
    if registry_from_global_secret_enabled(values):
        namespace = registry_secret_key(values, "namespace", DEFAULT_REGISTRY_SECRET_NAMESPACE)
        name = registry_secret_key(values, "name", DEFAULT_REGISTRY_SECRET_NAME)
        username_key = registry_secret_key(values, "usernameKey", "username")
        password_key = registry_secret_key(values, "passwordKey", "password")
        secret = kubectl_get_secret_json(values, namespace, name, timeout)
        data = secret.get("data") or {}
        if not isinstance(data, dict):
            raise ValueError(f"secret/{name} data 不是对象")
        username = str(require(data.get(username_key), f"secret/{namespace}/{name} 缺少 data.{username_key}"))
        password = str(require(data.get(password_key), f"secret/{namespace}/{name} 缺少 data.{password_key}"))
        return {"registryUsername": username, "registryPassword": password}
    return {
        "registryPassword": b64_text(str(require(get(values, "registry.password", ""), "registry.password 不能为空"))),
        "registryUsername": b64_text(str(require(get(values, "registry.username", ""), "registry.username 不能为空"))),
    }


def registry_secret(values: dict[str, Any], spec: dict[str, Any], timeout: int) -> dict[str, Any]:
    name = spec["name"]
    return {
        "apiVersion": "v1",
        "kind": "Secret",
        "metadata": {
            "labels": {
                "cluster.x-k8s.io/cluster-name": name,
                "cpaas.io/cluster-credential": "",
            },
            "name": f"{name}-credential",
            "namespace": spec["namespace"],
        },
        "type": "Opaque",
        "data": registry_secret_data(values, timeout),
    }


def capi_cluster(values: dict[str, Any], spec: dict[str, Any]) -> dict[str, Any]:
    name = spec["name"]
    join_cidr = str(require(get(values, "network.joinCIDR", ""), "network.joinCIDR 不能为空")).strip()
    return {
        "apiVersion": "cluster.x-k8s.io/v1beta1",
        "kind": "Cluster",
        "metadata": {
            "annotations": {
                "capi.cpaas.io/tke-platform-cluster": "",
                "cpaas.io/display-name": spec["displayName"],
                "cpaas.io/network-type": "kube-ovn",
                "kube-ovn.cpaas.io/transmit-type": "overlay",
                "kube-ovn.cpaas.io/join-cidr": join_cidr,
            },
            "labels": {"capi.cpaas.io/alauda-cluster": "baremetal"},
            "name": name,
            "namespace": spec["namespace"],
        },
        "spec": {
            "controlPlaneRef": {
                "apiVersion": "infrastructure.cluster.x-k8s.io/v1beta1",
                "kind": "UserProvisionedCluster",
                "name": name,
                "namespace": spec["namespace"],
            },
            "infrastructureRef": {
                "apiVersion": "infrastructure.cluster.x-k8s.io/v1beta1",
                "kind": "UserProvisionedCluster",
                "name": name,
                "namespace": spec["namespace"],
            },
        },
    }


def machine_pool(values: dict[str, Any], spec: dict[str, Any], role: str, nodes: list[dict[str, Any]]) -> dict[str, Any] | None:
    if not nodes and role == "node":
        return None
    name = spec["name"]
    pool_name = f"{name}-pool-master" if role == "master" else f"{name}-pool-worker"
    pool: list[dict[str, Any]] = []
    for node in nodes:
        entry: dict[str, Any] = {
            "credentialRef": {"name": f"{name}-credential-node"},
            "ip": node["ip"],
            "port": node["port"],
        }
        if role == "master":
            entry["taints"] = [{"key": "node-role.kubernetes.io/control-plane", "effect": "NoSchedule"}]
        pool.append(entry)

    return {
        "apiVersion": "infrastructure.cluster.x-k8s.io/v1beta1",
        "kind": "UserProvisionedMachinePool",
        "metadata": {
            "labels": {"cluster.x-k8s.io/cluster-name": name},
            "name": pool_name,
            "namespace": spec["namespace"],
        },
        "spec": {
            "clusterName": name,
            "cri": {
                "type": "containerd",
                "version": str(require(get(values, "version.cri", ""), "version.cri 不能为空")),
            },
            "pool": pool,
            "role": role,
            "version": str(require(get(values, "version.kubernetes", ""), "version.kubernetes 不能为空")),
        },
    }


def node_credential_secret(values: dict[str, Any], spec: dict[str, Any]) -> dict[str, Any]:
    name = spec["name"]
    password = str(get(values, "ssh.password", "") or "")
    return {
        "apiVersion": "v1",
        "kind": "Secret",
        "metadata": {
            "name": f"{name}-credential-node",
            "namespace": spec["namespace"],
        },
        "type": "Opaque",
        "data": {
            "password": b64_text(password) if password else "",
            "privateKey": b64_file(spec["sshKeyFile"]),
            "username": b64_text(spec["sshUsername"]),
        },
    }


def user_provisioned_cluster(values: dict[str, Any], spec: dict[str, Any]) -> dict[str, Any]:
    name = spec["name"]
    cluster_spec: dict[str, Any] = {
        "clusterCIDR": {"cidrBlocks": [str(require(get(values, "network.podCIDR", ""), "network.podCIDR 不能为空"))]},
        "serviceCIDR": {"cidrBlocks": [str(require(get(values, "network.serviceCIDR", ""), "network.serviceCIDR 不能为空"))]},
        "controlPlaneEndpoint": {
            "host": str(require(get(values, "apiServer.endpoint", ""), "apiServer.endpoint 不能为空")),
            "port": spec["apiPort"],
        },
        "credentialRef": {"name": f"{name}-credential"},
        "dnsDomain": str(get(values, "network.dnsDomain", "cluster.local") or "cluster.local"),
        "etcd": {"local": {}},
        "hostnameAsNodeName": as_bool(get(values, "network.hostnameAsNodeName", False), False),
        "kubeProxy": {"ipvs": as_bool(get(values, "network.kubeProxy.ipvs", True), True)},
        "machinePoolRef": {"name": f"{name}-pool-master"},
        "maxNodePodNum": as_int(get(values, "network.maxPods", 110), 110),
        "networkConfig": {
            "device": str(get(values, "network.device", "") or ""),
            "stack": "Ipv4",
        },
        "networkType": "kube-ovn",
        "version": str(require(get(values, "version.kubernetes", ""), "version.kubernetes 不能为空")),
    }
    cluster_spec["ha"] = {
        "config": {
            "vip": str(require(get(values, "apiServer.keepalived.vip", get(values, "apiServer.endpoint", "")), "apiServer.keepalived.vip 不能为空")),
            "vport": spec["keepalivedVport"],
            "vrid": spec["vrid"],
        },
        "type": spec["haType"],
    }

    return {
        "apiVersion": "infrastructure.cluster.x-k8s.io/v1beta1",
        "kind": "UserProvisionedCluster",
        "metadata": {
            "annotations": {"cpaas.io/registry-address": str(require(get(values, "registry.address", ""), "registry.address 不能为空"))},
            "labels": {"cluster.x-k8s.io/cluster-name": name},
            "name": name,
            "namespace": spec["namespace"],
        },
        "spec": cluster_spec,
    }


def build_resources(values: dict[str, Any], needs_kubectl: bool = False, timeout: int = 60) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    spec = validate_values(values, needs_kubectl or registry_from_global_secret_enabled(values))
    resources: list[dict[str, Any]] = [
        registry_secret(values, spec, timeout),
        capi_cluster(values, spec),
        machine_pool(values, spec, "master", spec["controlPlanes"]),
    ]
    worker_pool = machine_pool(values, spec, "node", spec["workers"])
    if worker_pool:
        resources.append(worker_pool)
    resources.extend([node_credential_secret(values, spec), user_provisioned_cluster(values, spec)])
    return [item for item in resources if item], spec


def output_paths(values: dict[str, Any], spec: dict[str, Any]) -> tuple[Path, Path]:
    manifest = get(values, "output.manifestFile", "")
    redacted = get(values, "output.redactedManifestFile", "")
    if manifest:
        manifest_file = Path(str(manifest)).expanduser()
    else:
        manifest_file = BASE_DIR / "output" / f"{spec['name']}-manifest.yaml"
    if redacted:
        redacted_file = Path(str(redacted)).expanduser()
    else:
        redacted_file = BASE_DIR / "output" / f"{spec['name']}-manifest.redacted.yaml"
    return manifest_file, redacted_file


def state_path_from_values(values: dict[str, Any], spec: dict[str, Any], override: str = "") -> Path:
    if override:
        return Path(override).expanduser()
    configured = get(values, "output.stateFile", "")
    if configured:
        return Path(str(configured)).expanduser()
    return BASE_DIR / "state" / f"{spec['name']}-state.json"


def write_outputs(values: dict[str, Any], spec: dict[str, Any], resources: list[dict[str, Any]]) -> tuple[Path, Path]:
    manifest_file, redacted_file = output_paths(values, spec)
    manifest_file.parent.mkdir(parents=True, exist_ok=True)
    redacted_file.parent.mkdir(parents=True, exist_ok=True)
    manifest_file.write_text(dump_manifest(resources), encoding="utf-8")
    redacted_file.write_text(dump_manifest(redact(resources)), encoding="utf-8")
    try:
        manifest_file.chmod(0o600)
        redacted_file.chmod(0o600)
    except OSError:
        pass
    return manifest_file, redacted_file


def ssh_options(machine: dict[str, Any], values: dict[str, Any]) -> list[str]:
    timeout = as_int(get(values, "ssh.connectTimeout", 10), 10)
    strict_host_key_checking = str(get(values, "ssh.strictHostKeyChecking", "no") or "no")
    batch_mode = as_bool(get(values, "ssh.batchMode", True), True)
    args = [
        "-p",
        str(machine["port"]),
        "-o",
        f"ConnectTimeout={timeout}",
        "-o",
        f"StrictHostKeyChecking={'no' if strict_host_key_checking == 'accept-new' else strict_host_key_checking}",
        "-o",
        f"UserKnownHostsFile={get(values, 'ssh.knownHostsFile', '/dev/null')}",
    ]
    if batch_mode:
        args.extend(["-o", "BatchMode=yes"])
    if machine.get("keyFile"):
        args.extend(["-i", str(Path(str(machine["keyFile"])).expanduser())])
    return args


def global_host(values: dict[str, Any]) -> dict[str, Any]:
    return {
        "ip": str(require(get(values, "global.host.ip", ""), "global.host.ip 不能为空")),
        "username": str(get(values, "global.host.username", "root") or "root"),
        "port": as_int(get(values, "global.host.port", 22), 22),
        "keyFile": str(get(values, "global.host.keyFile", get(values, "ssh.keyFile", "")) or ""),
    }



def global_backend(values: dict[str, Any]) -> str:
    backend = str(get(values, "global.backend", "kubectl") or "kubectl").strip().lower()
    if backend not in {"kubectl", "ac"}:
        raise ValueError("global.backend 只能是 kubectl 或 ac")
    return backend



def ac_spec(values: dict[str, Any]) -> dict[str, str]:
    ac = get(values, "global.ac", {}) or {}
    if not isinstance(ac, dict):
        raise ValueError("global.ac 必须是 object")
    return {
        "binary": str(ac.get("binary") or ac.get("path") or get(values, "global.acPath", "") or DEFAULT_REMOTE_AC_PATH),
        "session": str(ac.get("session") or get(values, "global.acSession", "") or DEFAULT_AC_SESSION),
        "cluster": str(ac.get("cluster") or get(values, "global.acCluster", "") or "global"),
    }



def ac_ssh_command(values: dict[str, Any], remote_command: str) -> list[str]:
    machine = global_host(values)
    return ["ssh", *ssh_options(machine, values), f"{machine['username']}@{machine['ip']}", remote_command]


def ac_config_sync_enabled(values: dict[str, Any]) -> bool:
    if global_backend(values) != "ac":
        return False
    return as_bool(get(values, "global.ac.syncAfterReady", True), True)


def sync_ac_config(values: dict[str, Any], timeout: int) -> dict[str, Any]:
    ac = ac_spec(values)
    run_checked(ac_ssh_command(values, ac_config_sync_shell(ac["binary"], ac["session"], quiet=False)), timeout)
    return {"status": "success", "session": ac["session"], "syncedAt": now_iso()}


def kubectl_base_args(values: dict[str, Any]) -> list[str]:
    kubectl = str(get(values, "global.kubectl", "kubectl") or "kubectl")
    kubeconfig = str(get(values, "global.kubeconfig", "") or "")
    args = [kubectl]
    if kubeconfig:
        args.extend(["--kubeconfig", kubeconfig])
    return args


def kubectl_command(values: dict[str, Any], kubectl_args: list[str]) -> list[str]:
    mode = str(get(values, "global.applyMode", "ssh") or "ssh").strip()
    command = [*kubectl_base_args(values), *kubectl_args]
    if mode == "local":
        return command
    if mode != "ssh":
        raise ValueError("global.applyMode 只能是 ssh 或 local")
    machine = global_host(values)
    remote = command_text(command)
    return ["ssh", *ssh_options(machine, values), f"{machine['username']}@{machine['ip']}", remote]


def run_command(argv: list[str], timeout: int, input_text: str | None = None) -> subprocess.CompletedProcess[str]:
    result = run_streaming_command(argv, timeout=timeout, input_text=input_text)
    return result.as_completed_process()


def run_checked(argv: list[str], timeout: int, input_text: str | None = None) -> subprocess.CompletedProcess[str]:
    result = run_command(argv, timeout, input_text)
    if result.stdout.strip():
        print(result.stdout.strip())
    if result.returncode != 0:
        detail = result.stderr.strip() or result.stdout.strip()
        raise RuntimeError(f"命令失败：{command_text(argv)}\n{detail}")
    return result


def remote_host(machine: dict[str, Any]) -> str:
    return f"{machine['username']}@{machine['ip']}"


def ssh_command(machine: dict[str, Any], values: dict[str, Any], remote_command: str) -> list[str]:
    return ["ssh", *ssh_options(machine, values), remote_host(machine), remote_command]


def workload_node_machines(spec: dict[str, Any]) -> list[dict[str, Any]]:
    nodes: list[dict[str, Any]] = []
    seen: set[str] = set()
    for node in [*spec["controlPlanes"], *spec["workers"]]:
        ip = node["ip"]
        if ip in seen:
            continue
        seen.add(ip)
        nodes.append({**node, "username": spec["sshUsername"], "keyFile": spec["sshKeyFile"]})
    return nodes


def dependency_install_script(commands: list[dict[str, str]]) -> str:
    package_names = []
    lines = ["set -e"]
    for item in commands:
        command = item["command"]
        package = item["package"]
        package_names.append(package)
        lines.append(f"if ! command -v {shlex.quote(command)} >/dev/null 2>&1; then missing=1; fi")
    lines.extend(
        [
            "if [ \"${missing:-}\" = 1 ]; then",
            "  if command -v dnf >/dev/null 2>&1; then",
            f"    dnf install -y {' '.join(shlex.quote(name) for name in package_names)}",
            "  elif command -v yum >/dev/null 2>&1; then",
            f"    yum install -y {' '.join(shlex.quote(name) for name in package_names)}",
            "  elif command -v apt-get >/dev/null 2>&1; then",
            f"    DEBIAN_FRONTEND=noninteractive apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y {' '.join(shlex.quote(name) for name in package_names)}",
            "  elif command -v zypper >/dev/null 2>&1; then",
            f"    zypper --non-interactive install {' '.join(shlex.quote(name) for name in package_names)}",
            "  else",
            "    echo 'missing required commands and no supported package manager found' >&2",
            "    exit 127",
            "  fi",
            "fi",
        ]
    )
    for item in commands:
        command = item["command"]
        lines.append(f"command -v {shlex.quote(command)} >/dev/null 2>&1")
    return "\n".join(lines)


def print_node_preflight_plan(values: dict[str, Any], spec: dict[str, Any]) -> None:
    if not node_preflight_enabled(values):
        print("Node preflight: disabled")
        return
    commands = node_preflight_required_commands(values)
    if not commands:
        print("Node preflight: no required commands")
        return
    command_summary = ", ".join(f"{item['command']}({item['package']})" for item in commands)
    print("Node preflight: 检查/安装业务集群节点依赖命令", command_summary)
    script = dependency_install_script(commands)
    for machine in workload_node_machines(spec):
        print("    ", command_text(ssh_command(machine, values, script)))


def run_node_preflight(values: dict[str, Any], spec: dict[str, Any], timeout: int) -> dict[str, Any]:
    if not node_preflight_enabled(values):
        return {"status": "skipped", "reason": "nodePreflight.enabled=false"}
    commands = node_preflight_required_commands(values)
    if not commands:
        return {"status": "skipped", "reason": "nodePreflight.requiredCommands 为空"}
    script = dependency_install_script(commands)
    results: list[dict[str, Any]] = []
    for machine in workload_node_machines(spec):
        command_summary = ", ".join(item["command"] for item in commands)
        print(f"NODE_PREFLIGHT: {machine['ip']} role={machine['role']} commands={command_summary}")
        run_checked(ssh_command(machine, values, script), timeout)
        results.append({"ip": machine["ip"], "role": machine["role"], "commands": commands, "status": "success"})
    return {"status": "success", "nodes": results}


def resource_apply(values: dict[str, Any], manifest: str, server_dry_run: bool, timeout: int) -> None:
    if global_backend(values) == "ac":
        ac = ac_spec(values)
        run_checked(ac_ssh_command(values, ac_apply_shell(ac["binary"], ac["session"], ac["cluster"], server_dry_run)), timeout, manifest)
        return
    args = ["apply"]
    if server_dry_run:
        args.append("--dry-run=server")
    args.extend(["-f", "-"])
    run_checked(kubectl_command(values, args), timeout, manifest)


def resource_get_command(values: dict[str, Any], namespace: str, resource: str, name: str) -> list[str]:
    if global_backend(values) == "ac":
        ac = ac_spec(values)
        return ac_ssh_command(values, ac_get_json_shell(ac["binary"], ac["session"], ac["cluster"], namespace, resource, name))
    return kubectl_command(values, ["-n", namespace, "get", resource, name, "-o", "json"])


def resource_get_json(values: dict[str, Any], namespace: str, resource: str, name: str, timeout: int) -> dict[str, Any]:
    result = run_checked(resource_get_command(values, namespace, resource, name), timeout)
    data = json.loads(result.stdout)
    if not isinstance(data, dict):
        raise ValueError(f"get {resource}/{name} 返回值不是对象")
    return data


def kubectl_apply(values: dict[str, Any], manifest: str, server_dry_run: bool, timeout: int) -> None:
    resource_apply(values, manifest, server_dry_run, timeout)


def kubectl_get_json(values: dict[str, Any], namespace: str, resource: str, name: str, timeout: int) -> dict[str, Any]:
    return resource_get_json(values, namespace, resource, name, timeout)


def object_ready(obj: dict[str, Any]) -> bool:
    status = obj.get("status") or {}
    if not isinstance(status, dict):
        return False
    for condition in status.get("conditions") or []:
        if not isinstance(condition, dict):
            continue
        if str(condition.get("type") or "").lower() == "ready" and str(condition.get("status") or "").lower() == "true":
            return True
    phase = str(status.get("phase") or status.get("status") or "").replace(" ", "").lower()
    return phase in READY_PHASES


def resource_checks(spec: dict[str, Any]) -> list[tuple[str, str]]:
    name = spec["name"]
    checks = [
        ("clusters.cluster.x-k8s.io", name),
        ("userprovisionedclusters.infrastructure.cluster.x-k8s.io", name),
        ("userprovisionedmachinepools.infrastructure.cluster.x-k8s.io", f"{name}-pool-master"),
    ]
    if spec["workers"]:
        checks.append(("userprovisionedmachinepools.infrastructure.cluster.x-k8s.io", f"{name}-pool-worker"))
    return checks


def collect_resource_status(values: dict[str, Any], spec: dict[str, Any], timeout: int) -> tuple[bool, list[dict[str, Any]]]:
    namespace = spec["namespace"]
    results: list[dict[str, Any]] = []
    all_ready = True
    for resource, resource_name in resource_checks(spec):
        obj = kubectl_get_json(values, namespace, resource, resource_name, timeout)
        ready = object_ready(obj)
        if not ready:
            all_ready = False
        results.append(
            {
                "resource": resource,
                "name": resource_name,
                "ready": ready,
                "phase": get(obj, "status.phase", ""),
                "failure": common_failure_message(obj),
                "conditions": get(obj, "status.conditions", []),
            }
        )
    return all_ready, results


def verify_resources(values: dict[str, Any], spec: dict[str, Any], timeout: int, require_ready: bool) -> dict[str, Any]:
    name = spec["name"]
    namespace = spec["namespace"]
    all_ready, results = collect_resource_status(values, spec, timeout)

    summary = {"cluster": name, "namespace": namespace, "clusterReady": all_ready, "allReady": all_ready, "resources": results, "checkedAt": now_iso()}
    print("VERIFY_RESULT:")
    print(json_dumps(summary))
    if require_ready and not all_ready:
        raise RuntimeError(f"业务集群 {name} 尚未 Ready")
    return summary


def wait_cluster(
    values: dict[str, Any],
    spec: dict[str, Any],
    timeout: int,
    poll_interval: int,
    wait_timeout: int,
    state: dict[str, Any] | None = None,
    state_file: Path | None = None,
) -> dict[str, Any]:
    name = spec["name"]
    namespace = spec["namespace"]
    started = time.time()
    deadline = started + wait_timeout
    progress_interval = max(30, min(60, poll_interval))
    next_progress = started
    last_status = ""
    last_observation: dict[str, Any] = {}
    while True:
        try:
            all_ready, results = collect_resource_status(values, spec, timeout)
            last_observation = {
                "cluster": name,
                "namespace": namespace,
                "clusterReady": all_ready,
                "allReady": all_ready,
                "resources": results,
                "checkedAt": now_iso(),
            }
            if state is not None and state_file is not None:
                update_stage(state, "wait", {"lastObservation": last_observation})
                save_state(state_file, state)
            if all_ready:
                print(f"业务集群 {name} Ready，elapsed={int(time.time() - started)}s", flush=True)
                return last_observation
            status = ", ".join(f"{item['name']}={item['phase'] or item['failure'] or 'NotReady'}" for item in results)
            now = time.time()
            if status != last_status or now >= next_progress:
                remaining = max(0, int(deadline - now))
                print(f"业务集群 {name} 等待 Ready elapsed={int(now - started)}s remaining={remaining}s，{status}", flush=True)
                last_status = status
                next_progress = now + progress_interval
        except Exception as exc:
            last_observation = {"cluster": name, "namespace": namespace, "error": str(exc), "checkedAt": now_iso()}
            if state is not None and state_file is not None:
                update_stage(state, "wait", {"lastObservation": last_observation})
                save_state(state_file, state)
            now = time.time()
            remaining = max(0, int(deadline - now))
            print(f"业务集群 {name} 等待中 elapsed={int(now - started)}s remaining={remaining}s：{exc}", flush=True)
        if time.time() >= deadline:
            detail = last_status or last_observation.get("error") or "无有效观测结果"
            raise TimeoutError(f"等待业务集群 {name} Ready 超时：{detail}")
        time.sleep(poll_interval)


def print_result(
    step: str,
    dry_run: bool,
    manifest_file: Path,
    redacted_file: Path,
    state_file: Path,
    result_file: str = "",
    verify_result: dict[str, Any] | None = None,
    status: str = "success",
    error: dict[str, Any] | None = None,
) -> None:
    result = build_result(
        "workload-cluster",
        status,
        step,
        step=step,
        dryRun=dry_run,
        manifestFile=str(manifest_file),
        redactedManifestFile=str(redacted_file),
        stateFile=str(state_file),
    )
    if verify_result is not None:
        result["verify"] = verify_result
    if error is not None:
        result["error"] = error
    if result_file:
        write_result_file(result_file, result)
    print("RESULT_JSON:")
    print(json_dumps(result))


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="生成并创建 ACP Workload/Region 业务集群")
    parser.add_argument("--values", default=None, help="业务集群 values；相对路径优先在 workload-cluster/values/ 下查找")
    parser.add_argument("--step", choices=["render", "dry-run", "apply", "wait", "verify", "all"], default="render")
    parser.add_argument("--yes", action="store_true", help="允许真实执行 kubectl apply")
    parser.add_argument("--timeout", type=int, default=60, help="单次 kubectl 命令超时时间，单位秒")
    parser.add_argument("--poll-interval", type=int, default=15, help="等待业务集群 Ready 的轮询间隔，单位秒")
    parser.add_argument("--wait-timeout", type=int, default=3600, help="等待业务集群 Ready 的总超时时间，单位秒")
    parser.add_argument("--state-file", default="", help="可选：写入业务集群状态 JSON；默认使用 output.stateFile 或 workload-cluster/state/<cluster>-state.json")
    parser.add_argument("--result-file", default="", help="可选：写入 RESULT_JSON 到指定文件")
    parser.add_argument("--print-redacted", action="store_true", help="打印脱敏 manifest 到 stdout")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    state: dict[str, Any] | None = None
    state_file: Path | None = None
    manifest_file: Path | None = None
    redacted_file: Path | None = None
    current_stage = "render"
    try:
        if args.step in {"apply", "all"} and not args.yes:
            raise ValueError("apply/all 会修改 Global 集群，必须显式传 --yes")

        needs_kubectl = args.step in {"dry-run", "apply", "wait", "verify", "all"}
        values_path = resolve_values_path(args.values)
        values = load_values(values_path)
        resources, spec = build_resources(values, needs_kubectl=needs_kubectl, timeout=args.timeout)
        manifest = dump_manifest(resources)
        state_file = state_path_from_values(values, spec, args.state_file)
        state = load_state(state_file, {"schemaVersion": "acp-deploy-state/v1", "tool": "workload-cluster", "stages": {}, "events": []})
        state.update({"tool": "workload-cluster", "cluster": spec["name"], "namespace": spec["namespace"], "valuesFile": str(values_path)})

        state["status"] = "running"
        mark_stage_started(state, state_file, "render", step=args.step)
        manifest_file, redacted_file = write_outputs(values, spec, resources)
        state.update({"manifestFile": str(manifest_file), "redactedManifestFile": str(redacted_file)})
        mark_stage_succeeded(state, state_file, "render", manifestFile=str(manifest_file), redactedManifestFile=str(redacted_file))

        print("Values File:", values_path)
        print("Cluster:", spec["name"])
        print("Namespace:", spec["namespace"])
        print("Manifest File:", manifest_file)
        print("Redacted Manifest File:", redacted_file)
        print("State File:", state_file)
        if args.print_redacted or args.step == "render":
            print("REDACTED_MANIFEST:")
            print(dump_manifest(redact(resources)))

        verify_result = None
        if args.step == "render":
            print_result(args.step, True, manifest_file, redacted_file, state_file, args.result_file)
            return 0

        if args.step in {"dry-run", "all"}:
            current_stage = "dry-run"
            state["status"] = "running"
            mark_stage_started(state, state_file, current_stage)
            kubectl_apply(values, manifest, server_dry_run=True, timeout=args.timeout)
            print_node_preflight_plan(values, spec)
            mark_stage_succeeded(state, state_file, current_stage)
            if args.step == "dry-run":
                print_result(args.step, True, manifest_file, redacted_file, state_file, args.result_file)
                return 0

        if args.step in {"apply", "all"}:
            current_stage = "preflight-nodes"
            state["status"] = "running"
            mark_stage_started(state, state_file, current_stage)
            preflight_result = run_node_preflight(values, spec, args.timeout)
            mark_stage_succeeded(state, state_file, current_stage, result=preflight_result)

            current_stage = "apply"
            state["status"] = "running"
            mark_stage_started(state, state_file, current_stage)
            kubectl_apply(values, manifest, server_dry_run=False, timeout=args.timeout)
            mark_stage_succeeded(state, state_file, current_stage)

        if args.step in {"wait", "all"}:
            current_stage = "wait"
            state["status"] = "running"
            mark_stage_started(state, state_file, current_stage)
            verify_result = wait_cluster(values, spec, args.timeout, args.poll_interval, args.wait_timeout, state, state_file)
            mark_stage_succeeded(state, state_file, current_stage, result=verify_result)
            if ac_config_sync_enabled(values):
                current_stage = "ac-config-sync"
                mark_stage_started(state, state_file, current_stage)
                sync_result = sync_ac_config(values, args.timeout)
                mark_stage_succeeded(state, state_file, current_stage, result=sync_result)

        if args.step in {"verify", "all"}:
            current_stage = "verify"
            state["status"] = "running"
            mark_stage_started(state, state_file, current_stage)
            verify_result = verify_resources(values, spec, args.timeout, as_bool(get(values, "verify.requireReady", True), True))
            mark_stage_succeeded(state, state_file, current_stage, result=verify_result)

        print_result(args.step, args.step not in {"apply", "all"}, manifest_file, redacted_file, state_file, args.result_file, verify_result)
        return 0
    except Exception as exc:
        error = {"type": exc.__class__.__name__, "message": str(exc)}
        if state is not None and state_file is not None:
            try:
                mark_stage_failed(state, state_file, current_stage, exc)
            except Exception:
                pass
        if args.result_file:
            result = build_result(
                "workload-cluster",
                "failed",
                current_stage,
                step=args.step,
                stateFile=str(state_file) if state_file is not None else "",
                manifestFile=str(manifest_file) if manifest_file is not None else "",
                redactedManifestFile=str(redacted_file) if redacted_file is not None else "",
                error=error,
            )
            write_result_file(args.result_file, result)
        print(f"错误：{exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
