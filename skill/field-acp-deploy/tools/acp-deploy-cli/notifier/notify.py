#!/usr/bin/env python3
"""ACP 部署通知工具。"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path
from typing import Any

BASE_DIR = Path(__file__).resolve().parent
ACP_DEPLOY_DIR = BASE_DIR.parent
if str(ACP_DEPLOY_DIR) not in sys.path:
    sys.path.insert(0, str(ACP_DEPLOY_DIR))

from acp_deploy_common.notification import DEFAULT_WECOM_TOKEN_ENV, send_wecom_robot, validate_env_name, wecom_token_env_candidates, wecom_webhook_url  # noqa: E402
from acp_deploy_common.redaction import redact_text  # noqa: E402
from acp_deploy_common.result import build_result, print_result_json, write_result_file  # noqa: E402
from acp_deploy_common.state import load_state, mark_stage_failed, mark_stage_started, mark_stage_succeeded  # noqa: E402

DEFAULT_STATE_FILE = BASE_DIR / "state" / "notify-state.json"
DEFAULT_RESULT_FILE = BASE_DIR / "state" / "notify-result.json"


def read_message(args: argparse.Namespace) -> tuple[str, str]:
    if bool(args.message) == bool(args.message_file):
        raise ValueError("--message 和 --message-file 必须且只能指定一个")
    if args.message:
        return str(args.message), "argument"
    if args.message_file == "-":
        return sys.stdin.read(), "stdin"
    path = Path(args.message_file).expanduser()
    return path.read_text(encoding="utf-8"), str(path)


def collect_secrets(args: argparse.Namespace) -> list[str]:
    try:
        credential_envs = wecom_token_env_candidates(args.token_env, allow_alias=True)
    except ValueError:
        return []
    secrets: list[str] = []
    for credential_env in credential_envs:
        token = os.environ.get(credential_env, "")
        if token:
            secrets.extend([token, wecom_webhook_url(token)])
    return secrets


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="ACP 部署通知工具")
    parser.add_argument("--channel", choices=["wecom"], default="wecom", help="通知渠道；当前支持企业微信机器人")
    parser.add_argument("--msgtype", choices=["markdown", "text"], default="markdown", help="企业微信消息类型")
    parser.add_argument("--message", help="通知内容")
    parser.add_argument("--message-file", help="从文件读取通知内容；使用 - 表示 stdin")
    parser.add_argument("--token-env", default=DEFAULT_WECOM_TOKEN_ENV, help="企业微信机器人 key 所在环境变量，默认 WeChat_Robot_TOKEN，兼容 WeChatRobot_TOKEN")
    parser.add_argument("--timeout", type=int, default=15, help="HTTP 请求超时时间，单位秒")
    parser.add_argument("--state-file", default=str(DEFAULT_STATE_FILE), help="状态文件路径")
    parser.add_argument("--result-file", default=str(DEFAULT_RESULT_FILE), help="结果文件路径")
    parser.add_argument("--yes", action="store_true", help="确认发送外部通知")
    return parser.parse_args()


def send_notification(args: argparse.Namespace, message: str) -> dict[str, Any]:
    if args.channel != "wecom":
        raise ValueError("当前只支持企业微信机器人通知")
    if not args.yes:
        raise ValueError("发送企业微信通知必须显式传入 --yes")
    return send_wecom_robot(message, msgtype=args.msgtype, token_env=args.token_env, timeout=args.timeout)


def main() -> int:
    args = parse_args()
    secrets = collect_secrets(args)
    stage = f"send-{args.channel}"
    state_file = Path(args.state_file).expanduser()
    result_file = Path(args.result_file).expanduser()
    state = load_state(state_file, {"schemaVersion": "acp-deploy-state/v1", "tool": "notifier", "stages": {}, "events": []})
    try:
        message, source = read_message(args)
        mark_stage_started(
            state,
            state_file,
            stage,
            secrets,
            startedBy="notifier",
            channel=args.channel,
            msgtype=args.msgtype,
            credentialEnv=validate_env_name(args.token_env, "--token-env"),
            messageSource=source,
        )
        payload = send_notification(args, message)
        status = payload.get("status", "failed")
        if status == "success":
            mark_stage_succeeded(state, state_file, stage, secrets, result=payload)
        else:
            mark_stage_failed(state, state_file, stage, payload.get("errmsg") or payload.get("response") or "通知发送失败", secrets, result=payload)
        result = build_result("notifier", status, stage, result=payload)
        write_result_file(result_file, result, secrets)
        print_result_json(result, secrets)
        return 0 if status == "success" else 1
    except Exception as exc:
        message = redact_text(str(exc), secrets)
        mark_stage_failed(state, state_file, stage, message, secrets)
        result = build_result("notifier", "failed", stage, error={"type": exc.__class__.__name__, "message": message})
        write_result_file(result_file, result, secrets)
        print(f"错误：{message}", file=sys.stderr)
        print_result_json(result, secrets)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
