"""Run only ready tasks. Keep independent branches moving after a failure."""
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from run_progress import now, write, read


def validate(graph):
    pending = set(graph)
    if not pending:
        raise ValueError("空部署计划")
    for key, deps in graph.items():
        if set(deps) - pending:
            raise ValueError("缺少依赖 " + key)
    while pending:
        ready = {name for name in pending if not pending.intersection(graph[name])}
        if not ready:
            raise ValueError("循环依赖 " + ", ".join(sorted(pending)))
        pending -= ready


def execute(graph, actions, report, run, workers=5, extension_limit=4, capacity=None, recover=None):
    validate(graph)
    if min(workers,extension_limit)<1:
        raise ValueError("并发数必须大于零")
    if set(actions) != set(graph):
        raise ValueError("执行步骤和计划不一致")
    rows = {key: dict(status="PENDING", needs=list(deps)) for key, deps in graph.items()}
    prior=read(report)
    attempt=now()
    if prior.get("run")==run:
        write(report.parent/"attempts"/attempt.replace(":","-")/"module-status.json",prior)
    else:
        prior={}
    result = dict(run=run, attemptId=read(report.parent/"current-attempt.json").get("id"), status="RUNNING", started=prior.get("started",attempt),attemptStarted=attempt, steps=rows)
    write(report, result)
    def invoke(name):
        try:
            return actions[name]()
        except Exception as error:
            if not recover or name not in recover:
                raise
            rows[name]["firstFailure"] = dict(errorType=type(error).__name__,finished=now())
            return recover[name]()

    active = {}
    failures = {}
    with ThreadPoolExecutor(max_workers=workers) as pool:
        while any(row["status"] == "PENDING" for row in rows.values()) or active:
            # Limit new heavy tasks without occupying threads with semaphore waits.
            limit = max(1, min(extension_limit, capacity())) if capacity else extension_limit
            result["heavyTaskLimit"] = limit
            def heavy(key):
                return key.startswith(("ext.", "redis.")) or key in {"postgres","gitlab","harbor","sonarqube","nexus"}
            for name, row in rows.items():
                if row["status"] != "PENDING":
                    continue
                deps = {rows[key]["status"] for key in graph[name]}
                if deps & {"FAILED", "BLOCKED"}:
                    row.update(status="BLOCKED", finished=now())
                elif deps <= {"PASS"} and len(active) < workers:
                    if heavy(name) and sum(heavy(k) for k in active.values()) >= limit:
                        continue
                    from datetime import datetime
                    start=now()
                    row.update(status="RUNNING", started=start,dependencyAndQueueSeconds=(datetime.fromisoformat(start)-datetime.fromisoformat(attempt)).total_seconds())
                    active[pool.submit(invoke,name)] = name
            write(report, result)
            if active:
                for future in wait(active, return_when=FIRST_COMPLETED).done:
                    name = active.pop(future)
                    error = future.exception()
                    if error:
                        failures[name] = error
                        rows[name]["errorType"] = type(error).__name__
                    elif name in ("container.verify","devops.delivery") and future.result():
                        rows[name]["url"] = future.result()
                    end=now()
                    rows[name].update(status="FAILED" if error else "PASS", finished=end,executionSeconds=(datetime.fromisoformat(end)-datetime.fromisoformat(rows[name]["started"])).total_seconds())
                    write(report,result)
    result.update(status="BLOCKED" if failures else "PASS", finished=now())
    write(report, result)
    if failures:
        raise RuntimeError("部署失败 " + ", ".join(failures)) from next(iter(failures.values()))
    return result
