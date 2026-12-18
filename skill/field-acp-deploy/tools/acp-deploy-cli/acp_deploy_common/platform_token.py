from __future__ import annotations

import json
import shlex
import ssl
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import yaml

from .redaction import redact_text


TOKEN_KEYS = ("token", "accessToken", "access_token", "value")
TOKEN_CONTAINER_KEYS = ("data", "result", "status")


def bearer_value(value: str) -> str:
    text = value.strip()
    if text.lower().startswith("bearer "):
        return text
    return f"Bearer {text}"


def extract_generated_token(payload: Any) -> str:
    if isinstance(payload, str):
        return payload.strip()
    if not isinstance(payload, dict):
        return ""
    for key in TOKEN_KEYS:
        value = payload.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    for key in TOKEN_CONTAINER_KEYS:
        token = extract_generated_token(payload.get(key))
        if token:
            return token
    return ""


def expiration_epoch_from_now(seconds: int = 0, years: int = 0) -> int:
    if seconds > 0:
        return int(time.time()) + seconds
    if years > 0:
        return int(time.time()) + years * 365 * 24 * 60 * 60
    return int(time.time()) + 604800


def generate_platform_token(
    platform_url: str,
    authorization: str,
    description: str,
    expiration_epoch: int,
    insecure_skip_tls_verify: bool = False,
    timeout: int = 120,
) -> str:
    body = json.dumps({"description": description, "expiration": expiration_epoch}).encode("utf-8")
    request = urllib.request.Request(
        platform_url.rstrip("/") + "/auth/v1/accesstoken",
        data=body,
        headers={
            "accept": "application/json, text/plain, */*",
            "authorization": authorization,
            "content-type": "application/json",
        },
        method="POST",
    )
    context = ssl._create_unverified_context() if insecure_skip_tls_verify else None
    try:
        with urllib.request.urlopen(request, timeout=timeout, context=context) as response:
            text = response.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"生成 TOKEN 失败：HTTP {exc.code} {redact_text(detail, [authorization])}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"生成 TOKEN 失败：{exc.reason}") from exc
    try:
        payload: Any = json.loads(text)
    except json.JSONDecodeError:
        payload = text.strip()
    token = extract_generated_token(payload)
    if not token:
        raise RuntimeError("生成 TOKEN 失败：响应中没有 token/accessToken/access_token 字段")
    if token.lower().startswith("bearer "):
        token = token.split(None, 1)[1]
    return token


def extract_kubeconfig_token(kubeconfig_text: str, context_name: str = "") -> str:
    data = yaml.safe_load(kubeconfig_text) or {}
    if not isinstance(data, dict):
        raise ValueError("kubeconfig 顶层必须是对象")
    users = data.get("users") or []
    contexts = data.get("contexts") or []
    current_context = context_name or str(data.get("current-context") or "")
    user_name = ""
    for item in contexts:
        if not isinstance(item, dict):
            continue
        if str(item.get("name") or "") == current_context:
            context = item.get("context") or {}
            if isinstance(context, dict):
                user_name = str(context.get("user") or "")
            break
    candidates: list[dict[str, Any]] = []
    if user_name:
        for item in users:
            if isinstance(item, dict) and str(item.get("name") or "") == user_name:
                candidates.append(item)
                break
    candidates.extend(item for item in users if isinstance(item, dict) and item not in candidates)
    for item in candidates:
        user = item.get("user") or {}
        if not isinstance(user, dict):
            continue
        token = user.get("token")
        if isinstance(token, str) and token.strip():
            return token.strip()
        auth_provider = user.get("auth-provider") or {}
        if isinstance(auth_provider, dict):
            config = auth_provider.get("config") or {}
            if isinstance(config, dict):
                id_token = config.get("id-token")
                if isinstance(id_token, str) and id_token.strip():
                    return id_token.strip()
    raise ValueError("未在 kubeconfig 中找到 user.token 或 auth-provider.config.id-token")


def parse_token_env_content(content: str, env_name: str = "ACP_PLATFORM_TOKEN") -> str:
    for raw_line in content.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        try:
            parts = shlex.split(line, comments=True, posix=True)
        except ValueError:
            continue
        if parts and parts[0] == "export":
            parts = parts[1:]
        for part in parts:
            if not part.startswith(env_name + "="):
                continue
            value = part.split("=", 1)[1].strip()
            if value:
                return value
    return ""


def read_token_env_file(path_value: str, env_name: str = "ACP_PLATFORM_TOKEN") -> str:
    path = Path(path_value).expanduser()
    if not path.is_file():
        raise FileNotFoundError(f"TOKEN 文件不存在：{path_value}")
    token = parse_token_env_content(path.read_text(encoding="utf-8"), env_name)
    if not token:
        raise ValueError(f"TOKEN 文件中未找到 {env_name}")
    return token


def single_quote_env_value(value: str) -> str:
    return "'" + value.replace("'", "'\"'\"'") + "'"
