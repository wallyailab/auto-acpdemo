from __future__ import annotations

import shlex
import time

from .platform_token import single_quote_env_value

DEFAULT_AC_CLI_DOWNLOAD_URL = "https://downloads.invalid/attachments/knowledge/acp_cli/ac-linux-amd64"
DEFAULT_REMOTE_AC_PATH = "/usr/bin/ac"
DEFAULT_AC_SESSION = "apitest"


def ensure_remote_downloader_script() -> list[str]:
    return [
        "if ! command -v wget >/dev/null 2>&1 && ! command -v curl >/dev/null 2>&1; then",
        "  if command -v dnf >/dev/null 2>&1; then",
        "    dnf install -y wget",
        "  elif command -v yum >/dev/null 2>&1; then",
        "    yum install -y wget",
        "  elif command -v apt-get >/dev/null 2>&1; then",
        "    DEBIAN_FRONTEND=noninteractive apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y wget",
        "  elif command -v zypper >/dev/null 2>&1; then",
        "    zypper --non-interactive install wget",
        "  else",
        "    echo 'missing wget/curl and no supported package manager found' >&2",
        "    exit 127",
        "  fi",
        "fi",
        "command -v wget >/dev/null 2>&1 || command -v curl >/dev/null 2>&1",
    ]


def remote_download_file_script(url: str, output_path: str) -> list[str]:
    quoted_url = shlex.quote(url)
    quoted_output = shlex.quote(output_path)
    return [
        "if command -v wget >/dev/null 2>&1; then",
        f"  wget -O {quoted_output} {quoted_url}",
        "else",
        f"  curl -fL -o {quoted_output} {quoted_url}",
        "fi",
    ]


def ac_install_remote_script(url: str, path: str = DEFAULT_REMOTE_AC_PATH, force: bool = False) -> str:
    """生成远端 ac CLI 重装脚本。

    临时 ACP 节点可能预置了旧版或错误来源的 ``ac``。安装前使用
    ``which ac`` 找到 PATH 中实际生效的命令并移到 /tmp 备份，再下载目标版本；
    因此不会直接删除旧文件，下载失败时仍可人工恢复。保留 ``force`` 参数以
    兼容现有 values 和调用方，但 install-ac-cli 每次都会执行重装。
    """
    binary = shlex.quote(path)
    tmp_path = f"/tmp/ac-cli-{int(time.time())}"
    tmp = shlex.quote(tmp_path)
    parts = [
        "set -e",
        # 检查 PATH 中实际生效的 ac，而不是只检查目标安装路径。
        "existing_ac=$(which ac 2>/dev/null || true)",
        "if [ -n \"$existing_ac\" ]; then",
        "  backup_ac=\"/tmp/ac-cli-existing-$(date +%s)-$$\"",
        "  mv -f -- \"$existing_ac\" \"$backup_ac\"",
        "  printf '旧 ac 已移至 %s\\n' \"$backup_ac\"",
        "fi",
        *ensure_remote_downloader_script(),
        f"tmp={tmp}",
        "rm -f \"$tmp\"",
        "if command -v wget >/dev/null 2>&1; then",
        f"  wget -O \"$tmp\" {shlex.quote(url)}",
        "else",
        f"  curl -fL -o \"$tmp\" {shlex.quote(url)}",
        "fi",
        "chmod +x \"$tmp\"",
        f"mv -f \"$tmp\" {binary}",
        f"chmod +x {binary}",
        f"{binary} --help >/dev/null",
    ]
    return "\n".join(parts)


def ac_login_remote_script(binary: str, platform_url: str, session: str, username: str, password: str) -> str:
    return "\n".join(
        [
            "set -e",
            f"export AC_LOGIN_PLATFORM_URL={single_quote_env_value(platform_url)}",
            f"export AC_LOGIN_SESSION={single_quote_env_value(session)}",
            f"export AC_LOGIN_USERNAME={single_quote_env_value(username)}",
            f"export AC_LOGIN_PASSWORD={single_quote_env_value(password)}",
            shlex.quote(binary) + " login",
        ]
    )


def ac_config_sync_shell(binary: str, session: str = "", quiet: bool = False) -> str:
    commands: list[str] = []
    if session:
        commands.append(shlex.join([binary, "config", "use-session", session]) + " >/dev/null")
    sync = shlex.join([binary, "config", "sync"])
    if quiet:
        sync += " >/dev/null"
    commands.append(sync)
    return " && ".join(commands)


def ac_context_commands(binary: str, session: str, cluster: str) -> list[str]:
    commands: list[str] = []
    if session:
        commands.append(shlex.join([binary, "config", "use-session", session]) + " >/dev/null")
    if cluster:
        commands.append(shlex.join([binary, "config", "use-cluster", cluster]) + " >/dev/null")
    return commands


def ac_command_shell(binary: str, session: str, cluster: str, args: list[str]) -> str:
    return " && ".join([*ac_context_commands(binary, session, cluster), shlex.join([binary, *args])])


def ac_apply_shell(binary: str, session: str, cluster: str, server_dry_run: bool = False) -> str:
    args = ["apply"]
    if server_dry_run:
        args.append("--dry-run=server")
    args.extend(["-f", "-"])
    return ac_command_shell(binary, session, cluster, args)


def ac_get_json_shell(binary: str, session: str, cluster: str, namespace: str, resource: str, name: str) -> str:
    args = ["-n", namespace, "get", resource, name, "-o", "json"]
    return ac_command_shell(binary, session, cluster, args)


def cat_file_remote_script(path: str) -> str:
    return "set -e\ncat " + shlex.quote(path)
