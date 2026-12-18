"""Recover only resources that match the current task and account."""
import json
from run_progress import write, read


def reserve_once(folder, network, owner, request, validate, lookup=None):
    target = folder / "reservation.json"
    pending = folder / "reservation.pending"
    intent = folder / "reservation-owner.json"
    if not target.exists():
        if not pending.exists():
            write(intent, owner)
            with pending.open("x") as stream:
                request(stream)
        if read(intent) != owner:
            raise ValueError("预约归属不明，核对任务和账号后再继续")
    src = target if target.exists() else pending
    try:
        record = read(src)
    except json.JSONDecodeError as error:
        if src != pending or not lookup:
            raise ValueError("预约结果不完整，请核对云端租约，禁止重复申请") from error
        matches = [item for item in lookup().get("ips", [])
                   if item.get("description") == "ACP " + owner["run"] + " MetalLB"
                   and tuple(item.get(k) for k in ("regionID","vpcID","subnetID")) == network
                   and item.get("state") == "leased"]
        if len(matches) != 1:
            raise ValueError("无法唯一确认当前任务的云端预约，禁止重试创建") from error
        record = dict(status="READY", ip=matches[0]["ip"], regionID=network[0],
                      vpcID=network[1], subnetID=network[2])
    if (record.get("status") != "READY" or tuple(record.get(k) for k in ("regionID","vpcID","subnetID")) != network
            or (intent.exists() and read(intent) != owner)):
        raise ValueError("预约与当前账号、任务或网络不匹配")
    validate(record)
    if src == pending:
        write(pending, record)
        pending.replace(target)
    return record


def reuse_group(rows, count, run, owner, lookup):
    if len(rows) != count or len({r["instanceID"] for r in rows}) != count:
        raise ValueError("实例组台账不完整，先对账，禁止整组重建")
    for row in rows:
        if row.get("runId") != run or row.get("creatorCredentialFingerprint") != owner:
            raise ValueError("实例任务或账号不符")
    live = {item["instanceID"]: item for item in lookup(rows)}
    for row in rows:
        obj = live.get(row["instanceID"], {})
        if (obj.get("instanceStatus") != "running" or obj.get("instanceName") != row["instanceName"]
                or row["networkCardID"] not in {c["networkCardID"] for c in obj.get("networkCardList", [])}):
            raise ValueError("实例状态或网络无法核对，停止重建")
