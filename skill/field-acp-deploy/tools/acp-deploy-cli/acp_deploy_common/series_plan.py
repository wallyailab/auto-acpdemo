"""Offline plan and preflight shared by CLI, worker and installer."""
from pathlib import Path
import re
import yaml
from .version_profile import normalize_acp_version, resolve_acp_profile
from .series_contract import load_series_contract, resolve_exact_manifest
from .os_compatibility import rule_for_acp_version

ROOT = Path(__file__).resolve().parents[1]
REFS = ROOT.parent.parent / "references"


def plan(version):
    version = normalize_acp_version(version)
    contract = load_series_contract(version, allow_profile=True)
    flow = contract["workflow"]
    profile = resolve_acp_profile(version)
    installer = profile["installer"]
    policy = rule_for_acp_version(version)
    series = str(contract["series"])
    required = contract["installation"]["requiredAlignedExtensions"]
    checks = {
        "profile": flow["profile"] == f"profiles/acp/{series}.yaml",
        "core": installer["archiveNameTemplate"] == contract["installation"]["corePackage"].replace("<acpVersion>", version),
        "os": flow["defaultImage"] == policy["defaultImage"],
        "products": flow["products"] == installer["globalConfig"].get("product", []),
        "repositories": all(profile["kubernetes"][role][key] == value
                            for role in ("global", "workload") for key, value in flow["repositories"].items()),
        "bootstrap": required == installer.get("bootstrap", {}).get("requiredComponents", [])
                     and flow["bootstrap"] == ("aligned" if required else "profile")
                     and ("aligned-extensions" in flow["stages"]) == bool(required),
    }
    errors = [name for name, ok in checks.items() if not ok]
    if errors:
        raise ValueError(f"ACP {series} 契约与配置不一致: {errors}")
    return dict(version=version, series=series, logicVersion=str(contract["logicVersion"]), baseline=contract["onlineDocs"]["baselineStatus"],
                core=installer["archiveNameTemplate"], required=required,
                verification=contract["installation"]["verification"], **flow)


def exact_packages(names, components, version):
    core = {n for n in names if n.startswith("installer-core-v") and n.endswith("-x86.tar")}
    if core != {f"installer-core-v{version}-x86.tar"}:
        raise ValueError(f"清单与 ACP {version} 不符")
    result, problems = {}, []
    for name in sorted(set(components)):
        choices = [n for n in names if n.startswith(name + ".") and
                   re.fullmatch(r"[a-zA-Z0-9._+-]+[.]amd64[.]v[^/\s]+[.]tgz", n)]
        if len(choices) != 1:
            problems.append(name + ("（多版本）" if choices else "（缺失）"))
        else:
            result[name] = choices[0]
    if problems:
        raise ValueError(f"ACP {version} amd64 下载清单无法确定版本：" + "、".join(problems))
    return result


def preflight(version, manifest=None, *, delivery=False):
    result = plan(version)
    version = result["version"]
    if not re.fullmatch(r"\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.-]+)?", version):
        raise ValueError("部署需要完整补丁版本，系列号只能用于规划")
    if not version.startswith(("4.4.", "4.5.")):
        raise ValueError("当前仅适配 ACP 4.4.x 和 4.5.x")
    if delivery and version not in result["deliveryPatches"]:
        raise ValueError(f"{version} 尚无匹配的 delivery-live 套件")
    path = Path(manifest) if manifest else resolve_exact_manifest(version, REFS)
    names = {x.strip() for x in path.read_text(encoding="utf-8").splitlines()
             if x.strip() and not x.lstrip().startswith("#")}
    cores = {n for n in names if n.startswith("installer-core-v") and n.endswith("-x86.tar")}
    if cores != {result["core"]}:
        raise ValueError(f"清单必须唯一匹配 {result['core']}")
    if version == "4.5.2" and not (ROOT / "series/4.5/4.5.2.yaml").is_file():
        raise ValueError("需先核验内网 installer-core-v4.5.2-x86.tar 并生成补丁配置")
    if result["series"] == "4.5":
        if version not in result["deliveryPatches"] or "mirror-registry-v3.1.4-0.x86_64.tar.gz" not in names:
            raise ValueError("缺少匹配补丁的独立 Mirror Registry 包或部署配置")
    for component in result["required"]:
        if not any(n.startswith(component + ".") and ".amd64." in n and n.endswith(".tgz") for n in names):
            raise ValueError(f"清单缺少 {component} amd64 包")
    if delivery:
        kit = ROOT / "demo-kit"
        policy = yaml.safe_load((ROOT/"series/4.5/devops.yaml" if version.startswith('4.5.') else kit / "devops" / f"packages-{version}.yaml").read_text())
        expected = set(policy["manifestComponents"])
        if version not in policy.get("patches", [policy["version"]]):
            raise ValueError("交付套件版本不匹配")
        core = yaml.safe_load((kit / f"core-{version}.json").read_text())
        if core["productVersion"] != "v" + version:
            raise ValueError("Core 版本不匹配")
        bundled = {"metallb", "metallb-operator", "envoy-gateway-operator"}
        if not bundled.issubset(core["components"]):
            raise ValueError("Core 网络组件索引不完整")
        expected.update(bundled)
        external = expected - set(core["components"])
        listed = {key for key in external if any(n.startswith(key + ".") and ".amd64." in n for n in names)}
        selected = exact_packages(names, listed, version)
        if external != listed:
            raise ValueError(f"交付套件扩展集合不完整: {sorted(external-listed)}")
        result["packages"] = {key: selected.get(key, "") for key in expected}
    return dict(result, manifest=str(path))
