"""Per-run journal and five-minute reports shared by platform and demo workers."""
from contextlib import contextmanager
from datetime import datetime, timezone
import json
import os
import threading
import stat
from urllib.parse import urlsplit
from pathlib import Path


def now():
    return datetime.now(timezone.utc).isoformat()


def write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}")
    tmp.write_text(data if isinstance(data, str) else json.dumps(data, ensure_ascii=False, indent=2))
    tmp.replace(path)


def read(path):
    return json.loads(path.read_text()) if path.exists() else {}


@contextmanager
def stage(folder, key):
    path = folder / "timings" / (key + ".json")
    row = dict(started=now(), status="RUNNING",attemptId=read(folder/"current-attempt.json").get("id"))
    write(path, row)
    try:
        yield
    except BaseException:
        row["status"] = "BLOCKED"
        raise
    else:
        row["status"] = "PASS"
    finally:
        row["finished"] = now()
        write(path, row)


def global_access(job, state, platform):
    """Expose the verified console and a local file reference, never the password."""
    stage = state.get("stages", {}).get("deploy-global", {})
    verify = platform.get("stages", {}).get("verify", {})
    if (stage.get("status") != "success" or platform.get("status") != "success"
            or verify.get("status") != "success" or verify.get("dryRun")):
        return None
    url = verify.get("consoleUrl") or ""
    try:
        parts = urlsplit(url)
        if (parts.scheme not in ("https", "http") or not parts.hostname
                or parts.username is not None or parts.query or parts.fragment
                or any(c.isspace() or c in "<>()" for c in url)):
            return None
        path = job / "platform-access.txt"
        info = path.lstat()
        private = (stat.S_ISREG(info.st_mode) and stat.S_IMODE(info.st_mode) == 0o600
                   and info.st_uid == os.getuid() and info.st_size > 0)
    except ValueError:
        return None
    except OSError:
        private = False
    return {"consoleUrl": url, "accessFile": str(path.absolute()) if private else None}


def stage_rows(folder, state, stamp):
    rows = {}
    def add(key, row):
        start = row.get("started") or row.get("startedAt")
        status = row.get("status", "RUNNING")
        end = row.get("finished") or row.get("finishedAt")
        if status.lower() == "running":
            end = None
            if state.get("status") == "failed" or current(folder,folder / "acceptance.json").get("status") == "BLOCKED":
                status = "INTERRUPTED"
        def parsed(value):
            return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
        seconds = max(0, int(parsed(end or stamp) - parsed(start))) if start else None
        rows[key] = dict(status=status, started=start, finished=end, seconds=seconds)
    for key, row in state.get("stages", {}).items():
        add(key, row)
    for path in sorted((folder / "timings").glob("*.json")):
        value=current(folder,path)
        if value:
            add(path.stem,value)
    for key, branch in current(folder,folder / "dependencies/result.json").get("checks", {}).items():
        for row in branch.get("stages", []):
            add(key + "/" + row["command"], row)
    modules=current(folder,folder/"module-status.json")
    for key,row in modules.get("steps",{}).items():
        add("module/"+key,row)
    receipt=current(folder,folder/"acceptance.json")
    demo=rows.get("deploy-demo")
    if demo and demo["started"]:
        starts=[demo["started"]]+[v["started"] for v in (modules,receipt) if v.get("started")]
        first=min(starts,key=lambda s:datetime.fromisoformat(s.replace("Z","+00:00")))
        demo["attemptSeconds"]=demo["seconds"]
        demo["started"]=first
        demo["seconds"]=int((datetime.fromisoformat((demo["finished"] or stamp).replace("Z","+00:00"))-datetime.fromisoformat(first.replace("Z","+00:00"))).total_seconds())
    return rows

def begin_attempt(folder):
    from uuid import uuid4
    attempt = uuid4().hex
    for key in ("web-ready","java-acceptance","acceptance","storage-state","verification"):
        prior=read(folder/(key+".json"))
        if prior:
            write(folder/"attempts"/attempt/("previous-"+key+".json"),prior)
    write(folder/"current-attempt.json",dict(id=attempt,started=now()))
    return attempt


def current(folder, path):
    item=read(path)
    active=read(folder/"current-attempt.json").get("id")
    return item if not active or item.get("attemptId")==active else {}


def milestones(folder):
    result={}
    for file in ("web-ready","java-acceptance","acceptance"):
        info=current(folder, folder/(file+".json"))
        if info.get("run")==folder.name and info.get("status")=="PASS":
            result[file]=dict(status="PASS",url=info.get("url"),finished=info.get("finished") or info.get("updated"))
    for key,branch in current(folder,folder/"dependencies/result.json").get("checks",{}).items():
        if branch.get("status") in ("PASS","BLOCKED"):
            result[key]=dict(status=branch["status"],finished=(branch.get("stages") or [{}])[-1].get("finished"))
    for key,row in current(folder,folder/"module-status.json").get("steps",{}).items():
        if row.get("status") in ("PASS","FAILED","BLOCKED"):
            result["module/"+key]=dict(status=row["status"],finished=row.get("finished"),url=row.get("url"))
    for mode,row in current(folder,folder/"verification.json").get("checks",{}).items():
        if row.get("status") in ("PASS","FAILED"):
            result["verification/"+mode]=dict(status=row["status"],finished=row.get("finished"))
    for path in (folder/"timings").glob("*.json"):
        row=current(folder,path)
        if row.get("status") in ("PASS","BLOCKED"):
            result[path.stem]=dict(status=row["status"],finished=row.get("finished"))
    return result


def render(folder, job, health=None):
    stamp = now()
    state = read(job / "job-state.json")
    rows = stage_rows(folder, state, stamp)
    platform = rows.get("deploy-global", {}).get("status", state.get("status"))
    snapshot = dict(run=folder.name, updated=stamp, platform=platform, stages=rows)
    snapshot["milestones"]=milestones(folder)
    if health:
        try:
            snapshot["health"] = health(current(folder,folder / "acceptance.json"))
        except Exception:
            snapshot["health"] = dict(liveHealth="UNKNOWN", acceptance="BLOCKED")
    lines = [f"# {folder.name} · {stamp}", ""]
    if rows.get("deploy-global", {}).get("status") == "success":
        access = global_access(job, state, read(job / "global-state.json"))
        if access:
            snapshot["globalAccess"] = access
            lines.append(f'Global 已通过验收 · [登录控制台]({access["consoleUrl"]})')
            if access["accessFile"]:
                lines.append(f'[查看本机管理员账号和密码](<{access["accessFile"]}>)')
            else:
                lines.append("请检查本任务的登录文件及其权限。")
            lines.append("")
    lines.extend(["| 阶段 | 状态 | 耗时 |", "|---|---|---:|"])
    for key, row in rows.items():
        sec = row["seconds"]
        duration = "%02d:%02d" % divmod(sec, 60) if sec is not None else "—"
        lines.append(f"| {key} | {row['status']} | {duration} |")
    live = snapshot.get("health", {})
    for key, status in {**live.get("live", {}), **live.get("applications", {})}.items():
        lines.append(f"| {key} | {status} | — |")
    if live:
        lines.append("\n容器验收 " + live["acceptance"])
    verification=current(folder,folder/"verification.json")
    for key,item in verification.get("checks",{}).items():
        lines.append(f"- Java {key} · {item['status']}")
    modules=current(folder,folder/"module-status.json")
    if modules:
        lines.append("模块汇总 " + modules["status"])
    write(folder / "stage-timings.json", rows)
    write(folder / "progress.md", "\n".join(lines) + "\n")
    write(folder / "progress.json", snapshot)
    return snapshot


@contextmanager
def monitor(folder, job, health=None, interval=300):
    stop = threading.Event()
    def tick(callback):
        try:
            render(folder, job, callback)
        except Exception as exc:
            print("进度报告写入失败", type(exc).__name__, flush=True)
    def poll():
        import time
        previous={}
        last=time.monotonic()
        while not stop.wait(min(2,interval)):
            current=milestones(folder)
            if current!=previous or time.monotonic()-last>=interval:
                for key,entry in current.items():
                    if previous.get(key)!=entry:
                        observed=now()
                        event=dict(module=key,observed=observed,**entry)
                        if entry.get("finished"):
                            event["observationDelaySeconds"]=(datetime.fromisoformat(observed)-datetime.fromisoformat(entry["finished"].replace("Z","+00:00"))).total_seconds()
                        with (folder/"milestones.jsonl").open("a") as stream:
                            stream.write(json.dumps(event)+"\n")
                        print("Demo 进度",key,entry["status"],entry.get("url") or "",flush=True)
                tick(health)
                last=time.monotonic()
                previous=current
    tick(None)
    worker = threading.Thread(target=poll, daemon=True)
    worker.start()
    try:
        yield
    finally:
        stop.set()
        worker.join()
        tick(health)


@contextmanager
def exclusive(folder):
    import fcntl
    with (folder / "demo.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RuntimeError("相同任务已有 Demo Worker，使用 status 跟踪") from exc
        yield
