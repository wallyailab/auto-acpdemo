#!/usr/bin/env python3
"""ctyun-relay 实例创建工具。

以下为模板示例，部署时使用目标环境配置。
- endpoint: https://relay.invalid
- regionID: 目标区域 00000000000000000000000000000000
- Ubuntu 22.04 公共镜像: b3dec590-a0a8-46e0-975f-b97e9503f69d
- 私有镜像创建: 传 --image-id <private-image-id> --image-type 0 或 --private-image
- 默认 VPC/子网: relay 推荐配置中的 AI Agent 部署子网

AK/SK 只从环境变量读取，不写入脚本、不从命令行参数读取。
"""

from __future__ import annotations

import argparse
import base64
import gzip
import hashlib
import hmac
import ipaddress
import json
import os
import pty
import re
import select
import signal
import shlex
import shutil
import subprocess
import sys
import time
import uuid
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

DEFAULT_ENDPOINT = "https://relay.invalid"
DEFAULT_REGION_ID = "00000000000000000000000000000000"
DEFAULT_VPC_ID = "00000000-0000-0000-0000-000000000001"
DEFAULT_SUBNET_ID = "00000000-0000-0000-0000-000000000002"
DEFAULT_IMAGE_ID = "b3dec590-a0a8-46e0-975f-b97e9503f69d"
DEFAULT_IMAGE_TYPE = 1
DEFAULT_FLAVOR_NAME = "s2.large.2"
DEFAULT_ACP_MASTER_FLAVOR = "s2.xlarge.2"
DEFAULT_ACP_WORKER_FLAVOR = "s2.2xlarge.2"
DEFAULT_BOOT_DISK_TYPE = "SSD"
DEFAULT_DATA_DISK_TYPE = "SSD"
DEFAULT_DATA_DISK_MODE = "VBD"
DEFAULT_AZ_NAME = "default"
DEFAULT_USER_NAME = "root"
DEFAULT_STATE_FILE = str(Path(__file__).with_name("instances-state.json"))
DEFAULT_IMAGE_CATALOG_FILE = str(Path(__file__).with_name("image-catalog.json"))
MAX_INSTANCE_LIST_API_PAGE_SIZE = 50
MAX_INSTANCE_LIST_PAGE_SIZE = 50
RESERVED_LABELS = {"owner", "team", "created-by"}
FAILED_ORDER_STATUSES = {"4", "5", "16", "17", "18", "22"}
RESOURCE_DESCRIPTION_BY = "ctyun-relay"
RESOURCE_IDENTITY_PATTERN = re.compile(r"([a-z0-9]{1,32})_([a-z0-9]{1,32})", re.IGNORECASE)
RESOURCE_DESCRIPTION_PATTERN = re.compile(r"(?:^|[;\s,])(?P<key>owner|team|by)\s*=\s*(?P<value>[a-z0-9_.:-]+)", re.IGNORECASE)


class CtyunApiError(RuntimeError):
    """保留 HTTP 状态，供删除确认区分明确的资源不存在。"""

    def __init__(self, message: str, *, status_code: int | None = None, path: str = "", error_code: str = ""):
        super().__init__(message)
        self.error_code = error_code
        self.status_code = status_code
        self.path = path
BASE_DIR = Path(__file__).resolve().parent
ACP_DEPLOY_DIR = BASE_DIR.parent
if str(ACP_DEPLOY_DIR) not in sys.path:
    sys.path.insert(0, str(ACP_DEPLOY_DIR))

from acp_deploy_common.notification import send_wecom_robot_if_configured  # noqa: E402

try:
    sys.stdout.reconfigure(line_buffering=True)
    sys.stderr.reconfigure(line_buffering=True)
except AttributeError:
    pass


def load_credentials() -> tuple[str, str]:
    ak = os.getenv("CTYUN_RELAY_AK") or os.getenv("CTYUN_AK") or os.getenv("ak") or os.getenv("AK")
    sk = os.getenv("CTYUN_RELAY_SK") or os.getenv("CTYUN_SK") or os.getenv("sk") or os.getenv("SK")
    if not ak or not sk:
        raise SystemExit("缺少 CTYUN_RELAY_AK/CTYUN_RELAY_SK 环境变量")
    return ak, sk


def load_account_auth_token() -> str:
    return str(os.getenv("ANTHROPIC_AUTH_TOKEN") or "").strip()


def credential_fingerprint(ak: str) -> str:
    """返回可持久化的 relay AK 指纹，不保存或回显 AK 原文。"""
    return "sha256:" + hashlib.sha256(ak.encode("utf-8")).hexdigest()


def account_identity_from_auth_token(token: str) -> str:
    """从代理 token 提取非敏感的 owner_team 标识，例如 exampleteam_sampleuser。"""
    value = str(token or "").strip()
    if not value:
        return ""
    match = RESOURCE_IDENTITY_PATTERN.search(value)
    return f"{match.group(1).casefold()}_{match.group(2).casefold()}" if match else ""


def resource_description_fields(value: Any) -> dict[str, str]:
    text = str(value or "")
    fields: dict[str, str] = {}
    for match in RESOURCE_DESCRIPTION_PATTERN.finditer(text):
        fields[match.group("key").casefold()] = match.group("value").casefold()
    return fields


def resource_description_matches_account(description: Any, auth_token: str) -> bool:
    fields = resource_description_fields(description)
    identity = account_identity_from_auth_token(auth_token)
    if not identity:
        return False
    owner = fields.get("owner", "")
    team = fields.get("team", "")
    by = fields.get("by", "")
    return bool(owner and team and by == RESOURCE_DESCRIPTION_BY and f"{team}_{owner}" == identity)


def relay_owner_identity(ak: str) -> str:
    """Read owner metadata only from records matching this Relay credential."""
    token = load_account_auth_token()
    ledger = os.environ.get("CTYUN_OWNER_LEDGER")
    if not ledger:
        return token
    fingerprint = credential_fingerprint(ak)
    rows = json.loads(Path(ledger).read_text(encoding="utf-8"))["instances"]
    identities = set()
    for row in rows:
        if row.get("creatorCredentialFingerprint") != fingerprint:
            continue
        fields = resource_description_fields(row.get("description"))
        if fields.get("by") == RESOURCE_DESCRIPTION_BY and fields.get("team") and fields.get("owner"):
            identities.add(fields["team"] + "_" + fields["owner"])
    if len(identities) != 1 or not RESOURCE_IDENTITY_PATTERN.fullmatch(next(iter(identities))):
        raise SystemExit("无法从当前 Relay 账号台账唯一确认资源归属")
    identity = identities.pop()
    if token and account_identity_from_auth_token(token) != identity:
        raise SystemExit("资源归属与当前账号不一致")
    return identity


def resource_description_for_account(auth_token: str) -> str:
    identity = account_identity_from_auth_token(auth_token)
    if not identity:
        raise SystemExit("ANTHROPIC_AUTH_TOKEN 未包含可识别的 team_owner 标识，拒绝创建无归属描述的资源")
    team, owner = identity.split("_", 1)
    return f"owner={owner};team={team};by={RESOURCE_DESCRIPTION_BY}"


def resource_description_value(resource: dict[str, Any]) -> str:
    for key in ("description", "instanceDescription", "remark", "resourceDescription"):
        value = resource.get(key)
        if value not in (None, ""):
            return str(value)
    labels = resource.get("labelList") or resource.get("labels") or []
    if isinstance(labels, list):
        fields = {}
        for item in labels:
            if not isinstance(item, dict):
                continue
            key = str(item.get("labelKey") or item.get("key") or "").casefold()
            value = str(item.get("labelValue") or item.get("value") or "")
            if key in {"owner", "team", "created-by", "createdby"} and value:
                fields[key] = value
        if fields.get("owner") and fields.get("team"):
            created_by = fields.get("created-by") or fields.get("createdby") or RESOURCE_DESCRIPTION_BY
            return f"owner={fields['owner']};team={fields['team']};by={created_by}"
    return ""


def load_public_key(path: str | None) -> tuple[str, str]:
    candidates = [Path(path).expanduser()] if path else [
        Path.home() / ".ssh/id_rsa.pub",
        Path.home() / ".ssh/id_ed25519.pub",
        Path.home() / ".ssh/id_ecdsa.pub",
    ]
    for candidate in candidates:
        if candidate.exists():
            value = candidate.read_text().strip()
            if value:
                return str(candidate), value
    raise SystemExit("未找到本机 SSH 公钥，可用 --ssh-public-key 指定")


def load_image_catalog(path: str) -> list[dict[str, Any]]:
    catalog_path = Path(path).expanduser()
    if not catalog_path.exists():
        return []
    payload = json.loads(catalog_path.read_text())
    images = payload.get("images") if isinstance(payload, dict) else payload
    if not isinstance(images, list):
        raise SystemExit(f"镜像 catalog 格式错误：{catalog_path}")
    normalized: list[dict[str, Any]] = []
    for item in images:
        if not isinstance(item, dict):
            continue
        image_id = str(item.get("imageID") or "").strip()
        image_name = str(item.get("imageName") or "").strip()
        if not image_id or not image_name:
            continue
        record = dict(item)
        record["imageID"] = image_id
        record["imageName"] = image_name
        aliases = record.get("aliases") or []
        if isinstance(aliases, str):
            aliases = [aliases]
        record["aliases"] = [str(alias).strip() for alias in aliases if str(alias).strip()]
        record["imageType"] = parse_image_type(record.get("imageType", 0))
        record["defaultUser"] = str(record.get("defaultUser") or DEFAULT_USER_NAME).strip() or DEFAULT_USER_NAME
        record["defaultPassword"] = str(record.get("defaultPassword") or "")
        record["defaultPasswordEnv"] = str(record.get("defaultPasswordEnv") or "").strip()
        record["postCreateInjectSshKey"] = bool(record.get("postCreateInjectSshKey", bool(record["defaultPassword"] or record["defaultPasswordEnv"])))
        normalized.append(record)
    return normalized


def image_catalog_public_view(catalog: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {
            "imageID": item.get("imageID"),
            "imageName": item.get("imageName"),
            "aliases": item.get("aliases"),
            "imageType": item.get("imageType"),
            "osFamily": item.get("osFamily"),
            "osVersion": item.get("osVersion"),
            "architecture": item.get("architecture"),
            "defaultUser": item.get("defaultUser"),
            "defaultPasswordConfigured": bool(item.get("defaultPassword")),
            "defaultPasswordEnv": item.get("defaultPasswordEnv"),
            "postCreateInjectSshKey": item.get("postCreateInjectSshKey"),
        }
        for item in catalog
    ]


def normalize_image_catalog_name(value: str) -> str:
    return re.sub(r"[\s_\-]+", "", value.strip().casefold())


def image_catalog_names(item: dict[str, Any]) -> set[str]:
    values = [str(item.get("imageName") or "")]
    values.extend(str(alias) for alias in (item.get("aliases") or []))
    return {normalize_image_catalog_name(value) for value in values if value.strip()}


def find_image_catalog_entry(catalog: list[dict[str, Any]], *, image_id: str = "", image_name: str = "") -> dict[str, Any] | None:
    if image_id:
        for item in catalog:
            if item.get("imageID") == image_id:
                return item
        return None
    if image_name:
        normalized_name = normalize_image_catalog_name(image_name)
        matches = [item for item in catalog if normalized_name in image_catalog_names(item)]
        if not matches:
            return None
        if len(matches) > 1:
            choices = ", ".join(f"{item.get('imageName')}={item.get('imageID')}" for item in matches)
            raise SystemExit(f"镜像名不唯一，请改用 --image-id。候选：{choices}")
        return matches[0]
    return None


def resolve_image_args(args: argparse.Namespace, catalog: list[dict[str, Any]]) -> dict[str, Any] | None:
    entry = None
    if getattr(args, "image_name", ""):
        entry = find_image_catalog_entry(catalog, image_name=args.image_name)
        if entry:
            args.image_id = entry["imageID"]
            args.image_type = entry["imageType"]
            if args.user_name == DEFAULT_USER_NAME:
                args.user_name = entry.get("defaultUser") or DEFAULT_USER_NAME
        else:
            if args.image_type == 0:
                raise SystemExit(f"镜像 catalog 中找不到 imageName={args.image_name}；私有镜像必须提供 --image-id 或先维护 catalog 映射")
            args.image_id = args.image_name
            args.image_type = 1
            print(f"镜像 catalog 未命中 imageName={args.image_name}，按公共镜像处理：imageID={args.image_id} imageType=1", flush=True)
    else:
        entry = find_image_catalog_entry(catalog, image_id=args.image_id)
    return entry


def json_dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, indent=2)


def print_json(title: str, value: Any) -> None:
    print(title)
    print(json_dumps(value))


def now_iso() -> str:
    return datetime.utcnow().replace(microsecond=0).isoformat() + "Z"


def load_state(path: str) -> dict[str, Any]:
    state_path = Path(path).expanduser()
    if not state_path.exists():
        return {"version": 1, "instances": [], "orders": [], "havips": [], "events": []}
    state = json.loads(state_path.read_text())
    state.setdefault("version", 1)
    state.setdefault("instances", [])
    state.setdefault("orders", [])
    state.setdefault("havips", [])
    state.setdefault("events", [])
    return state


def save_state(path: str, state: dict[str, Any]) -> None:
    state_path = Path(path).expanduser()
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state["updatedAt"] = now_iso()
    state_path.write_text(json_dumps(state) + "\n")
    try:
        state_path.chmod(0o600)
    except OSError:
        pass
    print(f"状态台账已更新：{state_path}")


def write_result(path: str, result: dict[str, Any]) -> None:
    result_path = Path(path).expanduser()
    result_path.parent.mkdir(parents=True, exist_ok=True)
    result_path.write_text(json_dumps(result) + "\n")
    try:
        result_path.chmod(0o600)
    except OSError:
        pass
    print(f"结果已写入：{result_path}")


def find_record(records: list[dict[str, Any]], key: str, value: str) -> dict[str, Any] | None:
    for record in records:
        if record.get(key) == value:
            return record
    return None


def upsert_record(records: list[dict[str, Any]], key: str, value: str, patch: dict[str, Any]) -> dict[str, Any]:
    existing = find_record(records, key, value)
    if existing is None:
        records.append(patch)
        return patch
    existing.update(patch)
    return existing


def update_state_for_create(state_file: str, result: dict[str, Any]) -> None:
    state = load_state(state_file)
    timestamp = now_iso()
    creator_credential_fingerprint = str(result.get("creatorCredentialFingerprint") or "").strip()
    run_id = str(result.get("runId") or "").strip()
    scenario_key = str(result.get("scenarioKey") or "").strip()
    group_key = str(result.get("groupKey") or "").strip()
    order_by_instance_id: dict[str, dict[str, Any]] = {}

    if not creator_credential_fingerprint:
        raise RuntimeError("创建结果缺少 creatorCredentialFingerprint，拒绝写入无账号归属的实例台账")

    for order in result.get("orders", []):
        master_order_id = order.get("masterOrderID")
        if not master_order_id:
            continue
        order_record = {
            "masterOrderID": master_order_id,
            "masterOrderNO": order.get("masterOrderNO"),
            "name": order.get("name"),
            "type": "create",
            "instanceIDList": order.get("instanceIDList") or [],
            "updatedAt": timestamp,
        }
        existing_order = find_record(state["orders"], "masterOrderID", master_order_id)
        if existing_order and existing_order.get("createdAt"):
            order_record["createdAt"] = existing_order["createdAt"]
        else:
            order_record["createdAt"] = timestamp
        upsert_record(state["orders"], "masterOrderID", master_order_id, order_record)
        for instance_id in order_record["instanceIDList"]:
            order_by_instance_id[instance_id] = order_record

    seen_instance_ids: set[str] = set()
    for instance in result.get("instances", []):
        instance_id = instance.get("instanceID")
        if not instance_id:
            continue
        seen_instance_ids.add(instance_id)
        existing_instance = find_record(state["instances"], "instanceID", instance_id) or {}
        order = order_by_instance_id.get(instance_id, {})
        flavor = instance.get("flavor") or {}
        image = instance.get("image") or {}
        instance_status = instance.get("instanceStatus") or existing_instance.get("instanceStatus")
        instance_record = {
            "instanceID": instance_id,
            "instanceName": instance.get("instanceName"),
            "description": resource_description_value(instance) or existing_instance.get("description"),
            "displayName": instance.get("displayName"),
            "privateIP": instance.get("privateIP"),
            "instanceStatus": instance_status,
            "lifecycle": "running" if instance_status == "running" else existing_instance.get("lifecycle", "created"),
            "regionID": instance.get("regionID") or existing_instance.get("regionID"),
            "vpcID": instance.get("vpcID") or existing_instance.get("vpcID"),
            "subnetIDList": instance.get("subnetIDList") or existing_instance.get("subnetIDList") or [],
            "networkCardList": instance.get("networkCardList") or existing_instance.get("networkCardList") or [],
            "runId": run_id or existing_instance.get("runId"),
            "scenarioKey": scenario_key or existing_instance.get("scenarioKey"),
            "groupKey": group_key or existing_instance.get("groupKey"),
            "networkCardID": instance.get("networkCardID") or existing_instance.get("networkCardID") or "",
            "networkCardState": instance.get("networkCardState") or existing_instance.get("networkCardState", "unknown"),
            "attachedVolume": instance.get("attachedVolume"),
            "expiredTime": instance.get("expiredTime"),
            "flavorName": flavor.get("flavorName"),
            "flavorID": flavor.get("flavorID"),
            "flavorCPU": flavor.get("flavorCPU"),
            "flavorRAM": flavor.get("flavorRAM"),
            "imageID": image.get("imageID"),
            "imageName": image.get("imageName"),
            "masterOrderID": order.get("masterOrderID") or existing_instance.get("masterOrderID"),
            "masterOrderNO": order.get("masterOrderNO") or existing_instance.get("masterOrderNO"),
            "orderName": order.get("name") or existing_instance.get("orderName"),
            "creatorCredentialFingerprint": creator_credential_fingerprint,
            "createdAt": existing_instance.get("createdAt", timestamp),
            "lastSeenAt": timestamp,
            "updatedAt": timestamp,
        }
        upsert_record(state["instances"], "instanceID", instance_id, instance_record)

    for instance_id, order in order_by_instance_id.items():
        if instance_id in seen_instance_ids:
            continue
        existing_instance = find_record(state["instances"], "instanceID", instance_id) or {}
        instance_record = dict(existing_instance)
        instance_record.update(
            {
                "instanceID": instance_id,
                "instanceStatus": existing_instance.get("instanceStatus", "partial"),
                "lifecycle": existing_instance.get("lifecycle", "partial"),
                "masterOrderID": order.get("masterOrderID") or existing_instance.get("masterOrderID"),
                "masterOrderNO": order.get("masterOrderNO") or existing_instance.get("masterOrderNO"),
                "orderName": order.get("name") or existing_instance.get("orderName"),
                "creatorCredentialFingerprint": creator_credential_fingerprint,
                "runId": run_id or existing_instance.get("runId"),
                "scenarioKey": scenario_key or existing_instance.get("scenarioKey"),
                "groupKey": group_key or existing_instance.get("groupKey"),
                "createdAt": existing_instance.get("createdAt", timestamp),
                "updatedAt": timestamp,
            }
        )
        upsert_record(state["instances"], "instanceID", instance_id, instance_record)

    save_state(state_file, state)


def update_state_for_release(state_file: str, result: dict[str, Any], waited: bool) -> None:
    """记录释放结果；本地台账是缓存，不再是远端资源操作的前置条件。"""
    state = load_state(state_file)
    timestamp = now_iso()
    final_status = result.get("finalReleaseStatus") or {}
    creator_fingerprint = str(result.get("creatorCredentialFingerprint") or "").strip()

    for detail in result.get("details", []):
        instance_id = detail.get("instanceID")
        if not instance_id:
            continue
        existing_instance = find_record(state["instances"], "instanceID", instance_id) or {}
        raw_status = final_status.get(instance_id) if waited else None
        released = waited and raw_status in (None, "unsubscribed")
        lifecycle = "released" if released else "release_requested"
        instance_record = dict(existing_instance)
        instance_record.update(
            {
                "instanceID": instance_id,
                "instanceName": detail.get("instanceName") or existing_instance.get("instanceName"),
                "displayName": detail.get("displayName") or existing_instance.get("displayName"),
                "description": detail.get("description") or existing_instance.get("description"),
                "privateIP": detail.get("privateIP") or existing_instance.get("privateIP"),
                "instanceStatus": "released" if released else raw_status or detail.get("instanceStatus"),
                "lifecycle": lifecycle,
                "regionID": detail.get("regionID") or existing_instance.get("regionID"),
                "vpcID": detail.get("vpcID") or existing_instance.get("vpcID"),
                "creatorCredentialFingerprint": creator_fingerprint or existing_instance.get("creatorCredentialFingerprint"),
                "releaseRequestedAt": existing_instance.get("releaseRequestedAt", timestamp),
                "releasedAt": timestamp if released else existing_instance.get("releasedAt"),
                "releaseResponse": result.get("deleteResponse"),
                "updatedAt": timestamp,
            }
        )
        upsert_record(state["instances"], "instanceID", instance_id, instance_record)

    save_state(state_file, state)


class CtyunRelayClient:
    def __init__(self, endpoint: str, ak: str, sk: str, timeout: int = 60):
        self.endpoint = endpoint.rstrip("/")
        self.ak = ak
        self.sk = sk
        self.timeout = timeout

    @staticmethod
    def eop_date_now() -> str:
        # relay 文档要求按 Asia/Shanghai 口径生成 YYYYMMDDTHHMMSSZ。
        return (datetime.utcnow() + timedelta(hours=8)).strftime("%Y%m%dT%H%M%SZ")

    def sign_headers(self, body_bytes: bytes = b"", query: str = "") -> dict[str, str]:
        reqid = str(uuid.uuid4())
        eopdate = self.eop_date_now()
        date = eopdate[:8]
        body_hash = hashlib.sha256(body_bytes).hexdigest()
        signing_string = (
            f"ctyun-eop-request-id:{reqid}\n"
            f"eop-date:{eopdate}\n"
            "\n"
            f"{query}\n"
            f"{body_hash}"
        )
        ktime = hmac.new(self.sk.encode(), eopdate.encode(), hashlib.sha256).digest()
        kak = hmac.new(ktime, self.ak.encode(), hashlib.sha256).digest()
        kdate = hmac.new(kak, date.encode(), hashlib.sha256).digest()
        signature = base64.b64encode(hmac.new(kdate, signing_string.encode(), hashlib.sha256).digest()).decode()
        return {
            "Content-Type": "application/json",
            "ctyun-eop-request-id": reqid,
            "eop-date": eopdate,
            "Eop-Authorization": f"{self.ak} Headers=ctyun-eop-request-id;eop-date Signature={signature}",
        }

    def call(self, method: str, path: str, params: dict[str, Any] | None = None, body: dict[str, Any] | None = None, timeout: int | None = None) -> dict[str, Any]:
        query = urllib.parse.urlencode(sorted((params or {}).items()), doseq=True)
        body_bytes = b"" if body is None else json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        url = self.endpoint + path + (("?" + query) if query else "")
        request = urllib.request.Request(
            url,
            data=(body_bytes if method != "GET" else None),
            headers=self.sign_headers(body_bytes=body_bytes, query=query),
            method=method,
        )
        try:
            with urllib.request.urlopen(request, timeout=timeout or self.timeout) as response:
                text = response.read().decode("utf-8", "replace")
                http_status = response.status
        except urllib.error.HTTPError as error:
            text = error.read().decode("utf-8", "replace")
            http_status = error.code

        try:
            payload = json.loads(text)
        except Exception:
            payload = {"raw": text}

        if http_status >= 400:
            raise CtyunApiError(
                f"HTTP {http_status} {path}: {json.dumps(payload, ensure_ascii=False)[:2000]}",
                status_code=http_status,
                path=path,
            )
        if isinstance(payload, dict) and payload.get("statusCode") not in (None, 800):
            if http_status == 200 and payload.get("statusCode") == 900 and path == "/v4/vpc/havip/show":
                raise CtyunApiError("HAVIP 查询失败 " + str(payload.get("errorCode")),
                                    status_code=http_status, path=path, error_code=payload.get("errorCode"))
            raise RuntimeError(f"API 失败 {path}: " + json_dumps(payload))
        return payload

    def verify_flavor(self, region_id: str, az_name: str, flavor_name: str) -> dict[str, Any]:
        payload = self.call(
            "POST",
            "/v4/ecs/flavor/list",
            body={"regionID": region_id, "azName": az_name, "flavorName": flavor_name},
        )
        flavors = (payload.get("returnObj") or {}).get("flavorList") or []
        matched = [flavor for flavor in flavors if flavor.get("flavorName") == flavor_name]
        if not matched:
            raise RuntimeError(f"未在 flavor/list 返回中找到规格 {flavor_name}")
        flavor = matched[0]
        if flavor.get("available") is not True:
            raise RuntimeError(f"规格 {flavor_name} 当前不可用: {json.dumps(flavor, ensure_ascii=False)}")
        return {key: flavor.get(key) for key in ["flavorName", "flavorID", "flavorCPU", "flavorRAM", "flavorSeries", "available", "azList"]}

    def query_order(self, master_order_id: str) -> dict[str, Any]:
        return self.call("GET", "/v4/ecs/order/query-uuid", params={"masterOrderID": master_order_id})

    def update_instance_description(self, region_id: str, instance_id: str, description: str) -> dict[str, Any]:
        return self.call(
            "POST",
            "/v4/ecs/update-instance",
            body={"regionID": region_id, "instanceID": instance_id, "description": description},
        )

    def instance_detail(self, region_id: str, instance_id: str) -> dict[str, Any]:
        return self.call("GET", "/v4/ecs/instance-details", params={"regionID": region_id, "instanceID": instance_id})

    def list_instances(
        self,
        region_id: str,
        *,
        az_name: str = "",
        page_no: int = 1,
        page_size: int = 100,
        state: str = "",
        keyword: str = "",
        instance_name: str = "",
        instance_ids: list[str] | None = None,
        vpc_id: str = "",
        project_id: str = "",
        label_list: list[dict[str, str]] | None = None,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {
            "regionID": region_id,
            "pageNo": page_no,
            "pageSize": page_size,
        }
        optional_values = {
            "azName": az_name,
            "state": state,
            "keyword": keyword,
            "instanceName": instance_name,
            "vpcID": vpc_id,
            "projectID": project_id,
        }
        body.update({key: value for key, value in optional_values.items() if value})
        if instance_ids:
            body["instanceIDList"] = ",".join(instance_ids)
        if label_list:
            body["labelList"] = label_list
        return self.call("POST", "/v4/ecs/list-instances", body=body)

    def instance_status_list(self, region_id: str, instance_ids: list[str]) -> dict[str, Any]:
        return self.call(
            "POST",
            "/v4/ecs/instance-status-list",
            body={
                "regionID": region_id,
                "instanceIDList": ",".join(instance_ids),
                "pageNo": 1,
                "pageSize": min(max(len(instance_ids), 1), 50),
            },
        )

    def batch_stop_instances(self, region_id: str, instance_ids: list[str], force: bool) -> dict[str, Any]:
        return self.call(
            "POST",
            "/v4/ecs/batch-stop-instances",
            body={"regionID": region_id, "instanceIDList": ",".join(instance_ids), "force": force},
        )

    def batch_delete_instances(self, region_id: str, instance_ids: list[str]) -> dict[str, Any]:
        # 目标区域 不要带 deleteVolume/deleteEip；随主机创建的系统盘/数据盘默认随主机释放。
        return self.call(
            "POST",
            "/v4/ecs/batch-delete-instances",
            body={"regionID": region_id, "instanceIDList": ",".join(instance_ids)},
        )

    def query_async_result(self, region_id: str, job_id: str) -> dict[str, Any]:
        return self.call("GET", "/v4/ecs/query-async-result", params={"regionID": region_id, "jobID": job_id})

    def havip_create(
        self,
        region_id: str,
        subnet_id: str,
        *,
        vpc_id: str = "",
        ip_address: str = "",
        vip_type: str = "v4",
        description: str = "",
        client_token: str | None = None,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {
            "clientToken": client_token or str(uuid.uuid4()),
            "regionID": region_id,
            "subnetID": subnet_id,
            "vipType": vip_type,
        }
        if vpc_id:
            body["networkID"] = vpc_id
        if ip_address:
            body["ipAddress"] = ip_address
        if description:
            body["description"] = description
        return self.call("POST", "/v4/vpc/havip/create", body=body)

    def ip_reserve(
        self,
        *,
        region_id: str,
        vpc_id: str,
        subnet_id: str,
        ip_address: str = "",
        family: str = "",
        description: str = "",
    ) -> dict[str, Any]:
        body: dict[str, str] = {
            "regionID": region_id,
            "vpcID": vpc_id,
            "subnetID": subnet_id,
        }
        if ip_address:
            body["ip"] = ip_address
        if family:
            body["family"] = family
        if description:
            body["description"] = description
        return self.call("POST", "/relay/v1/ip/reserve", body=body)

    def ip_list(self) -> dict[str, Any]:
        return self.call("GET", "/relay/v1/ip/list")

    def havip_list(
        self,
        region_id: str,
        *,
        havip_id: str = "",
        vpc_id: str = "",
        subnet_id: str = "",
    ) -> dict[str, Any]:
        filters = []
        for key, value in (("haVipID", havip_id), ("vpcID", vpc_id), ("subnetID", subnet_id)):
            if value:
                filters.append({"key": key, "value": value})
        body: dict[str, Any] = {
            "clientToken": str(uuid.uuid4()),
            "regionID": region_id,
        }
        if filters:
            body["filters"] = filters
        return self.call("POST", "/v4/vpc/havip/list", body=body)

    def havip_show(self, region_id: str, havip_id: str) -> dict[str, Any]:
        return self.call(
            "GET",
            "/v4/vpc/havip/show",
            params={"regionID": region_id, "haVipID": havip_id},
        )

    def havip_bind(
        self,
        region_id: str,
        havip_id: str,
        instance_id: str,
        network_interface_id: str,
        *,
        resource_type: str = "VM",
        client_token: str | None = None,
    ) -> dict[str, Any]:
        return self.call(
            "POST",
            "/v4/vpc/havip/bind",
            body={
                "clientToken": client_token or str(uuid.uuid4()),
                "regionID": region_id,
                "resourceType": resource_type,
                "haVipID": havip_id,
                "instanceID": instance_id,
                "networkInterfaceID": network_interface_id,
            },
        )

    def havip_unbind(
        self,
        region_id: str,
        havip_id: str,
        instance_id: str,
        network_interface_id: str,
        *,
        resource_type: str = "VM",
        client_token: str | None = None,
    ) -> dict[str, Any]:
        return self.call(
            "POST",
            "/v4/vpc/havip/unbind",
            body={
                "clientToken": client_token or str(uuid.uuid4()),
                "regionID": region_id,
                "resourceType": resource_type,
                "haVipID": havip_id,
                "instanceID": instance_id,
                "networkInterfaceID": network_interface_id,
            },
        )

    def havip_delete(
        self,
        region_id: str,
        havip_id: str,
        *,
        client_token: str | None = None,
    ) -> dict[str, Any]:
        return self.call(
            "POST",
            "/v4/vpc/havip/delete",
            body={
                "clientToken": client_token or str(uuid.uuid4()),
                "regionID": region_id,
                "haVipID": havip_id,
            },
        )


@dataclass
class CreateSpec:
    name_prefix: str
    flavor_name: str
    count: int
    boot_disk_size: int
    boot_disk_type: str
    data_disk_sizes: list[int]
    mount_data_disk: str | None
    per_instance: bool


def validate_mount_path(path: str) -> str:
    if not path.startswith("/"):
        raise SystemExit("--mount-data-disk 必须是绝对路径，例如 /cpaas")
    if not re.fullmatch(r"/[A-Za-z0-9._/-]+", path):
        raise SystemExit("--mount-data-disk 只允许字母、数字、点、下划线、短横线和斜杠")
    return path


def render_mount_script(mount_path: str) -> str:
    quoted_mount_path = shlex.quote(mount_path)
    return f"""#!/bin/bash
set -euo pipefail
exec > >(tee -a /var/log/ctyun-mount-data-disk.log) 2>&1
MOUNT_PATH={quoted_mount_path}
mkdir -p "$MOUNT_PATH"
if findmnt -rn "$MOUNT_PATH" >/dev/null 2>&1; then
  exit 0
fi
pick=""
for dev in /dev/vdb /dev/vdc /dev/vdd /dev/vde /dev/xvdb /dev/xvdc /dev/xvdd; do
  if [ -b "$dev" ] && ! findmnt -rn "$dev" >/dev/null 2>&1; then
    pick="$dev"
    break
  fi
done
if [ -z "$pick" ]; then
  echo "No unmounted data disk found for $MOUNT_PATH" >&2
  exit 1
fi
if ! blkid "$pick" >/dev/null 2>&1; then
  mkfs.ext4 -F "$pick"
fi
uuid=$(blkid -s UUID -o value "$pick")
if ! grep -q "UUID=$uuid" /etc/fstab; then
  echo "UUID=$uuid $MOUNT_PATH ext4 defaults,nofail 0 2" >> /etc/fstab
fi
mount "$MOUNT_PATH"
"""


def render_user_data(public_key: str, mount_data_disk: str | None) -> str:
    lines = [
        "#cloud-config",
        "ssh_authorized_keys:",
        f"  - {public_key}",
    ]
    if mount_data_disk:
        mount_path = validate_mount_path(mount_data_disk)
        script = render_mount_script(mount_path)
        encoded_script = base64.b64encode(gzip.compress(script.encode("utf-8"))).decode()
        lines.extend(
            [
                "write_files:",
                "  - path: /usr/local/sbin/ctyun-mount-data-disk.sh",
                "    permissions: '0755'",
                "    owner: root:root",
                "    encoding: gz+b64",
                f"    content: {encoded_script}",
                "runcmd:",
                "  - [ bash, /usr/local/sbin/ctyun-mount-data-disk.sh ]",
            ]
        )
    cloud_config = "\n".join(lines) + "\n"
    return base64.b64encode(cloud_config.encode("utf-8")).decode()


def parse_image_type(value: str | int) -> int:
    if isinstance(value, int):
        image_type = value
    else:
        normalized = str(value).strip().lower()
        aliases = {
            "0": 0,
            "private": 0,
            "private-image": 0,
            "私有": 0,
            "私有镜像": 0,
            "1": 1,
            "public": 1,
            "public-image": 1,
            "公共": 1,
            "公共镜像": 1,
        }
        if normalized not in aliases:
            raise argparse.ArgumentTypeError("imageType 只能是 0/private/私有镜像 或 1/public/公共镜像")
        image_type = aliases[normalized]
    if image_type not in {0, 1}:
        raise argparse.ArgumentTypeError("imageType 只能是 0（私有镜像）或 1（公共镜像）")
    return image_type


def parse_label(raw: str) -> tuple[str, str]:
    if "=" not in raw:
        raise SystemExit(f"标签格式错误：{raw}，应为 key=value")
    key, value = raw.split("=", 1)
    if key in RESERVED_LABELS:
        raise SystemExit(f"禁止自带 relay 保留标签：{key}")
    if not key or not value:
        raise SystemExit(f"标签 key/value 不能为空：{raw}")
    if len(key) > 32 or len(value) > 32:
        raise SystemExit(f"标签 key/value 不能超过 32 字符：{raw}")
    return key, value


def build_labels(args: argparse.Namespace) -> list[dict[str, str]]:
    labels: list[dict[str, str]] = []
    if args.ttl_hours is not None:
        if args.ttl_hours <= 0 or args.ttl_hours > 8:
            raise SystemExit("--ttl-hours 必须在 0 到 8 之间")
        expire_at = int(time.time() + args.ttl_hours * 3600 - 60)
        labels.append({"labelKey": "expire-date", "labelValue": str(expire_at)})
    if args.batch_label:
        labels.append({"labelKey": "batch", "labelValue": args.name_prefix[:32]})
    for raw in args.label or []:
        key, value = parse_label(raw)
        labels.append({"labelKey": key, "labelValue": value})
    if len(labels) > 7:
        raise SystemExit("自定义 label 最多 7 个；relay 还会自动注入 owner/team/created-by")
    return labels


def build_create_body(args: argparse.Namespace, spec: CreateSpec, public_key: str, name: str, count: int) -> dict[str, Any]:
    labels = build_labels(args)
    body: dict[str, Any] = {
        "clientToken": str(uuid.uuid4()),
        "regionID": args.region_id,
        "azName": args.az_name,
        "instanceName": name,
        "displayName": name.replace("-{R:3}", ""),
        "flavorName": spec.flavor_name,
        "imageType": args.image_type,
        "imageID": args.image_id,
        "bootDiskType": spec.boot_disk_type,
        "bootDiskSize": spec.boot_disk_size,
        "vpcID": args.vpc_id,
        "onDemand": True,
        "extIP": "0",
        "networkCardList": [{"subnetID": args.subnet_id, "isMaster": True}],
        "userName": args.user_name,
        "userData": render_user_data(public_key, spec.mount_data_disk),
        "orderCount": count,
    }
    if spec.data_disk_sizes:
        body["dataDiskList"] = [
            {"diskMode": args.data_disk_mode, "diskType": args.data_disk_type, "diskSize": size}
            for size in spec.data_disk_sizes
        ]
    if labels:
        body["labelList"] = labels
    description = str(getattr(args, "resource_description", "") or "").strip()
    if description:
        body["description"] = description
    return body


def sanitize_body_for_print(body: dict[str, Any]) -> dict[str, Any]:
    sanitized = dict(body)
    if "userData" in sanitized:
        sanitized["userData"] = f"<base64 length={len(str(sanitized['userData']))}>"
    return sanitized


def iter_request_bodies(args: argparse.Namespace, spec: CreateSpec, public_key: str) -> list[tuple[str, dict[str, Any]]]:
    bodies: list[tuple[str, dict[str, Any]]] = []
    if spec.per_instance:
        width = max(2, len(str(spec.count)))
        for index in range(1, spec.count + 1):
            name = f"{spec.name_prefix}-{index:0{width}d}"
            bodies.append((name, build_create_body(args, spec, public_key, name, 1)))
    else:
        name = spec.name_prefix if spec.count == 1 else f"{spec.name_prefix}-{{R:3}}"
        bodies.append((spec.name_prefix, build_create_body(args, spec, public_key, name, spec.count)))
    return bodies


def normalize_network_cards(instance: dict[str, Any]) -> list[dict[str, Any]]:
    raw_cards = instance.get("networkCardList") or []
    if not isinstance(raw_cards, list):
        return []
    cards: list[dict[str, Any]] = []
    for raw_card in raw_cards:
        if not isinstance(raw_card, dict):
            continue
        card = {
            "networkCardID": raw_card.get("networkCardID"),
            "subnetID": raw_card.get("subnetID"),
            "privateIP": raw_card.get("privateIP") or raw_card.get("privateIp"),
            "isMaster": raw_card.get("isMaster"),
        }
        if raw_card.get("vpcID") is not None:
            card["vpcID"] = raw_card.get("vpcID")
        if raw_card.get("macAddress") is not None:
            card["macAddress"] = raw_card.get("macAddress")
        cards.append(card)
    return cards


def primary_network_card_id(network_cards: list[dict[str, Any]]) -> str:
    masters = [
        str(card.get("networkCardID") or "").strip()
        for card in network_cards
        if card.get("isMaster") is True and str(card.get("networkCardID") or "").strip()
    ]
    if len(masters) == 1:
        return masters[0]
    if not masters and len(network_cards) == 1:
        value = str(network_cards[0].get("networkCardID") or "").strip()
        if value:
            return value
    return ""


def summarize_instance(region_id: str, detail_response: dict[str, Any], instance_id: str) -> dict[str, Any]:
    instance = detail_response.get("returnObj") or {}
    network_cards = normalize_network_cards(instance)
    return {
        "instanceID": instance_id,
        "instanceName": instance.get("instanceName"),
        "displayName": instance.get("displayName"),
        "instanceStatus": instance.get("instanceStatus"),
        "description": resource_description_value(instance),
        "privateIP": instance.get("privateIP"),
        "image": instance.get("image"),
        "flavor": instance.get("flavor"),
        "vpcID": instance.get("vpcID"),
        "subnetIDList": instance.get("subnetIDList"),
        "networkCardList": network_cards,
        "networkCardID": primary_network_card_id(network_cards),
        "networkCardState": "known" if primary_network_card_id(network_cards) else "unknown",
        "attachedVolume": instance.get("attachedVolume"),
        "expiredTime": instance.get("expiredTime"),
        "regionID": region_id,
    }


def compact_value(value: Any, limit: int = 80) -> str:
    if value in (None, ""):
        return ""
    if isinstance(value, dict):
        for key in ("flavorName", "flavor", "imageName", "name", "imageID", "id"):
            if value.get(key):
                return compact_value(value.get(key), limit)
        text = json.dumps(value, ensure_ascii=False, default=str)
    else:
        text = str(value)
    text = " ".join(text.split())
    if len(text) > limit:
        return text[: limit - 3] + "..."
    return text


def build_create_notification_markdown(args: argparse.Namespace, result: dict[str, Any]) -> str:
    instances = result.get("instances") if isinstance(result.get("instances"), list) else []
    orders = result.get("orders") if isinstance(result.get("orders"), list) else []
    title = str(getattr(args, "name_prefix", "") or getattr(args, "batch", "") or "ctyun").strip()
    lines = [
        "**ACP 云主机创建完成**",
        f"- 批次：`{title}`",
        f"- 订单数：{len(orders)}",
        f"- 机器数：{len(instances)}",
    ]
    if instances:
        lines.append("- 机器：")
        for index, instance in enumerate(instances[:20], 1):
            name = compact_value(instance.get("displayName") or instance.get("instanceName") or instance.get("instanceID"), 60)
            ip = compact_value(instance.get("privateIP"), 40)
            status = compact_value(instance.get("instanceStatus"), 40)
            flavor = compact_value(instance.get("flavor"), 50)
            image = compact_value(instance.get("image"), 50)
            parts = [f"{index}. `{name}`"]
            if ip:
                parts.append(f"IP `{ip}`")
            if status:
                parts.append(f"状态 `{status}`")
            if flavor:
                parts.append(f"规格 `{flavor}`")
            if image:
                parts.append(f"镜像 `{image}`")
            lines.append("  - " + "，".join(parts))
        if len(instances) > 20:
            lines.append(f"  - ... 其余 {len(instances) - 20} 台未在通知中展开")
    return "\n".join(lines)


def notify_created_instances(args: argparse.Namespace, result: dict[str, Any]) -> dict[str, Any]:
    if getattr(args, "no_notify", False):
        return {"status": "skipped", "reason": "disabled-by-flag"}
    if not getattr(args, "yes", False) or getattr(args, "dry_run", False):
        return {"status": "skipped", "reason": "dry-run"}
    if not result.get("instances"):
        return {"status": "skipped", "reason": "no-instances"}
    return send_wecom_robot_if_configured(build_create_notification_markdown(args, result), msgtype="markdown", timeout=5)


def redacted_tail(text: str, secret: str, max_chars: int = 1200) -> str:
    if secret:
        text = text.replace(secret, "***REDACTED***")
    return text[-max_chars:]


def run_ssh_copy_id(host: str, user: str, public_key_path: str, password: str, timeout: int) -> dict[str, Any]:
    ssh_copy_id = shutil.which("ssh-copy-id")
    if not ssh_copy_id:
        return {"status": "skipped", "reason": "本机缺少 ssh-copy-id"}
    argv = [
        ssh_copy_id,
        "-i",
        public_key_path,
        "-o",
        "StrictHostKeyChecking=no",
        "-o",
        "UserKnownHostsFile=/dev/null",
        f"{user}@{host}",
    ]
    master_fd, slave_fd = pty.openpty()
    output_parts: list[str] = []
    process = subprocess.Popen(argv, stdin=slave_fd, stdout=slave_fd, stderr=slave_fd, close_fds=True, start_new_session=True)
    os.close(slave_fd)
    deadline = time.time() + timeout
    password_sent = False
    timed_out = False
    try:
        while process.poll() is None:
            if time.time() > deadline:
                timed_out = True
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except OSError:
                    process.kill()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    pass
                break
            readable, _, _ = select.select([master_fd], [], [], 1)
            if not readable:
                continue
            try:
                data = os.read(master_fd, 4096)
            except OSError:
                break
            if not data:
                break
            chunk = data.decode("utf-8", "replace")
            output_parts.append(chunk)
            recent = "".join(output_parts)[-200:].lower()
            if not password_sent and "password:" in recent:
                os.write(master_fd, (password + "\n").encode("utf-8"))
                password_sent = True
        if process.returncode is None:
            try:
                process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                timed_out = True
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except OSError:
                    process.kill()
        while True:
            readable, _, _ = select.select([master_fd], [], [], 0)
            if not readable:
                break
            try:
                data = os.read(master_fd, 4096)
            except OSError:
                break
            if not data:
                break
            chunk = data.decode("utf-8", "replace")
            output_parts.append(chunk)
    finally:
        os.close(master_fd)
    output = redacted_tail("".join(output_parts), password)
    return {
        "status": "failed" if timed_out or process.returncode not in (0, None) else "success",
        "returnCode": process.returncode,
        "timedOut": timed_out,
        "passwordPromptSeen": password_sent,
        "outputTail": output,
    }


def post_create_ssh_key_injection(args: argparse.Namespace, catalog: list[dict[str, Any]], instance: dict[str, Any], public_key_path: str) -> dict[str, Any]:
    if args.skip_ssh_copy_id:
        return {"status": "skipped", "reason": "--skip-ssh-copy-id"}
    image = instance.get("image") or {}
    entry = find_image_catalog_entry(catalog, image_id=str(image.get("imageID") or ""))
    if not entry or not entry.get("postCreateInjectSshKey"):
        return {"status": "skipped", "reason": "镜像未配置创建后 SSH key 注入"}
    password = str(entry.get("defaultPassword") or "")
    password_env = str(entry.get("defaultPasswordEnv") or "")
    password_source = "catalog.defaultPassword" if password else ""
    if not password and password_env:
        password = os.environ.get(password_env, "")
        password_source = password_env
    if not password:
        reason = f"缺少 {password_env} 环境变量" if password_env else "镜像 catalog 未配置 defaultPassword/defaultPasswordEnv"
        return {"status": "skipped", "reason": reason, "passwordEnv": password_env}
    host = str(instance.get("privateIP") or "").strip()
    if not host:
        return {"status": "skipped", "reason": "实例没有 privateIP"}
    user = str(entry.get("defaultUser") or args.user_name or DEFAULT_USER_NAME)
    print(f"创建后注入 SSH key：{user}@{host}，密码从 {password_source} 读取")
    copy_result = run_ssh_copy_id(host, user, public_key_path, password, args.ssh_copy_timeout)
    return {
        "instanceID": instance.get("instanceID"),
        "privateIP": host,
        "imageID": image.get("imageID"),
        "imageName": image.get("imageName"),
        "user": user,
        "passwordEnv": password_env,
        "passwordSource": password_source,
        **copy_result,
    }


def execute_specs(args: argparse.Namespace, specs: list[CreateSpec]) -> dict[str, Any]:
    ak, sk = load_credentials()
    current_credential_fingerprint = credential_fingerprint(ak)
    auth_token = relay_owner_identity(ak)
    args.resource_description = resource_description_for_account(auth_token)
    image_catalog = load_image_catalog(args.image_catalog)
    image_entry = resolve_image_args(args, image_catalog)
    public_key_path, public_key = load_public_key(args.ssh_public_key)
    client = CtyunRelayClient(args.endpoint, ak, sk, timeout=args.timeout)

    print_json(
        "参数确认",
        {
            "endpoint": args.endpoint,
            "regionID": args.region_id,
            "azName": args.az_name,
            "vpcID": args.vpc_id,
            "subnetID": args.subnet_id,
            "imageID": args.image_id,
            "imageName": args.image_name or (image_entry or {}).get("imageName"),
            "imageType": args.image_type,
            "imageCatalog": args.image_catalog,
            "imageCatalogMatched": image_catalog_public_view([image_entry]) if image_entry else [],
            "sshPublicKey": public_key_path,
            "specs": [spec.__dict__ for spec in specs],
        },
    )

    if not args.skip_flavor_check:
        flavor_cache: dict[str, dict[str, Any]] = {}
        for spec in specs:
            if spec.flavor_name not in flavor_cache:
                flavor_cache[spec.flavor_name] = client.verify_flavor(args.region_id, args.az_name, spec.flavor_name)
        print_json("规格确认", list(flavor_cache.values()))

    request_bodies: list[tuple[str, dict[str, Any]]] = []
    for spec in specs:
        request_bodies.extend(iter_request_bodies(args, spec, public_key))

    if args.dry_run and args.yes:
        raise SystemExit("--dry-run 和 --yes 不能同时使用")
    if args.dry_run or not args.yes:
        print_json("DRY_RUN_CREATE_BODIES", [{"name": name, "body": sanitize_body_for_print(body)} for name, body in request_bodies])
        if not args.yes:
            print("未加 --yes，仅预览创建请求；不会创建云主机。")
        result = {"dryRun": True, "requestCount": len(request_bodies), "requiresYes": not args.yes}
        if args.result_file:
            write_result(args.result_file, result)
        return result

    result: dict[str, Any] = {
        "orders": [],
        "instances": [],
        "sshKeyInjection": [],
        "resourceDescription": args.resource_description,
        "creatorCredentialFingerprint": current_credential_fingerprint,
        "runId": str(getattr(args, "run_id", "") or "").strip(),
        "scenarioKey": str(getattr(args, "scenario_key", "") or "").strip(),
        "groupKey": str(getattr(args, "group_key", "") or "").strip(),
    }

    print(f"开始提交创建订单：共 {len(request_bodies)} 个")
    for name, body in request_bodies:
        print(f"提交创建订单 {name}")
        try:
            create_response = client.call("POST", "/v4/ecs/batch-create-instances", body=body, timeout=args.create_timeout)
        except RuntimeError as error:
            if body.get("dataDiskList") and body.get("orderCount", 1) > 1:
                print("提示：带数据盘批量创建失败时，可加 --per-instance 逐台创建。", file=sys.stderr)
            raise error
        print_json("创建响应", create_response)
        master_order_id = (create_response.get("returnObj") or {}).get("masterOrderID")
        order_summary: dict[str, Any] = {
            "name": name,
            "masterOrderID": master_order_id,
            "masterOrderNO": (create_response.get("returnObj") or {}).get("masterOrderNO"),
            "create": create_response,
            "lastOrder": None,
            "instanceIDList": [],
        }
        result["orders"].append(order_summary)
        if args.state_file:
            update_state_for_create(args.state_file, result)

    if args.wait:
        pending_orders = {
            str(order["masterOrderID"]): order
            for order in result["orders"]
            if order.get("masterOrderID")
        }
        if pending_orders:
            print(f"开始统一轮询创建订单：共 {len(pending_orders)} 个，间隔 {args.poll_interval}s，最多 {args.poll_attempts} 轮")
        for index in range(args.poll_attempts):
            if not pending_orders:
                break
            for master_order_id, order_summary in list(pending_orders.items()):
                order_response = client.query_order(master_order_id)
                order_summary["lastOrder"] = order_response
                order_return = order_response.get("returnObj") or {}
                instance_ids = order_return.get("instanceIDList") or []
                order_status = str(order_return.get("orderStatus"))
                print(f"订单轮询 {order_summary['name']} {index + 1}/{args.poll_attempts}: status={order_status}, instances={instance_ids}")
                if order_status == "3" and instance_ids:
                    order_summary["instanceIDList"] = instance_ids
                    pending_orders.pop(master_order_id, None)
                    if args.state_file:
                        update_state_for_create(args.state_file, result)
                    continue
                if order_status in FAILED_ORDER_STATUSES:
                    raise RuntimeError("订单失败或取消: " + json_dumps(order_response))
            if pending_orders:
                time.sleep(args.poll_interval)
        if pending_orders:
            pending_names = ", ".join(str(order.get("name")) for order in pending_orders.values())
            print(f"订单轮询达到上限，仍未完成：{pending_names}", file=sys.stderr)

        print("开始查询已创建实例详情")
        seen_instance_ids: set[str] = set()
        for order_summary in result["orders"]:
            for instance_id in order_summary["instanceIDList"]:
                if instance_id in seen_instance_ids:
                    continue
                seen_instance_ids.add(instance_id)
                detail_response = client.instance_detail(args.region_id, instance_id)
                instance_summary = summarize_instance(args.region_id, detail_response, instance_id)
                if not str(instance_summary.get("description") or "").strip() and args.resource_description:
                    try:
                        client.update_instance_description(args.region_id, instance_id, args.resource_description)
                        instance_summary["description"] = args.resource_description
                        instance_summary["descriptionBackfilled"] = True
                    except (RuntimeError, CtyunApiError) as error:
                        print(f"补写实例描述失败 {instance_id}: {error}", file=sys.stderr)
                result["instances"].append(instance_summary)
        if args.state_file:
            update_state_for_create(args.state_file, result)

        print(f"开始创建后 SSH key 注入：共 {len(result['instances'])} 台")
        for index, instance_summary in enumerate(result["instances"], start=1):
            host = instance_summary.get("privateIP") or instance_summary.get("instanceID")
            print(f"SSH key 注入 {index}/{len(result['instances'])}: {host}")
            started_at = time.time()
            injection_result = post_create_ssh_key_injection(args, image_catalog, instance_summary, public_key_path)
            injection_result["durationSeconds"] = round(time.time() - started_at, 1)
            print(f"SSH key 注入结果 {index}/{len(result['instances'])}: {injection_result.get('status')}，耗时 {injection_result['durationSeconds']}s")
            result["sshKeyInjection"].append(injection_result)
            if args.state_file:
                update_state_for_create(args.state_file, result)

    try:
        result["notification"] = notify_created_instances(args, result)
    except Exception as exc:
        result["notification"] = {"status": "failed", "error": {"type": exc.__class__.__name__, "message": str(exc)}}

    print_json("RESULT_JSON", result)
    if args.state_file:
        update_state_for_create(args.state_file, result)
    if args.result_file:
        write_result(args.result_file, result)
    return result


def add_common_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--endpoint", default=DEFAULT_ENDPOINT)
    parser.add_argument("--region-id", default=DEFAULT_REGION_ID)
    parser.add_argument("--az-name", default=DEFAULT_AZ_NAME)
    parser.add_argument("--vpc-id", default=DEFAULT_VPC_ID)
    parser.add_argument("--subnet-id", default=DEFAULT_SUBNET_ID)
    parser.add_argument("--image-id", default=DEFAULT_IMAGE_ID, help="镜像 ID；默认 Ubuntu 22.04 公共镜像")
    parser.add_argument("--image-name", default="", help="镜像名；先按 catalog 解析 imageID，未命中且未指定私有镜像时按公共镜像 imageID=imageName 处理，重名时需改用 --image-id")
    parser.add_argument("--image-catalog", default=DEFAULT_IMAGE_CATALOG_FILE, help="镜像 catalog JSON，保存 imageID/imageName/defaultUser/defaultPassword/defaultPasswordEnv")
    parser.add_argument("--image-type", type=parse_image_type, default=DEFAULT_IMAGE_TYPE, help="镜像类型：1/public/公共镜像 或 0/private/私有镜像；私有镜像需配合 --image-id")
    parser.add_argument("--private-image", dest="image_type", action="store_const", const=0, help="等价于 --image-type 0")
    parser.add_argument("--public-image", dest="image_type", action="store_const", const=1, help="等价于 --image-type 1")
    parser.add_argument("--user-name", default=DEFAULT_USER_NAME)
    parser.add_argument("--ssh-public-key", help="SSH 公钥路径；默认依次尝试 id_rsa.pub/id_ed25519.pub/id_ecdsa.pub")
    parser.add_argument("--skip-ssh-copy-id", action="store_true", help="跳过 catalog 默认密码镜像的创建后 ssh-copy-id 注入")
    parser.add_argument("--ssh-copy-timeout", type=int, default=90, help="创建后 ssh-copy-id 超时时间，单位秒")
    parser.add_argument("--ttl-hours", type=float, help="可选：显式设置 expire-date，relay 上限 8 小时；不填则使用 relay 默认 TTL")
    parser.add_argument("--label", action="append", default=[], help="可选自定义标签 key=value；禁止 owner/team/created-by")
    parser.add_argument("--batch-label", action="store_true", help="把 name-prefix 作为 batch 标签写入 labelList")
    parser.add_argument("--skip-flavor-check", action="store_true")
    parser.add_argument("--wait", dest="wait", action="store_true", default=True)
    parser.add_argument("--no-wait", dest="wait", action="store_false")
    parser.add_argument("--poll-interval", type=int, default=10)
    parser.add_argument("--poll-attempts", type=int, default=24)
    parser.add_argument("--timeout", type=int, default=60)
    parser.add_argument("--create-timeout", type=int, default=90)
    parser.add_argument("--state-file", default=DEFAULT_STATE_FILE, help="实例状态台账文件；默认写入脚本同目录 instances-state.json")
    parser.add_argument("--result-file", help="可选：把 RESULT_JSON 写入指定路径")
    parser.add_argument("--dry-run", action="store_true", help="只打印将要提交的请求体，不调用 API")
    parser.add_argument("--yes", action="store_true", help="允许真实创建云主机；不加时只预览创建请求")
    parser.add_argument("--no-notify", action="store_true", help="跳过云主机开通完成通知，由上层流程统一发送汇总通知")
    parser.add_argument("--run-id", default="", help="可选：把实例结果关联到本次场景 runId")
    parser.add_argument("--scenario-key", default="", help="可选：场景 key，仅写入非敏感台账元数据")
    parser.add_argument("--group-key", default="", help="可选：实例组 key，仅写入非敏感台账元数据")


def add_havip_common_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--endpoint", default=DEFAULT_ENDPOINT)
    parser.add_argument("--region-id", default=DEFAULT_REGION_ID)
    parser.add_argument("--vpc-id", default=DEFAULT_VPC_ID)
    parser.add_argument("--subnet-id", default=DEFAULT_SUBNET_ID)
    parser.add_argument("--timeout", type=int, default=60)
    parser.add_argument("--state-file", default=DEFAULT_STATE_FILE)
    parser.add_argument("--result-file")
    parser.add_argument("--run-id", default="")
    parser.add_argument("--purpose", default="")
    parser.add_argument("--havip-poll-interval", type=int, default=10)
    parser.add_argument("--havip-poll-attempts", type=int, default=24)
    parser.add_argument("--havip-delete-poll-attempts", type=int, default=24)
    parser.add_argument("--yes", action="store_true", help="允许真实 HAVIP 写操作；不加时只预览")


def add_create_args(parser: argparse.ArgumentParser) -> None:
    add_common_args(parser)
    parser.add_argument("--name-prefix", default="ctyun-" + time.strftime("%m%d%H%M"))
    parser.add_argument("--flavor-name", default=DEFAULT_FLAVOR_NAME)
    parser.add_argument("--count", type=int, default=1)
    parser.add_argument("--boot-disk-type", default=DEFAULT_BOOT_DISK_TYPE)
    parser.add_argument("--boot-disk-size", type=int, default=100)
    parser.add_argument("--data-disk-size", action="append", type=int, default=[], help="可重复；例如 --data-disk-size 100")
    parser.add_argument("--data-disk-type", default=DEFAULT_DATA_DISK_TYPE)
    parser.add_argument("--data-disk-mode", default=DEFAULT_DATA_DISK_MODE)
    parser.add_argument("--mount-data-disk", help="把第一块未挂载数据盘格式化并挂载到该路径，例如 /cpaas")
    parser.add_argument("--per-instance", action="store_true", help="count>1 时逐台创建，带数据盘场景推荐开启")


def command_create(args: argparse.Namespace) -> dict[str, Any]:
    if args.count < 1 or args.count > 50:
        raise SystemExit("--count 必须在 1 到 50 之间")
    if args.mount_data_disk and not args.data_disk_size:
        raise SystemExit("使用 --mount-data-disk 时必须同时指定 --data-disk-size")
    spec = CreateSpec(
        name_prefix=args.name_prefix,
        flavor_name=args.flavor_name,
        count=args.count,
        boot_disk_size=args.boot_disk_size,
        boot_disk_type=args.boot_disk_type,
        data_disk_sizes=args.data_disk_size,
        mount_data_disk=args.mount_data_disk,
        per_instance=args.per_instance,
    )
    return execute_specs(args, [spec])


def command_create_acp_set(args: argparse.Namespace) -> dict[str, Any]:
    args.name_prefix = args.batch
    specs = [
        CreateSpec(
            name_prefix=f"{args.batch}-4c8g",
            flavor_name=DEFAULT_ACP_MASTER_FLAVOR,
            count=1,
            boot_disk_size=100,
            boot_disk_type=DEFAULT_BOOT_DISK_TYPE,
            data_disk_sizes=[],
            mount_data_disk=None,
            per_instance=False,
        ),
        CreateSpec(
            name_prefix=f"{args.batch}-8c16g",
            flavor_name=DEFAULT_ACP_WORKER_FLAVOR,
            count=2,
            boot_disk_size=100,
            boot_disk_type=DEFAULT_BOOT_DISK_TYPE,
            data_disk_sizes=[100],
            mount_data_disk="/cpaas",
            per_instance=True,
        ),
    ]
    args.data_disk_type = DEFAULT_DATA_DISK_TYPE
    args.data_disk_mode = DEFAULT_DATA_DISK_MODE
    return execute_specs(args, specs)


def response_return_object(response: dict[str, Any]) -> Any:
    return response.get("returnObj") if isinstance(response, dict) else None


def havip_bind_ports(response: dict[str, Any]) -> list[dict[str, Any]]:
    obj = response_return_object(response)
    if not isinstance(obj, dict):
        return []
    ports = obj.get("bindPorts") or []
    normalized: list[dict[str, Any]] = []
    for item in ports:
        if not isinstance(item, dict):
            continue
        port_id = item.get("portID") or item.get("networkInterfaceID") or item.get("networkCardID")
        if not port_id:
            continue
        entry = dict(item)
        entry["portID"] = str(port_id)
        normalized.append(entry)
    return normalized


def havip_status(response: dict[str, Any]) -> str:
    obj = response_return_object(response)
    return str(obj.get("status") or "") if isinstance(obj, dict) else ""


def wait_until_havip_ports(
    client: CtyunRelayClient,
    args: argparse.Namespace,
    havip_id: str,
    expected_port_ids: set[str],
    *,
    present: bool,
) -> dict[str, Any]:
    last_response: dict[str, Any] = {}
    attempts = max(1, int(getattr(args, "havip_poll_attempts", 24)))
    interval = max(0, int(getattr(args, "havip_poll_interval", 10)))
    for index in range(attempts):
        last_response = client.havip_show(args.region_id, havip_id)
        observed = {str(item.get("portID")) for item in havip_bind_ports(last_response)}
        status = havip_status(last_response)
        if status in {"failed", "error", "rejected"}:
            raise RuntimeError("HAVIP 状态明确失败：" + json_dumps({"havipID": havip_id, "status": status}))
        matched = expected_port_ids.issubset(observed) if present else expected_port_ids.isdisjoint(observed)
        print(f"HAVIP 绑定状态轮询 {index + 1}/{attempts}: ports={len(observed)} status={status}")
        if matched:
            return last_response
        if index + 1 < attempts:
            time.sleep(interval)
    raise RuntimeError("等待 HAVIP 绑定状态确认超时：" + json_dumps({"havipID": havip_id, "expected": sorted(expected_port_ids), "present": present}))


def havip_is_absent_error(exc: Exception) -> bool:
    return (isinstance(exc, CtyunApiError) and exc.path == "/v4/vpc/havip/show"
            and (exc.status_code == 404 or
                 (exc.status_code == 200 and exc.error_code == "Openapi.Havip.NotFound")))


def wait_until_havip_deleted(
    client: CtyunRelayClient,
    args: argparse.Namespace,
    havip_id: str,
    *,
    on_observation: Callable[[dict[str, Any]], None] | None = None,
) -> None:
    attempts = max(1, int(getattr(args, "havip_delete_poll_attempts", getattr(args, "havip_poll_attempts", 24))))
    interval = max(0, int(getattr(args, "havip_poll_interval", 10)))
    for index in range(attempts):
        try:
            response = client.havip_show(args.region_id, havip_id)
        except Exception as exc:
            if havip_is_absent_error(exc):
                print(f"HAVIP 删除确认 {index + 1}/{attempts}: resource_absent")
                return
            raise
        summary = havip_summary(response, fallback_id=havip_id)
        if on_observation:
            on_observation(summary)
        status = str(summary.get("status") or "").lower()
        if not havip_bind_ports(response) and status in {"deleted", "absent"}:
            print(f"HAVIP 删除确认 {index + 1}/{attempts}: status={status}")
            return
        print(f"HAVIP 删除确认 {index + 1}/{attempts}: status={status or 'present'}")
        if index + 1 < attempts:
            time.sleep(interval)
    raise RuntimeError("HAVIP 删除未得到明确完成确认：" + json_dumps({"havipID": havip_id}))


def havip_update_unsupported() -> dict[str, Any]:
    return {
        "operation": "update",
        "status": "unsupported",
        "reason": "CTYUN HAVIP API/relay 白名单没有 update endpoint；未执行任何请求",
    }


def load_current_account_state(args: argparse.Namespace) -> tuple[str, str, dict[str, Any], CtyunRelayClient]:
    ak, sk = load_credentials()
    fingerprint = credential_fingerprint(ak)
    state = load_state(args.state_file)
    client = CtyunRelayClient(args.endpoint, ak, sk, timeout=args.timeout)
    return ak, fingerprint, state, client


def parse_havip_bindings(raw_bindings: list[str]) -> list[dict[str, str]]:
    bindings: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    seen_ports: set[str] = set()
    for raw in raw_bindings:
        if ":" not in raw:
            raise SystemExit("--binding 格式必须是 instanceID:networkCardID")
        instance_id, port_id = (part.strip() for part in raw.split(":", 1))
        if not instance_id or not port_id:
            raise SystemExit("--binding 的 instanceID 和 networkCardID 不能为空")
        key = (instance_id, port_id)
        if key in seen:
            raise SystemExit(f"重复的 HAVIP 绑定：{raw}")
        if port_id in seen_ports:
            raise SystemExit(f"同一 networkCardID 不能绑定多个实例：{port_id}")
        seen.add(key)
        seen_ports.add(port_id)
        bindings.append({"instanceID": instance_id, "networkCardID": port_id})
    if not bindings:
        raise SystemExit("至少需要一个 --binding instanceID:networkCardID")
    return bindings


def account_havip_record(state: dict[str, Any], fingerprint: str, havip_id: str) -> dict[str, Any]:
    for item in state.get("havips", []):
        if isinstance(item, dict) and item.get("havipID") == havip_id:
            if item.get("creatorCredentialFingerprint") != fingerprint:
                raise SystemExit(f"HAVIP {havip_id} 没有当前 relay 账号的本地创建证明")
            if item.get("lifecycle") in {"deleted", "deleting"}:
                raise SystemExit(f"HAVIP {havip_id} 已处于不可继续操作的生命周期：{item.get('lifecycle')}")
            return item
    raise SystemExit(f"HAVIP {havip_id} 不在当前 relay 账号的本地 HAVIP 台账中")


def instance_network_card(instance: dict[str, Any], network_card_id: str) -> dict[str, Any]:
    for card in instance.get("networkCardList", []) or []:
        if isinstance(card, dict) and str(card.get("networkCardID") or "").strip() == network_card_id:
            return card
    raise SystemExit(f"networkCardID 不在实例台账中：{network_card_id}")


def validate_havip_scope(record: dict[str, Any], instance: dict[str, Any], card: dict[str, Any]) -> None:
    checks = {
        "regionID": (record.get("regionID"), instance.get("regionID")),
        "vpcID": (record.get("vpcID"), card.get("vpcID") or instance.get("vpcID")),
        "subnetID": (record.get("subnetID"), card.get("subnetID")),
    }
    for field, (havip_value, instance_value) in checks.items():
        expected = str(havip_value or "").strip()
        actual = str(instance_value or "").strip()
        if expected and actual and expected != actual:
            raise SystemExit(f"HAVIP {field} 与绑定目标不一致：{expected} != {actual}")
        if not expected or not actual:
            raise SystemExit(f"HAVIP/实例缺少绑定所需的 {field}，拒绝继续")


def havip_summary(response: dict[str, Any], *, fallback_id: str = "") -> dict[str, Any]:
    obj = response_return_object(response)
    if not isinstance(obj, dict):
        obj = {}
    return {
        "havipID": str(obj.get("uuid") or obj.get("id") or obj.get("haVipID") or fallback_id),
        "ipv4": obj.get("ipv4"),
        "ipv6": obj.get("ipv6"),
        "vpcID": obj.get("vpcID") or obj.get("networkID"),
        "subnetID": obj.get("subnetID"),
        "bindPorts": havip_bind_ports(response),
        "status": obj.get("status"),
    }


from acp_deploy_common.havip_lease import (parse_lease_expire_at, reservation_hours, validate_lease_duration, validate_havip_ip_lease)


def update_state_for_havip(state_file: str, record: dict[str, Any]) -> None:
    state = load_state(state_file)
    state.setdefault("havips", [])
    upsert_record(state["havips"], "havipID", str(record.get("havipID") or ""), record)
    save_state(state_file, state)


def command_havip_create(args: argparse.Namespace) -> dict[str, Any]:
    ak, fingerprint, state, client = load_current_account_state(args)
    del ak
    if not args.yes:
        plan = {
            "operation": "havip-create",
            "regionID": args.region_id,
            "vpcID": args.vpc_id,
            "subnetID": args.subnet_id,
            "ipAddress": args.ip_address,
            "vipType": args.vip_type,
            "description": args.description,
            "dryRun": True,
        }
        print_json("HAVIP 创建计划", plan)
        return plan
    lease_check = None
    family = "v6" if str(args.vip_type).lower() in {"v6", "ipv6", "6"} else "v4"
    # HAVIP 创建统一采用两段式流程：先预约地址，再创建 VIP。
    # 这样不会依赖 havip/create 的隐式自动分配，也能在创建前暴露租约问题。
    reserve_response = client.ip_reserve(
        region_id=args.region_id,
        vpc_id=args.vpc_id,
        subnet_id=args.subnet_id,
        ip_address=args.ip_address,
        family=("v6" if family == "v6" else ""),
        description=f"ACP {args.run_id} {args.purpose} VIP reservation".strip(),
    )
    reserve_item = response_return_object(reserve_response)
    if not isinstance(reserve_item, dict):
        reserve_item = reserve_response if isinstance(reserve_response, dict) else {}
    reserved_ip = str(reserve_item.get("ip") or "").strip()
    if not reserved_ip:
        raise RuntimeError("HAVIP 创建前预约失败：Relay 响应缺少 ip，拒绝继续创建")
    if args.ip_address and reserved_ip != args.ip_address:
        raise RuntimeError("Relay returned an unexpected VIP")
    args.ip_address = reserved_ip
    # Short-lived demo pools use the Relay five-hour lease. Keep the HA default.
    validate_lease_duration(reserve_item.get("leaseExpireAt"), minimum_hours=reservation_hours(args.purpose, args.run_id, args.description))
    lease_response = client.ip_list()
    lease_check = validate_havip_ip_lease(
        lease_response,
        ip_address=reserved_ip,
        vip_type=args.vip_type,
        region_id=args.region_id,
        vpc_id=args.vpc_id,
        subnet_id=args.subnet_id,
    )
    lease_check["reserve"] = {
        "status": "success",
        "ip": reserved_ip,
        "leaseExpireAt": reserve_item.get("leaseExpireAt"),
    }
    print_json("HAVIP 创建前预约校验", lease_check)
    response = client.havip_create(
        args.region_id,
        args.subnet_id,
        vpc_id=args.vpc_id,
        ip_address=args.ip_address,
        vip_type=args.vip_type,
        description=args.description,
    )
    summary = havip_summary(response)
    havip_id = summary.get("havipID")
    if not havip_id:
        raise RuntimeError("HAVIP 创建响应缺少 uuid/id，拒绝写入无法关联的资源")
    record = {
        **summary,
        "regionID": args.region_id,
        "vpcID": args.vpc_id or summary.get("vpcID"),
        "subnetID": args.subnet_id,
        "purpose": args.purpose,
        "runId": args.run_id,
        "creatorCredentialFingerprint": fingerprint,
        "lifecycle": "created",
        "desiredBindings": [],
        "bindings": [],
        "createdAt": now_iso(),
        "updatedAt": now_iso(),
    }
    update_state_for_havip(args.state_file, record)
    result = {"status": "success", "operation": "havip-create", "leaseCheck": lease_check, "havip": record}
    print_json("RESULT_JSON", result)
    if args.result_file:
        write_result(args.result_file, result)
    return result


def command_havip_list(args: argparse.Namespace) -> dict[str, Any]:
    _, fingerprint, state, client = load_current_account_state(args)
    local = [
        item for item in state.get("havips", [])
        if isinstance(item, dict)
        and item.get("creatorCredentialFingerprint") == fingerprint
        and item.get("lifecycle") != "deleted"
    ]
    if not local:
        raise SystemExit("本地 HAVIP 台账中没有由当前 relay 账号创建且未删除的资源")
    response = client.havip_list(args.region_id, vpc_id=args.vpc_id, subnet_id=args.subnet_id)
    result = {"regionID": args.region_id, "havips": response_return_object(response) or [], "tracked": local}
    print_json("RESULT_JSON", result)
    if args.result_file:
        write_result(args.result_file, result)
    return result


def command_havip_show(args: argparse.Namespace) -> dict[str, Any]:
    _, fingerprint, state, client = load_current_account_state(args)
    record = account_havip_record(state, fingerprint, args.havip_id)
    response = client.havip_show(args.region_id, args.havip_id)
    result = {"tracked": record, "observed": havip_summary(response, fallback_id=args.havip_id)}
    print_json("RESULT_JSON", result)
    if args.result_file:
        write_result(args.result_file, result)
    return result


def command_havip_bind(args: argparse.Namespace) -> dict[str, Any]:
    _, fingerprint, state, client = load_current_account_state(args)
    record = account_havip_record(state, fingerprint, args.havip_id)
    bindings = parse_havip_bindings(args.binding)
    tracked_instances = {str(item.get("instanceID")): item for item in state.get("instances", []) if isinstance(item, dict)}
    for binding in bindings:
        instance = tracked_instances.get(binding["instanceID"])
        if not instance or instance.get("creatorCredentialFingerprint") != fingerprint:
            raise SystemExit(f"绑定目标实例没有当前 relay 账号的本地创建证明：{binding['instanceID']}")
        if instance.get("lifecycle") != "running" or instance.get("instanceStatus") != "running":
            raise SystemExit(f"绑定目标实例不是 running：{binding['instanceID']}")
        card = instance_network_card(instance, binding["networkCardID"])
        validate_havip_scope(record, instance, card)
    desired = {item["networkCardID"] for item in bindings}
    if not args.yes:
        result = {"operation": "havip-bind", "havipID": args.havip_id, "bindings": bindings, "dryRun": True}
        print_json("HAVIP 绑定计划", result)
        return result
    observed = client.havip_show(args.region_id, args.havip_id)
    current = {str(item.get("portID")) for item in havip_bind_ports(observed)}
    unknown = current - desired
    if unknown:
        raise RuntimeError("HAVIP 已存在未在本次计划中的绑定端口，拒绝覆盖：" + ",".join(sorted(unknown)))
    for binding in bindings:
        if binding["networkCardID"] in current:
            continue
        token = str(uuid.uuid4())
        response = client.havip_bind(args.region_id, args.havip_id, binding["instanceID"], binding["networkCardID"], client_token=token)
        if havip_status(response) not in {"", "done", "in_progress"}:
            raise RuntimeError("HAVIP bind 返回未知状态：" + json_dumps(response))
    wait_until_havip_ports(client, args, args.havip_id, desired, present=True)
    record["desiredBindings"] = bindings
    record["bindings"] = bindings
    record["lifecycle"] = "bound"
    record["updatedAt"] = now_iso()
    update_state_for_havip(args.state_file, record)
    result = {"status": "success", "operation": "havip-bind", "havip": record}
    print_json("RESULT_JSON", result)
    if args.result_file:
        write_result(args.result_file, result)
    return result


def command_havip_unbind(args: argparse.Namespace) -> dict[str, Any]:
    _, fingerprint, state, client = load_current_account_state(args)
    record = account_havip_record(state, fingerprint, args.havip_id)
    bindings = record.get("bindings") or parse_havip_bindings(args.binding)
    if not bindings:
        raise SystemExit("HAVIP 台账没有 bindings，必须显式提供 --binding")
    if not args.yes:
        result = {"operation": "havip-unbind", "havipID": args.havip_id, "bindings": bindings, "dryRun": True}
        print_json("HAVIP 解绑计划", result)
        return result
    observed = client.havip_show(args.region_id, args.havip_id)
    current = {str(item.get("portID")) for item in havip_bind_ports(observed)}
    target = {str(item.get("networkCardID")) for item in bindings}
    unknown = current - target
    if unknown:
        raise RuntimeError("HAVIP 存在未在台账中的绑定端口，拒绝解绑/删除：" + ",".join(sorted(unknown)))
    for binding in reversed(bindings):
        port_id = str(binding.get("networkCardID") or "")
        if port_id not in current:
            continue
        response = client.havip_unbind(args.region_id, args.havip_id, str(binding["instanceID"]), port_id, client_token=str(uuid.uuid4()))
        if havip_status(response) not in {"", "done", "in_progress"}:
            raise RuntimeError("HAVIP unbind 返回未知状态：" + json_dumps(response))
    wait_until_havip_ports(client, args, args.havip_id, target, present=False)
    record["bindings"] = []
    record["desiredBindings"] = []
    record["lifecycle"] = "unbound"
    record["updatedAt"] = now_iso()
    update_state_for_havip(args.state_file, record)
    result = {"status": "success", "operation": "havip-unbind", "havip": record}
    print_json("RESULT_JSON", result)
    if args.result_file:
        write_result(args.result_file, result)
    return result


def command_havip_delete(args: argparse.Namespace) -> dict[str, Any]:
    _, fingerprint, state, client = load_current_account_state(args)
    record = account_havip_record(state, fingerprint, args.havip_id)
    if record.get("bindings"):
        raise SystemExit("HAVIP 仍有本地绑定记录，必须先 unbind 并确认 bindPorts 为空")
    observed = client.havip_show(args.region_id, args.havip_id)
    if havip_bind_ports(observed):
        raise SystemExit("HAVIP 仍有远端绑定，拒绝删除")
    if not args.yes:
        result = {"operation": "havip-delete", "havipID": args.havip_id, "dryRun": True}
        print_json("HAVIP 删除计划", result)
        return result
    response = client.havip_delete(args.region_id, args.havip_id)
    record["lifecycle"] = "deleting"
    record["updatedAt"] = now_iso()
    record["lastObservation"] = havip_summary(response, fallback_id=args.havip_id)
    update_state_for_havip(args.state_file, record)
    wait_until_havip_deleted(client, args, args.havip_id)
    record["lifecycle"] = "deleted"
    record["lastObservation"] = {"havipID": args.havip_id, "status": "absent"}
    record["updatedAt"] = now_iso()
    update_state_for_havip(args.state_file, record)
    result = {"status": "success", "operation": "havip-delete", "havipID": args.havip_id, "response": response}
    print_json("RESULT_JSON", result)
    if args.result_file:
        write_result(args.result_file, result)
    return result


def command_havip_update(args: argparse.Namespace) -> dict[str, Any]:
    result = havip_update_unsupported()
    print_json("RESULT_JSON", result)
    if args.result_file:
        write_result(args.result_file, result)
    return result


def unique_instance_ids(instance_ids: list[str]) -> list[str]:
    seen: set[str] = set()
    unique: list[str] = []
    for instance_id in instance_ids:
        value = instance_id.strip()
        if not value:
            continue
        if value in seen:
            continue
        seen.add(value)
        unique.append(value)
    if not unique:
        raise SystemExit("必须提供至少一个 instanceID")
    if len(unique) > 50:
        raise SystemExit("单次 release 最多 50 台")
    return unique


def status_map(status_response: dict[str, Any]) -> dict[str, str]:
    status_list = (status_response.get("returnObj") or {}).get("statusList") or []
    return {item.get("instanceID"): item.get("instanceStatus") for item in status_list if item.get("instanceID")}


def wait_until_stopped(client: CtyunRelayClient, args: argparse.Namespace, instance_ids: list[str]) -> dict[str, str]:
    releasable_statuses = {"stopped", "shelve", "error", "noBootDisk", "bootDiskExpired"}
    last_statuses: dict[str, str] = {}
    for index in range(args.poll_attempts):
        statuses = status_map(client.instance_status_list(args.region_id, instance_ids))
        last_statuses = statuses
        pending = {iid: statuses.get(iid) for iid in instance_ids if statuses.get(iid) not in releasable_statuses}
        print(f"关机状态轮询 {index + 1}/{args.poll_attempts}: {statuses}")
        if not pending:
            return statuses
        time.sleep(args.poll_interval)
    raise RuntimeError("等待 stopped 超时，最后状态：" + json_dumps(last_statuses))


def wait_until_released(client: CtyunRelayClient, args: argparse.Namespace, instance_ids: list[str]) -> dict[str, str | None]:
    remaining = set(instance_ids)
    last_statuses: dict[str, str | None] = {}
    for index in range(args.release_poll_attempts):
        statuses = status_map(client.instance_status_list(args.region_id, list(remaining))) if remaining else {}
        last_statuses = {iid: statuses.get(iid) for iid in instance_ids}
        remaining = {iid for iid in remaining if iid in statuses and statuses.get(iid) != "unsubscribed"}
        print(f"释放状态轮询 {index + 1}/{args.release_poll_attempts}: {last_statuses}")
        if not remaining:
            return last_statuses
        time.sleep(args.poll_interval)
    raise RuntimeError("等待释放完成超时，最后状态：" + json_dumps(last_statuses))


def instance_list_page_size(value: str) -> int:
    try:
        page_size = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("--page-size 必须是整数") from exc
    if not 1 <= page_size <= MAX_INSTANCE_LIST_PAGE_SIZE:
        raise argparse.ArgumentTypeError(
            f"--page-size 必须在 1 到 {MAX_INSTANCE_LIST_PAGE_SIZE} 之间"
        )
    return page_size


def instance_page_no(value: str) -> int:
    try:
        page_no = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("--page-no 必须是整数") from exc
    if page_no < 1:
        raise argparse.ArgumentTypeError("--page-no 必须大于等于 1")
    return page_no


def instance_list_results(response: dict[str, Any]) -> list[dict[str, Any]]:
    return [item for item in ((response.get("returnObj") or {}).get("results") or []) if isinstance(item, dict)]


def account_instance_records(
    state_file: str,
    credential_fingerprint_value: str,
    auth_token: str,
    *,
    include_released: bool = False,
) -> dict[str, dict[str, Any]]:
    """读取本地缓存中的当前账号实例；缓存缺失时返回空结果。"""
    del credential_fingerprint_value, auth_token
    state_path = Path(state_file).expanduser()
    if not state_path.is_file():
        return {}
    try:
        state = load_state(str(state_path))
    except (OSError, json.JSONDecodeError):
        return {}
    instances = state.get("instances")
    if not isinstance(instances, list):
        return {}
    records: dict[str, dict[str, Any]] = {}
    for item in instances:
        if not isinstance(item, dict) or (not include_released and item.get("lifecycle") == "released"):
            continue
        instance_id = str(item.get("instanceID") or "").strip()
        if instance_id:
            records[instance_id] = item
    return records


def tracked_instance_ids(state_file: str, credential_fingerprint_value: str, auth_token: str) -> list[str]:
    return list(account_instance_records(state_file, credential_fingerprint_value, auth_token))


def require_requested_account_instances(
    state_file: str,
    credential_fingerprint_value: str,
    auth_token: str,
    requested_instance_ids: list[str],
) -> dict[str, dict[str, Any]]:
    del state_file, credential_fingerprint_value, auth_token
    # 显式 instanceID 的最终归属证明由远端详情 description 校验完成。
    return {instance_id: {} for instance_id in requested_instance_ids}


def validate_release_details(
    requested_records: dict[str, dict[str, Any]],
    details: list[dict[str, Any]],
    region_id: str,
    auth_token: str,
) -> None:
    """以远端详情的 owner/team/by 作为归属校验，本地记录仅用于增强一致性检查。"""
    detail_by_id = {str(detail.get("instanceID") or ""): detail for detail in details}
    mismatches: list[str] = []
    allowed_lifecycles = {"", "created", "running", "release_requested"}
    for instance_id in detail_by_id:
        detail = detail_by_id[instance_id]
        if not resource_description_matches_account(resource_description_value(detail), auth_token):
            mismatches.append(f"{instance_id}: 远端 description 归属与当前账号不匹配")
        record = requested_records.get(instance_id) or {}
        lifecycle = str(record.get("lifecycle") or "").strip()
        if lifecycle not in allowed_lifecycles:
            mismatches.append(f"{instance_id}: 本地缓存 lifecycle={lifecycle} 不允许释放")
        record_region = str(record.get("regionID") or "").strip()
        if record_region and record_region != region_id:
            mismatches.append(f"{instance_id}: 本地缓存 regionID 与请求不一致")
        for field in ("instanceName", "privateIP", "vpcID"):
            expected = str(record.get(field) or "").strip()
            actual = str(detail.get(field) or "").strip()
            if expected and actual and expected != actual:
                mismatches.append(f"{instance_id}: {field} 与本地缓存不一致")
    if mismatches:
        raise SystemExit("机器身份校验失败，禁止释放：" + "；".join(mismatches))


def command_list(args: argparse.Namespace) -> dict[str, Any]:
    ak, sk = load_credentials()
    current_credential_fingerprint = credential_fingerprint(ak)
    auth_token = relay_owner_identity(ak)
    if not account_identity_from_auth_token(auth_token):
        raise SystemExit("无法确认资源归属，请加载可信账号标识或设置 CTYUN_OWNER_LEDGER 指向同账号台账")
    client = CtyunRelayClient(args.endpoint, ak, sk, timeout=args.timeout)
    requested_page_size = args.page_size
    api_page_size = min(requested_page_size, MAX_INSTANCE_LIST_API_PAGE_SIZE)
    page_no = args.page_no
    # 不再要求本地台账存在；无 --instance-id 时由 API 返回当前账号可见资源，
    # 随后仅保留 description owner/team/by 与当前账号匹配的实例。
    if args.instance_ids:
        filter_instance_ids = unique_instance_ids(args.instance_ids)
    else:
        filter_instance_ids = None
    pages: list[dict[str, Any]] = []
    matched_count = 0
    while matched_count < requested_page_size:
        response = client.list_instances(
            args.region_id,
            az_name=args.az_name,
            page_no=page_no,
            page_size=api_page_size,
            state=args.state,
            keyword=args.keyword,
            instance_name=args.instance_name,
            instance_ids=filter_instance_ids,
            vpc_id=args.vpc_id,
            project_id=args.project_id,
        )
        raw_page_items = instance_list_results(response)
        raw_return_obj = response.get("returnObj") if isinstance(response.get("returnObj"), dict) else {}
        remote_total_count = raw_return_obj.get("totalCount")
        page_items = [
            item for item in raw_page_items
            if (filter_instance_ids is None or str(item.get("instanceID") or "").strip() in filter_instance_ids)
            and resource_description_matches_account(resource_description_value(item), auth_token)
        ]
        response = dict(response)
        return_obj = dict(response.get("returnObj") or {})
        return_obj["results"] = page_items
        return_obj["totalCount"] = len(page_items)
        response["returnObj"] = return_obj
        pages.append(response)
        matched_count += len(page_items)
        # 继续按原始 API 页大小翻页；共享资源池中被过滤掉的条目不能让查询提前结束。
        if not raw_page_items or len(raw_page_items) < api_page_size:
            break
        if isinstance(remote_total_count, int) and page_no * api_page_size >= remote_total_count:
            break
        page_no += 1

    instances: list[dict[str, Any]] = []
    for response in pages:
        instances.extend(instance_list_results(response))
    first_return_obj = pages[0].get("returnObj") if pages and isinstance(pages[0].get("returnObj"), dict) else {}
    total_count = first_return_obj.get("totalCount")
    result = {
        "regionID": args.region_id,
        "pageNo": args.page_no,
        "pageSize": requested_page_size,
        "apiPageSize": api_page_size,
        "pagesFetched": len(pages),
        "currentCount": len(instances),
        "totalCount": total_count,
        "totalPage": (
            (int(total_count) + requested_page_size - 1) // requested_page_size
            if isinstance(total_count, int) and total_count >= 0
            else None
        ),
        "instances": instances,
        "responses": pages,
    }
    print_json("RESULT_JSON", result)
    if args.result_file:
        write_result(args.result_file, result)
    return result


def havip_records_for_instances(
    state: dict[str, Any],
    fingerprint: str,
    instance_ids: set[str],
) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    for record in state.get("havips", []):
        if not isinstance(record, dict):
            continue
        bindings = record.get("bindings") or []
        related = {
            str(binding.get("instanceID") or "")
            for binding in bindings
            if isinstance(binding, dict)
        } & instance_ids
        if not related:
            continue
        if record.get("creatorCredentialFingerprint") != fingerprint:
            raise SystemExit("目标实例关联了非当前 relay 账号的 HAVIP 台账，拒绝自动清理")
        if record.get("lifecycle") == "deleted":
            raise SystemExit(f"实例关联的 HAVIP 已标记 deleted，但仍存在绑定记录：{record.get('havipID')}")
        records.append(record)
    return records


def wait_until_havip_empty(client: CtyunRelayClient, args: argparse.Namespace, havip_id: str) -> dict[str, Any]:
    attempts = max(1, int(getattr(args, "havip_poll_attempts", 24)))
    interval = max(0, int(getattr(args, "havip_poll_interval", 10)))
    last_response: dict[str, Any] = {}
    for index in range(attempts):
        last_response = client.havip_show(args.region_id, havip_id)
        ports = havip_bind_ports(last_response)
        print(f"HAVIP 解绑状态轮询 {index + 1}/{attempts}: ports={len(ports)}")
        if not ports:
            return last_response
        if index + 1 < attempts:
            time.sleep(interval)
    raise RuntimeError("HAVIP 仍存在绑定端口，拒绝继续释放 ECS：" + json_dumps({"havipID": havip_id, "ports": havip_bind_ports(last_response)}))


def cleanup_havips_before_release(
    client: CtyunRelayClient,
    args: argparse.Namespace,
    state: dict[str, Any],
    havip_records: list[dict[str, Any]],
    instance_ids: set[str],
) -> list[str]:
    deleted_ids: list[str] = []
    for record in havip_records:
        havip_id = str(record.get("havipID") or "").strip()
        if not havip_id:
            raise RuntimeError("HAVIP 台账缺少 havipID，拒绝释放 ECS")
        record_region = str(record.get("regionID") or "").strip()
        if record_region != args.region_id:
            raise RuntimeError(f"HAVIP {havip_id} 的 regionID 与释放请求不一致")
        bindings = [item for item in (record.get("bindings") or []) if isinstance(item, dict)]
        binding_instances = {str(item.get("instanceID") or "") for item in bindings}
        if not binding_instances.issubset(instance_ids):
            raise RuntimeError(f"HAVIP {havip_id} 同时绑定了未请求释放的实例，拒绝删除 HAVIP")
        observed = client.havip_show(args.region_id, havip_id)
        observed_ports = havip_bind_ports(observed)
        known_ports = {str(item.get("networkCardID") or item.get("portID") or "") for item in bindings}
        unknown_ports = {str(item.get("portID")) for item in observed_ports} - known_ports
        if unknown_ports:
            raise RuntimeError(f"HAVIP {havip_id} 存在台账外绑定端口，拒绝继续释放：{','.join(sorted(unknown_ports))}")
        record["lifecycle"] = "unbinding" if observed_ports else "unbound"
        record["lastObservation"] = havip_summary(observed, fallback_id=havip_id)
        record["updatedAt"] = now_iso()
        update_state_for_havip(args.state_file, record)

        for binding in reversed(bindings):
            port_id = str(binding.get("networkCardID") or binding.get("portID") or "")
            if not port_id or port_id not in {str(item.get("portID")) for item in observed_ports}:
                continue
            remote = next((item for item in observed_ports if str(item.get("portID")) == port_id), {})
            remote_instance = str(remote.get("instanceID") or "").strip()
            if remote_instance and remote_instance != str(binding.get("instanceID") or "").strip():
                raise RuntimeError(f"HAVIP {havip_id} 的远端绑定实例与台账不一致：{port_id}")
            response = client.havip_unbind(
                args.region_id,
                havip_id,
                str(binding.get("instanceID") or ""),
                port_id,
                client_token=str(uuid.uuid4()),
            )
            if havip_status(response) not in {"", "done", "in_progress"}:
                raise RuntimeError("HAVIP unbind 返回未知状态：" + json_dumps(response))
        wait_until_havip_empty(client, args, havip_id)
        record["bindings"] = []
        record["desiredBindings"] = []
        record["lifecycle"] = "unbound"
        record["updatedAt"] = now_iso()
        update_state_for_havip(args.state_file, record)

        delete_response = client.havip_delete(args.region_id, havip_id, client_token=str(uuid.uuid4()))
        record["lifecycle"] = "deleting"
        record["lastObservation"] = havip_summary(delete_response, fallback_id=havip_id)
        record["updatedAt"] = now_iso()
        update_state_for_havip(args.state_file, record)
        wait_until_havip_deleted(client, args, havip_id)
        record["lifecycle"] = "deleted"
        record["lastObservation"] = {"havipID": havip_id, "status": "absent"}
        record["updatedAt"] = now_iso()
        update_state_for_havip(args.state_file, record)
        deleted_ids.append(havip_id)
    return deleted_ids


def command_release(args: argparse.Namespace) -> dict[str, Any]:
    instance_ids = unique_instance_ids(args.instance_ids)
    ak, sk = load_credentials()
    current_credential_fingerprint = credential_fingerprint(ak)
    auth_token = load_account_auth_token()
    requested_records = account_instance_records(args.state_file, current_credential_fingerprint, auth_token)
    if not auth_token and os.environ.get("CTYUN_OWNER_LEDGER"):
        if any(requested_records.get(i, {}).get("creatorCredentialFingerprint") != current_credential_fingerprint for i in instance_ids):
            raise SystemExit("无法验证目标机器的创建账号指纹")
        auth_token = relay_owner_identity(ak)
    state = load_state(args.state_file)
    client = CtyunRelayClient(args.endpoint, ak, sk, timeout=args.timeout)
    related_havips = havip_records_for_instances(state, current_credential_fingerprint, set(instance_ids))

    details: list[dict[str, Any]] = []
    for instance_id in instance_ids:
        detail_response = client.instance_detail(args.region_id, instance_id)
        details.append(summarize_instance(args.region_id, detail_response, instance_id))
    validate_release_details(requested_records, details, args.region_id, auth_token)
    print_json(
        "释放计划",
        {
            "instances": details,
            "havips": [
                {"havipID": item.get("havipID"), "bindings": item.get("bindings") or [], "lifecycle": item.get("lifecycle")}
                for item in related_havips
            ],
        },
    )

    if not args.yes:
        print("未加 --yes，仅预览释放计划；不会解绑 HAVIP、关机或释放。")
        return {"dryRun": True, "instances": details, "havips": related_havips}

    # 先完成所有实例状态预检，再进行任何不可逆的 HAVIP/ECS 写操作。
    # 否则一个不支持释放的实例可能导致 HAVIP 已删除而机器仍在运行。
    statuses = status_map(client.instance_status_list(args.region_id, instance_ids))
    running_ids = [iid for iid in instance_ids if statuses.get(iid) == "running"]
    stopping_ids = [iid for iid in instance_ids if statuses.get(iid) == "stopping"]
    releasable_statuses = {"stopped", "shelve", "error", "noBootDisk", "bootDiskExpired"}
    unsupported = {iid: statuses.get(iid) for iid in instance_ids if statuses.get(iid) not in releasable_statuses | {"running", "stopping"}}
    if unsupported:
        raise RuntimeError("存在当前不适合释放的状态：" + json_dumps(unsupported))

    deleted_havips = cleanup_havips_before_release(client, args, state, related_havips, set(instance_ids))
    stop_response = None
    if running_ids:
        print_json("下发关机", {"instanceIDList": running_ids, "force": args.force_stop})
        stop_response = client.batch_stop_instances(args.region_id, running_ids, force=args.force_stop)
        print_json("关机响应", stop_response)
    elif stopping_ids:
        print_json("已有机器正在关机", {"instanceIDList": stopping_ids})
    else:
        print("目标机器已经处于可释放状态，跳过关机。")

    final_stop_status = wait_until_stopped(client, args, instance_ids)
    delete_response = client.batch_delete_instances(args.region_id, instance_ids)
    print_json("释放响应", delete_response)

    final_release_status = None
    if args.wait:
        final_release_status = wait_until_released(client, args, instance_ids)

    result = {
        "instanceIDList": instance_ids,
        "creatorCredentialFingerprint": current_credential_fingerprint,
        "details": details,
        "havipCleanup": {"status": "success", "deletedHAVIPIDs": deleted_havips},
        "stopResponse": stop_response,
        "finalStopStatus": final_stop_status,
        "deleteResponse": delete_response,
        "finalReleaseStatus": final_release_status,
    }
    print_json("RESULT_JSON", result)
    if args.state_file:
        update_state_for_release(args.state_file, result, waited=args.wait)
    if args.result_file:
        write_result(args.result_file, result)
    return result


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="ctyun-relay 实例创建工具")
    subparsers = parser.add_subparsers(dest="command", required=True)

    create_parser = subparsers.add_parser("create", help="参数化创建一组同规格云主机")
    add_create_args(create_parser)
    create_parser.set_defaults(func=command_create)

    acp_parser = subparsers.add_parser("create-acp-set", help="快捷创建 1 台 4C8G + 2 台 8C16G(/cpaas)")
    add_common_args(acp_parser)
    acp_parser.add_argument("--batch", default="acp-ai-" + time.strftime("%m%d%H%M"), help="实例名前缀批次")
    acp_parser.set_defaults(func=command_create_acp_set)

    list_parser = subparsers.add_parser("list", help="分页查询已开通云主机信息")
    list_parser.add_argument("--endpoint", default=DEFAULT_ENDPOINT)
    list_parser.add_argument("--region-id", default=DEFAULT_REGION_ID)
    list_parser.add_argument("--az-name", default="")
    list_parser.add_argument("--project-id", default="")
    list_parser.add_argument("--page-no", type=instance_page_no, default=1)
    list_parser.add_argument("--page-size", type=instance_list_page_size, default=100)
    list_parser.add_argument("--state", default="", help="按状态过滤，例如 active、shutoff")
    list_parser.add_argument("--keyword", default="", help="按名称、ID 或内网 IP 模糊查询")
    list_parser.add_argument("--instance-name", default="", help="按实例名精确查询")
    list_parser.add_argument("--instance-id", dest="instance_ids", action="append", default=[], help="按 instanceID 过滤，可重复传入")
    list_parser.add_argument("--vpc-id", default="")
    list_parser.add_argument("--timeout", type=int, default=60)
    list_parser.add_argument("--state-file", default=DEFAULT_STATE_FILE, help="读取实例创建归属台账；只查询由当前 relay 账号创建的机器")
    list_parser.add_argument("--result-file", help="可选：把 RESULT_JSON 写入指定路径")
    list_parser.set_defaults(func=command_list)

    release_parser = subparsers.add_parser("release", help="按 instanceID 主动释放云主机")
    release_parser.add_argument("instance_ids", nargs="+", help="要释放的 instanceID；必须精确指定，不支持按标签/全量释放")
    release_parser.add_argument("--endpoint", default=DEFAULT_ENDPOINT)
    release_parser.add_argument("--region-id", default=DEFAULT_REGION_ID)
    release_parser.add_argument("--force-stop", action="store_true", help="关机时使用强制关机；默认普通关机")
    release_parser.add_argument("--yes", action="store_true", help="真正执行关机和释放；不加时只预览释放计划")
    release_parser.add_argument("--wait", dest="wait", action="store_true", default=True)
    release_parser.add_argument("--no-wait", dest="wait", action="store_false")
    release_parser.add_argument("--poll-interval", type=int, default=10)
    release_parser.add_argument("--poll-attempts", type=int, default=36, help="等待 stopped 的轮询次数")
    release_parser.add_argument("--release-poll-attempts", type=int, default=36, help="等待释放完成的轮询次数")
    release_parser.add_argument("--havip-poll-interval", type=int, default=10)
    release_parser.add_argument("--havip-poll-attempts", type=int, default=36)
    release_parser.add_argument("--havip-delete-poll-attempts", type=int, default=36)
    release_parser.add_argument("--timeout", type=int, default=60)
    release_parser.add_argument("--state-file", default=DEFAULT_STATE_FILE, help="实例创建归属台账；只允许释放由当前 relay 账号创建的机器")
    release_parser.add_argument("--result-file", help="可选：把 RESULT_JSON 写入指定路径")
    release_parser.set_defaults(func=command_release)

    havip_parser = subparsers.add_parser("havip", help="管理 CTYUN HAVIP 资源")
    havip_subparsers = havip_parser.add_subparsers(dest="havip_command", required=True)

    havip_create_parser = havip_subparsers.add_parser("create", help="创建 HAVIP")
    add_havip_common_args(havip_create_parser)
    havip_create_parser.add_argument("--ip-address", default="")
    havip_create_parser.add_argument("--vip-type", default="v4", choices=("v4", "v6"))
    havip_create_parser.add_argument("--description", default="")
    havip_create_parser.set_defaults(func=command_havip_create)

    havip_list_parser = havip_subparsers.add_parser("list", help="查询当前台账中的 HAVIP")
    add_havip_common_args(havip_list_parser)
    havip_list_parser.set_defaults(func=command_havip_list)

    havip_show_parser = havip_subparsers.add_parser("show", help="查询 HAVIP 详情")
    add_havip_common_args(havip_show_parser)
    havip_show_parser.add_argument("havip_id")
    havip_show_parser.set_defaults(func=command_havip_show)

    for operation, func, help_text in (
        ("bind", command_havip_bind, "绑定 HAVIP 到实例网卡"),
        ("unbind", command_havip_unbind, "解绑 HAVIP 的实例网卡"),
    ):
        operation_parser = havip_subparsers.add_parser(operation, help=help_text)
        add_havip_common_args(operation_parser)
        operation_parser.add_argument("havip_id")
        operation_parser.add_argument("--binding", action="append", default=[], help="instanceID:networkCardID，可重复")
        operation_parser.set_defaults(func=func)

    havip_delete_parser = havip_subparsers.add_parser("delete", help="删除 HAVIP")
    add_havip_common_args(havip_delete_parser)
    havip_delete_parser.add_argument("havip_id")
    havip_delete_parser.set_defaults(func=command_havip_delete)

    havip_update_parser = havip_subparsers.add_parser("update", help="HAVIP update（当前 relay 不支持）")
    add_havip_common_args(havip_update_parser)
    havip_update_parser.set_defaults(func=command_havip_update)

    return parser


def record_error(args: argparse.Namespace, exc: Exception) -> None:
    error = {"type": exc.__class__.__name__, "message": str(exc), "command": getattr(args, "command", "")}
    state_file = getattr(args, "state_file", "")
    if state_file:
        try:
            state = load_state(state_file)
            state["lastError"] = {**error, "failedAt": now_iso()}
            state.setdefault("events", []).append({"time": now_iso(), "type": "error", "error": error})
            save_state(state_file, state)
        except Exception:
            pass
    result_file = getattr(args, "result_file", "")
    if result_file:
        try:
            write_result(result_file, {"status": "failed", "error": error})
        except Exception:
            pass


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    try:
        args.func(args)
        return 0
    except SystemExit as exc:
        if exc.code in (None, 0):
            return 0
        message = str(exc.code)
        record_error(args, RuntimeError(message))
        print(f"错误：{message}", file=sys.stderr)
        return exc.code if isinstance(exc.code, int) else 1
    except Exception as exc:
        record_error(args, exc)
        print(f"错误：{exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
