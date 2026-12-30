#!/usr/bin/env python3
"""本地 ACP 部署 Job Manager：提交、查询和恢复脱离 CLI 生命周期的 Worker。"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import signal
import subprocess
import sys
import time
import urllib.error
from datetime import datetime, timezone
import urllib.request
from pathlib import Path
from typing import Any

import yaml

BASE_DIR = Path(__file__).resolve().parent
ACP_DIR = BASE_DIR.parent
ORCHESTRATOR = ACP_DIR / "global-orchestrator" / "global_orchestrator.py"
JOBS_DIR = ACP_DIR / "global-orchestrator" / "jobs"
LOCKS_DIR = ACP_DIR / "global-orchestrator" / "locks"
RUN_ID_PATTERN = re.compile(r"^[a-z0-9][a-z0-9-]*-\d{8}-\d{6}-[0-9a-f]{4}$")
if str(ACP_DIR) not in sys.path:
    sys.path.insert(0, str(ACP_DIR))
from acp_deploy_common.scenario_policy import resolve, check_quota

SCENARIO_KEYS = {"quick-create-democluster", "quick-create-global", "quick-create-acp", "global-ha-environment", "global-ha-haproxy", "deploy-acp-with-plugins", "custom"}
DEFAULT_HAPROXY_INSTALL_COMMAND = "apt-get update && apt-get install -y haproxy"
SCENARIO_MUTATION_STAGES = {
    "create-haproxy-instance",
    "create-global-instances",
    "create-workload-instances",
    "create-global-havip",
    "bind-global-havip",
    "create-workload-havip",
    "bind-workload-havip",
    "deploy-global",
    "create-workload-cluster",
}
ORCHESTRATOR_STEPS = {
    "all",
    "download-installer",
    "install-ac-cli",
    "init-nodes",
    "bootstrap-packages",
    "setup-installer",
    "install-global",
    "ac-login",
    "generate-platform-token",
    "install-global-extensions",
    "configure-console",
    "verify",
    "notify-global",
}

if str(ACP_DIR) not in sys.path:
    sys.path.insert(0, str(ACP_DIR))

from acp_deploy_common.redaction import command_text, redact_obj, redact_text, tail_text  # noqa: E402
from acp_deploy_common.secure_write import write_json_0600, write_text_0600  # noqa: E402
from acp_deploy_common.timeutil import now_iso  # noqa: E402


def valid_run_id(value: str) -> str:
    if not RUN_ID_PATTERN.fullmatch(value):
        raise ValueError("runId 必须符合 <slug>-YYYYMMDD-HHMMSS-<4hex>")
    return value


def safe_job_dir(run_id: str) -> Path:
    valid_run_id(run_id)
    return JOBS_DIR / run_id


def load_json(path: Path, default: Any = None) -> Any:
    if not path.exists():
        return default
    try:
        with path.open("r", encoding="utf-8") as stream:
            value = json.load(stream)
    except (OSError, json.JSONDecodeError):
        return default
    return value


def save_state(path: Path, state: dict[str, Any]) -> None:
    state["updatedAt"] = now_iso()
    write_json_0600(path, redact_obj(state))


def update_state(job_dir: Path, **patch: Any) -> dict[str, Any]:
    path = job_dir / "job-state.json"
    state = load_json(path, {})
    state.update(patch)
    save_state(path, state)
    return state


def append_event(job_dir: Path, event: dict[str, Any]) -> None:
    event = redact_obj({"time": now_iso(), **event})
    with (job_dir / "events.jsonl").open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(event, ensure_ascii=False) + "\n")


def input_path_from_arg(value: str) -> Path:
    candidate = Path(value).expanduser()
    if not candidate.is_absolute():
        candidate = ACP_DIR / candidate
    if candidate.is_symlink():
        raise ValueError("输入路径不能是符号链接")
    candidate = candidate.resolve()
    try:
        candidate.relative_to(ACP_DIR)
    except ValueError as exc:
        raise ValueError("输入路径必须位于 acp-deploy-cli 目录内") from exc
    if not candidate.is_file() or candidate.is_symlink():
        raise ValueError("输入文件不存在或不是普通文件")
    return candidate


def values_path_from_arg(value: str) -> Path:
    candidate = Path(value).expanduser()
    if not candidate.is_absolute():
        candidate = ACP_DIR / candidate
    if candidate.is_symlink():
        raise ValueError("values 路径不能是符号链接")
    candidate = candidate.resolve()
    try:
        candidate.relative_to(ACP_DIR)
    except ValueError as exc:
        raise ValueError("values 路径必须位于 acp-deploy-cli 目录内") from exc
    if not candidate.is_file() or candidate.is_symlink():
        raise ValueError("values 文件不存在或不是普通文件")
    return candidate


def inspect_values(path: Path) -> tuple[dict[str, Any], str, str]:
    raw = path.read_bytes()
    values = yaml.safe_load(raw.decode("utf-8"))
    if not isinstance(values, dict):
        raise ValueError("values 顶层必须是对象")
    cluster = values.get("cluster") or {}
    if cluster.get("name") != "global" or cluster.get("type") != "global":
        raise ValueError("Job Manager MVP 仅支持 Global-only values，cluster.name/type 必须为 global")
    installer = values.get("installerHost") or {}
    ip = str(installer.get("ip") or "").strip()
    if not ip:
        raise ValueError("values 缺少 installerHost.ip")
    return values, hashlib.sha256(raw).hexdigest(), f"global:{ip}"


def lock_path(kind: str, identity: str) -> Path:
    digest = hashlib.sha256(identity.encode("utf-8")).hexdigest()[:24]
    return LOCKS_DIR / f"{kind}-{digest}.lock"


def acquire_lock(path: Path, run_id: str) -> None:
    LOCKS_DIR.mkdir(parents=True, exist_ok=True)
    if path.exists():
        try:
            owner = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            owner = {}
        if not pid_alive(owner.get("pid")):
            release_lock(path)
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError as exc:
        owner = ""
        try:
            owner = path.read_text(encoding="utf-8")[:200]
        except OSError:
            pass
        raise RuntimeError(f"任务或 Global 正在运行，锁已存在：{owner or path.name}") from exc
    with os.fdopen(fd, "w", encoding="utf-8") as stream:
        stream.write(json.dumps({"runId": run_id, "pid": os.getpid(), "createdAt": now_iso()}))


def release_lock(path: Path) -> None:
    path.unlink(missing_ok=True)


def reclaim_dead_worker_locks(state: dict[str, Any]) -> None:
    worker = state.get("worker") or {}
    if pid_alive(worker.get("pid")):
        return
    locks = state.get("locks") or {}
    for value in locks.values():
        path = Path(str(value))
        if not path.is_absolute():
            path = ACP_DIR / path
        try:
            owner = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        except (OSError, json.JSONDecodeError):
            owner = {}
        if owner.get("runId") == state.get("runId"):
            release_lock(path)


def pid_alive(pid: Any) -> bool:
    try:
        value = int(pid)
    except (TypeError, ValueError):
        return False
    if value <= 0:
        return False
    try:
        os.kill(value, 0)
    except OSError:
        return False
    return True


def command_for(
    values: Path,
    step: str,
    *,
    resume: bool = False,
    retry_install_global: bool = False,
) -> list[str]:
    if step not in ORCHESTRATOR_STEPS:
        raise ValueError(f"不支持的编排器阶段：{step}")
    # global_orchestrator only accepts --resume together with --step all; its
    # own state machine then skips completed stages and resumes the first
    # incomplete one. Never emit the invalid combination --step <single-stage>
    # --resume.
    effective_step = "all" if resume else step
    command = [sys.executable, "-u", str(ORCHESTRATOR), "--values", str(values), "--step", effective_step, "--yes"]
    if resume:
        command.append("--resume")
    if retry_install_global:
        command.append("--retry-install-global")
    return command


def stop_worker(process: subprocess.Popen[str]) -> None:
    try:
        os.killpg(process.pid, signal.SIGTERM)
    except OSError:
        try:
            process.terminate()
        except OSError:
            pass


def start_worker(
    job_dir: Path,
    values: Path,
    step: str,
    run_id: str,
    cluster_identity: str,
    *,
    resume: bool = False,
    retry_install_global: bool = False,
) -> dict[str, Any]:
    run_lock = lock_path("run", run_id)
    cluster_lock = lock_path("cluster", cluster_identity)
    acquire_lock(run_lock, run_id)
    try:
        acquire_lock(cluster_lock, run_id)
    except Exception:
        release_lock(run_lock)
        raise
    command = command_for(
        values,
        step,
        resume=resume,
        retry_install_global=retry_install_global,
    )
    worker_log = job_dir / "worker.log"
    with worker_log.open("a", encoding="utf-8") as stream:
        stream.write(f"[{now_iso()}] START {command_text(command)}\n")
    worker: subprocess.Popen[str] | None = None
    try:
        worker_command = [
            sys.executable,
            str(Path(__file__).resolve()),
            "_worker",
            "--run-id",
            run_id,
            "--step",
            step,
        ]
        if resume:
            worker_command.append("--resume")
        if retry_install_global:
            worker_command.append("--retry-install-global")
        worker = subprocess.Popen(
            worker_command,
            cwd=str(ACP_DIR),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
            close_fds=True,
        )
        state = update_state(
            job_dir,
            status="queued",
            currentStage=step,
            worker={"pid": worker.pid, "pgid": worker.pid, "startedAt": now_iso()},
            command=command_text(command),
            locks={"run": str(run_lock), "cluster": str(cluster_lock)},
        )
        append_event(job_dir, {"type": "worker_started", "pid": worker.pid, "step": step})
        return state
    except Exception:
        if worker is not None:
            stop_worker(worker)
        release_lock(run_lock)
        release_lock(cluster_lock)
        raise


def scenario_spec_path_from_arg(value: str) -> Path:
    path = input_path_from_arg(value)
    # Scenario spec 由每次运行生成，文件名通常带 runId，例如
    # spec-global-ha-20261118-222733-5f2c.yaml；不能只接受固定 spec.yaml。
    name = path.name.lower()
    if not (
        name in {"spec.yaml", "spec.yml", "scenario.yaml", "scenario.yml"}
        or (name.startswith("spec-") and name.endswith((".yaml", ".yml")))
        or (name.startswith("scenario-") and name.endswith((".yaml", ".yml")))
    ):
        raise ValueError("scenario workflow 输入必须是 spec*.yaml/yml 或 scenario*.yaml/yml")
    return path


def scenario_identity(spec: dict[str, Any]) -> str:
    scenario_key = str(spec.get("scenarioKey") or (spec.get("scenario") or {}).get("key") or "").strip()
    if not scenario_key:
        raise ValueError("场景 spec 缺少 scenarioKey")
    return f"scenario:{scenario_key}"


def scenario_phase_order(spec: dict[str, Any]) -> list[str]:
    workload = spec.get("workload") or {}
    workload_enabled = bool(workload.get("enabled", False))
    haproxy_enabled = bool((spec.get("haproxy") or {}).get("enabled"))
    global_provider = str(((spec.get("global") or {}).get("vip") or {}).get("provider") or "").strip()
    workload_provider = str((((workload.get("apiServer") or {}).get("ha") or {}).get("provider") or "")).strip()
    order = [
        "credential-preflight", "resolve-image", "create-haproxy-instance", "create-global-instances", "create-workload-instances",
        "collect-global-network", "collect-workload-network", "create-global-havip", "bind-global-havip",
        "verify-global-havip", "create-workload-havip", "bind-workload-havip", "verify-workload-havip",
        "render-haproxy-config", "install-haproxy", "render-global-values", "deploy-global",
        "render-workload-values", "create-workload-cluster", "collect-summary",
    ]
    result = []
    for name in order:
        if name in {"create-haproxy-instance", "render-haproxy-config", "install-haproxy"} and not haproxy_enabled:
            continue
        if name in {"create-global-havip", "bind-global-havip", "verify-global-havip"} and (haproxy_enabled or global_provider != "ctyun-havip"):
            continue
        if name in {"create-workload-havip", "bind-workload-havip", "verify-workload-havip"} and (not workload_enabled or workload_provider != "ctyun-havip"):
            continue
        if not workload_enabled and (name.startswith("collect-workload") or name in {"create-workload-instances", "render-workload-values", "create-workload-cluster"}):
            continue
        result.append(name)
    return result


def scenario_initial_stages(spec: dict[str, Any]) -> dict[str, dict[str, Any]]:
    all_phases = {
        "credential-preflight", "resolve-image", "create-haproxy-instance", "create-global-instances", "create-workload-instances",
        "collect-global-network", "collect-workload-network", "create-global-havip", "bind-global-havip",
        "verify-global-havip", "create-workload-havip", "bind-workload-havip", "verify-workload-havip",
        "render-haproxy-config", "install-haproxy", "render-global-values", "deploy-global",
        "render-workload-values", "create-workload-cluster", "collect-summary",
    }
    stages: dict[str, dict[str, Any]] = {}
    for name in scenario_phase_order(spec):
        stages[name] = {"status": "pending"}
    for name in sorted(all_phases - set(stages)):
        stages[name] = {"status": "skipped", "reason": "not-applicable"}
    return stages


def _validate_custom_haproxy(spec: dict[str, Any], names: set[str], workload: dict[str, Any]) -> None:
    haproxy = spec.get("haproxy") or {}
    if not haproxy.get("enabled"):
        return
    if not isinstance(haproxy, dict):
        raise ValueError("自定义场景 haproxy 配置必须是对象")
    install = haproxy.get("install") or {}
    if not isinstance(install, dict):
        raise ValueError("自定义场景 HAProxy install 配置必须是对象")
    configured_command = str(install.get("command") or "").strip()
    if configured_command and configured_command != DEFAULT_HAPROXY_INSTALL_COMMAND:
        raise ValueError("HAProxy install.command 只能使用固定安装命令，禁止自定义 Shell 命令")
    if install.get("method") not in (None, "apt"):
        raise ValueError("HAProxy install.method 只支持 apt")
    if install.get("package") not in (None, "haproxy"):
        raise ValueError("HAProxy install.package 只支持 haproxy")
    haproxy_group = str(haproxy.get("instanceGroup") or "")
    if not haproxy_group or haproxy_group not in names:
        raise ValueError("自定义场景启用 HAProxy 时必须引用有效实例组")
    if workload.get("enabled"):
        workload_proxy_group = str(haproxy.get("workloadInstanceGroup") or ((haproxy.get("listeners") or {}).get("workload") or {}).get("addressFromInstanceGroup") or "")
        if not workload_proxy_group or workload_proxy_group not in names or workload_proxy_group == haproxy_group:
            raise ValueError("自定义场景的 Workload HAProxy 必须与 Global HAProxy 使用不同实例组")


def validate_scenario_spec_for_submission(spec: dict[str, Any], run_id: str) -> dict[str, Any]:
    """执行提交前的纯本地结构校验。

    这里不能调用完整 runtime 校验：runtime 模块会加载较多部署逻辑，且未来
    可能引入 profile、网络或远端探测；提交入口必须在企业微信请求内快速返回。
    Worker 启动后会再次执行完整 validate_spec，失败会写入 job-state.json。
    """
    spec = resolve(spec)
    if spec.get("workflowKind") != "scenario-workflow":
        raise ValueError("scenario spec.workflowKind 必须是 scenario-workflow")
    scenario_key = str(spec.get("scenarioKey") or (spec.get("scenario") or {}).get("key") or "").strip()
    if scenario_key not in SCENARIO_KEYS:
        raise ValueError(f"不支持的场景 key：{scenario_key or '<empty>'}")
    acp_version = str(spec.get("acpVersion") or (spec.get("inputs") or {}).get("acpVersion") or "").strip()
    if not acp_version or "<" in acp_version or ">" in acp_version:
        raise ValueError("场景 spec 必须包含已解析的完整 acpVersion，不能保留占位符")
    if not re.fullmatch(r"\d+\.\d+(?:\.\d+)?", acp_version):
        raise ValueError("场景 spec.acpVersion 必须是完整数字版本")
    groups = (spec.get("cloudInstances") or {}).get("groups") or []
    if not isinstance(groups, list) or not groups:
        raise ValueError("场景 spec.cloudInstances.groups 不能为空")
    names = {str(item.get("key") or "") for item in groups if isinstance(item, dict)}
    global_group = str(((spec.get("global") or {}).get("controlPlanes") or {}).get("fromInstanceGroup") or "")
    if not global_group or global_group not in names:
        raise ValueError("Global control-plane 必须引用 cloudInstances.groups 中的实例组")
    workload = spec.get("workload") or {}
    if workload.get("enabled"):
        workload_group = str(((workload.get("controlPlanes") or {}).get("fromInstanceGroup") or ""))
        if not workload_group or workload_group not in names:
            raise ValueError("Workload control-plane 必须引用 cloudInstances.groups 中的实例组")
        if str(workload.get("defaultClusterName") or workload.get("clusterName") or "") == "global":
            raise ValueError("Workload 集群名称不能是 global")
    if scenario_key == "global-ha-haproxy":
        haproxy = spec.get("haproxy") or {}
        haproxy_group = str(haproxy.get("instanceGroup") or "")
        if not haproxy.get("enabled") or not haproxy_group or haproxy_group not in names:
            raise ValueError("global-ha-haproxy 必须启用 haproxy 并引用有效实例组")
        install = haproxy.get("install") or {}
        if not isinstance(install, dict):
            raise ValueError("HAProxy install 配置必须是对象")
        configured_command = str(install.get("command") or "").strip()
        if configured_command and configured_command != DEFAULT_HAPROXY_INSTALL_COMMAND:
            raise ValueError("HAProxy install.command 只能使用固定安装命令，禁止自定义 Shell 命令")
        if install.get("method") not in (None, "apt"):
            raise ValueError("HAProxy install.method 只支持 apt")
        if install.get("package") not in (None, "haproxy"):
            raise ValueError("HAProxy install.package 只支持 haproxy")
        if workload.get("enabled"):
            workload_proxy_group = str(haproxy.get("workloadInstanceGroup") or ((haproxy.get("listeners") or {}).get("workload") or {}).get("addressFromInstanceGroup") or "")
            if not workload_proxy_group or workload_proxy_group not in names or workload_proxy_group == haproxy_group:
                raise ValueError("global-ha-haproxy 的 Workload 必须使用与 Global 不同的 HAProxy 实例组")
    elif scenario_key == "custom":
        _validate_custom_haproxy(spec, names, workload)
    else:
        for name in ("global", "workload"):
            if name == "workload" and not workload.get("enabled"):
                continue
            section = spec.get(name) or {}
            vip = section.get("vip") if name == "global" else section.get("apiServer")
            if not isinstance(vip, dict):
                raise ValueError(f"{name} 缺少 VIP 配置")
            vip_data = vip.get("ha") if name == "workload" else vip
            provider = str((vip_data or {}).get("provider") or "").strip()
            if provider not in {"ctyun-havip", "node-ip"}:
                raise ValueError(f"{name} 入口 provider 必须明确为 ctyun-havip 或 node-ip")
    return {**spec, "scenarioKey": scenario_key, "runId": run_id, "acpVersion": acp_version}


def inspect_scenario_spec(path: Path, run_id: str) -> tuple[dict[str, Any], str, str]:
    raw = path.read_bytes()
    spec = yaml.safe_load(raw.decode("utf-8"))
    if not isinstance(spec, dict):
        raise ValueError("场景 spec 顶层必须是对象")
    if spec.get("workflowKind") != "scenario-workflow":
        raise ValueError("scenario spec.workflowKind 必须是 scenario-workflow")
    spec_run_id = str(spec.get("runId") or "").strip()
    if spec_run_id and spec_run_id != run_id:
        raise ValueError("scenario spec 的 runId 与命令参数不一致")
    spec["runId"] = run_id
    spec = validate_scenario_spec_for_submission(spec, run_id)
    identity = scenario_identity(spec)
    canonical = yaml.safe_dump(spec, allow_unicode=True, sort_keys=False).encode("utf-8")
    return spec, hashlib.sha256(canonical).hexdigest(), identity


def start_scenario_worker(
    job_dir: Path,
    run_id: str,
    identity: str,
    *,
    resume: bool = False,
    retry_stage: str = "",
    retry_reason: str = "",
    retry_actor: str = "",
    force_retry: bool = False,
) -> dict[str, Any]:
    run_lock = lock_path("run", run_id)
    workflow_lock = lock_path("workflow", identity)
    acquire_lock(run_lock, run_id)
    try:
        acquire_lock(workflow_lock, run_id)
    except Exception:
        release_lock(run_lock)
        raise
    worker: subprocess.Popen[str] | None = None
    try:
        worker_command = [
            sys.executable, str(Path(__file__).resolve()), "_worker",
            "--run-id", run_id, "--step", "all", "--scenario",
        ]
        if resume:
            worker_command.append("--resume")
        if retry_stage:
            worker_command.extend(["--retry-stage", retry_stage])
        if retry_reason:
            worker_command.extend(["--retry-reason", retry_reason])
        if retry_actor:
            worker_command.extend(["--retry-actor", retry_actor])
        if force_retry:
            worker_command.append("--force-retry")
        current = load_json(job_dir / "job-state.json", {}) or {}
        worker = subprocess.Popen(
            worker_command, cwd=str(ACP_DIR), stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            start_new_session=True, close_fds=True,
        )
        state = update_state(
            job_dir,
            status="queued",
            currentStage=retry_stage or current.get("currentStage") or "credential-preflight",
            worker={"pid": worker.pid, "pgid": worker.pid, "startedAt": now_iso()},
            locks={"run": str(run_lock), "workflow": str(workflow_lock)},
        )
        append_event(job_dir, {
            "type": "worker_started", "pid": worker.pid,
            "workflowKind": "scenario-workflow", "stage": retry_stage or None,
        })
        return state
    except Exception:
        if worker is not None:
            stop_worker(worker)
        release_lock(run_lock)
        release_lock(workflow_lock)
        raise


def demo_preflight(spec):
    """Fail before opening an order, including on a clean deployment machine."""
    if not (ACP_DIR / ".configured").is_file():
        raise ValueError("请先运行 configure.py，在生成目录内启动")
    import importlib.util
    for name in ("yaml", "cryptography", "requests"):
        if not importlib.util.find_spec(name):
            raise ValueError(f"缺少 {name}，请在虚拟环境安装 requirements.txt")
    import shutil
    for tool in ("git", "ssh", "scp", "ssh-keygen"):
        if not shutil.which(tool):
            raise ValueError(f"部署机缺少 {tool}")
    if not all(os.getenv(k) for k in ("CTYUN_RELAY_AK", "CTYUN_RELAY_SK")):
        raise ValueError("缺少 Relay 环境变量")
    sys.path.insert(0, str(ACP_DIR / "instance-manager"))
    import ctyun_instance_manager as cloud
    cloud.resource_description_for_account(cloud.relay_owner_identity(os.environ["CTYUN_RELAY_AK"]))
    private = Path.home() / ".ssh/id_rsa"
    public = private.with_suffix(".pub")
    if not private.is_file() or not public.is_file():
        raise ValueError("默认 Demo 需要 ~/.ssh/id_rsa 和对应的 .pub 文件")
    key = subprocess.run(["ssh-keygen", "-y", "-P", "", "-f", str(private)],
                         capture_output=True, text=True)
    if key.returncode or key.stdout.split()[:2] != public.read_text().split()[:2]:
        raise ValueError("默认 SSH 密钥对不匹配或私钥无法非交互读取")
    lock = load_json(ACP_DIR / "demo-kit/resources-4.4.2.json", {})
    git = subprocess.run(["git", "ls-remote", "--exit-code", lock["repo"], "refs/heads/" + lock["branch"]],
                         env=dict(os.environ, GIT_TERMINAL_PROMPT="0"), capture_output=True, timeout=45)
    if git.returncode:
        raise ValueError("无法匿名读取公开 Demo 仓库，请检查 Git 和 HTTPS 网络")
    import contextlib
    from acp_deploy_common.recovery import capacity
    from acp_deploy_common.scenario_policy import QUOTA
    sys.path.insert(0, str(ACP_DIR / "demo-kit"))
    from package_guard import BASE
    with urllib.request.urlopen(BASE, timeout=20) as response:
        if response.status != 200:
            raise RuntimeError("安装包站点未就绪")
    args = cloud.build_parser().parse_args(["list", "--page-size", "50"])
    with open(os.devnull,"w") as sink, contextlib.redirect_stdout(sink):
        listing = cloud.command_list(args)
    if not listing["responses"] or any(
            str(page.get("statusCode")) != "800" or not isinstance(page.get("returnObj", {}).get("results"),list)
            for page in listing["responses"]):
        raise ValueError("云端实例清单不完整")
    capacity(listing["instances"], check_quota(spec), QUOTA)
    print("已核对云主机清单，独立云盘及实际配额仍以云端为准", file=sys.stderr)
    print("本次节点镜像", spec["cloudInstances"]["image"], file=sys.stderr)


def create_scenario_job(args: argparse.Namespace) -> dict[str, Any]:
    if not args.yes:
        raise ValueError("场景 start 是会启动后台 Worker 的变更操作，必须显式提供 --yes")
    run_id = valid_run_id(args.run_id)
    spec_path = scenario_spec_path_from_arg(args.spec)
    spec, spec_hash, identity = inspect_scenario_spec(spec_path, run_id)
    sys.path.insert(0, str(ACP_DIR))
    from acp_deploy_common.series_plan import preflight
    preflight(spec.get("acpVersion") or spec["inputs"]["acpVersion"])
    demo_enabled = (spec.get("scenarioKey") == "quick-create-democluster"
                    and (ACP_DIR / "submissions" / run_id / "default-demo.enabled").is_file())
    if demo_enabled and "devops" in spec.get("demoModules", []):
        if spec["acpVersion"] not in ("4.4.1","4.4.2","4.5.1", "4.5.2"):
            raise ValueError("组合部署需要 4.4.1、4.4.2、4.5.1 或 4.5.2 默认 Demo 标记")
        preflight(spec["acpVersion"], delivery=True)
    if demo_enabled:
        if not spec.get("demoModules"):
            raise ValueError("此补丁无已适配的 Demo 套件")
        for other in JOBS_DIR.glob("*/job-state.json"):
            old = load_json(other, {})
            if (old.get("scenarioKey") == spec["scenarioKey"] and
                    old.get("status") in ("running", "queued")):
                raise RuntimeError(f"已有任务 {other.parent.name}，请先用 status --latest 核对")
        demo_preflight(spec)
        if "servicemesh" in spec["demoModules"]:
            sys.path.insert(0, str(ACP_DIR / "demo-kit"))
            from servicemesh.packages import selection
            selection(spec["acpVersion"])
            import shutil
            if not all(shutil.which(name) for name in ("curl", "tar")):
                raise ValueError("Mesh 包准备需要 curl 和 tar")
        if spec["demoModules"] != ["servicemesh"]:
            subprocess.run([sys.executable, str(ACP_DIR / "demo-kit/package_guard.py"),
                            str(ACP_DIR / "submissions" / run_id / "dependencies"), spec["acpVersion"]],
                           check=True, stdout=sys.stderr)
    check_quota(spec)
    job_dir = safe_job_dir(run_id)
    if job_dir.exists():
        existing = load_json(job_dir / "job-state.json", {})
        raise RuntimeError(f"runId 已存在，当前状态：{existing.get('status', 'unknown')}；请使用 status 或 resume")
    job_dir.mkdir(parents=True, mode=0o700)
    job_dir.chmod(0o700)
    job_spec = job_dir / "spec.yaml"
    write_text_0600(job_spec, yaml.safe_dump(spec, allow_unicode=True, sort_keys=False))
    request = {"schemaVersion": "acp-deploy-job/v2", "workflowKind": "scenario-workflow", "runId": run_id, "specFile": str(spec_path), "jobSpecFile": str(job_spec), "specHash": f"sha256:{spec_hash}", "clusterIdentity": identity, "requestedStep": "all", "phaseOrder": scenario_phase_order(spec), "createdAt": now_iso()}
    state = {**request, "status": "queued", "currentStage": "credential-preflight", "stages": scenario_initial_stages(spec)}
    if demo_enabled:
        request["phaseOrder"].append("deploy-demo")
        state["stages"]["deploy-demo"] = {"status": "pending"}
    write_json_0600(job_dir / "request.json", request)
    write_text_0600(job_dir / "events.jsonl", "")
    save_state(job_dir / "job-state.json", state)
    try:
        return start_scenario_worker(job_dir, run_id, identity)
    except Exception:
        save_state(job_dir / "job-state.json", {**load_json(job_dir / "job-state.json", {}), "status": "failed", "lastError": redact_text(str(sys.exc_info()[1]))})
        raise


def create_job(args: argparse.Namespace) -> dict[str, Any]:
    if getattr(args, "workflow_kind", "global-only") == "scenario-workflow" or getattr(args, "spec", None):
        if not getattr(args, "spec", None):
            raise ValueError("scenario-workflow 必须提供 --spec")
        return create_scenario_job(args)
    if not args.yes:
        raise ValueError("start 是会启动后台 Worker 的变更操作，必须显式提供 --yes")
    run_id = valid_run_id(args.run_id)
    values = values_path_from_arg(args.values)
    parsed, spec_hash, cluster_identity = inspect_values(values)
    job_dir = safe_job_dir(run_id)
    if job_dir.exists():
        existing = load_json(job_dir / "job-state.json", {})
        raise RuntimeError(f"runId 已存在，当前状态：{existing.get('status', 'unknown')}；请使用 status 或 resume")
    job_dir.mkdir(parents=True, mode=0o700)
    job_dir.chmod(0o700)
    job_values = job_dir / "values.yaml"
    write_text_0600(job_values, values.read_text(encoding="utf-8"))
    request = {
        "schemaVersion": "acp-deploy-job/v1", "runId": run_id, "valuesFile": str(values), "jobValuesFile": str(job_values),
        "specHash": f"sha256:{spec_hash}", "clusterIdentity": cluster_identity, "requestedStep": args.step, "createdAt": now_iso(),
    }
    state = {**request, "valuesFile": str(job_values), "status": "queued", "stages": {}}
    write_json_0600(job_dir / "request.json", request)
    write_text_0600(job_dir / "events.jsonl", "")
    save_state(job_dir / "job-state.json", state)
    try:
        return start_worker(job_dir, job_values, args.step, run_id, cluster_identity)
    except Exception:
        save_state(job_dir / "job-state.json", {**load_json(job_dir / "job-state.json", {}), "status": "failed", "lastError": redact_text(str(sys.exc_info()[1]))})
        raise


def read_job(run_id: str) -> tuple[Path, dict[str, Any]]:
    job_dir = safe_job_dir(run_id)
    state = load_json(job_dir / "job-state.json")
    if not isinstance(state, dict):
        raise ValueError(f"任务不存在：{run_id}")
    return job_dir, state


def reconcile_state(job_dir: Path, state: dict[str, Any]) -> dict[str, Any]:
    if state.get("status") not in {"queued", "running"} or pid_alive((state.get("worker") or {}).get("pid")):
        return state
    started_at = str((state.get("worker") or {}).get("startedAt") or "")
    try:
        started = datetime.fromisoformat(started_at.replace("Z", "+00:00"))
        age = (datetime.now(timezone.utc) - started).total_seconds()
    except ValueError:
        age = 9999
    # 企业微信确认命令会先记录自己的短生命周期 PID。刚启动的几秒内不要把任务判成丢失。
    if age < 30:
        return state
    reclaim_dead_worker_locks(state)
    state["status"] = "unknown"
    state["lastError"] = {"message": "Worker 进程已退出但未写入最终状态", "detectedAt": now_iso()}
    save_state(job_dir / "job-state.json", state)
    append_event(job_dir, {"type": "worker_lost"})
    return state


def stage_statuses(orchestrator_state: dict[str, Any]) -> dict[str, str]:
    return {
        name: str((value or {}).get("status") or "unknown")
        for name, value in (orchestrator_state.get("stages") or {}).items()
        if isinstance(value, dict)
    }


def command_status(args: argparse.Namespace) -> int:
    from acp_deploy_common.recovery import latest, durations
    if getattr(args, "latest", False):
        args.run_id = latest(JOBS_DIR)
    reporting = getattr(args, "wait_report", False)
    wait = getattr(args, "wait_global", 0)
    if reporting:
        sys.path.insert(0,str(ACP_DIR/"demo-kit"))
        from run_progress import milestones
        progress_folder=ACP_DIR/"submissions"/args.run_id
        before=milestones(progress_folder)
        _, initial = read_job(args.run_id)
        created = datetime.fromisoformat(initial["createdAt"].replace("Z", "+00:00")).timestamp()
        wait = 300 - max(0, time.time() - created) % 300
        initial_global = initial["stages"].get("deploy-global", {}).get("status")
    deadline = time.monotonic() + wait
    while True:
        job_dir, state = read_job(args.run_id)
        state = reconcile_state(job_dir, state)
        remaining = deadline - time.monotonic()
        if (remaining <= 0 or (reporting and milestones(progress_folder)!=before) or state.get("workflowKind") != "scenario-workflow"
                or state.get("status") not in {"queued", "running"}
                or ((not reporting or initial_global != "success") and
                    state.get("stages", {}).get("deploy-global", {}).get("status")
                    in {"success", "failed", "unknown", "skipped"})):
            break
        time.sleep(min(2, remaining))
    if state.get("workflowKind") == "scenario-workflow":
        stages = {name: str((value or {}).get("status") or "unknown") for name, value in (state.get("stages") or {}).items() if isinstance(value, dict)}
        workload = (state.get("stages") or {}).get("create-workload-cluster") or {}
        global_state = load_json(job_dir / "global-state.json", {}) or {}
        global_stages = stage_statuses(global_state)
        ac_login = (global_state.get("stages") or {}).get("acLogin") or {}
        sys.path.insert(0, str(ACP_DIR / "demo-kit"))
        from run_progress import global_access
        access = global_access(job_dir, state, global_state)
        workload_state = load_json(job_dir / "workload-state.json", {}) or {}
        output = {
            "runId": state.get("runId"), "workflowKind": state.get("workflowKind"), "scenarioKey": state.get("scenarioKey"),
            "status": state.get("status"), "currentStage": state.get("currentStage"), "workerAlive": pid_alive((state.get("worker") or {}).get("pid")),
            "createdAt": state.get("createdAt"), "updatedAt": state.get("updatedAt"), "finishedAt": state.get("finishedAt"),
            "lastError": state.get("lastError"), "stages": stages,
            "demoStatus": stages.get("deploy-demo"),
            "globalStatus": global_state.get("status"),
            "globalCurrentStage": global_state.get("currentStage"),
            "globalStages": global_stages,
            "workloadStatus": workload_state.get("status"),
            "workloadCurrentStage": workload_state.get("currentStage"),
            "workloadStages": stage_statuses(workload_state) or workload.get("children") or {},
            "globalAccess": access,
            "platformUrl": (access or {}).get("consoleUrl") or ac_login.get("platformUrl") or ac_login.get("consoleUrl") or "",
            "username": ac_login.get("username") or "",
        }
        folder = ACP_DIR / "submissions" / args.run_id
        if state.get("createdAt"):
            output["elapsed"] = durations(job_dir, state, datetime.now(timezone.utc).isoformat())
        if folder.is_dir():
            from run_progress import stage_rows, now, read
            from run_progress import milestones
            output["milestones"]=milestones(folder)
            output["timings"] = stage_rows(folder, state, now())
            from run_progress import current
            container=current(folder,folder/"acceptance.json").get("status")
            modules=current(folder,folder/"module-status.json")
            output["containerAcceptance"]=container
            output["devopsChecks"]=current(folder,folder/"verification.json").get("checks",{})
            output["acceptance"]=modules.get("status",container)
        print(json.dumps(redact_obj(output), ensure_ascii=False, indent=2), flush=True)
        return 0
    values = values_path_from_arg(state.get("jobValuesFile") or state["valuesFile"])
    orchestrator_state_file = orchestrator_state_path(values)
    orchestrator_state = load_json(orchestrator_state_file, {}) or {}
    output = {
        "runId": state.get("runId"), "status": state.get("status"), "currentStage": orchestrator_state.get("currentStage") or state.get("currentStage"),
        "workerAlive": pid_alive((state.get("worker") or {}).get("pid")), "createdAt": state.get("createdAt"), "updatedAt": state.get("updatedAt"),
        "finishedAt": state.get("finishedAt"), "returnCode": state.get("returnCode"), "lastError": orchestrator_state.get("lastError") or state.get("lastError"),
        "stages": stage_statuses(orchestrator_state), "notification": (orchestrator_state.get("notifications") or {}).get("platformAccess"),
    }
    print(json.dumps(redact_obj(output), ensure_ascii=False, indent=2), flush=True)
    return 0


def command_logs(args: argparse.Namespace) -> int:
    if args.tail < 0 or args.tail > 10000:
        raise ValueError("tail 必须在 0 到 10000 之间")
    job_dir, _ = read_job(args.run_id)
    lines = (job_dir / "worker.log").read_text(encoding="utf-8", errors="replace").splitlines()
    for line in lines[-args.tail :]:
        print(redact_text(line))
    return 0


def orchestrator_state_path(values: Path) -> Path:
    parsed, _, _ = inspect_values(values)
    configured = str(((parsed.get("paths") or {}).get("orchestratorStateFile") or "")).strip()
    if configured:
        path = Path(configured).expanduser()
        if not path.is_absolute():
            path = ACP_DIR / path
        return path.resolve()
    return ACP_DIR / "global-orchestrator" / "state" / f"{values.stem}-state.json"


def installer_endpoint(values: dict[str, Any]) -> str:
    configured = str(((values.get("installerHost") or {}).get("endpoint") or "")).strip()
    if configured:
        return configured.rstrip("/")
    ip = str(((values.get("installerHost") or {}).get("ip") or "")).strip()
    if not ip:
        raise ValueError("values 缺少 installerHost.ip，无法 reconcile installer 状态")
    return f"http://{ip}:8080"


def installer_progress_endpoint(values: dict[str, Any]) -> str:
    return installer_endpoint(values) + "/api/progress"


def installer_health_endpoint(values: dict[str, Any]) -> str:
    return installer_endpoint(values) + "/health"


def read_installer_health(values: dict[str, Any], timeout: int = 3) -> dict[str, Any]:
    """只读检查 installer 是否可接收新任务；仅 HTTP 200 视为健康。"""
    request = urllib.request.Request(installer_health_endpoint(values), method="GET")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return {"statusCode": int(response.status), "healthy": response.status == 200}
    except urllib.error.HTTPError as exc:
        return {"statusCode": int(exc.code), "healthy": False}
    except (OSError, urllib.error.URLError, TimeoutError) as exc:
        return {"statusCode": None, "healthy": False, "probeError": f"{exc.__class__.__name__}: {exc}"}


def read_installer_progress(values: dict[str, Any], timeout: int = 3) -> dict[str, Any]:
    """只读获取 installer 状态；失败时返回 unknown，不把网络错误当作 Failed。"""
    request = urllib.request.Request(installer_progress_endpoint(values), method="GET")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            payload = json.loads(response.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as exc:
        try:
            payload = json.loads(exc.read().decode("utf-8", "replace"))
        except (OSError, json.JSONDecodeError):
            return {"status": "Unknown", "probeError": f"HTTP {exc.code}"}
    except (OSError, urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
        return {"status": "Unknown", "probeError": f"{exc.__class__.__name__}: {exc}"}
    if not isinstance(payload, dict):
        return {"status": "Unknown", "raw": str(payload)[:500]}
    return payload


def platform_install_state_path(values: Path) -> Path:
    return orchestrator_state_path(values).parent / "platform-install-state.json"


def approve_repaired_values(
    job_dir: Path,
    state: dict[str, Any],
    current_values: Path,
    repair_values_arg: str,
) -> tuple[Path, dict[str, Any]]:
    """校验修复后的总 values，执行 plan-only 后替换任务快照。"""
    repaired_values = values_path_from_arg(repair_values_arg)
    _, repaired_hash, repaired_identity = inspect_values(repaired_values)
    if repaired_identity != state.get("clusterIdentity"):
        raise RuntimeError("修复后的 values 改变了 Global 身份，拒绝用于原任务恢复")
    repaired_spec_hash = f"sha256:{repaired_hash}"
    if repaired_spec_hash == state.get("specHash"):
        raise RuntimeError("修复后的 values 与原任务完全相同，拒绝重复提交原错误配置")

    plan_command = [
        sys.executable,
        "-u",
        str(ORCHESTRATOR),
        "--values",
        str(repaired_values),
        "--step",
        "plan-only",
    ]
    plan = subprocess.run(
        plan_command,
        cwd=str(ACP_DIR),
        text=True,
        capture_output=True,
        check=False,
    )
    if plan.returncode != 0:
        detail = redact_text(tail_text((plan.stdout or "") + "\n" + (plan.stderr or "")))
        raise RuntimeError(f"修复后的 values 未通过 plan-only，未更新任务快照：{detail}")

    write_text_0600(current_values, repaired_values.read_text(encoding="utf-8"))
    state = update_state(
        job_dir,
        specHash=repaired_spec_hash,
        specRepairApproved={
            "specHash": repaired_spec_hash,
            "sourceValuesFile": str(repaired_values),
            "planOnlyStatus": "success",
            "approvedAt": now_iso(),
        },
    )
    append_event(
        job_dir,
        {
            "type": "spec_repair_approved",
            "specHash": repaired_spec_hash,
            "sourceValuesFile": str(repaired_values),
        },
    )
    return current_values, state


def controlled_install_global_retry(
    state: dict[str, Any],
    values: Path,
) -> dict[str, Any]:
    """验证 installGlobal 可受控重试，不修改总 values。

    没有 postConfig 成功记录时要求 installer /health=200；已有提交记录时，
    只有实时 installer 明确为 Failed 才允许再次提交。网络异常、Unknown、
    仍在运行或 installGlobal 已成功都继续 fail closed。
    """
    parsed_values, _, _ = inspect_values(values)
    orchestrator_state = load_json(orchestrator_state_path(values), {}) or {}
    install_stage = (orchestrator_state.get("stages") or {}).get("installGlobal") or {}
    if install_stage.get("status") in {"success", "skipped"}:
        raise RuntimeError("installGlobal 已成功或跳过，不允许按失败重试")

    platform_state = load_json(platform_install_state_path(values), {}) or {}
    post_config = (platform_state.get("stages") or {}).get("postConfig") or {}
    post_config_status = str(post_config.get("status") or "").strip().lower()

    if post_config_status != "success":
        health = read_installer_health(parsed_values)
        if not health.get("healthy"):
            raise RuntimeError(
                "installer 尚无成功的 postConfig 记录时，必须先确认 /health 返回 HTTP 200；"
                f"当前状态码为 {health.get('statusCode') or 'unreachable'}，未启动 Worker"
            )
        return {
            "installerHealthStatusCode": health.get("statusCode"),
            "installerStatus": "ready-for-new-submit",
            "postConfigStatus": post_config.get("status") or "not-recorded",
            "previousInstallGlobalStatus": install_stage.get("status") or "unknown",
            "reason": "resume-install-global-without-previous-post-config",
        }

    repair_approval = state.get("specRepairApproved") or {}
    if (
        repair_approval.get("planOnlyStatus") != "success"
        or repair_approval.get("specHash") != state.get("specHash")
    ):
        raise RuntimeError(
            "已有 postConfig 提交记录时，受控 installGlobal 重试必须先提供修复后的 values，"
            "并通过 Job Manager 的 spec 修复门禁；拒绝用原错误配置重复提交"
        )

    progress = read_installer_progress(parsed_values)
    progress_status = str(progress.get("status") or "").strip().lower()
    if progress_status != "failed":
        raise RuntimeError(
            "已有 postConfig 提交记录时，受控 installGlobal 重试要求 installer /api/progress 明确为 Failed；"
            f"当前状态为 {progress.get('status') or 'Unknown'}，未启动 Worker"
        )

    return {
        "installerStatus": progress.get("status"),
        "postConfigStatus": post_config.get("status"),
        "previousInstallGlobalStatus": install_stage.get("status") or "unknown",
        "reason": "explicit-install-global-retry-after-failed-progress",
    }


def resume_step(state: dict[str, Any], values: Path, *, retry_install_global: bool = False) -> tuple[str, dict[str, Any] | None]:
    orchestrator_state = orchestrator_state_path(values)
    raw = load_json(orchestrator_state, {}) or {}
    stages = raw.get("stages") or {}
    order = ["downloadInstaller", "installAcCli", "initNodes", "bootstrapPackages", "setupInstaller", "installGlobal", "acLogin", "generatePlatformToken", "installGlobalExtensions", "configureConsole", "verify", "notifyGlobal"]
    for stage in order:
        if (stages.get(stage) or {}).get("status") not in {"success", "skipped"}:
            if stage == "installGlobal":
                platform_state = load_json(platform_install_state_path(values), {}) or {}
                post_config = (platform_state.get("stages") or {}).get("postConfig") or {}
                post_config_status = str(post_config.get("status") or "").strip().lower()
                if post_config_status == "success" and not retry_install_global:
                    raise RuntimeError("installGlobal 已有 /api/config 提交记录；如确认 installer 已 Failed，请使用显式 installGlobal 受控重试")
                return "install-global", controlled_install_global_retry(state, values)
            return {"downloadInstaller": "download-installer", "installAcCli": "install-ac-cli", "initNodes": "init-nodes", "bootstrapPackages": "bootstrap-packages", "setupInstaller": "setup-installer", "acLogin": "ac-login", "generatePlatformToken": "generate-platform-token", "installGlobalExtensions": "install-global-extensions", "configureConsole": "configure-console", "verify": "verify", "notifyGlobal": "notify-global"}[stage], None
    return "verify", None


def scenario_stage_order(state: dict[str, Any]) -> list[str]:
    order = state.get("phaseOrder") or []
    if not isinstance(order, list) or not order:
        raise RuntimeError("scenario Job 缺少冻结的 phaseOrder")
    return [str(value) for value in order]


def scenario_stage_index(state: dict[str, Any], stage: str) -> int:
    order = scenario_stage_order(state)
    try:
        return order.index(stage)
    except ValueError as exc:
        raise ValueError(f"未知或未启用的 scenario 阶段：{stage}") from exc


def scenario_prepare_retry(
    job_dir: Path,
    state: dict[str, Any],
    stage: str,
    *,
    reason: str,
    actor: str = "",
    force: bool = False,
) -> dict[str, Any]:
    if not reason.strip():
        raise ValueError("人工重试必须提供非空 --reason")
    if state.get("workflowKind") != "scenario-workflow":
        raise ValueError("retry 只支持 scenario-workflow；Global-only 请使用 resume")
    worker_pid = (state.get("worker") or {}).get("pid")
    if pid_alive(worker_pid):
        raise RuntimeError("Worker 仍在运行，不能并行重试")
    index = scenario_stage_index(state, stage)
    stages = state.get("stages") or {}
    current = stages.get(stage) or {}
    status = str(current.get("status") or "pending")
    if status in {"running", "queued"}:
        raise RuntimeError(f"阶段 {stage} 仍在运行，拒绝重复启动")
    if status == "unknown":
        raise RuntimeError(f"阶段 {stage} 状态为 unknown；必须先完成只读 reconcile，拒绝直接重试")
    if stage in SCENARIO_MUTATION_STAGES and status != "failed" and not force:
        raise RuntimeError(f"阶段 {stage} 不是 failed，拒绝 mutation 重试")
    if status == "pending":
        raise RuntimeError(f"阶段 {stage} 尚未失败，拒绝人工重试")
    if status in {"success", "skipped"} and not force:
        raise RuntimeError(f"阶段 {stage} 已是 {status}；如需强制重跑必须显式提供 --force-retry")
    for dependency in scenario_stage_order(state)[:index]:
        dependency_status = str((stages.get(dependency) or {}).get("status") or "pending")
        if dependency_status not in {"success", "skipped"}:
            raise RuntimeError(f"阶段 {stage} 的前置阶段 {dependency} 尚未成功：{dependency_status}")
    attempt = int(current.get("attempt") or 0) + 1
    history = list(state.get("retryHistory") or [])
    retry_id = f"{state['runId']}-retry-{attempt:04d}"
    approval = {
        "retryId": retry_id, "stage": stage, "attempt": attempt,
        "reason": redact_text(reason.strip())[:500], "actor": redact_text(actor.strip())[:120] or "local-user",
        "force": bool(force), "previousStatus": status, "requestedAt": now_iso(),
    }
    history.append(approval)
    for downstream in scenario_stage_order(state)[index:]:
        downstream_state = stages.setdefault(downstream, {})
        if downstream_state.get("status") != "skipped":
            downstream_state.update({"status": "pending", "retryOf": downstream_state.get("status"), "manualRetry": True})
    stages[stage].update({"attempt": attempt, "manualRetry": True, "retryOf": status, "retryId": retry_id, "retryReason": approval["reason"], "status": "pending"})
    state.update({"retry": approval, "retryHistory": history, "status": "queued", "currentStage": stage, "lastError": None, "stages": stages})
    save_state(job_dir / "job-state.json", state)
    append_event(job_dir, {"type": "retry_requested", **approval})
    append_event(job_dir, {"type": "retry_authorized", **approval})
    return state


def command_retry(args: argparse.Namespace) -> int:
    if not args.yes:
        raise ValueError("人工阶段重试必须显式提供 --yes")
    job_dir, state = read_job(args.run_id)
    state = reconcile_state(job_dir, state)
    state = scenario_prepare_retry(
        job_dir, state, args.stage, reason=args.reason,
        actor=getattr(args, "actor", ""), force=bool(args.force_retry),
    )
    identity = str(state.get("clusterIdentity") or scenario_identity(state))
    started = start_scenario_worker(
        job_dir, args.run_id, identity,
        retry_stage=args.stage, retry_reason=args.reason,
        retry_actor=getattr(args, "actor", ""), force_retry=bool(args.force_retry),
    )
    print(json.dumps(started, ensure_ascii=False, indent=2))
    return 0


def command_resume(args: argparse.Namespace) -> int:
    job_dir, state = read_job(args.run_id)
    if state.get("workflowKind") == "scenario-workflow":
        state = reconcile_state(job_dir, state)
        if state.get("status") in {"queued", "running"} and pid_alive((state.get("worker") or {}).get("pid")):
            raise RuntimeError("Worker 仍在运行，不能重复启动")
        order = scenario_stage_order(state)
        stages = state.get("stages") or {}
        stage = next((name for name in order if str((stages.get(name) or {}).get("status") or "pending") not in {"success", "skipped"}), "")
        if not stage:
            raise RuntimeError("scenario Job 没有可恢复的未完成阶段")
        status = str((stages.get(stage) or {}).get("status") or "pending")
        if status == "unknown":
            raise RuntimeError(f"阶段 {stage} 状态为 unknown，普通 resume 不会重复提交，请人工使用 retry 并先确认云侧状态")
        if status == "running":
            raise RuntimeError(f"阶段 {stage} 仍为 running，拒绝普通 resume")
        if stage in SCENARIO_MUTATION_STAGES and status == "failed":
            raise RuntimeError(f"阶段 {stage} 的 mutation 已失败，普通 resume 不会重复提交，请使用 retry --stage {stage} --yes --reason <人工确认原因>")
        state = update_state(job_dir, status="queued", currentStage=stage, resumeOf=state.get("status"))
        append_event(job_dir, {"type": "resume_requested", "stage": stage})
        started = start_scenario_worker(job_dir, args.run_id, str(state.get("clusterIdentity") or scenario_identity(state)), resume=True)
        print(json.dumps(started, ensure_ascii=False, indent=2))
        return 0
    if state.get("status") in {"queued", "running"} and pid_alive((state.get("worker") or {}).get("pid")):
        raise RuntimeError("Worker 仍在运行，不能重复启动")
    values = values_path_from_arg(state.get("jobValuesFile") or state["valuesFile"])
    _, current_hash, cluster_identity = inspect_values(values)
    if state.get("specHash") != f"sha256:{current_hash}" or state.get("clusterIdentity") != cluster_identity:
        raise RuntimeError("values 内容或 Global 身份已变化，拒绝 resume")
    if args.repair_values:
        if not args.retry_install_global:
            raise RuntimeError("--repair-values 只能与 --retry-install-global 一起使用")
        values, state = approve_repaired_values(
            job_dir,
            state,
            values,
            args.repair_values,
        )
    step, retry_detail = resume_step(
        state,
        values,
        retry_install_global=bool(args.retry_install_global),
    )
    patch: dict[str, Any] = {
        "status": "queued",
        "currentStage": step,
        "resumeOf": state.get("status"),
    }
    if retry_detail:
        patch["controlledRetry"] = retry_detail
        append_event(job_dir, {"type": "controlled_retry_authorized", "step": step, **retry_detail})
    update_state(job_dir, **patch)
    start_worker(
        job_dir,
        values,
        step,
        args.run_id,
        cluster_identity,
        resume=True,
        retry_install_global=bool(retry_detail),
    )
    print(json.dumps(load_json(job_dir / "job-state.json"), ensure_ascii=False, indent=2))
    return 0


def command_verify(args: argparse.Namespace) -> int:
    job_dir, state = read_job(args.run_id)
    if state.get("status") in {"queued", "running"} and pid_alive((state.get("worker") or {}).get("pid")):
        raise RuntimeError("部署 Worker 仍在运行，不能并行 verify")
    values = values_path_from_arg(state.get("jobValuesFile") or state["valuesFile"])
    _, current_hash, cluster_identity = inspect_values(values)
    if state.get("specHash") != f"sha256:{current_hash}" or state.get("clusterIdentity") != cluster_identity:
        raise RuntimeError("values 内容或 Global 身份已变化，拒绝 verify")
    update_state(job_dir, status="queued", currentStage="verify")
    start_worker(job_dir, values, "verify", args.run_id, cluster_identity)
    print(json.dumps(load_json(job_dir / "job-state.json"), ensure_ascii=False, indent=2))
    return 0


def worker_main(args: argparse.Namespace) -> int:
    job_dir, state = read_job(args.run_id)
    if getattr(args, "scenario", False) or state.get("workflowKind") == "scenario-workflow":
        from importlib.util import module_from_spec, spec_from_file_location

        runtime_path = ACP_DIR / "scenario-workflow" / "scenario_workflow.py"
        module_spec = spec_from_file_location("acp_scenario_workflow", runtime_path)
        if module_spec is None or module_spec.loader is None:
            raise RuntimeError("无法加载 scenario-workflow runtime")
        runtime = module_from_spec(module_spec)
        module_spec.loader.exec_module(runtime)
        try:
            state = update_state(job_dir, status="running", currentStage=state.get("currentStage") or "credential-preflight", worker={"pid": os.getpid(), "pgid": os.getpgrp(), "startedAt": now_iso()})
            runtime_spec = runtime.validate_spec(runtime.load_yaml(job_dir / "spec.yaml"), args.run_id, submitted=True)
            return_code = runtime.execute(
                runtime_spec,
                job_dir,
                start_stage=getattr(args, "retry_stage", "") or None,
                resume=bool(getattr(args, "resume", False)),
                retry_metadata={
                    "reason": getattr(args, "retry_reason", ""),
                    "actor": getattr(args, "retry_actor", ""),
                    "force": bool(getattr(args, "force_retry", False)),
                } if getattr(args, "retry_stage", "") else None,
            )
            update_state(job_dir, status="success" if return_code == 0 else "failed", returnCode=return_code, finishedAt=now_iso(), lastError=None if not return_code else {"returnCode":return_code})
            append_event(job_dir, {"type": "worker_finished", "status": "success" if return_code == 0 else "failed", "returnCode": return_code})
            return return_code
        except Exception as exc:
            message = redact_text(str(exc))
            update_state(job_dir, status="failed", finishedAt=now_iso(), lastError={"type": exc.__class__.__name__, "message": message})
            append_event(job_dir, {"type": "worker_failed", "error": message})
            return 1
        finally:
            release_lock(lock_path("run", args.run_id))
            for value in (state.get("locks") or {}).values():
                release_lock(Path(str(value)))
    values = values_path_from_arg(state["valuesFile"])
    cluster_identity = str(state["clusterIdentity"])
    run_lock = lock_path("run", args.run_id)
    cluster_lock = lock_path("cluster", cluster_identity)
    log_path = job_dir / "worker.log"
    update_state(job_dir, status="running", currentStage=args.step, worker={"pid": os.getpid(), "pgid": os.getpgrp(), "startedAt": now_iso()})
    try:
        command = command_for(
            values,
            args.step,
            resume=bool(args.resume),
            retry_install_global=bool(args.retry_install_global),
        )
        with log_path.open("a", encoding="utf-8") as log:
            log.write(f"[{now_iso()}] RUN {command_text(command)}\n")
            process = subprocess.Popen(command, cwd=str(ACP_DIR), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace", start_new_session=True)
            assert process.stdout is not None
            for line in process.stdout:
                log.write(redact_text(line))
                log.flush()
            return_code = process.wait()
        status = "success" if return_code == 0 else "failed"
        update_state(job_dir, status=status, currentStage=args.step, finishedAt=now_iso(), returnCode=return_code, lastError=None if status == "success" else {"returnCode": return_code, "logTail": tail_text(log_path.read_text(encoding="utf-8", errors="replace"))})
        append_event(job_dir, {"type": "worker_finished", "status": status, "returnCode": return_code})
        return return_code
    except Exception as exc:
        message = redact_text(str(exc))
        update_state(job_dir, status="failed", finishedAt=now_iso(), lastError={"type": exc.__class__.__name__, "message": message})
        append_event(job_dir, {"type": "worker_failed", "error": message})
        return 1
    finally:
        release_lock(run_lock)
        release_lock(cluster_lock)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="本地 ACP 部署 Job Manager")
    sub = parser.add_subparsers(dest="command", required=True)
    start = sub.add_parser("start", help="创建并异步启动部署 Worker")
    workflow = start.add_mutually_exclusive_group(required=True)
    workflow.add_argument("--values")
    workflow.add_argument("--spec")
    start.add_argument("--workflow-kind", choices=["global-only", "scenario-workflow"], default="global-only")
    start.add_argument("--run-id", required=True)
    start.add_argument("--step", default="all", choices=["all", "verify"])
    start.add_argument("--yes", action="store_true", help="确认启动后台 Worker")
    for name in ("status", "logs", "resume", "verify"):
        item = sub.add_parser(name)
        identifier = item.add_mutually_exclusive_group(required=True)
        identifier.add_argument("--run-id")
        if name == "status":
            identifier.add_argument("--latest", action="store_true", help="优先找回正在运行的任务")
            item.add_argument("--wait-report", action="store_true",
                              help="等到任务开始后的下一个五分钟刻度，平台完成或任务终止时立即返回")
            item.add_argument("--wait-global", type=int, default=0, metavar="SECONDS",
                              help="最多等待指定秒数，Global 完成或任务终止时提前返回")
    retry = sub.add_parser("retry", help="人工确认后从指定 scenario 阶段重试")
    retry.add_argument("--run-id", required=True)
    retry.add_argument("--stage", required=True)
    retry.add_argument("--reason", required=True)
    retry.add_argument("--actor", default="")
    retry.add_argument("--force-retry", action="store_true")
    retry.add_argument("--yes", action="store_true")
    sub.choices["resume"].add_argument(
        "--retry-install-global",
        action="store_true",
        help="仅当 installer /api/progress 明确为 Failed，且修复后的 values 已通过门禁时，允许受控重试 installGlobal",
    )
    sub.choices["resume"].add_argument(
        "--repair-values",
        default="",
        help="修复后的总 values；Job Manager 会先运行 plan-only，再原子更新任务快照",
    )
    logs = sub.choices["logs"]
    logs.add_argument("--tail", type=int, default=100)
    hidden = sub.add_parser("_worker", help=argparse.SUPPRESS)
    hidden.add_argument("--run-id", required=True)
    hidden.add_argument("--step", required=True)
    hidden.add_argument("--resume", action="store_true")
    hidden.add_argument("--scenario", action="store_true")
    hidden.add_argument("--retry-install-global", action="store_true")
    hidden.add_argument("--retry-stage", default="")
    hidden.add_argument("--retry-reason", default="")
    hidden.add_argument("--retry-actor", default="")
    hidden.add_argument("--force-retry", action="store_true")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    try:
        if args.command == "start":
            state = create_job(args)
            print(json.dumps(state, ensure_ascii=False, indent=2))
            return 0
        if args.command == "status":
            return command_status(args)
        if args.command == "logs":
            return command_logs(args)
        if args.command == "resume":
            return command_resume(args)
        if args.command == "retry":
            return command_retry(args)
        if args.command == "verify":
            return command_verify(args)
        if args.command == "_worker":
            return worker_main(args)
        raise ValueError(f"未知命令：{args.command}")
    except Exception as exc:
        print(f"错误：{redact_text(str(exc))}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
