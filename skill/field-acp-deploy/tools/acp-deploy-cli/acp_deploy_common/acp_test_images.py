from __future__ import annotations
from typing import Any
from .value_fields import get, require, as_bool

DEFAULT_SOURCE_REGISTRY = "mirror.invalid"
DEFAULT_ARES_IMAGE = f"{DEFAULT_SOURCE_REGISTRY}/automation/ares:release-4.2"
DEFAULT_QA_IMAGE = f"{DEFAULT_SOURCE_REGISTRY}/automation/qaimages:helloworld"


def normalize_image_ref(ref: str) -> str:
    text = str(ref or "").strip()
    if not text:
        raise ValueError("镜像地址不能为空")
    if text.startswith("docker://"):
        return text[len("docker://") :]
    return text


def docker_ref(ref: str) -> str:
    text = normalize_image_ref(ref)
    return f"docker://{text}"


def image_basename(ref: str) -> str:
    text = normalize_image_ref(ref)
    last = text.split("/")[-1]
    if not last or ":" not in last:
        raise ValueError(f"镜像必须包含 tag：{ref}")
    return last


def default_destination_image(values: dict[str, Any], source: str) -> str:
    address = str(require(get(values, "registry.destination.address", ""), "registry.destination.address 不能为空")).strip().rstrip("/")
    namespace = str(get(values, "registry.destination.namespace", "automation") or "automation").strip().strip("/")
    return f"{address}/{namespace}/{image_basename(source)}"


def default_images(values: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        {
            "name": "ares",
            "source": DEFAULT_ARES_IMAGE,
            "destination": default_destination_image(values, DEFAULT_ARES_IMAGE),
            "envName": "",
            "required": True,
        },
        {
            "name": "qaimages-helloworld",
            "source": DEFAULT_QA_IMAGE,
            "destination": default_destination_image(values, DEFAULT_QA_IMAGE),
            "envName": "IMAGE",
            "required": False,
        },
    ]


def build_image_plan(values: dict[str, Any]) -> list[dict[str, Any]]:
    raw_items = get(values, "images.items", None)
    if raw_items is None:
        raw_items = default_images(values)
    if not isinstance(raw_items, list):
        raise ValueError("images.items 必须是 list")
    items: list[dict[str, Any]] = []
    for index, raw in enumerate(raw_items):
        if not isinstance(raw, dict):
            raise ValueError(f"images.items[{index}] 必须是 object")
        if not as_bool(raw.get("enabled"), True):
            continue
        source = normalize_image_ref(str(require(raw.get("source"), f"images.items[{index}].source 不能为空")))
        destination = normalize_image_ref(str(raw.get("destination") or default_destination_image(values, source)))
        name = str(raw.get("name") or image_basename(source).split(":", 1)[0]).strip()
        items.append(
            {
                "name": name,
                "source": source,
                "destination": destination,
                "envName": str(raw.get("envName") or "").strip(),
                "required": as_bool(raw.get("required"), True),
            }
        )
    return items


