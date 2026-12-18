#!/usr/bin/env python3
import json
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

ACP_DEPLOY_DIR = Path(__file__).resolve().parent.parent
if str(ACP_DEPLOY_DIR) not in sys.path:
    sys.path.insert(0, str(ACP_DEPLOY_DIR))

from acp_deploy_common.notification import (
    ACP_DEFAULT_ADMIN_PASSWORD,
    ACP_DEFAULT_ADMIN_PASSWORD_LINE,
    build_wecom_payload,
    send_new_global_default_admin_if_configured,
    send_wecom_robot,
    send_wecom_robot_if_configured,
)


class NotificationTests(unittest.TestCase):
    def test_payload_rejects_secrets_and_sensitive_paths(self):
        forbidden = [
            "password: plain-text",
            "登录密码：plain-text",
            ACP_DEFAULT_ADMIN_PASSWORD_LINE,
            "token=plain-text",
            "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=secret",
            "/tmp/state/run-state.json",
            "/tmp/platform-token.env",
        ]
        for content in forbidden:
            with self.subTest(content=content):
                with self.assertRaises(ValueError):
                    build_wecom_payload("markdown", content)

    @patch("acp_deploy_common.notification.urllib.request.urlopen")
    @patch.dict(os.environ, {"WeChat_Robot_TOKEN": "unique-webhook-token"}, clear=True)
    def test_new_global_default_admin_can_send_default_password(self, urlopen):
        response = MagicMock()
        response.status = 200
        response.read.return_value = b'{"errcode": 0, "errmsg": "ok"}'
        response.__enter__.return_value = response
        response.__exit__.return_value = False
        urlopen.return_value = response
        content = "\n".join(
            [
                "**ACP Global 集群安装完成**",
                "- 集群：`global`",
                "- 用户名：`admin`",
                ACP_DEFAULT_ADMIN_PASSWORD_LINE,
            ]
        )

        result = send_new_global_default_admin_if_configured(
            content,
            username="admin",
            password=ACP_DEFAULT_ADMIN_PASSWORD,
        )

        request = urlopen.call_args.args[0]
        self.assertIn(ACP_DEFAULT_ADMIN_PASSWORD, request.data.decode("utf-8"))
        self.assertNotIn(ACP_DEFAULT_ADMIN_PASSWORD, json.dumps(result))
        self.assertEqual(result["status"], "success")

    def test_new_global_rejects_non_default_credentials(self):
        with self.assertRaisesRegex(ValueError, "默认 admin 账号"):
            send_new_global_default_admin_if_configured(
                ACP_DEFAULT_ADMIN_PASSWORD_LINE,
                username="other",
                password=ACP_DEFAULT_ADMIN_PASSWORD,
            )
        with self.assertRaisesRegex(ValueError, "默认 admin 密码"):
            send_new_global_default_admin_if_configured(
                "- 登录密码：`custom`",
                username="admin",
                password="custom",
            )

    @patch.dict(os.environ, {}, clear=True)
    def test_if_configured_skips_when_token_is_unset(self):
        result = send_wecom_robot_if_configured("safe content")

        self.assertEqual(result["status"], "skipped")
        self.assertEqual(result["reason"], "token-env-unset")

    @patch("acp_deploy_common.notification.urllib.request.urlopen")
    @patch.dict(os.environ, {"WeChat_Robot_TOKEN": "unique-webhook-token"}, clear=True)
    def test_send_success_does_not_return_token(self, urlopen):
        response = MagicMock()
        response.status = 200
        response.read.return_value = json.dumps({"errcode": 0, "errmsg": "ok"}).encode()
        response.__enter__.return_value = response
        response.__exit__.return_value = False
        urlopen.return_value = response

        result = send_wecom_robot("safe content")

        self.assertEqual(result["status"], "success")
        self.assertNotIn("unique-webhook-token", json.dumps(result))

    @patch("acp_deploy_common.notification.urllib.request.urlopen")
    @patch.dict(os.environ, {"WeChat_Robot_TOKEN": "unique-webhook-token"}, clear=True)
    def test_wecom_errcode_is_recorded_as_failed(self, urlopen):
        response = MagicMock()
        response.status = 200
        response.read.return_value = json.dumps({"errcode": 40001, "errmsg": "invalid credential"}).encode()
        response.__enter__.return_value = response
        response.__exit__.return_value = False
        urlopen.return_value = response

        result = send_wecom_robot("safe content")

        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["errcode"], 40001)
        self.assertNotIn("unique-webhook-token", json.dumps(result))


if __name__ == "__main__":
    unittest.main()
