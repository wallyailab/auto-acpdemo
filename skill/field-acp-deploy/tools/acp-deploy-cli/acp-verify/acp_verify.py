#!/usr/bin/env python3
"""ACP 部署通用只读检查工具。"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

BASE_DIR = Path(__file__).resolve().parent
ACP_DEPLOY_DIR = BASE_DIR.parent
if str(ACP_DEPLOY_DIR) not in sys.path:
    sys.path.insert(0, str(ACP_DEPLOY_DIR))

from acp_deploy_common.result import build_result, print_result_json, write_result_file  # noqa: E402
from acp_deploy_common.state import load_state, mark_stage_failed, mark_stage_started, mark_stage_succeeded  # noqa: E402
from acp_deploy_common.verify import (  # noqa: E402
    check_clustermodule,
    check_console,
    check_installer_progress,
    check_nodes,
    check_pods,
    global_checks,
)


def json_dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, indent=2)


def add_common_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--state-file", default="", help="可选：写入检查状态 JSON")
    parser.add_argument("--result-file", default="", help="可选：写入检查结果 JSON")
    parser.add_argument("--timeout", type=int, default=60, help="单次检查超时时间，单位秒")
    parser.add_argument("--require-ready", action=argparse.BooleanOptionalAction, default=True, help="检查未 Ready 时返回非零；默认启用")


def add_kubectl_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--kubectl", default="kubectl", help="kubectl 命令路径")
    parser.add_argument("--kubeconfig", default="", help="kubeconfig 路径；ssh 模式下是远端路径")
    parser.add_argument("--context", default="", help="kubectl context")
    parser.add_argument("--ssh-host", default="", help="通过 SSH 在远端执行 kubectl 时的主机 IP/域名")
    parser.add_argument("--ssh-user", default="root", help="SSH 用户名")
    parser.add_argument("--ssh-port", type=int, default=22, help="SSH 端口")
    parser.add_argument("--ssh-key-file", default="~/.ssh/id_rsa", help="SSH 私钥路径")
    parser.add_argument("--ssh-connect-timeout", type=int, default=10, help="SSH 连接超时，单位秒")
    parser.add_argument("--ssh-strict-host-key-checking", default="no", help="SSH StrictHostKeyChecking；临时 ACP 节点默认不读取本机 known_hosts")
    parser.add_argument("--ssh-batch-mode", action=argparse.BooleanOptionalAction, default=True, help="SSH BatchMode；默认启用")


def access_from_args(args: argparse.Namespace) -> dict[str, Any]:
    access: dict[str, Any] = {
        "applyMode": "ssh" if args.ssh_host else "local",
        "kubectl": args.kubectl,
        "kubeconfig": args.kubeconfig,
        "context": args.context,
    }
    if args.ssh_host:
        access["host"] = {
            "ip": args.ssh_host,
            "username": args.ssh_user,
            "port": args.ssh_port,
            "keyFile": str(Path(args.ssh_key_file).expanduser()) if args.ssh_key_file else "",
            "connectTimeout": args.ssh_connect_timeout,
            "strictHostKeyChecking": args.ssh_strict_host_key_checking,
            "batchMode": args.ssh_batch_mode,
        }
    return access


def run_check(args: argparse.Namespace) -> dict[str, Any]:
    command = args.command
    if command == "installer-progress":
        return check_installer_progress(
            args.installer_endpoint,
            args.timeout,
            args.require_ready,
            args.installer_result_file,
            args.installer_values_file,
        )
    if command == "console":
        return check_console(args.console_url, args.timeout)

    access = access_from_args(args)
    if command == "nodes":
        return check_nodes(access, args.timeout, args.require_ready)
    if command == "pods":
        return check_pods(access, args.timeout, args.require_ready)
    if command == "clustermodule":
        return check_clustermodule(access, args.timeout, args.name, args.require_ready)
    if command == "global":
        return global_checks(
            access,
            args.timeout,
            installer_endpoint=args.installer_endpoint,
            console_url=args.console_url,
            require_ready=args.require_ready,
            installer_result_file=args.installer_result_file,
            installer_values_file=args.installer_values_file,
            include_kubernetes_checks=args.include_kubernetes_checks,
        )
    raise ValueError(f"未知检查命令：{command}")


def command_status(payload: dict[str, Any]) -> str:
    if "checks" in payload:
        return str(payload.get("status") or "failed")
    return str(payload.get("status") or "failed")


def write_outputs(args: argparse.Namespace, payload: dict[str, Any], status: str) -> None:
    result = build_result("acp-verify", status, args.command, verify=payload)
    if args.result_file:
        write_result_file(args.result_file, result)
    print("VERIFY_RESULT:")
    print(json_dumps(payload))
    print_result_json(result)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="ACP 部署通用只读检查工具")
    subparsers = parser.add_subparsers(dest="command", required=True)

    installer = subparsers.add_parser("installer-progress", help="检查 installer /api/progress 顶层状态")
    add_common_args(installer)
    installer.add_argument("--installer-endpoint", required=True, help="installer endpoint，例如 http://<ip>:8080")
    installer.add_argument("--installer-result-file", default="", help="endpoint 退出时可校验的 platform-installer result JSON")
    installer.add_argument("--installer-values-file", default="", help="持久化 result 必须匹配的 platform-installer values 路径")

    nodes = subparsers.add_parser("nodes", help="检查 Kubernetes 节点 Ready")
    add_common_args(nodes)
    add_kubectl_args(nodes)

    pods = subparsers.add_parser("pods", help="检查非 Running/Succeeded 的异常 Pod")
    add_common_args(pods)
    add_kubectl_args(pods)

    module = subparsers.add_parser("clustermodule", help="检查 ClusterModule 状态")
    add_common_args(module)
    add_kubectl_args(module)
    module.add_argument("--name", default="global", help="ClusterModule 名称，默认 global")

    console = subparsers.add_parser("console", help="检查 Console HTTPS/HTTP 可达")
    add_common_args(console)
    console.add_argument("--console-url", required=True, help="Console URL，例如 https://<ip>")

    global_parser = subparsers.add_parser("global", help="执行 Global 完成标准检查")
    add_common_args(global_parser)
    add_kubectl_args(global_parser)
    global_parser.add_argument("--installer-endpoint", default="", help="installer endpoint，例如 http://<ip>:8080")
    global_parser.add_argument("--installer-result-file", default="", help="endpoint 退出时可校验的 platform-installer result JSON")
    global_parser.add_argument("--installer-values-file", default="", help="持久化 result 必须匹配的 platform-installer values 路径")
    global_parser.add_argument("--console-url", default="", help="Console URL，例如 https://<ip>")
    global_parser.add_argument(
        "--include-kubernetes-checks",
        action="store_true",
        default=True,
        help="兼容参数；Global 默认检查 nodes/Pod/ClusterModule/AppRelease/Console",
    )

    return parser.parse_args()


def main() -> int:
    args = parse_args()
    state = None
    if args.state_file:
        state = load_state(args.state_file, {"schemaVersion": "acp-deploy-state/v1", "tool": "acp-verify", "stages": {}, "events": []})
        mark_stage_started(state, args.state_file, args.command)
    try:
        payload = run_check(args)
        status = command_status(payload)
        if state is not None:
            if status == "failed":
                mark_stage_failed(state, args.state_file, args.command, payload.get("summary", "检查失败"), result=payload)
            else:
                mark_stage_succeeded(state, args.state_file, args.command, result=payload)
        write_outputs(args, payload, status)
        return 1 if status == "failed" and args.require_ready else 0
    except Exception as exc:
        if state is not None:
            mark_stage_failed(state, args.state_file, args.command, exc)
        result = build_result("acp-verify", "failed", args.command, error={"type": exc.__class__.__name__, "message": str(exc)})
        if args.result_file:
            write_result_file(args.result_file, result)
        print(f"错误：{exc}", file=sys.stderr)
        print_result_json(result)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
