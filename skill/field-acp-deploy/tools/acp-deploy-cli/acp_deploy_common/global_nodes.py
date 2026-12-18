from __future__ import annotations
from typing import Any
from .value_fields import as_bool, as_int, get
from datetime import datetime

def now_iso() -> str:
    return datetime.utcnow().replace(microsecond=0).isoformat() + "Z"


def require(value: Any, message: str) -> Any:
    if value in (None, ""):
        raise ValueError(message)
    return value




def all_cluster_nodes(values: dict[str, Any]) -> list[dict[str, Any]]:
    nodes: list[dict[str, Any]] = []
    for item in get(values, "global.nodes.controlPlanes", []) or []:
        node = dict(item)
        node["role"] = node.get("role") or "control-plane"
        nodes.append(node)
    for item in get(values, "global.nodes.workers", []) or []:
        node = dict(item)
        node["role"] = node.get("role") or "worker"
        nodes.append(node)
    return nodes


def validate_instances(values: dict[str, Any], instance_state: dict[str, Any]) -> list[dict[str, Any]]:
    instances = instance_state.get("instances") or []
    if not isinstance(instances, list):
        raise ValueError("instances-state.json 中 instances 必须是列表")
    by_ip = {str(item.get("privateIP")): item for item in instances if item.get("privateIP")}

    require_running = as_bool(get(values, "safety.requireRunningInstances", True), True)
    validated: list[dict[str, Any]] = []
    for node in all_cluster_nodes(values):
        ip = str(require(node.get("ip"), "节点 ip 不能为空"))
        instance = by_ip.get(ip)
        if not instance:
            raise ValueError(f"节点 {ip} 不在 instance-manager 状态台账中")
        if require_running and (instance.get("instanceStatus") != "running" or instance.get("lifecycle") != "running"):
            raise ValueError(f"节点 {ip} 不是 running 状态：instanceStatus={instance.get('instanceStatus')} lifecycle={instance.get('lifecycle')}")

        expected = node.get("expected") or {}
        min_cpu = as_int(expected.get("minCPU"), 0)
        min_ram = as_int(expected.get("minRAMMiB"), 0)
        cpu = as_int(instance.get("flavorCPU"), 0)
        ram = as_int(instance.get("flavorRAM"), 0)
        if min_cpu and cpu < min_cpu:
            raise ValueError(f"节点 {ip} CPU 不满足要求：实际 {cpu}，要求 >= {min_cpu}")
        if min_ram and ram < min_ram:
            raise ValueError(f"节点 {ip} 内存不满足要求：实际 {ram} MiB，要求 >= {min_ram} MiB")

        validated.append(
            {
                "ip": ip,
                "role": node.get("role"),
                "displayName": node.get("displayName") or instance.get("displayName"),
                "instanceID": instance.get("instanceID"),
                "instanceStatus": instance.get("instanceStatus"),
                "lifecycle": instance.get("lifecycle"),
                "flavorCPU": cpu,
                "flavorRAM": ram,
                "flavorName": instance.get("flavorName"),
                "imageName": instance.get("imageName"),
                "mountDataDisk": instance.get("mountDataDisk"),
                "validatedAt": now_iso(),
            }
        )
    return validated


