"""Resolve the default cluster before submission and again on worker resume."""
import argparse
import re
from copy import deepcopy
from pathlib import Path

import yaml

from .os_compatibility import default_os_image_for_scenario

ROOT = Path(__file__).resolve().parents[1] / "scenarios"
CATALOG = yaml.safe_load((ROOT / "catalog.yaml").read_text())
DEFAULT = CATALOG["routing"]["defaultScenarioKey"]
QUOTA = {k: v for k, v in CATALOG["resourceQuota"].items() if k.startswith("max")}


def merge(base, override):
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(base.get(key), dict):
            merge(base[key], value)
        else:
            base[key] = deepcopy(value)
    return base


def resolve(spec):
    keys = {k for k in (spec.get("scenarioKey"), (spec.get("scenario") or {}).get("key")) if k}
    if len(keys) > 1:
        raise ValueError("scenarioKey 与 scenario.key 冲突")
    if keys and DEFAULT not in keys:
        return spec
    if not keys and (spec.get("cloudInstances", {}).get("groups") or spec.get("global") or spec.get("workload")):
        raise ValueError("指定拓扑时请提供场景 key 或 custom")
    inputs = spec.get("inputs") or {}
    version = str(spec.get("acpVersion") or inputs.get("acpVersion") or "").strip().removeprefix("v")
    if not re.fullmatch(r"\d+\.\d+\.\d+", version):
        raise ValueError("请指定完整 acpVersion，例如 4.4.2")
    template = yaml.safe_load((ROOT / f"{DEFAULT}.yaml").read_text())
    result = merge(deepcopy(template), spec)
    result.update(scenarioKey=DEFAULT, acpVersion=version)
    policy = result["versionPolicy"] = template["versionPolicy"]
    series = tuple(map(int, version.split(".")[:2]))
    registry = series >= tuple(map(int, policy["registryFromSeries"].split(".")))
    size = policy["dataDiskGiBFrom" if registry else "dataDiskGiBBefore"]
    cloud = result["cloudInstances"]
    groups = template["cloudInstances"]["groups"]
    cloud["groups"] = [g for g in groups if registry or g["key"] != "global-registry"]
    for group in cloud["groups"]:
        group["attachDataDisks"][0]["sizeGiB"] = size
    image = cloud["image"]
    if not image.get("imageID") and not image.get("imageName"):
        image["imageName"] = inputs.get("osImage") or default_os_image_for_scenario(version, DEFAULT)
    global_spec = result["global"]
    global_spec["version"].update(acpVersion=version, platformVersion="v" + version)
    global_spec["runtimeValues"]["installerHostIpFromInstanceGroup"] = "global-registry" if registry else "global-master"
    for role in ("controlPlanes", "workers"):
        global_spec[role] = template["global"][role]
    result["execution"]["resourceBudget"] = QUOTA.copy()
    return result


def validate_default_demo(spec):
    """Check the resolved default Demo before creating resources or resuming."""
    version = spec["acpVersion"]
    baseline = resolve({"acpVersion": version})
    cloud = spec["cloudInstances"]
    image = cloud["image"]
    expected = baseline["cloudInstances"]
    if cloud["groups"] != expected["groups"]:
        raise ValueError("默认 Demo 实例组、规格或磁盘与版本策略不符")
    if (image.get("imageName") != expected["image"]["imageName"]
            or image.get("imageID") or str(image.get("imageType", 1)) != "1"
            or (cloud.get("images") and cloud["images"].get("acpNodes") != image)):
        raise ValueError("默认 Demo 要求使用版本策略的节点镜像名称，禁止镜像 ID 或分组覆盖")
    if (spec.get("workload") or {}).get("enabled") or spec["global"]["clusterName"] != "global":
        raise ValueError("默认 Demo 仅支持 global 集群")
    for field in ("valuesTemplate", "globalExtensions", "controlPlanes", "workers"):
        if spec["global"].get(field) != baseline["global"].get(field):
            raise ValueError(f"默认 Demo 不允许覆盖 global.{field}")


def check_quota(spec):
    totals = dict.fromkeys(QUOTA, 0)
    def positive(n):
        if type(n) is not int or n <= 0:
            raise ValueError("实例数量、CPU、内存及磁盘必须是正整数")
        return n
    for g in spec["cloudInstances"]["groups"]:
        count = positive(g.get("count", 1))
        resources = g.get("resources") or {}
        cpu, ram = positive(resources.get("cpu")), positive(resources.get("memoryGiB"))
        expected = {"s2.large.2": 2, "s2.xlarge.2": 4, "s2.2xlarge.2": 8,
                    "s2.4xlarge.2": 16, "c7.3xlarge.2": 12}.get(g.get("flavorName"))
        if expected and (cpu, ram) != (expected, expected * 2):
            raise ValueError("机型与声明资源不一致")
        disk = positive((g.get("systemDisk") or {}).get("sizeGiB", 50))
        disk += sum(positive(d.get("sizeGiB")) for d in g.get("attachDataDisks") or [])
        totals["maxCpu"] += count * cpu
        totals["maxMemoryGiB"] += count * ram
        totals["maxDiskGiB"] += count * disk
    excess = {k: n - QUOTA[k] for k, n in totals.items() if n > QUOTA[k]}
    if excess:
        raise ValueError(f"超出个人配额，超出量 {excess}")
    return totals


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="生成默认 Demo 集群 spec，不申请资源")
    parser.add_argument("version")
    plan = resolve({"acpVersion": parser.parse_args().version})
    check_quota(plan)
    print(yaml.safe_dump(plan, allow_unicode=True, sort_keys=False))
