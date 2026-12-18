"""ACP major.minor 系列 profile 解析与版本占位符展开。"""

from __future__ import annotations

import copy
import re
from pathlib import Path
from typing import Any

import yaml

ACP_VERSION_PATTERN = re.compile(r"^[vV]?(\d+)\.(\d+)(?:\.(\d+))?(?:[-+][0-9A-Za-z.-]+)?$")


def normalize_acp_version(value: str) -> str:
    """规范化 ACP 版本，并保留完整版本（仅移除可选前导 v）。"""
    version = str(value or "").strip()
    match = ACP_VERSION_PATTERN.fullmatch(version)
    if not match:
        raise ValueError(
            f"无效 ACP 版本 {value!r}；应为 4.0、4.0.1 或 v4.0.12 这类数字版本"
        )
    return version[1:] if version[:1].lower() == "v" else version


def acp_version_series(value: str) -> str:
    """从完整 ACP 版本提取 major.minor 系列。"""
    version = normalize_acp_version(value)
    major, minor, *_ = version.split(".")
    return f"{major}.{minor}"


def profile_path_for_version(profiles_dir: str | Path, value: str) -> Path:
    """返回版本对应的 major.minor 系列 profile 路径。"""
    return Path(profiles_dir) / f"{acp_version_series(value)}.yaml"


def _expand_version_placeholders(value: Any, version: str) -> Any:
    if isinstance(value, str):
        return value.replace("<acpVersion>", version)
    if isinstance(value, list):
        return [_expand_version_placeholders(item, version) for item in value]
    if isinstance(value, dict):
        return {
            key: _expand_version_placeholders(item, version)
            for key, item in value.items()
        }
    return value


def default_profiles_dir() -> Path:
    """返回随工具分发的 ACP 系列 profile 目录。"""
    return Path(__file__).resolve().parent.parent / "profiles" / "acp"


def resolve_acp_profile(
    value: str,
    profiles_dir: str | Path | None = None,
) -> dict[str, Any]:
    """加载系列 profile，并将版本占位符展开为完整 ACP 版本。"""
    version = normalize_acp_version(value)
    series = acp_version_series(version)
    path = profile_path_for_version(profiles_dir or default_profiles_dir(), version)
    if not path.is_file():
        raise FileNotFoundError(
            f"ACP {version} 对应的系列 profile 不存在：{path}；需要新增 {series}.yaml"
        )

    payload = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError(f"ACP 系列 profile 格式错误：{path}")

    profile = payload.get("profile")
    if not isinstance(profile, dict):
        raise ValueError(f"ACP 系列 profile 缺少 profile 对象：{path}")
    if str(profile.get("series") or "") != series:
        raise ValueError(
            f"ACP 系列 profile 声明不匹配：{path} 中 profile.series={profile.get('series')!r}，预期 {series!r}"
        )
    if profile.get("versionPolicy") != "major-minor-series":
        raise ValueError(
            f"ACP 系列 profile 缺少 versionPolicy=major-minor-series：{path}"
        )

    resolved = _expand_version_placeholders(copy.deepcopy(payload), version)
    resolved_profile = resolved["profile"]
    resolved_profile["acpVersion"] = version
    resolved_profile["platformVersion"] = f"v{version}"
    resolved_profile["sourceFile"] = str(path)
    return resolved
