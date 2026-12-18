from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from .redaction import redact_text

DEFAULT_WECOM_TOKEN_ENV = "WeChat_Robot_TOKEN"
LEGACY_WECOM_TOKEN_ENV = "WeChatRobot_TOKEN"
WECOM_TOKEN_ENV_CANDIDATES = (DEFAULT_WECOM_TOKEN_ENV, LEGACY_WECOM_TOKEN_ENV)
WECOM_WEBHOOK_ENDPOINT = "https://qyapi.weixin.qq.com/cgi-bin/webhook/send"
WECOM_MESSAGE_LIMITS = {
    "markdown": 4096,
    "text": 2048,
}
ACP_DEFAULT_ADMIN_USERNAME = "admin"
ACP_DEFAULT_ADMIN_PASSWORD = "<redacted>"
ACP_DEFAULT_ADMIN_PASSWORD_LINE = (
    f"- 登录密码：`{ACP_DEFAULT_ADMIN_PASSWORD}`"
)
FORBIDDEN_NOTIFICATION_PATTERNS = (
    re.compile(r"(?i)\b(password|passwd|pwd|token|secret|authorization)\s*[:=：]"),
    re.compile(r"(?:登录)?密码\s*[:=：]"),
    re.compile(r"(?i)https://qyapi\.weixin\.qq\.com/cgi-bin/webhook/send\?key="),
    re.compile(r"(?i)(?:^|[\s`])(?:/[^\s`]+/)?(?:state|result|output)/[^\s`]+"),
    re.compile(r"(?i)[^\s`]*(?:access|platform-token|token)\.(?:txt|env|json)"),
)


def lint_notification_content(
    content: str,
    secrets: list[str] | None = None,
    allowed_sensitive_lines: list[str] | None = None,
) -> None:
    text = str(content or "")
    for secret in secrets or []:
        if secret and secret in text:
            raise ValueError("通知内容包含敏感值")
    allowed = set(allowed_sensitive_lines or [])
    checked_text = "\n".join(
        line for line in text.splitlines()
        if line not in allowed
    )
    if any(pattern.search(checked_text) for pattern in FORBIDDEN_NOTIFICATION_PATTERNS):
        raise ValueError("通知内容包含密码、token、webhook 或本地敏感路径")


def validate_env_name(name: str, field_name: str = "env") -> str:
    text = str(name or "").strip()
    if not text:
        raise ValueError(f"{field_name} 不能为空")
    if not re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", text):
        raise ValueError(f"{field_name} 必须是合法环境变量名")
    return text


def wecom_token_env_candidates(token_env: str | None = None, *, allow_alias: bool = True) -> list[str]:
    candidates: list[str] = []
    if token_env:
        candidates.append(validate_env_name(token_env, "token_env"))
    if allow_alias and (not candidates or candidates[0] in WECOM_TOKEN_ENV_CANDIDATES):
        for item in WECOM_TOKEN_ENV_CANDIDATES:
            if item not in candidates:
                candidates.append(item)
    return candidates


def resolve_wecom_token(token_env: str | None = DEFAULT_WECOM_TOKEN_ENV, *, allow_alias: bool = True, required: bool = True) -> tuple[str, str]:
    candidates = wecom_token_env_candidates(token_env, allow_alias=allow_alias)
    for credential_env in candidates:
        token = os.environ.get(credential_env, "").strip()
        if token:
            return credential_env, token
    if required:
        raise ValueError(f"环境变量 {' 或 '.join(candidates)} 未设置")
    return "", ""


def wecom_webhook_url(token: str) -> str:
    return f"{WECOM_WEBHOOK_ENDPOINT}?key={urllib.parse.quote(token, safe='')}"


def _build_wecom_payload(
    msgtype: str,
    content: str,
    *,
    allowed_sensitive_lines: list[str] | None = None,
) -> tuple[dict[str, Any], bool, int]:
    lint_notification_content(
        content,
        allowed_sensitive_lines=allowed_sensitive_lines,
    )
    message_type = str(msgtype or "markdown").strip().lower()
    if message_type not in WECOM_MESSAGE_LIMITS:
        raise ValueError("企业微信通知 msgtype 只支持 markdown 或 text")
    limit = WECOM_MESSAGE_LIMITS[message_type]
    text = str(content or "")
    if not text.strip():
        raise ValueError("通知内容不能为空")
    sent_text = text[:limit]
    truncated = len(text) > len(sent_text)
    if message_type == "markdown":
        return {"msgtype": "markdown", "markdown": {"content": sent_text}}, truncated, len(sent_text)
    return {"msgtype": "text", "text": {"content": sent_text}}, truncated, len(sent_text)


def build_wecom_payload(
    msgtype: str,
    content: str,
) -> tuple[dict[str, Any], bool, int]:
    return _build_wecom_payload(msgtype, content)


def _send_wecom_robot(
    content: str,
    *,
    msgtype: str,
    token_env: str,
    timeout: int,
    allowed_sensitive_lines: list[str] | None = None,
    redaction_secrets: list[str] | None = None,
) -> dict[str, Any]:
    credential_env, token = resolve_wecom_token(
        token_env,
        allow_alias=True,
        required=True,
    )
    payload_obj, truncated, sent_length = _build_wecom_payload(
        msgtype,
        content,
        allowed_sensitive_lines=allowed_sensitive_lines,
    )
    payload = json.dumps(payload_obj, ensure_ascii=False).encode("utf-8")
    webhook = wecom_webhook_url(token)
    request = urllib.request.Request(
        webhook,
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    secrets = [token, webhook, *(redaction_secrets or [])]
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = response.read().decode("utf-8", errors="replace")
            code = response.status
    except urllib.error.URLError as exc:
        raise RuntimeError(
            f"企业微信通知失败：{redact_text(str(exc), secrets)}"
        ) from exc

    parsed: dict[str, Any] = {}
    try:
        decoded = json.loads(body)
        if isinstance(decoded, dict):
            parsed = decoded
    except json.JSONDecodeError:
        parsed = {}
    errcode = parsed.get("errcode")
    errmsg = parsed.get("errmsg")
    status = (
        "success"
        if 200 <= code < 300 and errcode in (0, "0")
        else "failed"
    )
    return {
        "status": status,
        "channel": "wecom",
        "msgtype": payload_obj["msgtype"],
        "credentialEnv": credential_env,
        "httpStatus": code,
        "errcode": errcode,
        "errmsg": errmsg,
        "response": redact_text(body, secrets),
        "contentLength": len(str(content or "")),
        "sentLength": sent_length,
        "truncated": truncated,
    }


def send_wecom_robot(
    content: str,
    *,
    msgtype: str = "markdown",
    token_env: str = DEFAULT_WECOM_TOKEN_ENV,
    timeout: int = 15,
) -> dict[str, Any]:
    return _send_wecom_robot(
        content,
        msgtype=msgtype,
        token_env=token_env,
        timeout=timeout,
    )


def _token_unset_result(token_env: str) -> dict[str, Any]:
    return {
        "status": "skipped",
        "channel": "wecom",
        "reason": "token-env-unset",
        "candidateEnvs": wecom_token_env_candidates(
            token_env,
            allow_alias=True,
        ),
    }


def send_new_global_default_admin_if_configured(
    content: str,
    *,
    username: str,
    password: str,
    token_env: str = DEFAULT_WECOM_TOKEN_ENV,
    timeout: int = 15,
) -> dict[str, Any]:
    if username != ACP_DEFAULT_ADMIN_USERNAME:
        raise ValueError("仅允许发送新部署 ACP 的默认 admin 账号")
    if password != ACP_DEFAULT_ADMIN_PASSWORD:
        raise ValueError("仅允许发送新部署 ACP 的默认 admin 密码")
    try:
        credential_env, _ = resolve_wecom_token(
            token_env,
            allow_alias=True,
            required=False,
        )
        if not credential_env:
            return _token_unset_result(token_env)
        return _send_wecom_robot(
            content,
            msgtype="markdown",
            token_env=credential_env,
            timeout=timeout,
            allowed_sensitive_lines=[ACP_DEFAULT_ADMIN_PASSWORD_LINE],
            redaction_secrets=[password],
        )
    except Exception as exc:
        return {
            "status": "failed",
            "channel": "wecom",
            "credentialEnv": str(token_env or ""),
            "error": {
                "type": exc.__class__.__name__,
                "message": redact_text(str(exc), [password]),
            },
        }


def send_wecom_robot_if_configured(
    content: str,
    *,
    msgtype: str = "markdown",
    token_env: str = DEFAULT_WECOM_TOKEN_ENV,
    timeout: int = 15,
) -> dict[str, Any]:
    try:
        credential_env, _ = resolve_wecom_token(
            token_env,
            allow_alias=True,
            required=False,
        )
        if not credential_env:
            return _token_unset_result(token_env)
        return send_wecom_robot(
            content,
            msgtype=msgtype,
            token_env=credential_env,
            timeout=timeout,
        )
    except Exception as exc:
        return {
            "status": "failed",
            "channel": "wecom",
            "credentialEnv": str(token_env or ""),
            "error": {"type": exc.__class__.__name__, "message": str(exc)},
        }
