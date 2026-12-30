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


def modules(value):
    order = ("container", "devops", "servicemesh")
    if not isinstance(value, list) or not value or any(x not in order for x in value):
        raise ValueError("demoModules 只接受非空的 container、devops、servicemesh 列表")
    return [x for x in order if x in value]


LOGGING_VERSIONS = ("4.4.1", "4.4.2", "4.5.1")


def default_logging(version, selected):
    return (version in LOGGING_VERSIONS and "container" in selected
            and (ROOT.parent / "demo-kit/logging/alauda-log-quickstart-v4.4.0.tgz").is_file())


def resolve(spec, *, submitted=False):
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
    for source in (inputs, spec, spec.get("cloudInstances",{})):
        invalid=set(source)&{"workerCount","masterCount","registryCount","nodeCount","cpu","memoryGiB","diskGiB","dataDiskGiB","systemDiskGiB"}
        if invalid:
            raise ValueError("无法应用简写规格 "+",".join(sorted(invalid))+"，请使用 cloudInstances.groups 或 custom 场景")
    supplied = spec.get("cloudInstances", {}).get("groups", inputs.get("groups"))
    if supplied is not None:
        expected = cloud["groups"]
        if (not isinstance(supplied,list) or not all(isinstance(g,dict) for g in supplied)
                or [g.get("key") for g in supplied] != [g["key"] for g in expected]):
            raise ValueError("默认场景的节点组不符，调整规模请使用 custom 场景")
        for base, override in zip(expected,supplied):
            unknown=set(override)-set(base)
            if unknown:
                raise ValueError("未知节点组配置 "+",".join(sorted(unknown)))
            merged = merge(deepcopy(base),override)
            for key in ("count","role","namePrefix","systemDisk","attachDataDisks"):
                if merged.get(key)!=base.get(key):
                    raise ValueError(f"{base['key']} 的 {key} 请求 {merged.get(key)}，默认场景要求 {base.get(key)}，请使用 custom")
            if merged["resources"]!=base["resources"] and merged.get("flavorName")==base.get("flavorName"):
                raise ValueError("调整 CPU 或内存时需同时指定匹配的机型")
            base.update(merged)
    image = cloud["image"]
    if not image.get("imageID") and not image.get("imageName"):
        image["imageName"] = inputs.get("osImage") or default_os_image_for_scenario(version, DEFAULT)
    global_spec = result["global"]
    global_spec["version"].update(acpVersion=version, platformVersion="v" + version)
    global_spec["runtimeValues"]["installerHostIpFromInstanceGroup"] = "global-registry" if registry and series != (4, 5) else "global-master"
    for role in ("controlPlanes", "workers"):
        if global_spec[role] != template["global"][role]:
            raise ValueError(f"默认场景不支持修改 {role}，请使用 custom 场景")
    result["execution"]["resourceBudget"] = QUOTA.copy()
    defaults = ["container", "devops"]
    if version in ("4.4.1", "4.4.2", "4.5.2") and not submitted:
        defaults.append("servicemesh")
    requested = spec.get("demoModules", inputs.get("demoModules", defaults))
    if isinstance(requested, list) and "servicemesh" in requested and version not in ("4.4.1", "4.4.2", "4.5.2"):
        raise ValueError("Mesh 仅支持 4.4.1、4.4.2 和 4.5.2")
    if version in ("4.4.1", "4.4.2", "4.5.1", "4.5.2"):
        result["demoModules"] = modules(requested)
        result["devopsAcceptance"]=spec.get("devopsAcceptance",inputs.get("devopsAcceptance","basic"))
        if result["devopsAcceptance"]=="full" and "devops" not in result["demoModules"]:
            raise ValueError("完整 DevOps 验收需要选择 devops 模块")
        if result["devopsAcceptance"] not in ("basic","full"):
            raise ValueError("devopsAcceptance 仅支持 basic 或 full")
    # Preserve a package-only request and the original scope of stored jobs.
    packages = spec.get("loggingPackages", inputs.get("loggingPackages", False))
    automatic = (not submitted and "loggingPackages" not in spec and "loggingPackages" not in inputs
                 and default_logging(version, result.get("demoModules", [])))
    deploy = spec.get("loggingDeploy", inputs.get("loggingDeploy", automatic))
    if not isinstance(packages, bool) or not isinstance(deploy, bool):
        raise ValueError("loggingPackages 和 loggingDeploy 仅接受 true 或 false")
    if packages or deploy:
        if version not in LOGGING_VERSIONS:
            raise ValueError("日志部署仅支持 ACP 4.4.1 / 4.4.2 / 4.5.1")
        result["loggingPackages"] = True
        if deploy:
            result["loggingDeploy"] = True
    return result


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
