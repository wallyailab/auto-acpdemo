"""Verify the final ACP 4.4.2 installer log after the progress server exits."""
import json
import re
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit


def instant(value):
    value = re.sub(r"(\.\d{6})\d+", r"\1", value)
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        raise ValueError("安装时间缺少时区")
    return dt


def completion(lines, start, end):
    steps = []
    previous = instant(start)
    limit = instant(end)
    for line in lines.splitlines():
        stamp, sep, body = line.partition(" stdout F ")
        if not sep:
            continue
        t = instant(stamp)
        if t < instant(start) or t > limit:
            continue
        row = json.loads(body)
        if row.get("logger") != "cpaas-installer":
            continue
        msg = row.get("msg", "")
        if "[Failed]" in msg or t < previous:
            raise ValueError("安装失败或日志时间不连续")
        match = re.match(r"^(\d+)\.(.+?) \[Success\]", msg)
        if match:
            steps.append((int(match[1]), match[2]))
            previous = t
    if [i for i, _ in steps] != list(range(13)) or steps[-1][1] != "End":
        raise ValueError("缺少本次完整且唯一的 0–12 步安装成功日志")
    return previous.isoformat()


def confirm(path, endpoint, expected, access, read_logs):
    path = Path(path)
    result = json.loads(path.read_text())
    state = json.loads(path.with_name("platform-install-state.json").read_text())
    host = access.get("host", {}).get("ip")
    post = state["stages"]["postConfig"]
    progress = result["progress"]
    if not (expected and access.get("applyMode") == "ssh" and host
            and urlsplit(endpoint).hostname == host
            and result["endpoint"].rstrip("/") == endpoint.rstrip("/")
            and result["tool"] == state["tool"] == "platform-installer"
            and result["valuesFile"] == state["valuesFile"] == str(expected)
            and Path(expected).resolve().parent == path.resolve().parent
            and Path(expected).is_file()
            and result["stage"] == "install" and result["wait"] is True
            and result["status"] == post["status"] == "success"
            and progress.get("type") is None and progress["status"] == "Success"
            and progress.get("inferredFrom") == "installer-shutdown-after-console-ready"
            and progress.get("consoleStatus") == 200):
        raise ValueError("无法核实本次 Installer 任务")
    return completion(read_logs(), post["startedAt"], result["generatedAt"])
