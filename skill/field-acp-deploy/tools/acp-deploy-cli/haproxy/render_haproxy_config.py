#!/usr/bin/env python3
"""Render and validate the single-node HAProxy TCP configuration."""

from __future__ import annotations

import argparse
import ipaddress
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

try:
    import yaml
except ImportError as exc:  # pragma: no cover - dependency is declared by the skill
    raise SystemExit("缺少 PyYAML，请先安装 python3 -m pip install pyyaml") from exc


DEFAULT_TEMPLATE = Path(__file__).parent / "templates" / "haproxy.cfg.template"
PLACEHOLDER_RE = re.compile(r"__[A-Z0-9_]+__")
FORBIDDEN_RE = re.compile(r"(?i)(password|token|private\s*key|secret|BEGIN [A-Z ]+PRIVATE KEY)")
OLD_ADDRESSES: set[str] = set()


def read_yaml(path: Path) -> dict[str, Any]:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"values 必须是 YAML 对象: {path}")
    return data


def get_required(data: dict[str, Any], *keys: str) -> Any:
    value: Any = data
    for key in keys:
        if not isinstance(value, dict) or key not in value:
            raise ValueError(f"values 缺少字段: {'.'.join(keys)}")
        value = value[key]
    return value


def validate_ip(value: Any, field: str, allow_any: bool = False) -> str:
    text = str(value or "").strip()
    if allow_any and text in {"*", "0.0.0.0", "::"}:
        return "0.0.0.0" if text == "*" else text
    try:
        ipaddress.ip_address(text)
    except ValueError as exc:
        raise ValueError(f"{field} 不是有效 IP 地址: {text!r}") from exc
    if text in OLD_ADDRESSES:
        raise ValueError(f"{field} 使用了已释放验证环境地址，必须替换为本次运行地址: {text}")
    return text


def validate_backend_list(data: dict[str, Any], section: str, key: str) -> list[str]:
    values = get_required(data, section, key)
    if not isinstance(values, list) or not values:
        raise ValueError(f"{section}.{key} 必须是非空 IP 列表")
    return [validate_ip(value, f"{section}.{key}[{index}]") for index, value in enumerate(values)]


GLOBAL_PORTS = ("443", "6443", "11443")
GLOBAL_BACKENDS = {"cpaas_global_443", "cpaas_global_6443", "cpaas_global_11443"}
WORKLOAD_PORTS = ("6443", "11780", "11781")
WORKLOAD_BACKENDS = {"cpaas_workload_6443", "cpaas_workload_11780", "cpaas_workload_11781"}


def profile_from_values(data: dict[str, Any]) -> str:
    workload = data.get("workload") or {}
    if isinstance(workload, dict) and workload.get("enabled"):
        return "workload"
    return "global"


def validate_values(data: dict[str, Any]) -> dict[str, Any]:
    stats = data.get("stats", {})
    if not isinstance(stats, dict):
        raise ValueError("stats 必须是对象")
    if stats.get("enabled", False):
        raise ValueError("当前模板默认关闭 stats；请先在模板中显式配置 stats 认证后再启用")

    if profile_from_values(data) == "workload":
        address = validate_ip(get_required(data, "workload", "listenAddress"), "workload.listenAddress")
        control_planes = validate_backend_list(data, "workload", "controlPlanes")
        service_11780 = validate_backend_list(data, "workload", "service11780Backends")
        service_11781 = validate_backend_list(data, "workload", "service11781Backends")
        if len(control_planes) != 3:
            raise ValueError("workload.controlPlanes 必须包含 3 个后端 IP")
        if not service_11780 or not service_11781:
            raise ValueError("workload 11780/11781 后端必须由运行时确认，不能为空")
        return {
            "__WORKLOAD_LISTEN_ADDRESS__": address,
            "__WORKLOAD_CP_1_IP__": control_planes[0],
            "__WORKLOAD_CP_2_IP__": control_planes[1],
            "__WORKLOAD_CP_3_IP__": control_planes[2],
            "__WORKLOAD_11780_BACKENDS__": "\n".join(
                f"    server workload-11780-{index} {ip}:11780 check port 11780 inter 1000 maxconn 51200"
                for index, ip in enumerate(service_11780, 1)
            ),
            "__WORKLOAD_11781_BACKENDS__": "\n".join(
                f"    server workload-11781-{index} {ip}:11781 check port 11781 inter 1000 maxconn 51200"
                for index, ip in enumerate(service_11781, 1)
            ),
        }

    global_address = validate_ip(
        get_required(data, "global", "listenAddress"),
        "global.listenAddress",
        allow_any=True,
    )
    global_cps = validate_backend_list(data, "global", "controlPlanes")
    if len(global_cps) != 3:
        raise ValueError("global.controlPlanes 必须包含 3 个后端 IP")

    return {
        "__GLOBAL_LISTEN_ADDRESS__": global_address,
        "__GLOBAL_CP_1_IP__": global_cps[0],
        "__GLOBAL_CP_2_IP__": global_cps[1],
        "__GLOBAL_CP_3_IP__": global_cps[2],
    }


def render(template: str, replacements: dict[str, str]) -> str:
    rendered = template
    for placeholder, value in replacements.items():
        rendered = rendered.replace(placeholder, value)
    return rendered


def validate_config(config: str, require_no_placeholders: bool = True, profile: str = "global") -> None:
    if require_no_placeholders:
        placeholders = sorted(set(PLACEHOLDER_RE.findall(config)))
        if placeholders:
            raise ValueError(f"配置仍包含未替换占位符: {', '.join(placeholders)}")
    if FORBIDDEN_RE.search(config):
        raise ValueError("配置包含疑似敏感字段或私钥标记，拒绝继续")
    for address in OLD_ADDRESSES:
        if address in config:
            raise ValueError(f"配置包含已释放验证环境地址: {address}")

    expected_ports = WORKLOAD_PORTS if profile == "workload" else GLOBAL_PORTS
    bind_pattern = r"^\s*bind\s+(\S+):(" + "|".join(expected_ports) + r")\s*$"
    frontend_binds = re.findall(bind_pattern, config, re.MULTILINE)
    placeholder = "__WORKLOAD_LISTEN_ADDRESS__" if profile == "workload" else "__GLOBAL_LISTEN_ADDRESS__"
    expected_binds = {(placeholder, port) for port in expected_ports}
    if not require_no_placeholders:
        actual_template_binds = set(frontend_binds)
        if actual_template_binds != expected_binds:
            raise ValueError(f"模板监听端口不完整或重复: {sorted(actual_template_binds)}")
    else:
        ports = [port for _, port in frontend_binds]
        if sorted(ports) != sorted(expected_ports):
            raise ValueError(f"监听端口不符合 {profile} 契约: {ports}")
        addresses = {address for address, _ in frontend_binds}
        if len(addresses) != 1:
            raise ValueError(f"{profile} 监听必须绑定同一个地址: {sorted(addresses)}")

    backend_names = re.findall(r"^backend\s+(\S+)", config, re.MULTILINE)
    frontend_names = re.findall(r"^frontend\s+(\S+)", config, re.MULTILINE)
    if len(backend_names) != len(set(backend_names)):
        raise ValueError("backend 名称重复")
    if len(frontend_names) != len(set(frontend_names)):
        raise ValueError("frontend 名称重复")
    required_backends = WORKLOAD_BACKENDS if profile == "workload" else GLOBAL_BACKENDS
    if set(backend_names) != required_backends:
        raise ValueError(f"backend 集合不符合契约: {backend_names}")


def haproxy_check(config_path: Path) -> None:
    executable = shutil.which("haproxy")
    if executable is None:
        print("提示：本机未安装 haproxy，已完成结构化配置检查，跳过 haproxy -c。")
        return
    result = subprocess.run(
        [executable, "-c", "-f", str(config_path)],
        check=False,
        capture_output=True,
        text=True,
    )
    if result.stdout:
        print(result.stdout.rstrip())
    if result.stderr:
        print(result.stderr.rstrip(), file=sys.stderr)
    if result.returncode != 0:
        raise ValueError(f"haproxy -c 校验失败，退出码 {result.returncode}")


def command_render(args: argparse.Namespace) -> None:
    values = read_yaml(Path(args.values))
    replacements = validate_values(values)
    profile = profile_from_values(values)
    template_path = Path(args.template)
    if profile == "workload" and template_path == DEFAULT_TEMPLATE:
        template_path = DEFAULT_TEMPLATE.with_name("haproxy-workload.cfg.template")
    config = render(template_path.read_text(encoding="utf-8"), replacements)
    validate_config(config, profile=profile)
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(config, encoding="utf-8")
    print(f"HAProxy 配置已生成: {output}")
    if args.check:
        haproxy_check(output)


def command_check(args: argparse.Namespace) -> None:
    config_path = Path(args.config)
    config = config_path.read_text(encoding="utf-8")
    validate_config(config, profile="workload" if "cpaas_workload_6443" in config else "global")
    haproxy_check(config_path)
    print(f"HAProxy 配置检查通过: {config_path}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="渲染并检查单 HAProxy ACP TCP 配置")
    subparsers = parser.add_subparsers(dest="command", required=True)

    render_parser = subparsers.add_parser("render", help="替换 values 中的监听地址和后端 IP")
    render_parser.add_argument("--values", required=True, help="HAProxy values YAML")
    render_parser.add_argument("--template", default=str(DEFAULT_TEMPLATE), help="HAProxy 配置模板")
    render_parser.add_argument("--output", required=True, help="渲染后的配置文件")
    render_parser.add_argument("--check", action="store_true", help="生成后执行 haproxy -c（若本机可用）")
    render_parser.set_defaults(func=command_render)

    check_parser = subparsers.add_parser("check", help="检查已渲染的 HAProxy 配置")
    check_parser.add_argument("--config", required=True, help="已渲染的 HAProxy 配置")
    check_parser.set_defaults(func=command_check)
    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    try:
        args.func(args)
    except (OSError, ValueError, yaml.YAMLError) as exc:
        print(f"错误: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
