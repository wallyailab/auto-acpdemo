#!/usr/bin/env python3
"""受控 ACP 场景后台运行时：实例、HAVIP、Global 和 Workload。"""

from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable

import yaml

BASE_DIR = Path(__file__).resolve().parent
ACP_DIR = BASE_DIR.parent
INSTANCE_MANAGER = ACP_DIR / "instance-manager" / "ctyun_instance_manager.py"
GLOBAL_ORCHESTRATOR = ACP_DIR / "global-orchestrator" / "global_orchestrator.py"
WORKLOAD_CLUSTER = ACP_DIR / "workload-cluster" / "workload_cluster.py"
HAPROXY_RENDERER = ACP_DIR / "haproxy" / "render_haproxy_config.py"
HAPROXY_TEMPLATE = ACP_DIR / "haproxy" / "values" / "haproxy-values.template.yaml"
GLOBAL_TEMPLATE = ACP_DIR / "global-orchestrator" / "values" / "global-orchestrator-values.template.yaml"
WORKLOAD_TEMPLATE = ACP_DIR / "workload-cluster" / "values" / "workload-cluster-values.template.yaml"
DEFAULT_HAPROXY_INSTALL_COMMAND = "apt-get update && apt-get install -y haproxy"

if str(ACP_DIR) not in sys.path:
    sys.path.insert(0, str(ACP_DIR))

from acp_deploy_common.redaction import command_text, redact_obj, redact_text  # noqa: E402
from acp_deploy_common.secure_write import write_json_0600, write_text_0600, write_yaml_0600  # noqa: E402
from acp_deploy_common.timeutil import now_iso  # noqa: E402

from acp_deploy_common.scenario_policy import resolve, check_quota

SCENARIO_KEYS = {"quick-create-democluster", "quick-create-global", "quick-create-acp", "global-ha-environment", "global-ha-haproxy", "deploy-acp-with-plugins", "custom"}
PHASES = (
    "credential-preflight",
    "resolve-image",
    "create-haproxy-instance",
    "create-global-instances",
    "create-workload-instances",
    "collect-global-network",
    "collect-workload-network",
    "create-global-havip",
    "bind-global-havip",
    "verify-global-havip",
    "create-workload-havip",
    "bind-workload-havip",
    "verify-workload-havip",
    "render-haproxy-config",
    "install-haproxy",
    "render-global-values",
    "deploy-global",
    "render-workload-values",
    "create-workload-cluster",
    "collect-summary",
)
WORKLOAD_CHILD_PHASES = ("render", "dry-run", "preflight-nodes", "apply", "wait", "ac-config-sync", "verify")


def load_json(path: Path, default: Any = None) -> Any:
    try:
        with path.open("r", encoding="utf-8") as stream:
            return json.load(stream)
    except (OSError, json.JSONDecodeError):
        return default


def load_yaml(path: Path) -> dict[str, Any]:
    with path.open("r", encoding="utf-8") as stream:
        value = yaml.safe_load(stream) or {}
    if not isinstance(value, dict):
        raise ValueError(f"YAML 顶层必须是对象：{path}")
    return value


def resolve_path(value: str | Path, base: Path = ACP_DIR) -> Path:
    path = Path(str(value)).expanduser()
    if not path.is_absolute():
        path = base / path
    return path.resolve()


def save_state(path: Path, state: dict[str, Any]) -> None:
    state["updatedAt"] = now_iso()
    write_json_0600(path, redact_obj(state))


def append_event(job_dir: Path, event: dict[str, Any]) -> None:
    event_path = job_dir / "events.jsonl"
    event_path.parent.mkdir(parents=True, exist_ok=True)
    with event_path.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(redact_obj({"time": now_iso(), **event}), ensure_ascii=False) + "\n")


def phase_state(status: str = "pending", **extra: Any) -> dict[str, Any]:
    return {"status": status, **extra}


def uses_haproxy(spec: dict[str, Any]) -> bool:
    scenario_key = str(spec.get("scenarioKey") or (spec.get("scenario") or {}).get("key") or "")
    if scenario_key == "global-ha-haproxy":
        return True
    return scenario_key == "custom" and bool((spec.get("haproxy") or {}).get("enabled"))


def uses_havip(spec: dict[str, Any], name: str) -> bool:
    if uses_haproxy(spec):
        return False
    section = havip_section(spec, name)
    return str(section.get("provider") or "").strip() == "ctyun-havip"


def phase_enabled(spec: dict[str, Any], phase: str) -> bool:
    workload_enabled = bool((spec.get("workload") or {}).get("enabled", False))
    if phase in {"create-haproxy-instance", "render-haproxy-config", "install-haproxy"}:
        return uses_haproxy(spec)
    if phase in {"create-global-havip", "bind-global-havip", "verify-global-havip"}:
        return uses_havip(spec, "global")
    if phase in {"create-workload-havip", "bind-workload-havip", "verify-workload-havip"}:
        return workload_enabled and uses_havip(spec, "workload")
    if phase.startswith("collect-workload") or phase in {"create-workload-instances", "render-workload-values", "create-workload-cluster"}:
        return workload_enabled
    return True


def scenario_phase_order(spec: dict[str, Any]) -> list[str]:
    return [phase for phase in PHASES if phase_enabled(spec, phase)]


def initialize_phases(spec: dict[str, Any]) -> dict[str, dict[str, Any]]:
    stages: dict[str, dict[str, Any]] = {}
    for phase in PHASES:
        if phase_enabled(spec, phase):
            stages[phase] = phase_state()
        else:
            stages[phase] = phase_state("skipped", reason="not-applicable")
    return stages


def validate_spec(spec: dict[str, Any], run_id: str, *, submitted=False) -> dict[str, Any]:
    spec = resolve(spec, submitted=submitted)
    if spec.get("workflowKind") != "scenario-workflow":
        raise ValueError("场景 spec.workflowKind 必须是 scenario-workflow")
    acp_version = str(spec.get("acpVersion") or get_path(spec, "inputs.acpVersion", "")).strip()
    if not re.fullmatch(r"\d+\.\d+(?:\.\d+)?(?:[-+][0-9A-Za-z.-]+)?", acp_version):
        raise ValueError("场景 spec 必须包含已解析的完整 acpVersion（例如 4.4.1），不能保留占位符")
    scenario_key = str(spec.get("scenarioKey") or (spec.get("scenario") or {}).get("key") or "").strip()
    if scenario_key not in SCENARIO_KEYS:
        raise ValueError(f"不支持的场景 key：{scenario_key or '<empty>'}")
    if str(spec.get("runId") or run_id) != run_id:
        raise ValueError("场景 spec 的 runId 与 Job runId 不一致")
    groups = (spec.get("cloudInstances") or {}).get("groups") or []
    if not isinstance(groups, list) or not groups:
        raise ValueError("场景 spec.cloudInstances.groups 不能为空")
    names = {str(item.get("key") or "") for item in groups if isinstance(item, dict)}
    global_group = str(((spec.get("global") or {}).get("controlPlanes") or {}).get("fromInstanceGroup") or "")
    if not global_group or global_group not in names:
        raise ValueError("Global control-plane 必须引用 cloudInstances.groups 中的实例组")
    workload = spec.get("workload") or {}
    if workload.get("enabled"):
        workload_group = str(((workload.get("controlPlanes") or {}).get("fromInstanceGroup") or ""))
        if not workload_group or workload_group not in names:
            raise ValueError("Workload control-plane 必须引用 cloudInstances.groups 中的实例组")
        cluster_name = str(workload.get("defaultClusterName") or workload.get("clusterName") or "")
        if cluster_name == "global":
            raise ValueError("Workload 集群名称不能是 global")
    if scenario_key == "global-ha-haproxy":
        haproxy = spec.get("haproxy") or {}
        haproxy_group = str(haproxy.get("instanceGroup") or "")
        if not haproxy.get("enabled") or not haproxy_group or haproxy_group not in names:
            raise ValueError("global-ha-haproxy 必须启用 haproxy 并引用有效实例组")
        install = haproxy.get("install") or {}
        if not isinstance(install, dict):
            raise ValueError("HAProxy install 配置必须是对象")
        configured_command = str(install.get("command") or "").strip()
        if configured_command and configured_command != DEFAULT_HAPROXY_INSTALL_COMMAND:
            raise ValueError("HAProxy install.command 只能使用固定安装命令，禁止自定义 Shell 命令")
        if install.get("method") not in (None, "apt"):
            raise ValueError("HAProxy install.method 只支持 apt")
        if install.get("package") not in (None, "haproxy"):
            raise ValueError("HAProxy install.package 只支持 haproxy")
        if workload.get("enabled"):
            workload_group = str(((workload.get("controlPlanes") or {}).get("fromInstanceGroup") or ""))
            if not workload_group or workload_group not in names:
                raise ValueError("global-ha-haproxy 启用 Workload 时必须引用有效的 control-plane 实例组")
            listener = ((haproxy.get("listeners") or {}).get("workload") or {})
            workload_proxy_group = str(listener.get("addressFromInstanceGroup") or haproxy.get("workloadInstanceGroup") or "")
            if not listener.get("enabled") or not workload_proxy_group or workload_proxy_group not in names:
                raise ValueError("global-ha-haproxy 的 Workload 入口必须启用，并引用独立的 HAProxy 实例组")
            if workload_proxy_group == haproxy_group:
                raise ValueError("Workload HAProxy 必须与 Global HAProxy 使用不同实例，避免 6443 冲突")
    elif scenario_key == "custom" and uses_haproxy(spec):
        haproxy = spec.get("haproxy") or {}
        install = haproxy.get("install") or {}
        if not isinstance(install, dict):
            raise ValueError("自定义场景 HAProxy install 配置必须是对象")
        configured_command = str(install.get("command") or "").strip()
        if configured_command and configured_command != DEFAULT_HAPROXY_INSTALL_COMMAND:
            raise ValueError("HAProxy install.command 只能使用固定安装命令，禁止自定义 Shell 命令")
        if install.get("method") not in (None, "apt"):
            raise ValueError("HAProxy install.method 只支持 apt")
        if install.get("package") not in (None, "haproxy"):
            raise ValueError("HAProxy install.package 只支持 haproxy")
        haproxy_group = str(haproxy.get("instanceGroup") or "")
        if not haproxy_group or haproxy_group not in names:
            raise ValueError("自定义场景启用 HAProxy 时必须引用有效实例组")
        if workload.get("enabled"):
            listener = ((haproxy.get("listeners") or {}).get("workload") or {})
            workload_proxy_group = str(listener.get("addressFromInstanceGroup") or haproxy.get("workloadInstanceGroup") or "")
            if not listener.get("enabled") or not workload_proxy_group or workload_proxy_group not in names or workload_proxy_group == haproxy_group:
                raise ValueError("自定义场景的 Workload HAProxy 必须与 Global HAProxy 使用不同实例组")
    else:
        for name in ("global", "workload"):
            section = spec.get(name) or {}
            if name == "workload" and not workload.get("enabled"):
                continue
            if not section:
                continue
            vip = section.get("vip") if name == "global" else section.get("apiServer")
            if not isinstance(vip, dict):
                raise ValueError(f"{name} 缺少 VIP 配置")
            provider = str(vip.get("provider") or (vip.get("ha") or {}).get("provider") or "").strip()
            if provider not in {"ctyun-havip", "node-ip"}:
                raise ValueError(f"{name} 入口 provider 必须明确为 ctyun-havip 或 node-ip")
    return {**spec, "scenarioKey": scenario_key, "runId": run_id}


def set_path(data: dict[str, Any], path: str, value: Any) -> None:
    parts = path.split(".")
    current = data
    for part in parts[:-1]:
        child = current.get(part)
        if not isinstance(child, dict):
            child = {}
            current[part] = child
        current = child
    current[parts[-1]] = value


def get_path(data: dict[str, Any], path: str, default: Any = None) -> Any:
    current: Any = data
    for part in path.split("."):
        if not isinstance(current, dict) or part not in current:
            return default
        current = current[part]
    return current


def group_map(spec: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {str(item.get("key")): item for item in (spec.get("cloudInstances") or {}).get("groups", []) if isinstance(item, dict)}


def group_keys(spec: dict[str, Any], role_prefix: str) -> list[str]:
    return [key for key, item in group_map(spec).items() if str(item.get("role") or "").startswith(role_prefix)]


def run_command(command: list[str], *, cwd: Path, log_path: Path, timeout: int | None = None, cancel=None) -> int:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("a", encoding="utf-8") as log:
        log.write(f"[{now_iso()}] RUN {command_text(command)}\n")
        process = subprocess.Popen(command, start_new_session=cancel is not None, cwd=str(cwd), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace")
        assert process.stdout is not None
        import threading, signal
        finished=threading.Event()
        def guard_prefetch():
            while not finished.wait(0.25):
                if cancel.is_set():
                    try:
                        os.killpg(process.pid,signal.SIGTERM)
                        if not finished.wait(3):
                            os.killpg(process.pid,signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    return
        if cancel is not None:
            threading.Thread(target=guard_prefetch,daemon=True).start()
        try:
            for line in process.stdout:
                log.write(redact_text(line))
                log.flush()
            return_code = process.wait(timeout=timeout)
        finally:
            finished.set()
        log.write(f"[{now_iso()}] EXIT {return_code}\n")
        return return_code


def phase_context(job_dir: Path, state: dict[str, Any], name: str) -> tuple[Path, dict[str, Any]]:
    path = job_dir / "job-state.json"
    stages = state.setdefault("stages", {})
    stage = stages.setdefault(name, phase_state())
    stage.update({"status": "running", "startedAt": now_iso()})
    state["currentStage"] = name
    save_state(path, state)
    return path, stage


def finish_phase(path: Path, state: dict[str, Any], name: str, status: str, **extra: Any) -> None:
    stage = (state.setdefault("stages", {})).setdefault(name, phase_state())
    stage.update({"status": status, "finishedAt": now_iso(), **extra})
    state["currentStage"] = name
    save_state(path, state)


def instance_manager_base(spec: dict[str, Any], job_dir: Path) -> list[str]:
    cloud = spec.get("cloudInstances") or {}
    image = cloud.get("image") or {}
    image_id = str(image.get("imageID") or "").strip()
    image_name = str(image.get("imageName") or "").strip()
    if not image_id and not image_name:
        raise ValueError("resolve-image 未生成 imageID/imageName；拒绝使用实例管理器默认镜像")
    if "<" in image_id or ">" in image_id or "<" in image_name or ">" in image_name:
        raise ValueError("resolve-image 仍保留镜像占位符")
    command = [sys.executable, "-u", str(INSTANCE_MANAGER), "create"]
    for flag, key in (("--endpoint", "endpoint"), ("--region-id", "regionID"), ("--az-name", "azName"), ("--vpc-id", "vpcID"), ("--subnet-id", "subnetID")):
        value = cloud.get(key) or image.get(key)
        if value:
            command.extend([flag, str(value)])
    if image_id:
        command.extend(["--image-id", image_id])
    elif image_name:
        command.extend(["--image-name", image_name])
    command.extend(["--image-type", str(image.get("imageType", 1))])
    ssh = cloud.get("ssh") or {}
    if ssh.get("publicKeyFile"):
        command.extend(["--ssh-public-key", str(ssh["publicKeyFile"])])
    command.extend([
        "--state-file", str(job_dir / "instances-state.json"),
        "--run-id", str(spec["runId"]),
        "--scenario-key", str(spec["scenarioKey"]),
        "--no-notify", "--yes",
    ])
    return command


def image_for_group(spec: dict[str, Any], group: dict[str, Any]) -> dict[str, Any]:
    cloud = spec.get("cloudInstances") or {}
    images = cloud.get("images") or {}
    if images:
        image_key = "haproxy" if str(group.get("role") or "") == "load-balancer" else "acpNodes"
        selected = images.get(image_key) or {}
        if not isinstance(selected, dict):
            raise ValueError(f"cloudInstances.images.{image_key} 必须是对象")
        return selected
    image = cloud.get("image") or {}
    if not isinstance(image, dict):
        raise ValueError("cloudInstances.image 必须是对象")
    return image


def create_group(spec: dict[str, Any], group: dict[str, Any], job_dir: Path, log_path: Path) -> tuple[int, Path]:
    output = job_dir / f"create-{group['key']}.json"
    runtime_spec = dict(spec)
    runtime_cloud = dict(spec.get("cloudInstances") or {})
    runtime_cloud["image"] = image_for_group(spec, group)
    runtime_spec["cloudInstances"] = runtime_cloud
    command = instance_manager_base(runtime_spec, job_dir)
    resources = group.get("resources") or {}
    command.extend(["--group-key", str(group["key"]), "--name-prefix", str(group.get("namePrefix") or group["key"]), "--flavor-name", str(group.get("flavorName") or "s2.large.2"), "--count", str(group.get("count", 1)), "--boot-disk-size", str((group.get("systemDisk") or {}).get("sizeGiB", 50)), "--result-file", str(output)])
    for disk in group.get("attachDataDisks") or []:
        if isinstance(disk, dict) and disk.get("sizeGiB"):
            command.extend(["--data-disk-size", str(disk["sizeGiB"])])
            if disk.get("type"):
                command.extend(["--data-disk-type", str(disk["type"])])
    if int(group.get("count", 1)) > 1 or group.get("attachDataDisks"):
        command.append("--per-instance")
    return run_command(command, cwd=ACP_DIR, log_path=log_path), output


def tracked_instances(job_dir: Path) -> list[dict[str, Any]]:
    value = load_json(job_dir / "instances-state.json", {}) or {}
    return [item for item in value.get("instances", []) if isinstance(item, dict)]


def instances_for_groups(spec: dict[str, Any], job_dir: Path, keys: set[str]) -> list[dict[str, Any]]:
    return [item for item in tracked_instances(job_dir) if str(item.get("groupKey") or "") in keys and item.get("instanceID")]


def primary_card(instance: dict[str, Any]) -> str:
    card = str(instance.get("networkCardID") or "").strip()
    if card:
        return card
    cards = instance.get("networkCardList") or []
    if cards and isinstance(cards[0], dict):
        return str(cards[0].get("networkCardID") or cards[0].get("portID") or "").strip()
    return ""


def havip_section(spec: dict[str, Any], name: str) -> dict[str, Any]:
    if name == "global":
        return dict((spec.get("global") or {}).get("vip") or {})
    return dict(((spec.get("workload") or {}).get("apiServer") or {}).get("ha") or (((spec.get("workload") or {}).get("apiServer") or {}).get("vip") or {}))


def havip_operation(spec: dict[str, Any], name: str, job_dir: Path, log_path: Path, operation: str) -> tuple[int, Path]:
    cloud = spec.get("cloudInstances") or {}
    section = havip_section(spec, name)
    result_path = job_dir / f"{name}-havip-{operation}.json"
    command = [sys.executable, "-u", str(INSTANCE_MANAGER), "havip", operation]
    for flag, key in (("--endpoint", "endpoint"), ("--region-id", "regionID"), ("--vpc-id", "vpcID"), ("--subnet-id", "subnetID")):
        value = section.get(key) or cloud.get(key)
        if value:
            command.extend([flag, str(value)])
    command.extend(["--state-file", str(job_dir / "instances-state.json"), "--result-file", str(result_path), "--run-id", str(spec["runId"]), "--purpose", f"{spec['scenarioKey']}-{name}-vip", "--yes"])
    if operation == "create":
        if section.get("address") or section.get("ipAddress"):
            command.extend(["--ip-address", str(section.get("address") or section.get("ipAddress"))])
        command.extend(["--description", f"ACP {spec['runId']} {name} external HAVIP"])
    else:
        havip_id = str(section.get("havipID") or load_json(job_dir / f"{name}-havip-create.json", {}).get("havip", {}).get("havipID") or "")
        if not havip_id:
            raise ValueError(f"{name} HAVIP ID 尚未生成")
        command.append(havip_id)
        if operation == "bind":
            group_key = str(((spec.get("global") if name == "global" else spec.get("workload")) or {}).get("controlPlanes", {}).get("fromInstanceGroup") or "")
            for instance in instances_for_groups(spec, job_dir, {group_key}):
                card = primary_card(instance)
                if not card:
                    raise ValueError(f"实例 {instance.get('instanceID')} 缺少主网卡，拒绝绑定 HAVIP")
                command.extend(["--binding", f"{instance['instanceID']}:{card}"])
    return run_command(command, cwd=ACP_DIR, log_path=log_path), result_path


def operation_result(spec: dict[str, Any], name: str, job_dir: Path, log_path: Path, operation: str) -> Path:
    code, result_path = havip_operation(spec, name, job_dir, log_path, operation)
    if code != 0:
        raise RuntimeError(f"{name} HAVIP {operation} 失败，return code={code}")
    return result_path


def update_havip_runtime(spec: dict[str, Any], name: str, job_dir: Path, result_path: Path) -> None:
    result = load_json(result_path, {}) or {}
    havip = result.get("havip") or {}
    section = havip_section(spec, name)
    if havip.get("havipID"):
        section["havipID"] = havip["havipID"]
    if havip.get("ipv4"):
        section["address"] = havip["ipv4"]
    if name == "global":
        spec.setdefault("global", {})["vip"] = section
    else:
        spec.setdefault("workload", {}).setdefault("apiServer", {})["ha"] = section
    write_yaml_0600(job_dir / "resolved-spec.yaml", spec)


def haproxy_instance(spec: dict[str, Any], job_dir: Path, group_key: str = "") -> dict[str, Any]:
    resolved_group = group_key or str((spec.get("haproxy") or {}).get("instanceGroup") or "")
    instances = instances_for_groups(spec, job_dir, {resolved_group})
    if len(instances) != 1 or not instances[0].get("privateIP"):
        raise ValueError(f"HAProxy 实例组 {resolved_group or '<empty>'} 尚未确认，必须且只能有一台带私网 IP 的实例")
    return instances[0]


def workload_haproxy_group(spec: dict[str, Any]) -> str:
    haproxy = spec.get("haproxy") or {}
    listener = (haproxy.get("listeners") or {}).get("workload") or {}
    return str(listener.get("addressFromInstanceGroup") or haproxy.get("workloadInstanceGroup") or "")


def workload_haproxy_address(spec: dict[str, Any], job_dir: Path) -> str:
    """业务集群单独一台 HAProxy，6443 不与 Global HAProxy 共用地址。"""
    group_key = workload_haproxy_group(spec)
    if not group_key:
        raise ValueError("Workload HAProxy 实例组尚未配置")
    proxy = haproxy_instance(spec, job_dir, group_key)
    address = str(proxy.get("privateIP") or "").strip()
    global_address = str(haproxy_instance(spec, job_dir).get("privateIP") or "").strip()
    if not address or address == global_address:
        raise ValueError("Workload HAProxy 地址必须存在，且不能与 Global HAProxy 地址相同")
    return address


def render_haproxy_values(spec: dict[str, Any], job_dir: Path) -> dict[str, tuple[Path, Path]]:
    """Global 与 Workload 各渲染一份配置，分别安装到各自的 HAProxy。"""
    rendered: dict[str, tuple[Path, Path]] = {}
    global_values = load_yaml(HAPROXY_TEMPLATE)
    proxy = haproxy_instance(spec, job_dir)
    cp_group = str(((spec.get("global") or {}).get("controlPlanes") or {}).get("fromInstanceGroup") or "")
    control_planes = instances_for_groups(spec, job_dir, {cp_group})
    if len(control_planes) != 3 or any(not item.get("privateIP") for item in control_planes):
        raise ValueError("global-ha-haproxy 必须确认三台 Global control-plane 私网 IP")
    set_path(global_values, "global.listenAddress", str(proxy["privateIP"]))
    set_path(global_values, "global.controlPlanes", [str(item["privateIP"]) for item in control_planes])
    set_path(global_values, "output.configFile", str(job_dir / f"haproxy-global-{spec['runId']}.cfg"))
    global_values_path = job_dir / f"haproxy-global-values-{spec['runId']}.yaml"
    global_config_path = job_dir / f"haproxy-global-{spec['runId']}.cfg"
    write_yaml_0600(global_values_path, global_values)
    rendered["global"] = (global_values_path, global_config_path)

    if (spec.get("workload") or {}).get("enabled"):
        workload_values = load_yaml(HAPROXY_TEMPLATE)
        workload_group = str((((spec.get("workload") or {}).get("controlPlanes") or {}).get("fromInstanceGroup") or ""))
        workload_cps = instances_for_groups(spec, job_dir, {workload_group})
        if len(workload_cps) != 3 or any(not item.get("privateIP") for item in workload_cps):
            raise ValueError("global-ha-haproxy 必须确认三台 Workload control-plane 私网 IP")
        workload_address = workload_haproxy_address(spec, job_dir)
        backends = [str(item["privateIP"]) for item in workload_cps]
        set_path(workload_values, "workload.enabled", True)
        set_path(workload_values, "workload.listenAddress", workload_address)
        set_path(workload_values, "workload.controlPlanes", backends)
        set_path(workload_values, "workload.service11780Backends", backends)
        set_path(workload_values, "workload.service11781Backends", backends)
        set_path(workload_values, "output.configFile", str(job_dir / f"haproxy-workload-{spec['runId']}.cfg"))
        workload_values_path = job_dir / f"haproxy-workload-values-{spec['runId']}.yaml"
        workload_config_path = job_dir / f"haproxy-workload-{spec['runId']}.cfg"
        write_yaml_0600(workload_values_path, workload_values)
        rendered["workload"] = (workload_values_path, workload_config_path)
    return rendered


def ssh_options(spec: dict[str, Any], *, scp: bool = False) -> list[str]:
    ssh = (spec.get("cloudInstances") or {}).get("ssh") or {}
    port_flag = "-P" if scp else "-p"
    options = [
        port_flag, str(ssh.get("port") or 22),
        "-o", "ConnectTimeout=10",
        "-o", "StrictHostKeyChecking=no",
        "-o", "UserKnownHostsFile=/dev/null",
        "-o", "BatchMode=yes",
    ]
    key_file = str(ssh.get("keyFile") or "~/.ssh/id_rsa").strip()
    if key_file:
        options.extend(["-i", str(Path(key_file).expanduser())])
    return options


def install_haproxy_config(spec: dict[str, Any], job_dir: Path, config_path: Path, log_path: Path, group_key: str = "") -> dict[str, Any]:
    proxy = haproxy_instance(spec, job_dir, group_key)
    ssh = (spec.get("cloudInstances") or {}).get("ssh") or {}
    remote = f"{ssh.get('username') or 'root'}@{proxy['privateIP']}"
    remote_path = f"/tmp/haproxy.cfg.{spec['runId']}"
    if run_command(["scp", *ssh_options(spec, scp=True), str(config_path), f"{remote}:{remote_path}"], cwd=ACP_DIR, log_path=log_path) != 0:
        raise RuntimeError("上传 HAProxy 配置失败")
    # Never execute a command supplied by the scenario spec.  The spec may be
    # generated from untrusted input; keep the remote installation procedure
    # fixed even when the legacy command field is present.
    install_command = DEFAULT_HAPROXY_INSTALL_COMMAND
    remote_script = "\n".join([
        "set -e",
        install_command,
        f"haproxy -c -f {shlex.quote(remote_path)}",
        "if test -f /etc/haproxy/haproxy.cfg; then cp /etc/haproxy/haproxy.cfg /etc/haproxy/haproxy.cfg.bak.$(date +%Y%m%d%H%M%S); fi",
        f"install -m 0644 {shlex.quote(remote_path)} /etc/haproxy/haproxy.cfg",
        "systemctl enable haproxy",
        "systemctl restart haproxy",
        "systemctl is-active --quiet haproxy",
    ])
    if run_command(["ssh", *ssh_options(spec), remote, remote_script], cwd=ACP_DIR, log_path=log_path) != 0:
        raise RuntimeError("安装或配置 HAProxy 失败")
    ports = [6443, 11780, 11781] if group_key and group_key == workload_haproxy_group(spec) else [443, 6443, 11443]
    return {"host": str(proxy["privateIP"]), "configFile": str(config_path), "ports": ports}


def ensure_job_credentials(values, output):
    """Generate only when the template omits a password. Preserve it on resume."""
    import secrets
    if get_path(values, "global.admin.password", ""):
        return
    previous = load_yaml(output) if output.exists() else {}
    password = get_path(previous, "global.admin.password", "")
    if not password:
        password = "Ac9!" + secrets.token_hex(10)
    set_path(values, "global.admin.password", password)


def render_global_values(spec: dict[str, Any], job_dir: Path) -> Path:
    values = load_yaml(resolve_path((spec.get("global") or {}).get("valuesTemplate") or GLOBAL_TEMPLATE))
    instances = instances_for_groups(spec, job_dir, {str(((spec.get("global") or {}).get("controlPlanes") or {}).get("fromInstanceGroup"))})
    if not instances:
        raise ValueError("Global control-plane 实例尚未确认")
    node_values = [{"ip": str(item["privateIP"]), "role": "control-plane", "displayName": f"global-control-plane-{index}", "initialize": True} for index, item in enumerate(instances, 1)]
    global_vip = havip_section(spec, "global")
    provider = str(global_vip.get("provider") or "").strip()
    if uses_haproxy(spec):
        address = str(haproxy_instance(spec, job_dir).get("privateIP") or "").strip()
    elif provider == "node-ip":
        address = str(instances[0].get("privateIP") or "").strip()
    else:
        address = str(global_vip.get("address") or "").strip()
    if not address:
        raise ValueError("Global 入口地址尚未确认")
    set_path(values, "cluster.name", "global")
    set_path(values, "cluster.type", "global")
    set_path(values, "paths.instanceStateFile", str(job_dir / "instances-state.json"))
    set_path(values, "paths.orchestratorStateFile", str(job_dir / "global-state.json"))
    set_path(values, "paths.platformAccessFile", str(job_dir / "platform-access.txt"))
    installer = instances[0]
    if get_path(spec, "global.runtimeValues.installerHostIpFromInstanceGroup", "") == "global-registry":
        hosts = instances_for_groups(spec, job_dir, {"global-registry"})
        if len(hosts) != 1 or not hosts[0].get("privateIP"):
            raise ValueError("需要一台独立的 global-registry")
        installer = hosts[0]
    set_path(values, "installerHost.ip", installer["privateIP"])
    set_path(values, "installerHost.endpoint", f"http://{installer['privateIP']}:8080")
    set_path(values, "global.vip.address", address)
    set_path(values, "global.vip.selfVip", False)
    if uses_haproxy(spec):
        set_path(values, "global.vip.provider", "haproxy")
        set_path(values, "global.vip.externalProxy", True)
        set_path(values, "global.vip.external", True)
        set_path(values, "global.vip.thirdParty", True)
    elif provider == "node-ip":
        set_path(values, "global.vip.provider", "node-ip")
        set_path(values, "global.vip.external", False)
        set_path(values, "global.vip.thirdParty", False)
    else:
        set_path(values, "global.vip.provider", "ctyun-havip")
        set_path(values, "global.vip.havipID", global_vip.get("havipID", ""))
        set_path(values, "global.vip.external", True)
        set_path(values, "global.vip.thirdParty", True)
    set_path(values, "global.console.clusterHA", address)
    set_path(values, "global.console.platformDomain", address)
    set_path(values, "global.nodes.controlPlanes", node_values)
    global_workers = (spec.get("global") or {}).get("workers")
    if global_workers is not None:
        if not isinstance(global_workers, dict):
            raise ValueError("Global workers 配置必须是对象")
        worker_group = str(global_workers.get("fromInstanceGroup") or "")
        if not worker_group:
            raise ValueError("Global workers 配置必须包含 fromInstanceGroup")
        worker_instances = instances_for_groups(spec, job_dir, {worker_group})
        if not worker_instances:
            raise ValueError("Global worker 实例尚未确认")
        set_path(
            values,
            "global.nodes.workers",
            [{"ip": str(item["privateIP"]), "role": "worker", "displayName": f"global-worker-{index}", "initialize": True} for index, item in enumerate(worker_instances, 1)],
        )
    version = str(spec.get("acpVersion") or get_path(spec, "inputs.acpVersion", ""))
    if version.startswith("4.5."):
        mirrors = instances_for_groups(spec, job_dir, {"global-registry"})
        if (len(mirrors) != 1 or not mirrors[0].get("instanceID") or
                not mirrors[0].get("privateIP") or installer is not instances[0] or
                mirrors[0]["privateIP"] in [n["ip"] for n in node_values + get_path(values,"global.nodes.workers",[])]):
            raise ValueError("4.5 需要独立 Registry，安装器必须在首个 Master")
        patch = load_yaml(ACP_DIR / "series" / "4.5" / (version + ".yaml"))
        for name in ("kubernetes", "cri"):
            set_path(values, "global.version." + name, patch[name])
        address = mirrors[0]["privateIP"]
        set_path(values, "global.version.registryEndpoint", "https://" + address)
        set_path(values, "global.registry", dict(domain=address, username="acp",
                 passwordFile=str(job_dir / "registry-password")))
        set_path(values, "installerHost.mirror", {k: mirrors[0][k] for k in ("privateIP","instanceID")})
    if version:
        set_path(values, "global.version.acpVersion", version)
        set_path(values, "global.version.platformVersion", f"v{version}")
        set_path(values, "installerHost.ctyunRepository.platformVersion", f"v{version}")
        set_path(values, "installerHost.packagePath", f"/root/installer-core-v{version}-x86.tar")
    if spec.get("scenarioKey") == "quick-create-democluster" and version in ("4.4.1","4.4.2"):
        disks = group_map(spec)["global-master"].get("attachDataDisks") or []
        if (len(instances) != 1 or installer is not instances[0] or
                installer.get("groupKey") != "global-master" or not installer.get("instanceID")
                or len(disks) != 1 or disks[0].get("sizeGiB") != 70):
            raise ValueError("4.4.x Demo 需要唯一管理节点和一块 70 GiB 仓库数据盘")
        set_path(values, "installerHost.demoMinioMasterID", str(installer["instanceID"]))
        if spec.get("prepareMesh"):
            set_path(values, "installerHost.demoMesh", True)
    cloud_ssh = (spec.get("cloudInstances") or {}).get("ssh") or {}
    if cloud_ssh.get("keyFile"):
        set_path(values, "ssh.keyFile", str(cloud_ssh["keyFile"]))
    if cloud_ssh.get("publicKeyFile"):
        set_path(values, "ssh.publicKeyFile", str(cloud_ssh["publicKeyFile"]))
    set_path(values, "paths.generatedNodeInitValues", str(job_dir / f"node-init-{spec['runId']}.yaml"))
    set_path(values, "paths.generatedPlatformInstallValues", str(job_dir / f"platform-install-{spec['runId']}.yaml"))
    set_path(values, "paths.generatedGlobalExtensionsValues", str(job_dir / f"global-extensions-{spec['runId']}.yaml"))
    set_path(values, "acCli.token.outputFile", str(job_dir / f"{spec['runId']}-platform-token.env"))
    if version:
        series = ".".join(version.split(".", 2)[:2])
        profile_path = resolve_path(f"profiles/acp/{series}.yaml")
        if profile_path.is_file():
            profile = load_yaml(profile_path)
            # Profile plugin lists describe compatible packages only. They do
            # not automatically install extensions during a base deployment.
            requested = spec.get("globalExtensions") or {}
            if isinstance(requested, dict) and requested.get("enabled"):
                set_path(values, "globalExtensions.enabled", True)
                set_path(values, "globalExtensions.platformVersion", f"v{version}")
                if requested.get("plugins"):
                    set_path(values, "globalExtensions.plugins", requested["plugins"])
    output = job_dir / f"global-values-{spec['runId']}.yaml"
    ensure_job_credentials(values, output)
    write_yaml_0600(output, values)
    return output


def render_workload_values(spec: dict[str, Any], job_dir: Path) -> Path:
    values = load_yaml(resolve_path((spec.get("workload") or {}).get("valuesTemplate") or WORKLOAD_TEMPLATE))
    workload = spec.get("workload") or {}
    cluster_name = str(workload.get("defaultClusterName") or workload.get("clusterName") or "workload-1")
    if cluster_name == "global":
        raise ValueError("Workload 集群名称不能是 global")
    cp_key = str((workload.get("controlPlanes") or {}).get("fromInstanceGroup") or "")
    worker_key = str((workload.get("workers") or {}).get("fromInstanceGroup") or "")
    cps = instances_for_groups(spec, job_dir, {cp_key})
    workers = instances_for_groups(spec, job_dir, {worker_key}) if worker_key else []
    if not cps:
        raise ValueError("Workload control-plane 实例尚未确认")
    global_instances = instances_for_groups(spec, job_dir, {str(((spec.get("global") or {}).get("controlPlanes") or {}).get("fromInstanceGroup"))})
    workload_ha = havip_section(spec, "workload")
    provider = str(workload_ha.get("provider") or "").strip()
    if uses_haproxy(spec):
        address = workload_haproxy_address(spec, job_dir)
        provider = "haproxy"
    elif provider == "node-ip":
        address = str(cps[0].get("privateIP") or "").strip()
    else:
        address = str(workload_ha.get("address") or "").strip()
    if not address:
        raise ValueError("Workload 入口地址尚未确认")
    set_path(values, "cluster.name", cluster_name)
    set_path(values, "cluster.displayName", cluster_name)
    cloud_ssh = (spec.get("cloudInstances") or {}).get("ssh") or {}
    set_path(values, "ssh.keyFile", str(cloud_ssh.get("keyFile") or "~/.ssh/id_rsa"))
    set_path(values, "ssh.username", str(cloud_ssh.get("username") or "root"))
    set_path(values, "global.host.ip", str(global_instances[0]["privateIP"]))
    set_path(values, "global.host.keyFile", str(cloud_ssh.get("keyFile") or "~/.ssh/id_rsa"))
    set_path(values, "apiServer.endpoint", address)
    set_path(values, "apiServer.keepalived.enabled", False)
    set_path(values, "apiServer.keepalived.type", "external")
    set_path(values, "apiServer.keepalived.vip", address)
    set_path(values, "apiServer.keepalived.vrid", 0)
    set_path(values, "apiServer.ha.provider", provider)
    set_path(values, "apiServer.ha.external", True)
    if provider == "ctyun-havip":
        set_path(values, "apiServer.ha.havipID", workload_ha.get("havipID", ""))
    set_path(values, "nodes.controlPlanes", [{"ip": str(item["privateIP"]), "port": 22} for item in cps])
    set_path(values, "nodes.workers", [{"ip": str(item["privateIP"]), "port": 22} for item in workers])
    set_path(values, "global.acCluster", "global")
    registry_host = str(global_instances[0].get("privateIP") or "").strip()
    if registry_host:
        set_path(values, "registry.address", f"{registry_host}:11443")
    version = str(spec.get("acpVersion") or get_path(spec, "inputs.acpVersion", ""))
    if version:
        series = ".".join(version.split(".", 2)[:2])
        profile_path = resolve_path(f"profiles/acp/{series}.yaml")
        resolved_k8s = ""
        resolved_cri = ""
        install_state = job_dir / "platform-install-state.json"
        if install_state.is_file():
            try:
                cluster = (((json.loads(install_state.read_text(encoding="utf-8")).get("stages") or {}).get("postConfig") or {}).get("response") or {}).get("cluster") or {}
                resolved_k8s = str(cluster.get("version") or "")
                runtime = str((cluster.get("annotations") or {}).get("cpaas.io/container-runtime") or "")
                resolved_cri = runtime.split("://", 1)[1] if "://" in runtime else runtime
            except (OSError, json.JSONDecodeError, AttributeError):
                resolved_k8s = ""
                resolved_cri = ""
        if profile_path.is_file():
            workload_k8s = ((load_yaml(profile_path).get("kubernetes") or {}).get("workload") or {})
            set_path(values, "version.kubernetes", resolved_k8s or str(workload_k8s.get("kubernetes") or "latest"))
            set_path(values, "version.cri", resolved_cri or str(workload_k8s.get("cri") or "latest"))
            set_path(values, "version.kubernetesRepository", str(workload_k8s.get("kubernetesRepository") or "acp/kube-node"))
            set_path(values, "version.criRepository", str(workload_k8s.get("criRepository") or "acp/cri-containerd"))
    set_path(values, "output.manifestFile", str(job_dir / f"workload-{spec['runId']}-manifest.yaml"))
    set_path(values, "output.redactedManifestFile", str(job_dir / f"workload-{spec['runId']}-manifest.redacted.yaml"))
    output = job_dir / f"workload-values-{spec['runId']}.yaml"
    write_yaml_0600(output, values)
    return output


def execute_phase(
    spec: dict[str, Any],
    state: dict[str, Any],
    job_dir: Path,
    name: str,
    handler: Callable[[], dict[str, Any] | None],
    *,
    enabled: bool = True,
    run_from: str | None = None,
    resume: bool = False,
) -> None:
    stage = (state.setdefault("stages", {})).setdefault(name, phase_state())
    if not enabled:
        stage.update({"status": "skipped", "reason": "workload-disabled"})
        save_state(job_dir / "job-state.json", state)
        return
    if run_from is not None:
        phase_order = state.get("phaseOrder") or scenario_phase_order(spec)
        if run_from not in phase_order:
            raise ValueError(f"未知或未启用的 scenario 阶段：{run_from}")
        if name != run_from and phase_order.index(name) < phase_order.index(run_from):
            return
        if name != run_from and str(stage.get("status") or "pending") in {"success", "skipped"}:
            return
    elif resume and str(stage.get("status") or "pending") in {"success", "skipped"}:
        return
    attempt = int(stage.get("attempt") or 0) + 1
    stage["attempt"] = attempt
    state_path, _ = phase_context(job_dir, state, name)
    append_event(job_dir, {"type": "phase_started", "stage": name, "attempt": attempt})
    try:
        result = handler() or {}
        finish_phase(state_path, state, name, "success", result=redact_obj(result), attempt=attempt)
        append_event(job_dir, {"type": "phase_succeeded", "stage": name, "attempt": attempt, "result": redact_obj(result)})
    except Exception as exc:
        error = {"type": exc.__class__.__name__, "message": redact_text(str(exc))}
        finish_phase(state_path, state, name, "failed", error=error, attempt=attempt)
        append_event(job_dir, {"type": "phase_failed", "stage": name, "attempt": attempt, "error": error})
        raise


def logging_command(run_id, action):
    trial = ACP_DIR / "submissions" / run_id / "logging-ck452.trial"
    extra = []
    if trial.is_file():
        if trial.is_symlink() or trial.read_text().strip() != run_id:
            raise ValueError("日志试验标记与本任务不符")
        extra = ["--trial-ck452"]
    if action == "install":
        return [sys.executable, "-u", str(ACP_DIR / "demo-kit/logging/quickstart.py"),
                "install", "--run-id", run_id, "--job-access", "--yes", *extra]
    return [sys.executable, "-u", str(ACP_DIR / "demo-kit/logging/packages.py"),
            action, "--run-id", run_id, "--yes", *extra]


def execute(
    spec: dict[str, Any],
    job_dir: Path,
    *,
    start_stage: str | None = None,
    resume: bool = False,
    retry_metadata: dict[str, Any] | None = None,
) -> int:
    folder = ACP_DIR / "submissions" / spec["runId"]
    path = job_dir / "job-state.json"
    existing = load_json(path, {}) or {}
    enabled = (spec["scenarioKey"] == "quick-create-democluster"
               and (folder / "default-demo.enabled").is_file())
    # A manager-created job must retain the scope frozen at submission.
    if "phaseOrder" in existing and enabled != ("deploy-demo" in existing["phaseOrder"]):
        raise ValueError("默认 Demo 标记与提交时的阶段不一致")
    options = dict(start_stage=start_stage, resume=resume, retry_metadata=retry_metadata, demo=enabled)
    if not enabled:
        return execute_platform(spec, job_dir, **options)
    if not (ACP_DIR / "series" / spec["acpVersion"].rsplit(".", 1)[0] / "demo.yaml").is_file():
        raise ValueError("缺少该系列的 Demo 配置")
    sys.path.insert(0, str(ACP_DIR / "demo-kit"))
    from run_progress import monitor, render
    with monitor(folder, job_dir):
        execute_platform(spec, job_dir, **options)
    state = load_json(path, {})
    def deploy_demo():
        command = [sys.executable, "-u", str(ACP_DIR / "demo-kit/quick_demo.py"),
                   "deploy", "--run-id", spec["runId"], "--yes"]
        selected = spec.get("demoModules", ["container"])
        combined = "devops" in selected
        mesh = "servicemesh" in selected
        mesh_only = selected == ["servicemesh"]
        java_only = combined and "container" not in selected
        if combined:
            command = [sys.executable, "-u", str(ACP_DIR / "demo-kit/devops/demo.py"), "deploy", spec["runId"]]
        if java_only:
            command.append("--devops-only")
        acceptance = folder / ("java-acceptance.json" if java_only else "acceptance.json")
        previous = acceptance.stat().st_mtime_ns if acceptance.exists() else None
        from concurrent.futures import ThreadPoolExecutor
        hold_logs = spec.get("loggingDeploy") is True and (folder / "logging-install.hold").exists()
        install_logs = spec.get("loggingDeploy") is True and not hold_logs
        log_path = folder / ("logging-worker.log" if install_logs else "logging-packages.log")
        receipt = folder / "logging-acceptance.json"
        prior = receipt.stat().st_mtime_ns if receipt.exists() else None
        mesh_receipt = folder / "mesh-acceptance.json"
        previous_mesh = mesh_receipt.stat().st_mtime_ns if mesh_receipt.exists() else None
        with ThreadPoolExecutor(max_workers=2) as pool:
            if mesh:
                task = pool.submit(run_command, [sys.executable, "-u", str(ACP_DIR / "demo-kit/servicemesh/demo.py"),
                                   "deploy", spec["runId"]], cwd=ACP_DIR, log_path=folder / "mesh-worker.log")
            logs = None
            if install_logs or spec.get("loggingPackages") is True:
                # Start the whole logging branch alongside the demo, without a storage or metrics gate.
                logs = pool.submit(run_command, logging_command(spec["runId"], "install" if install_logs else "push"),
                                   cwd=ACP_DIR, log_path=log_path)
            code = 0 if mesh_only else run_command(command, cwd=ACP_DIR, log_path=folder / "demo-worker.log")
        if mesh:
            record = load_json(mesh_receipt, {}) or {}
            if (task.result() or record.get("run") != spec["runId"] or record.get("status") != "PASS"
                    or record.get("namespace") != "acp-mesh" or mesh_receipt.stat().st_mtime_ns == previous_mesh):
                raise RuntimeError("Mesh 未通过本轮验收，查看 mesh-worker.log")
        if code:
            raise RuntimeError("Demo 部署或验收失败，查看 demo-worker.log")
        if logs and logs.result():
            raise RuntimeError("日志分支失败，查看 " + log_path.name)
        if hold_logs:
            raise RuntimeError("日志包已准备，按本任务要求暂停在日志实例安装前，整单未验收")
        if install_logs:
            check = load_json(receipt, {}) or {}
            if (check.get("run") != spec["runId"] or check.get("status") != "PASS"
                    or not receipt.exists() or receipt.stat().st_mtime_ns == prior):
                raise RuntimeError("缺少本轮日志组件验收记录")
        if mesh_only:
            return {"acceptance": "PASS", "servicemesh": "PASS"}
        if not acceptance.exists() or acceptance.stat().st_mtime_ns == previous:
            raise RuntimeError("Demo 未生成新的验收记录")
        result = load_json(acceptance, {}) or {}
        if result.get("run") != spec["runId"] or result.get("status") != "PASS":
            raise RuntimeError("未取得本次 Demo 的 PASS 验收记录")
        output = {"acceptance": "PASS"}
        if mesh:
            output["servicemesh"] = "PASS"
        if install_logs:
            output["logging"] = "PASS"
        if combined:
            report = load_json(folder / "module-status.json", {})
            if report.get("run") != spec["runId"] or report.get("status") != "PASS":
                raise RuntimeError("组合部署未通过")
            output["javaURL"] = report["steps"]["devops.delivery"]["url"]
            if not java_only:
                output["url"]=result["url"]
            return output
        return dict(output, url=result["url"])
    try:
        execute_phase(spec, state, job_dir, "deploy-demo", deploy_demo,
                      run_from=start_stage, resume=resume)
        state.update(status="success", finishedAt=now_iso())
        if retry_metadata:
            state["retry"].update(status="success", finishedAt=now_iso())
            append_event(job_dir, {"type":"retry_finished", "status":"success", "stage":start_stage})
        save_state(path, state)
    except Exception:
        state.update(status="failed", finishedAt=now_iso())
        if retry_metadata:
            state["retry"].update(status="failed", finishedAt=now_iso())
        save_state(path, state)
        raise
    finally:
        # Keep the live health snapshot written by quick_demo's final check.
        try:
            health = (load_json(folder / "progress.json", {}) or {}).get("health")
            render(folder, job_dir, (lambda _: health) if health else None)
        except Exception as exc:
            print("进度报告写入失败", type(exc).__name__, flush=True)
    return 0


def execute_platform(spec, job_dir, *, start_stage, resume, retry_metadata, demo):
    run_id = str(spec["runId"])
    state_path = job_dir / "job-state.json"
    state = load_json(state_path, {}) or {}
    state["workflowKind"] = "scenario-workflow"
    state["scenarioKey"] = spec["scenarioKey"]
    state.setdefault("phaseOrder", scenario_phase_order(spec))
    state.setdefault("stages", initialize_phases(spec))
    if start_stage:
        retry_metadata = retry_metadata or {}
        retry = {**(state.get("retry") or {}), "stage": start_stage, "status": "running", "startedAt": now_iso(), **redact_obj(retry_metadata)}
        state["retry"] = retry
        stage = state.setdefault("stages", {}).setdefault(start_stage, phase_state())
        stage.update({"manualRetry": True, "retryId": retry.get("retryId"), "retryReason": retry.get("reason"), "force": retry.get("force", False)})
        save_state(state_path, state)
        append_event(job_dir, {"type": "retry_started", "stage": start_stage, **redact_obj(retry_metadata)})
    log_path = job_dir / "worker.log"

    demo_dir = ACP_DIR / "submissions" / run_id
    if demo:
        if "deploy-demo" not in state["phaseOrder"]:
            state["phaseOrder"].append("deploy-demo")
        state["stages"].setdefault("deploy-demo", phase_state())
        state["status"] = "running"
        state.pop("finishedAt", None)
        state.pop("lastError", None)
        # A Demo-only resume skips every platform phase, so save before reloading.
        save_state(state_path, state)
        sys.path.insert(0, str(ACP_DIR / "demo-kit"))
        from batches import transport
        transport(demo_dir)

    container_demo = demo and "container" in spec.get("demoModules",["container"])
    import threading
    stop_prefetch=threading.Event()
    def demo_step(step):
        command = [sys.executable, "-u", str(ACP_DIR / "demo-kit/global-demo.py"), run_id, step]
        return run_command(command, cwd=ACP_DIR, log_path=log_path, cancel=stop_prefetch if step=="prefetch" else None)

    def credential() -> dict[str, Any]:
        if not (ACP_DIR / ".configured").is_file():
            raise RuntimeError("先按公开版 README 执行 configure.py，使用仓库外的配置副本")
        if not os.environ.get("CTYUN_RELAY_AK") or not os.environ.get("CTYUN_RELAY_SK"):
            raise RuntimeError("缺少 CTYUN_RELAY_AK 或 CTYUN_RELAY_SK")
        public_key = resolve_path(((spec.get("cloudInstances") or {}).get("ssh") or {}).get("publicKeyFile", "~/.ssh/id_rsa.pub"), Path.home())
        if not public_key.is_file():
            raise RuntimeError(f"SSH 公钥不存在：{public_key}")
        return {"sshPublicKey": str(public_key), "credential": "present"}

    execute_phase(spec, state, job_dir, "credential-preflight", credential, run_from=start_stage, resume=resume)
    execute_phase(spec, state, job_dir, "resolve-image", lambda: {"image": redact_obj((spec.get("cloudInstances") or {}).get("image") or {})}, run_from=start_stage, resume=resume)

    def create_groups(prefix: str) -> dict[str, Any]:
        selected = [item for item in group_map(spec).values() if str(item.get("role") or "").startswith(prefix)]
        results = []
        guarded = demo or str(spec.get("acpVersion", "")).startswith("4.5.")
        for group in selected:
            marker = job_dir / ("create-" + group["key"] + ".pending")
            existing = [r for r in tracked_instances(job_dir) if r.get("groupKey") == group["key"]] if guarded else []
            if guarded and existing:
                sys.path.insert(0, str(ACP_DIR / "demo-kit"))
                sys.path.insert(0, str(ACP_DIR / "instance-manager"))
                import ctyun_instance_manager as cloud
                from reconcile import reuse_group
                ak, sk = cloud.load_credentials()
                client = cloud.CtyunRelayClient(spec["cloudInstances"].get("endpoint") or cloud.DEFAULT_ENDPOINT, ak, sk)
                def lookup(rows):
                    return cloud.instance_list_results(client.list_instances(rows[0]["regionID"],
                                                      page_size=50, instance_ids=[r["instanceID"] for r in rows]))
                reuse_group(existing, int(group.get("count", 1)), run_id, cloud.credential_fingerprint(ak), lookup)
                results.append({"groupKey": group["key"], "reused": True})
                continue
            if guarded:
                if marker.exists():
                    raise ValueError("实例申请结果不明，需先核对云端，禁止重复创建")
                marker.touch(exist_ok=False)
            code, output = create_group(spec, group, job_dir, log_path)
            if code != 0:
                raise RuntimeError(f"实例组 {group['key']} 创建失败，return code={code}")
            results.append({"groupKey": group["key"], "resultFile": str(output)})
        if not results:
            raise RuntimeError(f"没有匹配 {prefix} 的实例组")
        if container_demo and prefix == "global-":
            for step in ("reserve", "allocate", "reserve"):
                if demo_step(step):
                    raise RuntimeError("MetalLB HAVIP " + step + " 失败，保留本次实例台账")
        return {"groups": results, "instanceCount": len(instances_for_groups(spec, job_dir, {item["groupKey"] for item in results}))}

    if uses_haproxy(spec):
        execute_phase(spec, state, job_dir, "create-haproxy-instance", lambda: create_groups("load-balancer"), run_from=start_stage, resume=resume)
    execute_phase(spec, state, job_dir, "create-global-instances", lambda: create_groups("global-"), run_from=start_stage, resume=resume)
    if (spec.get("workload") or {}).get("enabled"):
        execute_phase(spec, state, job_dir, "create-workload-instances", lambda: create_groups("workload-"), run_from=start_stage, resume=resume)
    execute_phase(spec, state, job_dir, "collect-global-network", lambda: {"instances": len(instances_for_groups(spec, job_dir, group_keys(spec, "global-control-plane"))), "stateFile": str(job_dir / "instances-state.json")}, run_from=start_stage, resume=resume)
    if (spec.get("workload") or {}).get("enabled"):
        execute_phase(spec, state, job_dir, "collect-workload-network", lambda: {"instances": len(instances_for_groups(spec, job_dir, group_keys(spec, "workload-"))), "stateFile": str(job_dir / "instances-state.json")}, run_from=start_stage, resume=resume)

    for name in ("global", "workload"):
        enabled = (name == "global" or bool((spec.get("workload") or {}).get("enabled"))) and uses_havip(spec, name)
        if not enabled:
            continue
        def create_havip(name: str = name) -> dict[str, Any]:
            result_path = operation_result(spec, name, job_dir, log_path, "create")
            update_havip_runtime(spec, name, job_dir, result_path)
            return {"resultFile": str(result_path)}
        def bind_havip(name: str = name) -> dict[str, Any]:
            result_path = operation_result(spec, name, job_dir, log_path, "bind")
            return {"resultFile": str(result_path)}
        execute_phase(spec, state, job_dir, f"create-{name}-havip", create_havip, run_from=start_stage, resume=resume)
        execute_phase(spec, state, job_dir, f"bind-{name}-havip", bind_havip, run_from=start_stage, resume=resume)
        execute_phase(spec, state, job_dir, f"verify-{name}-havip", lambda name=name: {"havipID": havip_section(spec, name).get("havipID"), "address": havip_section(spec, name).get("address"), "confirmed": True}, run_from=start_stage, resume=resume)

    haproxy_files: dict[str, dict[str, Path]] = {}
    if uses_haproxy(spec):
        def render_haproxy() -> dict[str, Any]:
            rendered = render_haproxy_values(spec, job_dir)
            result: dict[str, Any] = {}
            for target, (values_path, config_path) in rendered.items():
                command = [sys.executable, "-u", str(HAPROXY_RENDERER), "render", "--values", str(values_path), "--output", str(config_path), "--check"]
                if run_command(command, cwd=ACP_DIR, log_path=log_path) != 0:
                    raise RuntimeError(f"{target} HAProxy 配置渲染或校验失败")
                haproxy_files[target] = {"values": values_path, "config": config_path}
                result[f"{target}ValuesFile"] = str(values_path)
                result[f"{target}ConfigFile"] = str(config_path)
            return result
        execute_phase(spec, state, job_dir, "render-haproxy-config", render_haproxy, run_from=start_stage, resume=resume)

        def install_haproxy() -> dict[str, Any]:
            if "global" not in haproxy_files:
                raise RuntimeError("Global HAProxy 配置尚未生成")
            installed = {
                "global": install_haproxy_config(spec, job_dir, haproxy_files["global"]["config"], log_path),
            }
            if (spec.get("workload") or {}).get("enabled"):
                if "workload" not in haproxy_files:
                    raise RuntimeError("Workload HAProxy 配置尚未生成")
                installed["workload"] = install_haproxy_config(
                    spec, job_dir, haproxy_files["workload"]["config"], log_path, workload_haproxy_group(spec),
                )
            return installed
        execute_phase(spec, state, job_dir, "install-haproxy", install_haproxy, run_from=start_stage, resume=resume)

    runtime_files: dict[str, Path | None] = {"global": None, "workload": None}
    previous_global_values = get_path(state, "stages.render-global-values.result.valuesFile")
    previous_workload_values = get_path(state, "stages.render-workload-values.result.valuesFile")
    if previous_global_values:
        runtime_files["global"] = resolve_path(str(previous_global_values))
    if previous_workload_values:
        runtime_files["workload"] = resolve_path(str(previous_workload_values))
    def render_global() -> dict[str, Any]:
        runtime_files["global"] = render_global_values(dict(spec, prepareMesh=demo and
            "servicemesh" in spec.get("demoModules", [])), job_dir)
        return {"valuesFile": str(runtime_files["global"])}
    execute_phase(spec, state, job_dir, "render-global-values", render_global, run_from=start_stage, resume=resume)

    def deploy_global() -> dict[str, Any]:
        global_values = runtime_files["global"]
        if global_values is None:
            raise RuntimeError("Global values 尚未生成")
        plan = [sys.executable, "-u", str(GLOBAL_ORCHESTRATOR), "--values", str(global_values), "--step", "plan-only"]
        if run_command(plan, cwd=ACP_DIR, log_path=log_path) != 0:
            raise RuntimeError("Global plan-only 失败")
        deploy = plan[:-1] + ["all", "--yes"]
        if not str(spec.get("acpVersion","")).startswith("4.5."):
            deploy.insert(-1,"--resume")
        if str(spec.get("acpVersion","")).startswith("4.5.") and (resume or start_stage):
            stages = (load_json(job_dir / "global-state.json", {}) or {}).get("stages", {})
            if stages.get("setupInstaller", {}).get("status") == "success":
                submitted = (load_json(job_dir / "platform-install-state.json", {}) or {}).get("stages", {})
                if stages.get("installGlobal", {}).get("status") == "failed":
                    import urllib.request
                    endpoint = load_yaml(global_values)["installerHost"]["endpoint"].rstrip("/")
                    with urllib.request.urlopen(endpoint+"/health",timeout=10) as response:
                        if response.status != 200:
                            raise RuntimeError("安装器未就绪")
                    with urllib.request.urlopen(endpoint+"/api/progress",timeout=10) as response:
                        current = json.load(response)
                    if (submitted.get("postConfig",{}).get("status") == "success"
                            or current.get("type") != "Init" or current.get("step") != 0):
                        raise RuntimeError("Global 已提交或进度不明，不能重复提交")
                    deploy.extend(["--from-stage","installGlobal"])
                else:
                    deploy.append("--resume")
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=2) as pool:
            warm = {}
            if container_demo:
                warm["container"] = pool.submit(demo_step, "prefetch")
            if demo and spec.get("loggingPackages") is True:
                warm["logging"] = pool.submit(run_command, logging_command(run_id, "prefetch"),
                                              cwd=ACP_DIR, log_path=demo_dir / "logging-packages.log",
                                              cancel=stop_prefetch)
            try:
                if run_command(deploy, cwd=ACP_DIR, log_path=log_path) != 0:
                    raise RuntimeError("Global 部署失败")
                if warm:
                    from concurrent.futures import wait
                    wait(warm.values(), timeout=10)
            finally:
                stop_prefetch.set()
            for branch, future in warm.items():
                if future.exception() or future.result():
                    append_event(job_dir, {"type": "demo_prefetch_failed", "branch": branch,
                                           "retry": "logging push" if branch == "logging" else "quick_demo deploy"})
        return {"valuesFile": str(global_values)}

    execute_phase(spec, state, job_dir, "deploy-global", deploy_global, run_from=start_stage, resume=resume)
    if (spec.get("workload") or {}).get("enabled"):
        def render_workload() -> dict[str, Any]:
            runtime_files["workload"] = render_workload_values(spec, job_dir)
            return {"valuesFile": str(runtime_files["workload"])}
        execute_phase(spec, state, job_dir, "render-workload-values", render_workload, run_from=start_stage, resume=resume)

        def deploy_workload() -> dict[str, Any]:
            workload_values = runtime_files["workload"]
            if workload_values is None:
                raise RuntimeError("Workload values 尚未生成")
            child_state = job_dir / "workload-state.json"
            child_result = job_dir / "workload-result.json"
            command = [sys.executable, "-u", str(WORKLOAD_CLUSTER), "--values", str(workload_values), "--step", "all", "--yes", "--state-file", str(child_state), "--result-file", str(child_result)]
            state["stages"]["create-workload-cluster"]["children"] = {name: {"status": "pending"} for name in WORKLOAD_CHILD_PHASES}
            save_state(state_path, state)
            code = run_command(command, cwd=ACP_DIR, log_path=log_path)
            child = load_json(child_state, {}) or {}
            state["stages"]["create-workload-cluster"]["children"] = {name: {"status": str((child.get("stages") or {}).get(name, {}).get("status") or "unknown")} for name in WORKLOAD_CHILD_PHASES}
            save_state(state_path, state)
            if code != 0:
                raise RuntimeError("Workload 创建或验证失败")
            return {"stateFile": str(child_state), "resultFile": str(child_result)}

        execute_phase(spec, state, job_dir, "create-workload-cluster", deploy_workload, run_from=start_stage, resume=resume)
    execute_phase(spec, state, job_dir, "collect-summary", lambda: {"globalValues": str(runtime_files["global"]), "workloadValues": str(runtime_files["workload"]) if runtime_files["workload"] else None, "haproxyConfigs": {target: str(files["config"]) for target, files in haproxy_files.items()}}, run_from=start_stage, resume=resume)
    if demo:
        return 0
    state["status"] = "success"
    state["finishedAt"] = now_iso()
    state["currentStage"] = "collect-summary"
    if retry_metadata:
        state.setdefault("retry", {}).update({"status": "success", "finishedAt": now_iso()})
        append_event(job_dir, {"type": "retry_finished", "status": "success", "stage": start_stage})
    save_state(state_path, state)
    return 0


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="ACP 场景后台运行时")
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--job-dir", required=True)
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    job_dir = resolve_path(args.job_dir)
    try:
        spec_path = job_dir / "resolved-spec.yaml"
        if not spec_path.is_file():
            spec_path = job_dir / "spec.yaml"
        spec = validate_spec(load_yaml(spec_path), args.run_id, submitted=True)
        from acp_deploy_common.series_plan import preflight
        check_quota(spec)
        checked = preflight(spec.get("acpVersion") or spec["inputs"]["acpVersion"])
        write_json_0600(job_dir / "series-plan.json", checked)
        return execute(spec, job_dir)
    except Exception as exc:
        state_path = job_dir / "job-state.json"
        state = load_json(state_path, {}) or {}
        state.update({"status": "failed", "finishedAt": now_iso(), "lastError": {"type": exc.__class__.__name__, "message": redact_text(str(exc))}})
        if state.get("retry"):
            state["retry"].update({"status": "failed", "finishedAt": now_iso()})
        save_state(state_path, state)
        with (job_dir / "worker.log").open("a", encoding="utf-8") as log:
            log.write(f"[{now_iso()}] FAILED {redact_text(str(exc))}\n")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
