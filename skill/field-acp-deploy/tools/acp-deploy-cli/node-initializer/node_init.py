#!/usr/bin/env python3
"""复制 ACP init.sh 到节点并执行初始化。"""

from __future__ import annotations

import argparse
import json
import re
import shlex
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

try:
    import yaml
except ImportError as exc:
    raise SystemExit("缺少 PyYAML 依赖，请先执行：python3 -m pip install pyyaml") from exc


BASE_DIR = Path(__file__).resolve().parent
ACP_DEPLOY_DIR = BASE_DIR.parent
if str(ACP_DEPLOY_DIR) not in sys.path:
    sys.path.insert(0, str(ACP_DEPLOY_DIR))

from acp_deploy_common.process import run_command as run_streaming_command  # noqa: E402
from acp_deploy_common.result import build_result, write_result_file  # noqa: E402
from acp_deploy_common.state import load_state, mark_stage_failed, mark_stage_started, mark_stage_succeeded, save_state, update_stage  # noqa: E402
from acp_deploy_common.timeutil import now_iso  # noqa: E402

VALUES_DIR = BASE_DIR / "values"
DEFAULT_VALUES_FILE = VALUES_DIR / "values.yaml"
FALLBACK_VALUES_FILE = VALUES_DIR / "node-init-values.template.yaml"


def as_bool(value: Any, default: bool = False) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    return str(value).strip().lower() not in {"", "0", "false", "no", "off"}


def as_int(value: Any, default: int) -> int:
    if value in (None, ""):
        return default
    return int(value)


def require(value: Any, message: str) -> Any:
    if value in (None, ""):
        raise ValueError(message)
    return value


def get(data: dict[str, Any], path: str, default: Any = None) -> Any:
    current: Any = data
    for part in path.split("."):
        if not isinstance(current, dict):
            return default
        current = current.get(part, default)
    return current


def resolve_values_path(path_arg: str | None) -> Path:
    if path_arg:
        path = Path(path_arg).expanduser()
        if path.exists():
            return path
        if not path.is_absolute():
            values_path = VALUES_DIR / path
            if values_path.exists():
                return values_path
        return path

    if DEFAULT_VALUES_FILE.exists():
        return DEFAULT_VALUES_FILE

    generated = sorted(VALUES_DIR.glob("values-*.yaml"))
    if len(generated) == 1:
        return generated[0]

    return FALLBACK_VALUES_FILE


def load_values(path: Path) -> dict[str, Any]:
    with path.open("r", encoding="utf-8") as fh:
        data = yaml.safe_load(fh) or {}
    if not isinstance(data, dict):
        raise ValueError("YAML 顶层必须是对象")
    return data


def state_path_from_values(values: dict[str, Any], override: str = "") -> Path:
    if override:
        return Path(override).expanduser()
    configured = get(values, "output.stateFile", "")
    if configured:
        return Path(str(configured)).expanduser()
    return BASE_DIR / "state" / "node-init-state.json"


def update_node_step(state: dict[str, Any] | None, state_file: Path | None, target: dict[str, Any], step: str, patch: dict[str, Any]) -> None:
    if state is None or state_file is None:
        return
    nodes = state.setdefault("nodes", {})
    node_state = nodes.setdefault(target["ip"], {"ip": target["ip"], "status": "running"})
    steps = node_state.setdefault("steps", {})
    step_state = steps.setdefault(step, {})
    step_state.update(patch)
    step_state["updatedAt"] = now_iso()
    if patch.get("status") == "running":
        step_state.setdefault("startedAt", now_iso())
        node_state["status"] = "running"
    if patch.get("status") in {"success", "failed", "warning", "skipped"}:
        step_state.setdefault("finishedAt", now_iso())
    if patch.get("status") == "failed":
        node_state["status"] = "failed"
        state["lastError"] = {"node": target["ip"], "step": step, "message": str(patch.get("error") or "节点初始化失败"), "failedAt": now_iso()}
    save_state(state_file, state)


def validate_port(name: str, value: int) -> None:
    if value < 1 or value > 65535:
        raise ValueError(f"{name} 取值范围必须是 1-65535")


def normalize_machine(value: dict[str, Any], name: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError(f"{name} 必须是对象")

    port = as_int(value.get("port", 22), 22)
    validate_port(f"{name}.port", port)
    key_file = str(value.get("keyFile") or value.get("privateKeyFile") or "").strip()
    password = str(value.get("password") or "")

    if key_file and not Path(key_file).expanduser().is_file():
        raise ValueError(f"{name}.keyFile 不存在：{key_file}")
    if password and not key_file:
        raise ValueError(f"{name}.password 已配置，但当前版本不支持自动密码登录，请使用 keyFile 或 SSH agent")

    package_path = str(value.get("packagePath") or "").strip()
    extract_dir = str(value.get("extractDir") or "").strip()
    init_script_relative_path = str(value.get("initScriptRelativePath") or "installer/res/init.sh").strip()
    init_script_path = str(value.get("initScriptPath") or "").strip()
    if package_path:
        if not extract_dir:
            extract_dir = str(Path(package_path).parent)
        init_script_path = remote_join(extract_dir, init_script_relative_path)

    return {
        "ip": str(require(value.get("ip"), f"{name}.ip 不能为空")).strip(),
        "username": str(value.get("username") or "root").strip(),
        "port": port,
        "keyFile": key_file,
        "password": password,
        "packagePath": package_path,
        "extractDir": extract_dir,
        "initScriptRelativePath": init_script_relative_path,
        "initScriptPath": init_script_path,
    }


def unique_targets_by_ip(targets: list[dict[str, Any]]) -> list[dict[str, Any]]:
    unique: list[dict[str, Any]] = []
    seen_ips: set[str] = set()
    for target in targets:
        ip = str(target["ip"])
        if ip in seen_ips:
            continue
        seen_ips.add(ip)
        unique.append(target)
    return unique


def ssh_options(machine: dict[str, Any], values: dict[str, Any]) -> list[str]:
    timeout = as_int(get(values, "ssh.connectTimeout", 10), 10)
    strict_host_key_checking = str(get(values, "ssh.strictHostKeyChecking", "no") or "no")
    batch_mode = as_bool(get(values, "ssh.batchMode", True), True)

    args = [
        "-p",
        str(machine["port"]),
        "-o",
        f"ConnectTimeout={timeout}",
        "-o",
        f"StrictHostKeyChecking={'no' if strict_host_key_checking == 'accept-new' else strict_host_key_checking}",
        "-o",
        f"UserKnownHostsFile={get(values, 'ssh.knownHostsFile', '/dev/null')}",
    ]
    if batch_mode:
        args.extend(["-o", "BatchMode=yes"])
    if machine["keyFile"]:
        args.extend(["-i", str(Path(machine["keyFile"]).expanduser())])
    return args


def remote_host(machine: dict[str, Any]) -> str:
    return f"{machine['username']}@{machine['ip']}"


def remote_join(base: str, relative_path: str) -> str:
    if relative_path.startswith("/"):
        return relative_path
    return base.rstrip("/") + "/" + relative_path.lstrip("./")


def validate_required_token(value: str, name: str) -> str:
    token = value.strip()
    if not token:
        raise ValueError(f"{name} 不能为空")
    if not re.fullmatch(r"[A-Za-z0-9_.:+-]+", token):
        raise ValueError(f"{name} 包含不支持的字符：{token}")
    return token


def normalize_required_commands(value: Any, default: list[Any], field_name: str) -> list[dict[str, str]]:
    raw = default if value is None else value
    if isinstance(raw, str):
        raw = [raw]
    if not isinstance(raw, list):
        raise ValueError(f"{field_name} 必须是 list")
    commands: list[dict[str, str]] = []
    seen: set[str] = set()
    for item in raw:
        if isinstance(item, str):
            command = validate_required_token(item, f"{field_name}.command")
            package = command
        elif isinstance(item, dict):
            command = validate_required_token(str(item.get("command") or ""), f"{field_name}.command")
            package = validate_required_token(str(item.get("package") or command), f"{field_name}.package")
        else:
            raise ValueError(f"{field_name} 中的每一项必须是字符串或对象")
        key = f"{command}:{package}"
        if key in seen:
            continue
        seen.add(key)
        commands.append({"command": command, "package": package})
    return commands


def ensure_required_command(commands: list[dict[str, str]], command: str, package: str | None = None) -> list[dict[str, str]]:
    if not any(item["command"] == command for item in commands):
        commands.append({"command": command, "package": package or command})
    return commands


def target_required_commands(values: dict[str, Any]) -> list[dict[str, str]]:
    commands = normalize_required_commands(get(values, "init.requiredCommands", None), ["iptables", "tar"], "init.requiredCommands")
    ensure_required_command(commands, "iptables")
    return ensure_required_command(commands, "tar")


def agent_required_commands(values: dict[str, Any]) -> list[dict[str, str]]:
    commands = normalize_required_commands(get(values, "init.agentRequiredCommands", None), ["wget", "tar", "skopeo"], "init.agentRequiredCommands")
    ensure_required_command(commands, "wget")
    ensure_required_command(commands, "tar")
    return ensure_required_command(commands, "skopeo")


def installer_dependency_install_script(commands: list[dict[str, str]]) -> str:
    package_names = []
    lines = ["set -e"]
    for item in commands:
        command = item["command"]
        package = item["package"]
        package_names.append(package)
        lines.append(f"if ! command -v {shlex.quote(command)} >/dev/null 2>&1; then missing=1; fi")
    lines.extend(
        [
            "if [ \"${missing:-}\" = 1 ]; then",
            "  if command -v dnf >/dev/null 2>&1; then",
            f"    dnf install -y {' '.join(shlex.quote(name) for name in package_names)}",
            "  elif command -v yum >/dev/null 2>&1; then",
            f"    yum install -y {' '.join(shlex.quote(name) for name in package_names)}",
            "  elif command -v apt-get >/dev/null 2>&1; then",
            f"    DEBIAN_FRONTEND=noninteractive apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y {' '.join(shlex.quote(name) for name in package_names)}",
            "  elif command -v zypper >/dev/null 2>&1; then",
            f"    zypper --non-interactive install {' '.join(shlex.quote(name) for name in package_names)}",
            "  else",
            "    echo 'missing required commands and no supported package manager found' >&2",
            "    exit 127",
            "  fi",
            "fi",
        ]
    )
    for item in commands:
        command = item["command"]
        lines.append(f"command -v {shlex.quote(command)} >/dev/null 2>&1")
    return "\n".join(lines)


def redact_argv(argv: list[str]) -> list[str]:
    redacted: list[str] = []
    skip_next = False
    for item in argv:
        if skip_next:
            redacted.append("***REDACTED***")
            skip_next = False
            continue
        redacted.append(item)
        if item in {"--password", "-p-password"}:
            skip_next = True
    return redacted


def command_text(argv: list[str]) -> str:
    return " ".join(shlex.quote(item) for item in redact_argv(argv))


def run_command(argv: list[str], timeout: int, input_text: str | None = None) -> subprocess.CompletedProcess[str]:
    result = run_streaming_command(argv, timeout=timeout, input_text=input_text)
    return result.as_completed_process()


def run_checked(argv: list[str], timeout: int, input_text: str | None = None) -> subprocess.CompletedProcess[str]:
    result = run_command(argv, timeout, input_text)
    if result.returncode != 0:
        detail = result.stderr.strip() or result.stdout.strip()
        raise RuntimeError(f"命令失败：{command_text(argv)}\n{detail}")
    return result


def ssh_command(machine: dict[str, Any], values: dict[str, Any], remote_command: str) -> list[str]:
    return ["ssh", *ssh_options(machine, values), remote_host(machine), remote_command]


def scp_command(machine: dict[str, Any], values: dict[str, Any], source: str, dest: str) -> list[str]:
    opts = ssh_options(machine, values)
    scp_opts: list[str] = []
    index = 0
    while index < len(opts):
        item = opts[index]
        if item == "-p":
            scp_opts.extend(["-P", opts[index + 1]])
            index += 2
        else:
            scp_opts.append(item)
            index += 1
    return ["scp", *scp_opts, source, dest]


def check_agent_init_script(agent: dict[str, Any], values: dict[str, Any], timeout: int) -> None:
    path = shlex.quote(agent["initScriptPath"])
    run_checked(ssh_command(agent, values, f"test -r {path}"), timeout)


def extract_agent_package(agent: dict[str, Any], values: dict[str, Any], timeout: int) -> None:
    package_path = agent["packagePath"]
    if not package_path:
        return
    extract_dir = agent["extractDir"]
    init_script_path = agent["initScriptPath"]
    command = "\n".join(
        [
            "set -e",
            f"test -r {shlex.quote(package_path)}",
            f"mkdir -p {shlex.quote(extract_dir)}",
            f"tar -xf {shlex.quote(package_path)} -C {shlex.quote(extract_dir)}",
            f"test -r {shlex.quote(init_script_path)}",
        ]
    )
    print("EXTRACT_ON_AGENT:", command_text(ssh_command(agent, values, command)))
    run_checked(ssh_command(agent, values, command), timeout)


def prepare_agent_init_script(agent: dict[str, Any], values: dict[str, Any], timeout: int) -> None:
    install_commands(agent, values, agent_required_commands(values), timeout, "INSTALL_AGENT_REQUIRED_COMMANDS")
    extract_agent_package(agent, values, timeout)
    check_agent_init_script(agent, values, timeout)


def copy_init_script(agent: dict[str, Any], target: dict[str, Any], values: dict[str, Any], timeout: int) -> None:
    source_path = agent["initScriptPath"]
    remote_init_path = str(get(values, "init.remoteInitPath", "/tmp/init.sh") or "/tmp/init.sh")
    with tempfile.TemporaryDirectory(prefix="acp-node-init-") as tmpdir:
        local_init = str(Path(tmpdir) / "init.sh")
        pull = scp_command(agent, values, f"{remote_host(agent)}:{source_path}", local_init)
        push = scp_command(target, values, local_init, f"{remote_host(target)}:{remote_init_path}")
        print("COPY_FROM_AGENT:", command_text(pull))
        run_checked(pull, timeout)
        print("COPY_TO_TARGET:", command_text(push))
        run_checked(push, timeout)
    run_checked(ssh_command(target, values, f"chmod +x {shlex.quote(remote_init_path)}"), timeout)


def inspect_grub_cmdline(target: dict[str, Any], values: dict[str, Any], timeout: int) -> list[tuple[int, str]]:
    grub_path = str(get(values, "grub.path", "/etc/default/grub") or "/etc/default/grub")
    key = str(get(values, "grub.cmdlineKey", "GRUB_CMDLINE_LINUX") or "GRUB_CMDLINE_LINUX")
    command = f"grep -n -E '^[[:space:]]*{shlex.quote(key)}=' {shlex.quote(grub_path)} || true"
    result = run_checked(ssh_command(target, values, command), timeout)
    lines: list[tuple[int, str]] = []
    for raw in result.stdout.splitlines():
        number, _, content = raw.partition(":")
        if number.isdigit():
            lines.append((int(number), content))
    return lines


def fix_grub_cmdline_duplicates(target: dict[str, Any], values: dict[str, Any], timeout: int) -> None:
    grub_path = str(get(values, "grub.path", "/etc/default/grub") or "/etc/default/grub")
    key = str(get(values, "grub.cmdlineKey", "GRUB_CMDLINE_LINUX") or "GRUB_CMDLINE_LINUX")
    backup_suffix = str(get(values, "grub.backupSuffix", ".bak-node-initializer") or ".bak-node-initializer")
    script = f"""
set -e
file={shlex.quote(grub_path)}
key={shlex.quote(key)}
suffix={shlex.quote(backup_suffix)}
backup="${{file}}${{suffix}}.$(date +%Y%m%d%H%M%S)"
cp "$file" "$backup"
tmp=$(mktemp)
last_line=$(grep -n -E "^[[:space:]]*${{key}}=" "$file" | tail -n 1 | cut -d: -f1)
awk -v key="$key" -v last="$last_line" '{{
  if ($0 ~ "^[[:space:]]*" key "=" && NR != last) next
  print
}}' "$file" > "$tmp"
cat "$tmp" > "$file"
rm -f "$tmp"
echo "$backup"
""".strip()
    result = run_checked(ssh_command(target, values, script), timeout)
    print("GRUB_BACKUP:", result.stdout.strip())


def write_resolv_conf(target: dict[str, Any], values: dict[str, Any], timeout: int) -> None:
    nameserver = str(get(values, "init.nameserver", "223.5.5.5") or "223.5.5.5")
    lock_resolv_conf = as_bool(get(values, "init.lockResolvConf", True), True)
    content = shlex.quote("nameserver " + nameserver + "\n")
    # /etc/resolv.conf 可能由镜像预置 immutable(i) 属性；无论是否在
    # 写入后重新锁定，都必须先清除 i，否则重定向会返回 Operation not permitted。
    clear_immutable = "command -v chattr >/dev/null 2>&1 && chattr -i /etc/resolv.conf 2>/dev/null || true"
    write_command = f"printf %s {content} > /etc/resolv.conf"
    if lock_resolv_conf:
        command = " && ".join(
            [
                clear_immutable,
                write_command,
                "chattr +i /etc/resolv.conf",
            ]
        )
    else:
        command = " && ".join([clear_immutable, write_command])
    run_checked(ssh_command(target, values, command), timeout)


def cleanup_kylin_runc_script() -> str:
    """在 Kylin 节点初始化前移除镜像预装的 runc，避免 ACP runtime 安装冲突。"""
    return r"""
set -e
os_release="$(. /etc/os-release 2>/dev/null; printf '%s %s %s' "${ID:-}" "${ID_LIKE:-}" "${NAME:-}")"
os_release_lower=$(printf '%s' "$os_release" | tr '[:upper:]' '[:lower:]')
case "$os_release_lower" in
  *kylin*|*kylinos*|*麒麟*) ;;
  *) echo "CLEANUP_KYLIN_RUNC_SKIP os=$os_release"; exit 0 ;;
esac
runc_path=$(command -v runc 2>/dev/null || true)
if [ -z "$runc_path" ]; then
  echo "CLEANUP_KYLIN_RUNC_NOOP os=$os_release runc=not-found"
else
  runc_real_path=$(readlink -f "$runc_path" 2>/dev/null || printf '%s' "$runc_path")
  package_owner=""
  if command -v rpm >/dev/null 2>&1; then
    package_owner=$(rpm -qf "$runc_real_path" 2>/dev/null || true)
  fi
  if [ -z "$package_owner" ] && command -v dpkg-query >/dev/null 2>&1; then
    package_owner=$(dpkg-query -S "$runc_real_path" 2>/dev/null || true)
  fi
  echo "CLEANUP_KYLIN_RUNC_FOUND path=$runc_path realPath=$runc_real_path packageOwner=${package_owner:-none}"

  if rpm -q runc >/dev/null 2>&1; then
    if command -v dnf >/dev/null 2>&1; then
      dnf remove -y runc
    elif command -v yum >/dev/null 2>&1; then
      yum remove -y runc
    else
      echo "Kylin 节点检测到 rpm runc，但没有 dnf/yum" >&2
      exit 127
    fi
  elif dpkg-query -W -f='${Status}' runc 2>/dev/null | grep -q 'install ok installed'; then
    DEBIAN_FRONTEND=noninteractive apt-get remove -y runc
  else
    echo "CLEANUP_KYLIN_RUNC_BINARY: 未找到名为 runc 的独立包，按二进制清理 $runc_path"
  fi

  # 包卸载后仍可能残留独立二进制、软链接，统一删除命令入口；不删除其余 containerd 文件。
  runc_path=$(command -v runc 2>/dev/null || true)
  if [ -n "$runc_path" ]; then
    rm -f "$runc_path"
  fi
fi
if command -v runc >/dev/null 2>&1; then
  echo "Kylin 节点清理 runc 后仍存在：$(command -v runc)" >&2
  exit 1
fi
echo "CLEANUP_KYLIN_RUNC_DONE os=$os_release"
""".strip()


def cleanup_kylin_runc(target: dict[str, Any], values: dict[str, Any], timeout: int) -> dict[str, Any]:
    if not as_bool(get(values, "init.cleanupKylinRunc", True), True):
        return {"status": "skipped", "reason": "init.cleanupKylinRunc=false"}
    print(f"CLEANUP_KYLIN_RUNC: {target['ip']}")
    result = run_checked(ssh_command(target, values, cleanup_kylin_runc_script()), timeout)
    output = result.stdout.strip()
    if output:
        print(output)
    return {"status": "success", "output": output[-2000:]}


def install_commands(machine: dict[str, Any], values: dict[str, Any], commands: list[dict[str, str]], timeout: int, label: str) -> list[dict[str, str]]:
    if not commands:
        return []
    command_names = ", ".join(item["command"] for item in commands)
    print(f"{label}: {machine['ip']} {command_names}")
    run_checked(ssh_command(machine, values, installer_dependency_install_script(commands)), timeout)
    return commands


def install_required_commands(target: dict[str, Any], values: dict[str, Any], timeout: int) -> list[dict[str, str]]:
    return install_commands(target, values, target_required_commands(values), timeout, "INSTALL_REQUIRED_COMMANDS")


def grow_root_partition_script() -> str:
    return r"""
set -e
root_source=$(findmnt -n -o SOURCE /)
root_fstype=$(findmnt -n -o FSTYPE /)
if [ -e "$root_source" ]; then
  root_source=$(readlink -f "$root_source")
fi
install_package() {
  package=$1
  apt_package=${2:-$package}
  zypper_package=${3:-$package}
  if command -v dnf >/dev/null 2>&1; then
    dnf install -y "$package"
  elif command -v yum >/dev/null 2>&1; then
    yum install -y "$package"
  elif command -v apt-get >/dev/null 2>&1; then
    DEBIAN_FRONTEND=noninteractive apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y "$apt_package"
  elif command -v zypper >/dev/null 2>&1; then
    zypper --non-interactive install "$zypper_package"
  else
    echo "missing package manager for package=$package" >&2
    exit 127
  fi
}
if [ ! -b "$root_source" ]; then
  echo "GROW_ROOT_SKIP source=$root_source reason=not-block-device"
  df -Th /
  exit 0
fi
parent=$(lsblk -no PKNAME "$root_source" | head -n 1 | tr -d '[:space:]')
partnum=$(lsblk -no PARTN "$root_source" | head -n 1 | tr -d '[:space:]')
if [ -z "$parent" ] || [ -z "$partnum" ]; then
  echo "GROW_ROOT_SKIP source=$root_source fstype=$root_fstype reason=not-partition"
  df -Th /
  exit 0
fi
disk="/dev/$parent"
if ! command -v growpart >/dev/null 2>&1; then
  install_package cloud-utils-growpart cloud-guest-utils growpart
fi
command -v growpart >/dev/null 2>&1
set +e
grow_output=$(growpart "$disk" "$partnum" 2>&1)
grow_rc=$?
set -e
if [ "$grow_rc" -ne 0 ]; then
  if printf '%s\n' "$grow_output" | grep -qi 'NOCHANGE'; then
    echo "GROW_ROOT_NOCHANGE disk=$disk part=$partnum source=$root_source"
  else
    printf '%s\n' "$grow_output" >&2
    exit "$grow_rc"
  fi
else
  printf '%s\n' "$grow_output"
fi
case "$root_fstype" in
  ext2|ext3|ext4)
    if ! command -v resize2fs >/dev/null 2>&1; then
      install_package e2fsprogs
    fi
    resize2fs "$root_source"
    ;;
  xfs)
    if ! command -v xfs_growfs >/dev/null 2>&1; then
      install_package xfsprogs
    fi
    xfs_growfs /
    ;;
  *)
    echo "GROW_ROOT_SKIP_RESIZE source=$root_source fstype=$root_fstype reason=unsupported-fstype"
    ;;
esac
df -Th /
""".strip()


def grow_root_partition(target: dict[str, Any], values: dict[str, Any], timeout: int) -> dict[str, Any]:
    if not as_bool(get(values, "init.growRootPartition", True), True):
        return {"status": "skipped", "reason": "init.growRootPartition=false"}
    print(f"GROW_ROOT_PARTITION: {target['ip']}")
    result = run_checked(ssh_command(target, values, grow_root_partition_script()), timeout)
    output = result.stdout.strip()
    if output:
        print(output)
    return {"status": "success", "output": output[-2000:]}


def run_init_script(target: dict[str, Any], values: dict[str, Any], timeout: int) -> dict[str, Any]:
    remote_init_path = str(get(values, "init.remoteInitPath", "/tmp/init.sh") or "/tmp/init.sh")
    update_cmdline = as_bool(get(values, "init.updateCmdline", True), True)
    args = ["bash", shlex.quote(remote_init_path)]
    if update_cmdline:
        args.append("--update-cmdline")
    command = " ".join(args)
    result = run_command(ssh_command(target, values, command), timeout)
    if result.returncode == 0:
        return {"rebootDisconnectTolerated": False}
    detail = result.stderr.strip() or result.stdout.strip()
    reboot_disconnect_markers = [
        f"Connection to {target['ip']} closed by remote host",
        "client_loop: send disconnect",
        "Connection reset by peer",
        "Broken pipe",
    ]
    if update_cmdline and any(marker in detail for marker in reboot_disconnect_markers):
        print("INIT_REBOOT_DISCONNECT:", detail)
        return {"rebootDisconnectTolerated": True, "warning": detail}
    raise RuntimeError(f"命令失败：{command_text(ssh_command(target, values, command))}\n{detail}")


def print_dry_run(values_path: Path, agent: dict[str, Any], targets: list[dict[str, Any]], values: dict[str, Any]) -> None:
    remote_init_path = str(get(values, "init.remoteInitPath", "/tmp/init.sh") or "/tmp/init.sh")
    nameserver = str(get(values, "init.nameserver", "223.5.5.5") or "223.5.5.5")
    reboot_notice_seconds = get(values, "init.rebootNoticeSeconds", 10)
    lock_resolv_conf = as_bool(get(values, "init.lockResolvConf", True), True)
    agent_commands = agent_required_commands(values)
    required_commands = target_required_commands(values)
    grow_root_partition_enabled = as_bool(get(values, "init.growRootPartition", True), True)
    cleanup_kylin_runc_enabled = as_bool(get(values, "init.cleanupKylinRunc", True), True)
    print("DRY_RUN=true，仅打印计划，不连接远程机器。")
    print("Values File:", values_path)
    print("Agent:", f"{agent['username']}@{agent['ip']}")
    if agent_commands:
        command_summary = ", ".join(f"{item['command']}({item['package']})" for item in agent_commands)
        print("Agent 准备: 检查/安装下载、解压和镜像同步依赖命令", command_summary)
        print("     ssh", remote_host(agent), shlex.quote(installer_dependency_install_script(agent_commands)))
    else:
        print("Agent 准备: 跳过依赖命令检查")
    if agent["packagePath"]:
        extract_command = " && ".join(
            [
                f"test -r {shlex.quote(agent['packagePath'])}",
                f"mkdir -p {shlex.quote(agent['extractDir'])}",
                f"tar -xf {shlex.quote(agent['packagePath'])} -C {shlex.quote(agent['extractDir'])}",
                f"test -r {shlex.quote(agent['initScriptPath'])}",
            ]
        )
        print("Agent 准备: 解压安装包并检查 init.sh")
        print("     ssh", remote_host(agent), shlex.quote(extract_command))
    else:
        print("Agent 准备: 检查 init.sh 是否存在")
        print("     ssh", remote_host(agent), shlex.quote(f"test -r {agent['initScriptPath']}"))
    print("Init Script:", f"{remote_host(agent)}:{agent['initScriptPath']}")
    for target in targets:
        print("Target:", remote_host(target))
        if required_commands:
            command_summary = ", ".join(f"{item['command']}({item['package']})" for item in required_commands)
            print("  1. 检查/安装初始化依赖命令", command_summary)
            print("     ssh", remote_host(target), shlex.quote(installer_dependency_install_script(required_commands)))
        else:
            print("  1. 跳过初始化依赖命令检查")
        if cleanup_kylin_runc_enabled:
            print("  2. 检测 Kylin 系统并清理预装 runc（非 Kylin 自动跳过）")
            print("     ssh", remote_host(target), shlex.quote(cleanup_kylin_runc_script()))
        else:
            print("  2. 跳过 Kylin runc 清理")
        print("  3. 复制 init.sh 到", remote_init_path)
        print("     等价手工命令:", f"scp {remote_host(agent)}:{agent['initScriptPath']} {remote_host(target)}:{remote_init_path}")
        print("  3. 检查 /etc/default/grub 中 GRUB_CMDLINE_LINUX 未注释行数量")
        print("     ssh", remote_host(target), shlex.quote("grep -n -E '^[[:space:]]*GRUB_CMDLINE_LINUX=' /etc/default/grub || true"))
        print("  4. 如超过 1 条，备份 grub 并保留最后一条")
        print("  5. 覆盖 /etc/resolv.conf 为 nameserver", nameserver)
        if lock_resolv_conf:
            print("     ssh", remote_host(target), shlex.quote("chattr -i /etc/resolv.conf 2>/dev/null || true"))
            print("     ssh", remote_host(target), shlex.quote(f"printf 'nameserver {nameserver}\\n' > /etc/resolv.conf"))
            print("     ssh", remote_host(target), shlex.quote("chattr +i /etc/resolv.conf"))
        else:
            print("     ssh", remote_host(target), shlex.quote(f"printf 'nameserver {nameserver}\\n' > /etc/resolv.conf"))
        if grow_root_partition_enabled:
            print("  6. 自动扩容 / 所在分区：安装 growpart，执行 growpart <disk> <partnum>，再按 ext/xfs 扩容文件系统")
            print("     ssh", remote_host(target), shlex.quote(grow_root_partition_script()))
        else:
            print("  6. 跳过 / 分区自动扩容")
        print("  7. 执行 bash /tmp/init.sh --update-cmdline，完成约", reboot_notice_seconds, "秒后节点会自动重启")
        print("     ssh", remote_host(target), shlex.quote(f"bash {remote_init_path} --update-cmdline"))


def initialize_target(
    agent: dict[str, Any],
    target: dict[str, Any],
    values: dict[str, Any],
    timeout: int,
    state: dict[str, Any] | None = None,
    state_file: Path | None = None,
) -> dict[str, Any]:
    print(f"=== 初始化节点 {target['ip']} ===")
    current_step = "installRequiredCommands"
    try:
        update_node_step(state, state_file, target, current_step, {"status": "running"})
        required_commands = install_required_commands(target, values, timeout)
        if required_commands:
            update_node_step(state, state_file, target, current_step, {"status": "success", "commands": required_commands})
        else:
            update_node_step(state, state_file, target, current_step, {"status": "skipped", "reason": "init.requiredCommands 为空"})

        current_step = "cleanupKylinRunc"
        update_node_step(state, state_file, target, current_step, {"status": "running"})
        cleanup_result = cleanup_kylin_runc(target, values, timeout)
        update_node_step(state, state_file, target, current_step, cleanup_result)

        current_step = "copyInitScript"
        update_node_step(state, state_file, target, current_step, {"status": "running"})
        copy_init_script(agent, target, values, timeout)
        update_node_step(state, state_file, target, current_step, {"status": "success"})

        current_step = "inspectGrub"
        update_node_step(state, state_file, target, current_step, {"status": "running"})
        grub_lines = inspect_grub_cmdline(target, values, timeout)
        print(f"GRUB_CMDLINE_LINUX lines: {len(grub_lines)}")
        for number, content in grub_lines:
            print(f"  {number}: {content}")
        if len(grub_lines) == 0:
            raise RuntimeError("未找到未注释的 GRUB_CMDLINE_LINUX= 行，停止执行 init.sh")
        if len(grub_lines) > 1 and not as_bool(get(values, "grub.autoFixDuplicate", True), True):
            raise RuntimeError("检测到多条 GRUB_CMDLINE_LINUX=，且 grub.autoFixDuplicate=false，停止执行 init.sh")
        update_node_step(state, state_file, target, current_step, {"status": "success", "lineCount": len(grub_lines), "lines": grub_lines})

        current_step = "fixGrub"
        if len(grub_lines) > 1:
            update_node_step(state, state_file, target, current_step, {"status": "running"})
            fix_grub_cmdline_duplicates(target, values, timeout)
            grub_lines = inspect_grub_cmdline(target, values, timeout)
            if len(grub_lines) != 1:
                raise RuntimeError("GRUB_CMDLINE_LINUX 修复后仍不是 1 条，停止执行 init.sh")
            update_node_step(state, state_file, target, current_step, {"status": "success", "lineCount": len(grub_lines), "lines": grub_lines})
        else:
            update_node_step(state, state_file, target, current_step, {"status": "skipped", "reason": "GRUB_CMDLINE_LINUX 未重复"})

        current_step = "writeResolvConf"
        update_node_step(state, state_file, target, current_step, {"status": "running"})
        write_resolv_conf(target, values, timeout)
        update_node_step(state, state_file, target, current_step, {"status": "success"})

        current_step = "growRootPartition"
        update_node_step(state, state_file, target, current_step, {"status": "running"})
        grow_result = grow_root_partition(target, values, timeout)
        update_node_step(state, state_file, target, current_step, grow_result)

        current_step = "runInitScript"
        update_node_step(state, state_file, target, current_step, {"status": "running"})
        init_result = run_init_script(target, values, timeout)
        if init_result.get("rebootDisconnectTolerated"):
            update_node_step(state, state_file, target, current_step, {"status": "warning", **init_result})
        else:
            update_node_step(state, state_file, target, current_step, {"status": "success", **init_result})
        if state is not None and state_file is not None:
            node_state = state.setdefault("nodes", {}).setdefault(target["ip"], {"ip": target["ip"]})
            node_state["status"] = "success"
            save_state(state_file, state)
        reboot_notice_seconds = as_int(get(values, "init.rebootNoticeSeconds", 10), 10)
        print(f"节点 {target['ip']} init.sh 已执行，预计约 {reboot_notice_seconds}s 后自动重启。")
        result = {"ip": target["ip"], "status": "success"}
        if init_result.get("rebootDisconnectTolerated"):
            result["warning"] = "rebootDisconnectTolerated"
        return result
    except Exception as exc:
        update_node_step(state, state_file, target, current_step, {"status": "failed", "error": str(exc)})
        raise


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="复制 ACP init.sh 到节点并执行初始化")
    parser.add_argument("--values", default=None, help="节点初始化参数 YAML；相对路径会优先在 values/ 下查找")
    parser.add_argument("--target", action="append", default=[], help="只初始化指定目标 IP，可重复传入")
    parser.add_argument("--dry-run", action="store_true", help="只打印计划，不连接远程机器")
    parser.add_argument("--yes", action="store_true", help="真正执行远程初始化；会修改系统并触发节点重启")
    parser.add_argument("--timeout", type=int, default=120, help="单条 SSH/SCP 命令超时时间，单位秒")
    parser.add_argument("--state-file", default="", help="可选：写入节点初始化状态 JSON")
    parser.add_argument("--result-file", default="", help="可选：写入 RESULT_JSON 到指定文件")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    state: dict[str, Any] | None = None
    state_file: Path | None = None
    current_stage = "loadValues"
    try:
        if args.dry_run and args.yes:
            raise ValueError("--dry-run 和 --yes 不能同时使用")

        values_path = resolve_values_path(args.values)
        values = load_values(values_path)
        state_file = state_path_from_values(values, args.state_file)
        state = load_state(state_file, {"schemaVersion": "acp-deploy-state/v1", "tool": "node-initializer", "stages": {}, "events": []})
        agent = normalize_machine({**(get(values, "agent", {}) or {}), "initScriptPath": get(values, "agent.initScriptPath", "/root/installer/res/init.sh")}, "agent")
        raw_targets = get(values, "targets", [])
        if not isinstance(raw_targets, list) or not raw_targets:
            raise ValueError("targets 必须是非空列表")
        targets = unique_targets_by_ip(
            [normalize_machine(item, f"targets[{index}]") for index, item in enumerate(raw_targets)]
        )
        targets.sort(key=lambda target: target["ip"] == agent["ip"])
        if args.target:
            wanted = set(args.target)
            targets = [target for target in targets if target["ip"] in wanted]
            if not targets:
                raise ValueError("--target 未匹配到任何 targets[].ip")
        state.update({"tool": "node-initializer", "valuesFile": str(values_path), "stateFile": str(state_file), "agent": {"ip": agent["ip"], "username": agent["username"], "port": agent["port"]}, "targets": [target["ip"] for target in targets]})
        save_state(state_file, state)

        dry_run = args.dry_run or not args.yes
        if dry_run:
            current_stage = "dryRun"
            state["status"] = "running"
            mark_stage_started(state, state_file, current_stage)
            print_dry_run(values_path, agent, targets, values)
            result = build_result("node-initializer", "success", current_stage, dryRun=True, stateFile=str(state_file), targets=[target["ip"] for target in targets])
            mark_stage_succeeded(state, state_file, current_stage, result=result)
            if args.result_file:
                write_result_file(args.result_file, result)
            print("RESULT_JSON:")
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0

        current_stage = "prepareAgent"
        state["status"] = "running"
        mark_stage_started(state, state_file, current_stage)
        prepare_agent_init_script(agent, values, args.timeout)
        mark_stage_succeeded(state, state_file, current_stage)

        current_stage = "initializeNodes"
        state["status"] = "running"
        mark_stage_started(state, state_file, current_stage)
        results: list[dict[str, Any]] = []
        continue_on_error = as_bool(get(values, "execution.continueOnError", False), False)
        for target in targets:
            try:
                results.append(initialize_target(agent, target, values, args.timeout, state, state_file))
            except Exception as exc:
                results.append({"ip": target["ip"], "status": "failed", "error": str(exc)})
                if not continue_on_error:
                    raise
        mark_stage_succeeded(state, state_file, current_stage, result=results)

        result = build_result("node-initializer", "success", current_stage, dryRun=False, stateFile=str(state_file), results=results)
        if args.result_file:
            write_result_file(args.result_file, result)
        print("RESULT_JSON:")
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except Exception as exc:
        error = {"type": exc.__class__.__name__, "message": str(exc)}
        if state is not None and state_file is not None:
            try:
                mark_stage_failed(state, state_file, current_stage, exc)
            except Exception:
                pass
        if args.result_file:
            result = build_result("node-initializer", "failed", current_stage, dryRun=args.dry_run or not args.yes, stateFile=str(state_file) if state_file is not None else "", error=error)
            write_result_file(args.result_file, result)
        print(f"错误：{exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
