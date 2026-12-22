from __future__ import annotations

import json
import shlex
import ssl
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from .process import run_checked
from .timeutil import now_iso
from .version_profile import resolve_acp_profile

READY_PHASES = {"ready", "running", "provisioned", "completed", "available", "succeeded", "complete", "healthy"}
FAILURE_PHASES = {"failed", "error", "degraded", "unhealthy"}


def as_bool(value: Any, default: bool = False) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    return str(value).strip().lower() not in {"", "0", "false", "no", "off"}


def get(data: Any, path: str, default: Any = None) -> Any:
    current = data
    for part in path.split("."):
        if not isinstance(current, dict) or part not in current:
            return default
        current = current[part]
    return current


def check_result(name: str, status: str, summary: str, **extra: Any) -> dict[str, Any]:
    return {"name": name, "status": status, "summary": summary, "checkedAt": now_iso(), **extra}


def safe_check(name: str, func: Any, *args: Any, **kwargs: Any) -> dict[str, Any]:
    try:
        return func(*args, **kwargs)
    except Exception as exc:
        return check_result(name, "failed", str(exc), error={"type": exc.__class__.__name__, "message": str(exc)})


def ssh_options(host: dict[str, Any]) -> list[str]:
    options = [
        "-p",
        str(host.get("port", 22)),
        "-o",
        f"ConnectTimeout={host.get('connectTimeout', 10)}",
        "-o",
        "StrictHostKeyChecking=no",
        "-o",
        f"UserKnownHostsFile={host.get('knownHostsFile', '/dev/null')}",
    ]
    if as_bool(host.get("batchMode"), True):
        options.extend(["-o", "BatchMode=yes"])
    if host.get("keyFile"):
        options.extend(["-i", str(host["keyFile"])])
    return options


def kubectl_base_args(access: dict[str, Any]) -> list[str]:
    args = [str(access.get("kubectl") or "kubectl")]
    if access.get("kubeconfig"):
        args.extend(["--kubeconfig", str(access["kubeconfig"])])
    if access.get("context"):
        args.extend(["--context", str(access["context"])])
    return args


def kubectl_command(access: dict[str, Any], kubectl_args: list[str]) -> list[str]:
    base = kubectl_base_args(access) + kubectl_args
    mode = str(access.get("applyMode") or "local").strip()
    if mode == "local":
        return base
    if mode != "ssh":
        raise ValueError("applyMode 只能是 local 或 ssh")
    host = access.get("host") or {}
    address = host.get("ip") or host.get("address")
    if not address:
        raise ValueError("ssh 模式缺少 host.ip")
    username = host.get("username") or "root"
    return ["ssh", *(["-C"] if access.get("compression") else []), *ssh_options(host), f"{username}@{address}", shlex.join(base)]


def kubectl_get_json(access: dict[str, Any], args: list[str], timeout: int) -> dict[str, Any]:
    # Text redaction can damage JSON escaped strings in annotations/messages.
    # Parse raw stdout internally; only selected, structured results are logged.
    result = run_checked(kubectl_command(access, [*args, "-o", "json"]), timeout, print_output=False, redact_capture=False)
    data = json.loads(result.stdout)
    if not isinstance(data, dict):
        raise ValueError("kubectl 返回值不是 JSON object")
    return data


def condition_true(obj: dict[str, Any], names: set[str]) -> bool:
    names_lower = {name.lower() for name in names}
    for condition in get(obj, "status.conditions", []) or []:
        if not isinstance(condition, dict):
            continue
        if str(condition.get("type") or "").lower() in names_lower and str(condition.get("status") or "").lower() == "true":
            return True
    return False


def failure_message(obj: dict[str, Any]) -> str:
    failure_types = {"failed", "degraded", "resolutionfailed", "installplanfailed", "catalogsourcesunhealthy"}
    for condition in get(obj, "status.conditions", []) or []:
        if not isinstance(condition, dict):
            continue
        ctype = str(condition.get("type") or "").lower()
        if ctype in failure_types and str(condition.get("status") or "").lower() == "true":
            reason = condition.get("reason") or ctype
            message = condition.get("message") or ""
            return f"{reason}: {message}".strip()
    phase = str(get(obj, "status.phase", get(obj, "status.status", get(obj, "status.state", ""))) or "").replace(" ", "").lower()
    if phase in FAILURE_PHASES:
        return str(get(obj, "status.message", phase) or phase)
    return ""


def object_ready(obj: dict[str, Any]) -> bool:
    if condition_true(obj, {"Ready", "Installed", "Completed", "Available", "Healthy"}):
        return True
    phase = str(get(obj, "status.phase", get(obj, "status.status", get(obj, "status.state", ""))) or "").replace(" ", "").lower()
    return phase in READY_PHASES


def node_ready(node: dict[str, Any]) -> bool:
    for condition in get(node, "status.conditions", []) or []:
        if not isinstance(condition, dict):
            continue
        if condition.get("type") == "Ready" and condition.get("status") == "True":
            return True
    return False


def check_nodes(access: dict[str, Any], timeout: int, require_ready: bool = True) -> dict[str, Any]:
    data = kubectl_get_json(access, ["get", "nodes"], timeout)
    items = data.get("items") or []
    if not isinstance(items, list):
        items = []
    nodes = []
    for node in items:
        ready = node_ready(node)
        nodes.append({
            "name": get(node, "metadata.name", ""),
            "ready": ready,
            "phase": get(node, "status.phase", ""),
            "internalIPs": [v.get("address") for v in get(node, "status.addresses", []) if v.get("type") == "InternalIP"],
            "conditions": get(node, "status.conditions", []),
        })
    ready_count = sum(1 for item in nodes if item["ready"])
    all_ready = bool(nodes) and ready_count == len(nodes)
    status = "success" if all_ready or not require_ready else "failed"
    return check_result("nodes", status, f"{ready_count}/{len(nodes)} nodes Ready", ready=all_ready, nodes=nodes)


def pod_issue(pod: dict[str, Any]) -> str:
    statuses = []
    for path in ["status.initContainerStatuses", "status.containerStatuses"]:
        statuses.extend(get(pod, path, []) or [])
    for status in statuses:
        state = status.get("state") or {}
        for state_name in ["waiting", "terminated"]:
            detail = state.get(state_name)
            if isinstance(detail, dict) and (detail.get("reason") or detail.get("message")):
                return f"{status.get('name')}: {detail.get('reason') or state_name} {detail.get('message') or ''}".strip()
    return str(get(pod, "status.reason", get(pod, "status.phase", "")) or "")


def check_pods(access: dict[str, Any], timeout: int, require_clean: bool = True) -> dict[str, Any]:
    data = kubectl_get_json(access, ["get", "pods", "-A"], timeout)
    items = data.get("items") or []
    if not isinstance(items, list):
        items = []
    pods = [
        {
            "namespace": get(pod, "metadata.namespace", ""),
            "name": get(pod, "metadata.name", ""),
            "phase": get(pod, "status.phase", ""),
            "reason": pod_issue(pod),
        }
        for pod in items
        if get(pod, "status.phase") != "Succeeded" and (
            get(pod, "status.phase") != "Running" or
            not condition_true(pod, {"Ready"})
        )
    ]
    clean = len(pods) == 0
    status = "success" if clean or not require_clean else "failed"
    return check_result("pods", status, "no abnormal pods" if clean else f"{len(pods)} abnormal pods", ready=clean, pods=pods)


def check_productbase_artifacts(
    access: dict[str, Any],
    timeout: int,
    names: list[str],
    productbase_name: str = "base",
) -> dict[str, Any]:
    obj = kubectl_get_json(access, ["get", "productbase", productbase_name], timeout)
    artifacts = get(obj, "status.artifacts", []) or []
    by_name = {
        str(item.get("name") or ""): item
        for item in artifacts
        if isinstance(item, dict)
    }
    items: list[dict[str, Any]] = []
    missing: list[str] = []
    unknown: list[str] = []
    for name in names:
        artifact = by_name.get(name)
        if not artifact:
            missing.append(name)
            items.append({"name": name, "ready": False, "reason": "artifact-not-found"})
            continue
        channels = artifact.get("channels") or []
        channel = next(
            (item for item in channels if isinstance(item, dict) and item.get("default")),
            channels[0] if channels and isinstance(channels[0], dict) else None,
        )
        if not channel:
            unknown.append(name)
            items.append({"name": name, "ready": False, "reason": "default-channel-not-found"})
            continue
        artifact_status = str(channel.get("artifactStatus") or "").strip()
        normalized = artifact_status.lower()
        ready = normalized in {"ready", "present", "available", "succeeded", "success"}
        if normalized == "absent":
            missing.append(name)
        elif not ready:
            unknown.append(name)
        items.append(
            {
                "name": name,
                "ready": ready,
                "artifactStatus": artifact_status,
                "tag": str(channel.get("tag") or ""),
                "repository": str(channel.get("repository") or ""),
            }
        )
    all_ready = not missing and not unknown
    return check_result(
        "productbase-artifacts",
        "success" if all_ready else "failed",
        "all required artifacts ready" if all_ready else "required artifacts are missing or unknown",
        ready=all_ready,
        productBase=productbase_name,
        missing=missing,
        unknown=unknown,
        items=items,
    )


def check_clustermodule(
    access: dict[str, Any],
    timeout: int,
    name: str = "global",
    require_ready: bool = True,
    wait_seconds: int = 90,
    poll_seconds: int = 5,
) -> dict[str, Any]:
    obj = kubectl_get_json(access, ["get", "clustermodule", name], timeout)
    deploy_status = str(get(obj, "status.base.deployStatus", get(obj, "status.deployStatus", "")) or "")
    running_status = str(get(obj, "status.base.runningStatus", get(obj, "status.runningStatus", "")) or "")
    ready = (deploy_status.lower() == "completed" and running_status.lower() in {"healthy", "running", ""}) or object_ready(obj)
    failure = failure_message(obj)
    # Global/required extensions 完成后 ClusterModule 可能短暂处于 Deploying。
    # 仅对收敛中的状态做短轮询；明确 Failed/Error 不等待。
    started = time.monotonic()
    while require_ready and not ready and time.monotonic() - started < wait_seconds:
        if deploy_status.lower() in {"failed", "error"} or running_status.lower() in {"failed", "error"}:
            break
        time.sleep(poll_seconds)
        obj = kubectl_get_json(access, ["get", "clustermodule", name], timeout)
        deploy_status = str(get(obj, "status.base.deployStatus", get(obj, "status.deployStatus", "")) or "")
        running_status = str(get(obj, "status.base.runningStatus", get(obj, "status.runningStatus", "")) or "")
        ready = (deploy_status.lower() == "completed" and running_status.lower() in {"healthy", "running", ""}) or object_ready(obj)
        failure = failure_message(obj)
    status = "success" if ready or not require_ready else "failed"
    return check_result(
        "clustermodule",
        status,
        f"clustermodule/{name} deployStatus={deploy_status or '-'} runningStatus={running_status or '-'}",
        ready=ready,
        failure=failure,
        deployStatus=deploy_status,
        runningStatus=running_status,
        conditions=get(obj, "status.conditions", []),
        waitedSeconds=round(time.monotonic() - started, 1),
    )


def persisted_installer_success(
    result_file: str | Path,
    endpoint: str,
    expected_values_file: str = "",
) -> dict[str, Any]:
    path = Path(result_file).expanduser()
    if not path.is_file():
        raise FileNotFoundError(f"installer result 文件不存在：{path}")
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("installer result 顶层必须是对象")
    checks = {
        "tool": payload.get("tool") == "platform-installer",
        "status": str(payload.get("status") or "").lower() == "success",
        "endpoint": str(payload.get("endpoint") or "").rstrip("/") == endpoint.rstrip("/"),
        "progressType": str(get(payload, "progress.type", "") or "").lower() == "complete",
        "progressStatus": str(get(payload, "progress.status", "") or "").lower() == "success",
    }
    if expected_values_file:
        checks["valuesFile"] = str(payload.get("valuesFile") or "") == expected_values_file
    ready = all(checks.values())
    return {
        "ready": ready,
        "checks": checks,
        "progress": payload.get("progress") or {},
        "resultFile": str(path),
    }


def check_installer_progress(
    endpoint: str,
    timeout: int,
    require_success: bool = True,
    result_file: str | Path = "",
    expected_values_file: str = "",
    evidence_access=None,
) -> dict[str, Any]:
    if not endpoint:
        return check_result("installer-progress", "skipped", "installer endpoint not configured")
    url = f"{endpoint.rstrip('/')}/api/progress"
    try:
        with urllib.request.urlopen(url, timeout=timeout) as response:
            text = response.read().decode("utf-8", "replace")
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        if not result_file:
            raise
        persisted = persisted_installer_success(result_file, endpoint, expected_values_file)
        if (not persisted["ready"] and evidence_access and require_success
                and isinstance(getattr(exc, "reason", exc), ConnectionRefusedError)
                and persisted["progress"].get("inferredFrom") == "installer-shutdown-after-console-ready"):
            from .installer_evidence import confirm

            def logs():
                host = evidence_access["host"]
                address = host["ip"]
                target = host.get("username", "root") + "@" + address
                pattern = ("/var/lib/nerdctl/*/volumes/default/*/_data/log/pods/"
                           "cpaas-system_cpaas-installer-*/cpaas-installer/*.log")
                command = r"grep -hE '\[(Success|Failed)\]' " + pattern
                return run_checked(["ssh", *ssh_options(host), target, command],
                                   timeout, print_output=False).stdout

            ended = confirm(result_file, endpoint, expected_values_file, evidence_access, logs)
            return check_result("installer-progress", "success", "同一安装任务的 0–12 步日志完整",
                                ready=True, source="installer-log", completedAt=ended)
        if not persisted["ready"]:
            raise RuntimeError(
                "installer endpoint 不可达，且持久化 result 未通过同 run 校验"
            ) from exc
        return check_result(
            "installer-progress",
            "success",
            "installer endpoint 已退出，使用持久化 Complete/Success result",
            ready=True,
            source="persisted-result",
            warning=str(exc),
            progress=persisted["progress"],
            persistedChecks=persisted["checks"],
        )
    try:
        payload = json.loads(text)
    except json.JSONDecodeError:
        payload = {"raw": text[:500]}
    progress_status = str(payload.get("status") or "").lower()
    success = progress_status == "success"
    failed = progress_status == "failed"
    if success:
        status = "success"
    elif failed or require_success:
        status = "failed"
    else:
        status = "running"
    return check_result("installer-progress", status, f"installer status={payload.get('status') or '-'}", ready=success, progressStatus=payload.get("status"), progress=payload, source="live-endpoint")


def check_console(url: str, timeout: int) -> dict[str, Any]:
    if not url:
        return check_result("console", "skipped", "console url not configured")
    context = ssl._create_unverified_context() if url.startswith("https://") else None
    request = urllib.request.Request(url, method="GET")
    try:
        with urllib.request.urlopen(request, timeout=timeout, context=context) as response:
            status_code = response.status
            location = response.headers.get("Location", "")
    except urllib.error.HTTPError as error:
        status_code = error.code
        location = error.headers.get("Location", "") if error.headers else ""
    except urllib.error.URLError:
        request = urllib.request.Request(url, method="GET")
        with urllib.request.urlopen(request, timeout=timeout, context=context) as response:
            status_code = response.status
            location = response.headers.get("Location", "")
    ok = 200 <= status_code < 300
    return check_result("console", "success" if ok else "failed", f"HTTP {status_code}", ready=ok, statusCode=status_code, location=location)


def check_required_modules(access: dict[str, Any], timeout: int, expected: dict[str, str]) -> dict[str, Any]:
    data = kubectl_get_json(access, ["get", "moduleinfo", "-A", "-l", "cpaas.io/cluster-name=global"], timeout)
    by_name = {get(v, "metadata.labels", {}).get("cpaas.io/module-name"): v for v in data.get("items", [])}
    items = []
    for name, version in expected.items():
        obj = by_name.get(name, {})
        phase = str(get(obj, "status.phase", ""))
        current = str(get(obj, "status.version", ""))
        ready = bool(obj) and phase == "Running" and current == version
        items.append({"module": name, "expectedVersion": version, "currentVersion": current, "phase": phase or "Missing", "ready": ready})
    ready = bool(items) and all(v["ready"] for v in items)
    return check_result("required-modules", "success" if ready else "failed", f"{sum(v['ready'] for v in items)}/{len(items)} required modules Running at exact versions", ready=ready, items=items)


def check_aligned_modules_from_productbase(access: dict[str, Any], timeout: int) -> dict[str, Any]:
    """Standalone verifier discovers the baseline contract from the live version."""
    product = kubectl_get_json(access, ["get", "productbase", "base"], timeout)
    version = str(get(product, "spec.version", ""))
    names = get(resolve_acp_profile(version), "installer.bootstrap.requiredComponents", [])
    if not names:
        return check_result("required-modules", "skipped", f"no aligned baseline contract for {version}")
    artifacts = {v.get("name"): v for v in get(product, "status.artifacts", [])}
    expected = {}
    for name in names:
        channels = [v for v in artifacts.get(name, {}).get("channels", []) if v.get("default") is True]
        if len(channels) != 1 or not channels[0].get("tag"):
            return check_result("required-modules", "failed", f"{name}: missing exact default channel/version", ready=False)
        expected[name] = channels[0]["tag"]
    return check_required_modules(access, timeout, expected)


def check_appreleases(access: dict[str, Any], timeout: int) -> dict[str, Any]:
    data = kubectl_get_json(access, ["get", "apprelease", "-A"], timeout)
    issues = []
    for obj in data.get("items", []):
        charts = get(obj, "status.charts", {}) or {}
        failed = {k: v.get("phase") for k, v in charts.items() if str(v.get("phase", "")).lower() in {"failed", "error"}}
        if failed or failure_message(obj) or not condition_true(obj, {"Health"}):
            issues.append({"name": get(obj, "metadata.name", ""), "namespace": get(obj, "metadata.namespace", ""), "failedCharts": failed, "healthy": condition_true(obj, {"Health"})})
    ready = bool(data.get("items")) and not issues
    return check_result("appreleases", "success" if ready else "failed", f"{len(issues)} unhealthy AppReleases", ready=ready, issues=issues)


def overall_status(checks: list[dict[str, Any]]) -> str:
    failed = [item for item in checks if item.get("status") == "failed"]
    running = [item for item in checks if item.get("status") == "running"]
    if failed:
        return "failed"
    if running:
        return "running"
    return "success"


def global_checks(
    access: dict[str, Any],
    timeout: int,
    installer_endpoint: str = "",
    console_url: str = "",
    require_ready: bool = True,
    installer_result_file: str | Path = "",
    installer_values_file: str = "",
    required_artifacts: list[str] | None = None,
    include_kubernetes_checks: bool = True,
    required_modules: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Validate installer, core, aligned modules, workloads and console together."""
    if not installer_endpoint:
        checks = [
            check_result(
                "installer-progress",
                "failed",
                "Global 完成校验必须提供 installer endpoint",
                ready=False,
            )
        ]
    else:
        checks = [
            safe_check(
                "installer-progress",
                check_installer_progress,
                installer_endpoint,
                timeout,
                require_ready,
                installer_result_file,
                installer_values_file,
                access if include_kubernetes_checks and console_url else None,
            ),
        ]
    if include_kubernetes_checks:
        checks.extend(
            [
                safe_check("nodes", check_nodes, access, timeout, require_ready),
                safe_check("pods", check_pods, access, timeout, require_ready),
                safe_check("clustermodule", check_clustermodule, access, timeout, "global", require_ready),
                safe_check("appreleases", check_appreleases, access, timeout),
                safe_check("console", check_console, console_url, timeout),
            ]
        )
        if required_artifacts:
            checks.append(
                safe_check(
                    "productbase-artifacts",
                    check_productbase_artifacts,
                    access,
                    timeout,
                    required_artifacts,
                )
            )
        if required_modules:
            checks.append(safe_check("required-modules", check_required_modules, access, timeout, required_modules))
        else:
            checks.append(safe_check("required-modules", check_aligned_modules_from_productbase, access, timeout))
    status = overall_status(checks)
    return {
        "status": status,
        "allReady": status == "success",
        "checks": checks,
        "checkedAt": now_iso(),
        "kubernetesChecksIncluded": include_kubernetes_checks,
    }
