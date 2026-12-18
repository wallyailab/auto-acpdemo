from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any

import yaml


def write_text_0600(path: str | Path, content: str) -> Path:
    target = Path(path).expanduser()
    target.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{target.name}.",
        dir=str(target.parent),
        text=True,
    )
    temporary = Path(temporary_name)
    try:
        os.fchmod(descriptor, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, target)
        target.chmod(0o600)
    except BaseException:
        try:
            os.close(descriptor)
        except OSError:
            pass
        temporary.unlink(missing_ok=True)
        raise
    return target


def write_json_0600(path: str | Path, value: Any) -> Path:
    return write_text_0600(
        path,
        json.dumps(value, ensure_ascii=False, indent=2) + "\n",
    )


def write_yaml_0600(path: str | Path, value: Any) -> Path:
    return write_text_0600(
        path,
        yaml.safe_dump(value, allow_unicode=True, sort_keys=False),
    )
