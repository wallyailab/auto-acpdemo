"""ACP 版本与操作系统兼容性校验。"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import yaml

from acp_deploy_common.version_profile import acp_version_series, normalize_acp_version


def default_policy_path() -> Path:
    return Path(__file__).resolve().parent.parent / "scenarios" / "os-compatibility.yaml"


def load_os_compatibility_policy(path: str | Path | None = None) -> dict[str, Any]:
    policy_path = Path(path or default_policy_path())
    payload = yaml.safe_load(policy_path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict) or not isinstance(payload.get("rules"), list):
        raise ValueError(f"ACP OS 兼容策略格式错误：{policy_path}")
    return payload


def _series_tuple(value: str) -> tuple[int, int]:
    major, minor = value.split(".", 1)
    return int(major), int(minor)


def _rule_matches_series(rule: dict[str, Any], series: str) -> bool:
    value = _series_tuple(series)
    version_range = rule.get("versionRange") or {}
    minimum = version_range.get("minimumSeries")
    maximum_exclusive = version_range.get("maximumSeriesExclusive")
    if minimum and value < _series_tuple(str(minimum)):
        return False
    if maximum_exclusive and value >= _series_tuple(str(maximum_exclusive)):
        return False
    return True


def rule_for_acp_version(
    acp_version: str,
    policy: dict[str, Any] | None = None,
) -> dict[str, Any]:
    series = acp_version_series(acp_version)
    matches = [
        rule
        for rule in (policy or load_os_compatibility_policy())["rules"]
        if _rule_matches_series(rule, series)
    ]
    if len(matches) != 1:
        raise ValueError(f"ACP {series} 应唯一匹配一条 OS 兼容规则，实际为 {len(matches)} 条")
    return matches[0]


def default_os_image_for_scenario(
    acp_version: str,
    scenario_key: str,
    policy: dict[str, Any] | None = None,
) -> str:
    payload = policy or load_os_compatibility_policy()
    defaults = (payload.get("scenarioDefaults") or {}).get(scenario_key)
    if not isinstance(defaults, dict):
        raise ValueError(f"场景 {scenario_key!r} 未配置默认 OS 策略")
    series = _series_tuple(acp_version_series(acp_version))
    key = "from4.4" if series >= (4, 4) else "before4.4"
    image = defaults.get(acp_version_series(acp_version), defaults.get(key))
    if not image:
        raise ValueError(f"场景 {scenario_key!r} 要求显式提供 osImage")
    return str(image)


def validate_scenario_default_os(
    acp_version: str,
    scenario_key: str,
    resolved_image: str,
    policy: dict[str, Any] | None = None,
) -> None:
    expected = default_os_image_for_scenario(acp_version, scenario_key, policy)
    if resolved_image.strip() != expected.strip():
        raise ValueError(
            f"ACP {normalize_acp_version(acp_version)} 场景 {scenario_key} 必须使用版本策略默认镜像 "
            f"{expected}，实际解析为 {resolved_image}"
        )


def validate_os_for_acp(
    acp_version: str,
    *,
    os_family: str,
    os_version: str,
    architecture: str = "x86_64",
    policy: dict[str, Any] | None = None,
) -> None:
    version = normalize_acp_version(acp_version)
    rule = rule_for_acp_version(version, policy)
    expected_arch = str(rule.get("architecture") or "").strip()
    if expected_arch and architecture != expected_arch:
        raise ValueError(
            f"ACP {version} 当前仅支持 {expected_arch} ACP 节点镜像，实际为 {architecture}"
        )

    allowed = rule.get("allowedOperatingSystems")
    if allowed == "profile-and-image-catalog":
        return
    family_normalized = os_family.strip().casefold()
    for item in allowed or []:
        if family_normalized != str(item.get("osFamily") or "").strip().casefold():
            continue
        pattern = str(item.get("allowedVersionPattern") or "")
        if pattern and re.search(pattern, os_version.split("|", 1)[0].strip(), flags=re.IGNORECASE):
            required_kernel = str(item.get("requiredKernel") or "").strip()
            if required_kernel:
                observed_kernel = str(os_version.split("|", 1)[1] if "|" in os_version else "").strip()
                allowed_kernel = item.get("allowedKernelPattern") or re.escape(required_kernel)
                if observed_kernel and not re.fullmatch(allowed_kernel, observed_kernel):
                    raise ValueError(f"ACP {version} {os_family} {os_version} 需要匹配内核 {allowed_kernel}，实际为 {observed_kernel}")
            return
        raise ValueError(f"ACP {version} {item.get('description')}")

    supported = "；".join(str(item.get("description") or "") for item in allowed or [])
    raise ValueError(f"ACP {version} 不支持操作系统 {os_family} {os_version}；{supported}")
