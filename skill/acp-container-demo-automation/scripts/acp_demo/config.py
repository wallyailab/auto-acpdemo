from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Optional

import yaml


class ConfigError(ValueError):
    pass


def _expand(value: Any) -> Any:
    if isinstance(value, str):
        return re.sub(r"\$\{([A-Z0-9_]+)\}", lambda m: os.environ.get(m.group(1), m.group(0)), value)
    if isinstance(value, dict):
        return {k: _expand(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_expand(v) for v in value]
    return value


@dataclass
class Environment:
    raw: Dict[str, Any]
    path: Path

    @property
    def acp(self) -> Dict[str, Any]:
        return self.raw["acp"]

    @property
    def registry(self) -> Dict[str, Any]:
        return self.raw.get("registry", {})

    @property
    def exposure(self) -> Dict[str, Any]:
        return self.raw.get("exposure", {})

    @property
    def defaults(self) -> Dict[str, Any]:
        return self.raw.get("defaults", {})

    @property
    def demos(self) -> Dict[str, Any]:
        return self.raw.get("demos", {})

    @property
    def cluster(self) -> str:
        return self.acp["cluster"]

    @property
    def namespace(self) -> str:
        return self.acp["namespace"]

    @property
    def project(self) -> str:
        return self.acp["project"]

    def image(self, name: str, fallback: str) -> str:
        return self.registry.get("images", {}).get(name, fallback)


def load_config(path: str) -> Environment:
    file_path = Path(path).expanduser().resolve()
    if not file_path.exists():
        raise ConfigError(f"配置文件不存在: {file_path}")
    try:
        raw = _expand(yaml.safe_load(file_path.read_text(encoding="utf-8")) or {})
    except yaml.YAMLError as exc:
        raise ConfigError(f"YAML 配置无效: {exc}") from exc
    validate_config(raw)
    return Environment(raw=raw, path=file_path)


def validate_config(raw: Dict[str, Any]) -> None:
    acp = raw.get("acp")
    if not isinstance(acp, dict):
        raise ConfigError("缺少 acp 配置")
    required = ("endpoint", "cluster", "project", "namespace")
    missing = [key for key in required if not str(acp.get(key, "")).strip() or str(acp.get(key)).startswith("replace-me")]
    if missing:
        raise ConfigError("acp 配置缺少或仍使用占位值: " + ", ".join(missing))
    if not str(acp["endpoint"]).startswith(("http://", "https://")):
        raise ConfigError("acp.endpoint 必须使用 http:// 或 https://")
    if not str(acp["namespace"]).replace("-", "").replace("_", "").isalnum():
        raise ConfigError("acp.namespace 只能包含字母、数字、下划线和连字符")
    exposure = raw.get("exposure", {})
    if exposure.get("mode") not in (None, "", "ingress", "httproute", "loadbalancer", "nodeport", "internal"):
        raise ConfigError("exposure.mode 必须是 ingress、httproute、loadbalancer、nodeport 或 internal")
    if exposure.get('mode') == 'nodeport' and not exposure.get('node_address'):
        raise ConfigError('NodePort 访问需要 exposure.node_address')

