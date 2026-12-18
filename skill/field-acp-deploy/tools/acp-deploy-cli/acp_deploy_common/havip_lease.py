from __future__ import annotations
from typing import Any
from datetime import datetime, timedelta, timezone
import ipaddress
import re

def parse_lease_expire_at(value: Any) -> datetime | None:
    """解析 relay 的预约到期时间；无时区文本按 relay 的北京时间处理。"""
    if value in (None, ""):
        return None
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(float(value), tz=timezone.utc)
    text = str(value).strip()
    if not text:
        return None
    normalized = text.replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError:
        for pattern in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
            try:
                parsed = datetime.strptime(text, pattern)
                break
            except ValueError:
                continue
        else:
            return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone(timedelta(hours=8)))
    return parsed.astimezone(timezone.utc)


def reservation_hours(purpose: str, run_id: str, description: str) -> float:
    if purpose == "demo-metallb" and run_id and description == f"ACP {run_id} MetalLB":
        return 5 - 3 / 60  # five-hour demo lease, three minutes for request latency
    return 8.0


def validate_lease_duration(lease_expire_at: Any, *, minimum_hours: float = 8.0) -> None:
    expires_at = parse_lease_expire_at(lease_expire_at)
    if expires_at is None:
        raise RuntimeError("IP 预约响应缺少有效 leaseExpireAt，拒绝继续创建 HAVIP")
    remaining_hours = (expires_at - datetime.now(timezone.utc)).total_seconds() / 3600
    if remaining_hours < minimum_hours:
        raise RuntimeError(
            f"IP 预约有效期不足 {minimum_hours:g} 小时：leaseExpireAt={lease_expire_at}，"
            f"拒绝继续创建 HAVIP，请检查 Relay 账号的预约 TTL 是否达到 {minimum_hours:g} 小时"
        )


def validate_havip_ip_lease(
    response: dict[str, Any],
    *,
    ip_address: str,
    vip_type: str,
    region_id: str,
    vpc_id: str,
    subnet_id: str,
) -> dict[str, Any]:
    """在显式指定 VIP 地址时，确认它是当前账号在本次网络中的有效预约。"""
    family = "v6" if str(vip_type).lower() in {"v6", "ipv6", "6"} else "v4"
    try:
        parsed_ip = ipaddress.ip_address(ip_address)
    except ValueError as exc:
        raise RuntimeError(f"HAVIP 创建前预约校验失败：ipAddress 不是合法 IP：{ip_address}") from exc
    if (parsed_ip.version == 6) != (family == "v6"):
        raise RuntimeError(f"HAVIP 创建前预约校验失败：vipType={vip_type} 与 ipAddress 地址族不一致")

    entries = response.get("ipv6" if family == "v6" else "ips") if isinstance(response, dict) else []
    if not isinstance(entries, list):
        entries = []
    ip_text = str(ip_address).strip()
    matches: list[dict[str, Any]] = []
    for item in entries:
        if not isinstance(item, dict):
            continue
        try:
            listed_ip = ipaddress.ip_address(str(item.get("ip") or "").strip())
        except ValueError:
            continue
        if listed_ip == parsed_ip:
            matches.append(item)
    if not matches:
        raise RuntimeError(
            f"HAVIP 创建前预约校验失败：{ip_text} 没有当前账号可用的 {family} 预约；"
            "请先调用 POST /relay/v1/ip/reserve，再重试创建"
        )

    expected = {"regionID": str(region_id).strip(), "vpcID": str(vpc_id).strip(), "subnetID": str(subnet_id).strip()}
    required_state = "reserved" if family == "v6" else "leased"
    mismatch: list[str] = []
    for item in matches:
        candidate_mismatch: list[str] = []
        observed_state = str(item.get("state") or "").strip().lower()
        if observed_state != required_state:
            candidate_mismatch.append(f"state={observed_state or '<missing>'}")
            mismatch.extend(candidate_mismatch)
            continue
        for field, expected_value in expected.items():
            if not expected_value:
                continue
            observed_value = str(item.get(field) or "").strip()
            # IPv6 ip/list 响应可能不返回 regionID/vpcID；subnetID 始终是 VIP 创建的硬约束。
            if field == "subnetID" and not observed_value:
                candidate_mismatch.append("subnetID=<missing>")
            elif observed_value and observed_value != expected_value:
                candidate_mismatch.append(f"{field}={observed_value}（期望 {expected_value}）")
        expires_at = parse_lease_expire_at(item.get("leaseExpireAt"))
        if expires_at is None:
            candidate_mismatch.append("leaseExpireAt=<missing-or-invalid>")
        elif expires_at <= datetime.now(timezone.utc):
            candidate_mismatch.append(f"leaseExpireAt={item.get('leaseExpireAt')}（已过期）")
        mismatch.extend(candidate_mismatch)
        if not candidate_mismatch:
            return {
                "status": "valid",
                "family": family,
                "ip": ip_text,
                "regionID": expected["regionID"],
                "vpcID": expected["vpcID"],
                "subnetID": expected["subnetID"],
                "state": observed_state,
                "leaseExpireAt": item.get("leaseExpireAt"),
            }
    details = "；".join(dict.fromkeys(mismatch)) or "预约状态不满足创建要求"
    raise RuntimeError(
        f"HAVIP 创建前预约校验失败：{ip_text} 存在预约但不是当前网络中的有效预约：{details}；"
        "请重新预约同一子网地址后再重试"
    )


