from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .redaction import redact_obj, tail_text
from .secure_write import write_json_0600
from .timeutil import now_iso


def json_dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, indent=2)


def load_state(path: str | Path, default: dict[str, Any] | None = None) -> dict[str, Any]:
    state_path = Path(path).expanduser()
    if not state_path.exists():
        return dict(default or {"schemaVersion": "acp-deploy-state/v1", "stages": {}, "events": []})
    data = json.loads(state_path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"状态文件顶层必须是对象：{state_path}")
    data.setdefault("schemaVersion", "acp-deploy-state/v1")
    data.setdefault("stages", {})
    data.setdefault("events", [])
    return data


def save_state(path: str | Path, state: dict[str, Any], secrets: list[str] | None = None) -> None:
    state["updatedAt"] = now_iso()
    write_json_0600(path, redact_obj(state, secrets))


def update_stage(state: dict[str, Any], stage: str, patch: dict[str, Any]) -> dict[str, Any]:
    stages = state.setdefault("stages", {})
    stage_state = stages.setdefault(stage, {})
    stage_state.update(patch)
    stage_state["updatedAt"] = now_iso()
    return stage_state


def mark_stage_started(state: dict[str, Any], state_file: str | Path, stage: str, secrets: list[str] | None = None, **extra: Any) -> None:
    state["currentStage"] = stage
    update_stage(state, stage, {"status": "running", "startedAt": now_iso(), **extra})
    save_state(state_file, state, secrets)


def mark_stage_succeeded(state: dict[str, Any], state_file: str | Path, stage: str, secrets: list[str] | None = None, **extra: Any) -> None:
    stage_state = update_stage(state, stage, {"status": "success", "finishedAt": now_iso(), **extra})
    stage_state.pop("error", None)
    state["status"] = "success"
    state.pop("lastError", None)
    save_state(state_file, state, secrets)


def error_payload(exc: BaseException | str, *, return_code: int | None = None, stdout: str = "", stderr: str = "", timeout_seconds: int | None = None) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "type": exc.__class__.__name__ if isinstance(exc, BaseException) else "Error",
        "message": str(exc),
    }
    if return_code is not None:
        payload["returnCode"] = return_code
    if timeout_seconds is not None:
        payload["timeoutSeconds"] = timeout_seconds
    if stdout:
        payload["stdoutTail"] = tail_text(stdout)
    if stderr:
        payload["stderrTail"] = tail_text(stderr)
    return payload


def mark_stage_failed(
    state: dict[str, Any],
    state_file: str | Path,
    stage: str,
    exc: BaseException | str,
    secrets: list[str] | None = None,
    **extra: Any,
) -> None:
    error = error_payload(exc, return_code=extra.pop("returnCode", None), stdout=extra.pop("stdout", ""), stderr=extra.pop("stderr", ""), timeout_seconds=extra.pop("timeoutSeconds", None))
    update_stage(state, stage, {"status": "failed", "finishedAt": now_iso(), "error": error, **extra})
    state["status"] = "failed"
    state["lastError"] = {"stage": stage, **error, "failedAt": now_iso()}
    save_state(state_file, state, secrets)


def append_event(state: dict[str, Any], state_file: str | Path, event: dict[str, Any], secrets: list[str] | None = None) -> None:
    events = state.setdefault("events", [])
    events.append({"time": now_iso(), **event})
    save_state(state_file, state, secrets)
