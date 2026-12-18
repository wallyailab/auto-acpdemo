from __future__ import annotations

import re
import shlex
import urllib.parse
from typing import Any

REDACTED = "***REDACTED***"
SENSITIVE_KEYWORDS = {
    "password",
    "passwd",
    "pwd",
    "token",
    "secret",
    "authorization",
    "cookie",
    "privatekey",
    "privatekeyfile",
    "keyfile",
    "clientkeydata",
    "client-key-data",
    "clientcertificatedata",
    "client-certificate-data",
    "certificateauthoritydata",
    "certificate-authority-data",
    "accesskey",
    "access_key",
    "secretkey",
    "secret_key",
    "ak",
    "sk",
    "pullsecret",
    ".dockerconfigjson",
    "kubeconfig",
    "creds",
    "credential",
    "credentials",
    "dest-creds",
    "destcreds",
    "src-creds",
    "srccreds",
}
SENSITIVE_CONTAINER_KEYS = {"data", "stringData"}
SECRET_FLAG_NAMES = {
    "--password",
    "--token",
    "--access-token",
    "--platform-token",
    "--platform-password",
    "--authorization",
    "--id-token",
    "--refresh-token",
    "--client-secret",
    "--secret",
    "--secret-key",
    "--access-key",
    "--username",
    "--registry-password",
    "--private-key",
    "--dest-creds",
    "--src-creds",
}
PEM_PATTERN = re.compile(r"-----BEGIN [^-]+-----.*?-----END [^-]+-----", re.DOTALL)
AUTH_PATTERN = re.compile(r"(?i)(authorization|eop-authorization|cookie):\s*[^\r\n]+")
JSON_SECRET_PATTERN = re.compile(r'(?i)("(?:password|passwd|pwd|token|access_token|id_token|refresh_token|secret|authorization|cookie|privateKey|client-key-data|client-certificate-data|certificate-authority-data)"\s*:\s*")([^"]+)(")')
PY_SECRET_PATTERN = re.compile(r"(?i)('(?:password|passwd|pwd|token|access_token|id_token|refresh_token|secret|authorization|cookie)'\s*:\s*')([^']+)(')")
ASSIGN_SECRET_PATTERN = re.compile(r"(?i)(\b[a-z0-9_.-]*(?:password|passwd|pwd|token|secret|authorization|cookie|private[_-]?key|access[_-]?key|secret[_-]?key|creds|credential)[a-z0-9_.-]*\s*=\s*)(['\"]?)([^'\"\s,)}&]+)(['\"]?)")
BEARER_PATTERN = re.compile(r"(?i)(\bBearer\s+)[A-Za-z0-9._~+/=-]{20,}")
JWT_PATTERN = re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b")
URL_PATTERN = re.compile(r"https?://[^\s'\"<>]+")
SENSITIVE_QUERY_KEYS = {
    "access_key",
    "accesskey",
    "access_token",
    "authorization",
    "credential",
    "q-ak",
    "q-key-time",
    "q-sign-algorithm",
    "q-sign-time",
    "q-signature",
    "signature",
    "token",
    "x-amz-algorithm",
    "x-amz-credential",
    "x-amz-security-token",
    "x-amz-signature",
}


def sensitive_query_key(key: str) -> bool:
    lowered = key.strip().lower()
    return (
        lowered in SENSITIVE_QUERY_KEYS
        or lowered.startswith("x-amz-")
        or lowered.startswith("x-goog-")
        or "signature" in lowered
        or lowered.endswith("token")
        or lowered.endswith("credential")
    )


def redact_url_query(match: re.Match[str]) -> str:
    text = match.group(0)
    trailing = ""
    while text and text[-1] in ".,;:)]}":
        trailing = text[-1] + trailing
        text = text[:-1]
    try:
        parsed = urllib.parse.urlsplit(text)
        query = urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
        if not query:
            return match.group(0)
        redacted = [
            (key, REDACTED if sensitive_query_key(key) else value)
            for key, value in query
        ]
        query_text = "&".join(
            f"{urllib.parse.quote_plus(key)}="
            f"{REDACTED if value == REDACTED else urllib.parse.quote_plus(value)}"
            for key, value in redacted
        )
        return urllib.parse.urlunsplit(
            (parsed.scheme, parsed.netloc, parsed.path, query_text, parsed.fragment)
        ) + trailing
    except ValueError:
        return match.group(0)


def sensitive_key(key: Any) -> bool:
    text = str(key).strip()
    lowered = re.sub(r"[^a-z0-9_.-]+", "", text.lower())
    compact = lowered.replace("_", "").replace("-", "").replace(".", "")
    return lowered in SENSITIVE_KEYWORDS or compact in SENSITIVE_KEYWORDS or any(word in compact for word in ["password", "passwd", "pwd", "token", "secret", "privatekey", "creds", "credential"])


def redact_text(text: str, secrets: list[str] | None = None) -> str:
    output = text
    for secret in sorted({item for item in (secrets or []) if item}, key=len, reverse=True):
        output = output.replace(secret, REDACTED)
    output = PEM_PATTERN.sub(REDACTED, output)
    output = AUTH_PATTERN.sub(lambda match: f"{match.group(1)}: {REDACTED}", output)
    output = JSON_SECRET_PATTERN.sub(lambda match: match.group(1) + REDACTED + match.group(3), output)
    output = PY_SECRET_PATTERN.sub(lambda match: match.group(1) + REDACTED + match.group(3), output)
    output = ASSIGN_SECRET_PATTERN.sub(lambda match: match.group(1) + match.group(2) + REDACTED + (match.group(4) if match.group(2) else ""), output)
    output = BEARER_PATTERN.sub(lambda match: match.group(1) + REDACTED, output)
    output = JWT_PATTERN.sub(REDACTED, output)
    output = URL_PATTERN.sub(redact_url_query, output)
    return output


def redact_obj(
    value: Any,
    secrets: list[str] | None = None,
    _path: tuple[str, ...] = (),
) -> Any:
    if isinstance(value, dict):
        output: dict[Any, Any] = {}
        for key, item in value.items():
            key_text = str(key)
            is_stage_name = bool(_path and _path[-1] == "stages")
            if sensitive_key(key) and not is_stage_name:
                output[key] = REDACTED if item not in (None, "") else item
            elif key_text in SENSITIVE_CONTAINER_KEYS and isinstance(item, dict):
                output[key] = {data_key: REDACTED for data_key in item}
            else:
                output[key] = redact_obj(item, secrets, (*_path, key_text))
        return output
    if isinstance(value, list):
        return [redact_obj(item, secrets, _path) for item in value]
    if isinstance(value, str):
        return redact_text(value, secrets)
    return value


def redact_argv(argv: list[str], secrets: list[str] | None = None) -> list[str]:
    redacted: list[str] = []
    skip_next = False
    for item in argv:
        if skip_next:
            redacted.append(REDACTED)
            skip_next = False
            continue
        if item in SECRET_FLAG_NAMES:
            redacted.append(item)
            skip_next = True
            continue
        if "=" in item:
            key, value = item.split("=", 1)
            if key in SECRET_FLAG_NAMES or sensitive_key(key.lstrip("-")):
                redacted.append(f"{key}={REDACTED}")
                continue
        redacted.append(redact_text(item, secrets))
    return redacted


def command_text(argv: list[str], secrets: list[str] | None = None) -> str:
    return shlex.join(redact_argv(argv, secrets))


def tail_text(text: str, limit: int = 4000) -> str:
    if len(text) <= limit:
        return text
    return text[-limit:]
