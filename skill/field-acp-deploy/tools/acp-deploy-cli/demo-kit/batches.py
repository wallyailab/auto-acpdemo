"""Shared scheduling and per-run transport for the 4.4.x demo."""
import os
import time
import subprocess
import sys
import shutil
import shlex
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path


def parallel(tasks):
    with ThreadPoolExecutor(max_workers=len(tasks)) as pool:
        futures = [pool.submit(task) for task in tasks]
        return [future.result() for future in futures]


def transport(folder):
    folder = Path(folder).resolve()
    bin_dir = folder / "ssh-bin"
    bin_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    if str(bin_dir) in os.environ["PATH"].split(os.pathsep):
        return
    # Short private path fits macOS Unix socket limits. One directory per run.
    import hashlib
    import stat
    token = hashlib.sha256(str(folder).encode()).hexdigest()[:20]
    sockets = Path("/tmp") / f"acp-{os.getuid()}-{token}"
    sockets.mkdir(mode=0o700, exist_ok=True)
    info = sockets.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise PermissionError("SSH 连接目录权限异常")
    mux = f"-o ControlMaster=auto -o ControlPersist=60 -o ServerAliveInterval=15 -o ServerAliveCountMax=4 -o ControlPath={sockets}/%C-{os.getpid()}"
    for tool in ("ssh", "scp"):
        exe = shlex.quote(shutil.which(tool))
        opt = shlex.quote("UserKnownHostsFile=" + str(folder / "known_hosts"))
        path = bin_dir / tool
        path.write_text(f'#!/bin/sh\nexec {exe} {mux} -o {opt} -o StrictHostKeyChecking=accept-new "$@"\n')
        path.chmod(0o700)
    os.environ["PATH"] = str(bin_dir) + os.pathsep + os.environ["PATH"]


_scripts = Path(__file__).resolve().parents[4] / "acp-container-demo-automation/scripts"
if str(_scripts) not in sys.path:
    sys.path.insert(0, str(_scripts))


def snapshot(items):
    from acp_demo.health import snapshot as evaluate
    return evaluate(items)


def health_report(items, demo_ids, recorded, branches, deployment):
    live = snapshot(items)
    from acp_demo.health import application_states
    states, app_ok = application_states(items, demo_ids)
    expected = set(states)
    healthy = app_ok and all(v == "READY" for v in live.values())
    previous = recorded.get("status", "PENDING")
    accepted = (healthy and deployment == "success" and set(recorded.get("applications", [])) == expected
                and all(branches.get(k, {}).get("status") == "PASS"
                        for k in ("verify-storage", "verify-network", "verify-hpa")))
    return dict(deploymentStatus=deployment, live=live, applications=states,
                liveHealth="HEALTHY" if healthy else "NOT_READY",
                lastRecordedStatus=previous, lastAcceptedAt=recorded.get("updated") if previous == "PASS" else None,
                acceptance="BLOCKED" if previous == "PASS" and not accepted else previous)

def wait_for_images(gate, command):
    """Allow infrastructure to run early, never create consumers before import."""
    deadline = time.monotonic() + 900
    while True:
        if gate.with_suffix(".failed").exists() or time.monotonic() >= deadline:
            raise subprocess.CalledProcessError(1, "node-images")
        if command not in {"hpa", "pvc", "verify-network"} or gate.exists():
            return
        time.sleep(2)
