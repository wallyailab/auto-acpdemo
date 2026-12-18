from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .redaction import redact_obj
from .timeutil import now_iso


def json_dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, indent=2)


def build_result(tool: str, status: str, stage: str, **details: Any) -> dict[str, Any]:
    return {
        "schemaVersion": "acp-deploy-result/v1",
        "tool": tool,
        "status": status,
        "stage": stage,
        "generatedAt": now_iso(),
        **details,
    }


def write_result_file(path: str | Path, payload: dict[str, Any], secrets: list[str] | None = None) -> None:
    result_path = Path(path).expanduser()
    result_path.parent.mkdir(parents=True, exist_ok=True)
    result_path.write_text(json_dumps(redact_obj(payload, secrets)) + "\n", encoding="utf-8")
    try:
        result_path.chmod(0o600)
    except OSError:
        pass


def print_result_json(payload: dict[str, Any], secrets: list[str] | None = None) -> None:
    print("RESULT_JSON:")
    print(json_dumps(redact_obj(payload, secrets)))
