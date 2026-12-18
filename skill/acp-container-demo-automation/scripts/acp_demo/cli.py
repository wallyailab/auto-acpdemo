from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any, Dict

from .catalog import DEMO_CATALOG, selected_demos
from .client import HttpAcpClient, MemoryClient
from .config import ConfigError, load_config
from .selection import load_selection
from .engine import apply, destroy, plan, preflight, verify, verify_applications, write_report


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="acp-demo", description="Alauda Container Platform Demo 自动化工具")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("list", help="列出已实现的 Demo")
    selection = sub.add_parser("selection", help="汇总容器功能清单，不部署资源")
    selection.add_argument("--file", required=True)
    for name in ("preflight", "plan", "apply", "verify", "verify-applications", "destroy"):
        command = sub.add_parser(name)
        command.add_argument("--config", required=True, help="环境 YAML 配置文件")
        command.add_argument("--demo", default="configured", help="Demo ID，多个 ID 使用逗号分隔，也可使用 all 或 configured")
        command.add_argument("--client", choices=("http", "memory"), default="http", help="使用 memory 进行离线验证")
        command.add_argument("--no-report", action="store_true", help="不写入 .acp-demo/runs")
        if name == 'verify':
            command.add_argument('--exercise', action='store_true', help='执行 Pod 重建、临时扩容、发布回滚和临时网络探测 Job')
    report = sub.add_parser("report", help="读取已生成的 JSON 报告")
    report.add_argument("--run-id", required=True)
    report.add_argument("--directory", default=".acp-demo/runs")
    return parser


def _client(env: Any, mode: str) -> Any:
    if mode == "memory":
        return MemoryClient()
    token = os.environ.get("ACP_TOKEN")
    username = os.environ.get("ACP_USERNAME")
    password = os.environ.get("ACP_PASSWORD")
    return HttpAcpClient(env.acp, token=token, username=username, password=password, timeout=int(env.defaults.get("timeout_seconds", 180)))


def _print(data: Dict[str, Any]) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2))


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.command == "selection":
            _print(load_selection(args.file))
            return 0
        if args.command == "list":
            _print({"demos": [{"id": item.demo_id, "title": item.title, "description": item.description, "required_capabilities": list(item.required_capabilities)} for item in DEMO_CATALOG.values()]})
            return 0
        if args.command == "report":
            path = Path(args.directory) / f"{args.run_id}.json"
            if not path.exists():
                print(f"报告不存在: {path}", file=sys.stderr)
                return 2
            print(path.read_text(encoding="utf-8"))
            return 0
        env = load_config(args.config)
        if args.command == "plan":
            result = plan(env, args.demo)
        else:
            client = _client(env, args.client)
            if args.command == "preflight":
                result = preflight(client, env, args.demo)
            elif args.command == "apply":
                result = apply(client, env, args.demo)
            elif args.command == "verify-applications":
                result = verify_applications(client, env, args.demo)
            elif args.command == "verify":
                result = verify(client, env, args.demo, exercise=args.exercise)
            else:
                result = destroy(client, env, args.demo)
        _print(result)
        if not args.no_report and args.command != "plan":
            report_path = write_report(result)
            print(f"报告: {report_path}")
        return 0 if result.get("status") in {"PASS", "APPLIED"} else 1
    except (ConfigError, ValueError, RuntimeError) as exc:
        print(f"错误: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
