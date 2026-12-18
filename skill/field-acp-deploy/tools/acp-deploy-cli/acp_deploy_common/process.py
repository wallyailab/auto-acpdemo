from __future__ import annotations

import queue
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .redaction import command_text, redact_argv, redact_text, tail_text
from .timeutil import now_iso


def ensure_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return str(value)


@dataclass
class CommandResult:
    args: list[str]
    returncode: int
    stdout: str
    stderr: str
    started_at: str
    finished_at: str
    duration_seconds: float

    def as_completed_process(self) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(self.args, self.returncode, self.stdout, self.stderr)


def stream_reader(stream: Any, is_stderr: bool, output_queue: queue.Queue[tuple[bool, str]]) -> None:
    try:
        for chunk in iter(stream.readline, ""):
            if chunk:
                output_queue.put((is_stderr, chunk))
    finally:
        try:
            stream.close()
        except Exception:
            pass


def drain_output_queue(
    output_queue: queue.Queue[tuple[bool, str]],
    stdout_parts: list[str],
    stderr_parts: list[str],
    secrets: list[str] | None,
    print_output: bool,
    redact_capture: bool,
) -> None:
    while True:
        try:
            is_stderr, chunk = output_queue.get_nowait()
        except queue.Empty:
            break
        printed_text = redact_text(chunk, secrets)
        captured_text = printed_text if redact_capture else chunk
        if is_stderr:
            stderr_parts.append(captured_text)
            if print_output:
                print(printed_text, end="", file=sys.stderr, flush=True)
        else:
            stdout_parts.append(captured_text)
            if print_output:
                print(printed_text, end="", flush=True)


def run_command(
    argv: list[str],
    timeout: int,
    input_text: str | None = None,
    env: dict[str, str] | None = None,
    cwd: Path | None = None,
    secrets: list[str] | None = None,
    print_output: bool = True,
    redact_capture: bool = True,
) -> CommandResult:
    command_display = command_text(argv, secrets)
    print("RUN:", command_display, flush=True)
    started_at = now_iso()
    started = time.monotonic()
    heartbeat_interval = 30
    next_heartbeat = started + heartbeat_interval
    stdout_parts: list[str] = []
    stderr_parts: list[str] = []
    output_queue: queue.Queue[tuple[bool, str]] = queue.Queue()
    process = subprocess.Popen(
        argv,
        stdin=subprocess.PIPE if input_text is not None else None,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        bufsize=1,
        env=env,
        cwd=str(cwd) if cwd else None,
    )
    assert process.stdout is not None
    assert process.stderr is not None
    stdout_thread = threading.Thread(target=stream_reader, args=(process.stdout, False, output_queue), daemon=True)
    stderr_thread = threading.Thread(target=stream_reader, args=(process.stderr, True, output_queue), daemon=True)
    stdout_thread.start()
    stderr_thread.start()
    if input_text is not None and process.stdin is not None:
        process.stdin.write(input_text)
        process.stdin.close()

    timed_out = False
    while process.poll() is None:
        now = time.monotonic()
        elapsed = now - started
        if timeout and elapsed > timeout:
            timed_out = True
            process.kill()
            break
        if now >= next_heartbeat:
            if timeout:
                remaining = max(0, int(timeout - elapsed))
                timeout_text = f"timeout={timeout}s remaining={remaining}s"
            else:
                timeout_text = "timeout=none"
            print(f"WAIT: 命令仍在运行 elapsed={int(elapsed)}s {timeout_text}: {command_display}", flush=True)
            next_heartbeat = now + heartbeat_interval
        try:
            is_stderr, chunk = output_queue.get(timeout=0.1)
        except queue.Empty:
            continue
        printed_text = redact_text(chunk, secrets)
        captured_text = printed_text if redact_capture else chunk
        if is_stderr:
            stderr_parts.append(captured_text)
            if print_output:
                print(printed_text, end="", file=sys.stderr, flush=True)
        else:
            stdout_parts.append(captured_text)
            if print_output:
                print(printed_text, end="", flush=True)

    returncode = process.wait()
    stdout_thread.join(timeout=1)
    stderr_thread.join(timeout=1)
    drain_output_queue(output_queue, stdout_parts, stderr_parts, secrets, print_output, redact_capture)
    stdout = "".join(stdout_parts)
    stderr = "".join(stderr_parts)
    if timed_out:
        raise subprocess.TimeoutExpired(command_display, timeout, output=stdout, stderr=stderr)
    finished_at = now_iso()
    duration = round(time.monotonic() - started, 3)
    if duration >= 5:
        print(f"DONE: returnCode={returncode} duration={duration}s: {command_display}", flush=True)
    return CommandResult(list(argv), returncode, stdout, stderr, started_at, finished_at, duration)


def run_checked(
    argv: list[str],
    timeout: int,
    input_text: str | None = None,
    env: dict[str, str] | None = None,
    cwd: Path | None = None,
    secrets: list[str] | None = None,
    print_output: bool = True,
    redact_capture: bool = True,
) -> CommandResult:
    result = run_command(
        argv,
        timeout,
        input_text=input_text,
        env=env,
        cwd=cwd,
        secrets=secrets,
        print_output=print_output,
        redact_capture=redact_capture,
    )
    if result.returncode != 0:
        detail = redact_text(result.stderr.strip() or result.stdout.strip(), secrets)
        raise RuntimeError(f"命令执行失败({result.returncode})：{command_text(argv, secrets)}\n{detail}")
    return result


def command_summary(
    result: CommandResult,
    stdout_limit: int = 4000,
    stderr_limit: int = 4000,
    secrets: list[str] | None = None,
) -> dict[str, Any]:
    return {
        "command": redact_argv(result.args, secrets),
        "returnCode": result.returncode,
        "startedAt": result.started_at,
        "finishedAt": result.finished_at,
        "durationSeconds": result.duration_seconds,
        "stdoutTail": redact_text(tail_text(result.stdout, stdout_limit), secrets),
        "stderrTail": redact_text(tail_text(result.stderr, stderr_limit), secrets),
    }
