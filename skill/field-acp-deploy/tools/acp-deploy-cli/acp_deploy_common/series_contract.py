"""Load the local ACP major.minor installation/Demo contract."""
from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

from .version_profile import acp_version_series, normalize_acp_version


def series_contract_path(value: str, base_dir: str | Path | None = None) -> Path:
    series = acp_version_series(value)
    root = Path(base_dir) if base_dir else Path(__file__).resolve().parent.parent / "series"
    return root / series / "contract.yaml"


def load_series_contract(value: str, base_dir: str | Path | None = None, *, allow_profile: bool = False) -> dict[str, Any]:
    version = normalize_acp_version(value)
    path = series_contract_path(version, base_dir)
    if not path.is_file():
        raise FileNotFoundError(
            f"ACP {version} 没有本地系列契约：{path}；正常安装不会在线补读文档"
        )
    payload = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if not isinstance(payload, dict) or str(payload.get("series")) != acp_version_series(version):
        raise ValueError(f"ACP 系列契约格式或 series 不匹配：{path}")
    status = payload.get("onlineDocs", {}).get("baselineStatus")
    if status != "verified" and not (allow_profile and status == "profile-only"):
        raise ValueError(f"ACP 系列契约尚未完成基线核对：{path}")
    return payload


def exact_manifest_candidates(version: str, references_dir: str | Path) -> list[Path]:
    normalized = normalize_acp_version(version)
    root = Path(references_dir)
    return [
        root / f"acp-{normalized}-package-manifest.txt",
        root / f"acp-{normalized}-download.txt",
        root / f"acp-{normalized}-download-manifest.txt",
    ]


def resolve_exact_manifest(version: str, references_dir: str | Path) -> Path:
    candidates = exact_manifest_candidates(version, references_dir)
    for path in candidates:
        if path.is_file():
            return path
    names = ", ".join(str(path) for path in candidates)
    raise FileNotFoundError(
        f"ACP {normalize_acp_version(version)} 缺少完整版本 AC 下载清单；"
        f"需要以下任一路径之一：{names}。禁止复用其它补丁版本清单"
    )
