"""Run only ready tasks. Keep independent branches moving after a failure."""
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from run_progress import now, write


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


def execute(graph, actions, report, run, workers=5):
    validate(graph)
    if set(actions) != set(graph):
        raise ValueError("执行步骤和计划不一致")
    rows = {key: dict(status="PENDING", needs=list(deps)) for key, deps in graph.items()}
    result = dict(run=run, status="RUNNING", started=now(), steps=rows)
    write(report, result)
    active = {}
    failures = {}
    with ThreadPoolExecutor(max_workers=workers) as pool:
        while any(row["status"] == "PENDING" for row in rows.values()) or active:
            for name, row in rows.items():
                if row["status"] != "PENDING":
                    continue
                deps = {rows[key]["status"] for key in graph[name]}
                if deps & {"FAILED", "BLOCKED"}:
                    row.update(status="BLOCKED", finished=now())
                elif deps <= {"PASS"} and len(active) < workers:
                    row.update(status="RUNNING", started=now())
                    active[pool.submit(actions[name])] = name
            write(report, result)
            if active:
                for future in wait(active, return_when=FIRST_COMPLETED).done:
                    name = active.pop(future)
                    error = future.exception()
                    if error:
                        failures[name] = error
                    rows[name].update(status="FAILED" if error else "PASS", finished=now())
    result.update(status="BLOCKED" if failures else "PASS", finished=now())
    write(report, result)
    if failures:
        raise RuntimeError("部署失败 " + ", ".join(failures)) from next(iter(failures.values()))
    return result
