"""Read-only recovery information and conservative deployment accounting."""
from datetime import datetime
import json


def latest(jobs):
    candidates = []
    for file in jobs.glob("*/job-state.json"):
        if file.is_symlink() or file.parent.is_symlink():
            continue
        state = json.loads(file.read_text())
        if state.get("runId") != file.parent.name or not state.get("createdAt"):
            continue
        candidates.append((state.get("status") in ("running", "queued"),
                           state["createdAt"], state["runId"]))
    if not candidates:
        raise ValueError("当前部署目录没有已登记任务")
    return max(candidates)[2]


def durations(job, state, at):
    def stamp(value):
        return int(datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp())
    start = stamp(state["createdAt"])
    end = stamp(state.get("finishedAt") if state["status"] in ("success","failed")
                and state.get("finishedAt") else at)
    spans = []
    pause = None
    path = job / "events.jsonl"
    if path.exists():
        for line in path.read_text().splitlines():
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue  # A writer can be appending the last event.
            if event.get("type") == "worker_failed":
                pause = stamp(event["time"])
            elif pause and event.get("type") == "worker_started":
                spans.append((pause, stamp(event["time"])))
                pause = None
    # Do not subtract polls lost while the cloud was still installing.
    result = job / "platform-install-result.json"
    global_state = job / "global-state.json"
    if result.exists() and global_state.exists():
        data = json.loads(global_state.read_text())
        verify = (data.get("stages") or {}).get("verify") or {}
        for check in (verify.get("result") or {}).get("checks", []):
            if check.get("source") == "installer-log" and check.get("completedAt"):
                spans.append((stamp(check["completedAt"]), stamp(json.loads(result.read_text())["generatedAt"])))
    cursor, excluded = start, 0
    for a,b in sorted(spans):
        excluded += max(0, min(b,end)-max(a,cursor))
        cursor = max(cursor,b)
    return dict(wallSeconds=end-start, excludedSeconds=excluded,
                effectiveSeconds=end-start-excluded)


def capacity(rows, totals, limits):
    if not rows:
        return
    cpu = sum(int(r["flavor"]["flavorCPU"]) for r in rows)
    ram = sum(int(r["flavor"]["flavorRAM"]) for r in rows)
    if (cpu + totals["maxCpu"] > limits["maxCpu"]
            or ram + totals["maxMemoryGiB"]*1024 > limits["maxMemoryGiB"]*1024
            or totals["maxDiskGiB"] >= limits["maxDiskGiB"]):
        raise ValueError(f"当前账号已有 {len(rows)} 台实例，剩余配额不满足整套申请。请查询原任务。")
