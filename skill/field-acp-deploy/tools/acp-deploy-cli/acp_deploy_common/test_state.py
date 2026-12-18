#!/usr/bin/env python3
import sys
import tempfile
import unittest
from pathlib import Path

ACP_DEPLOY_DIR = Path(__file__).resolve().parent.parent
if str(ACP_DEPLOY_DIR) not in sys.path:
    sys.path.insert(0, str(ACP_DEPLOY_DIR))

from acp_deploy_common.redaction import REDACTED, redact_obj, redact_text
from acp_deploy_common.secure_write import write_text_0600
from acp_deploy_common.state import mark_stage_started, mark_stage_succeeded


class StateTests(unittest.TestCase):
    def test_success_removes_stale_error_and_last_error(self):
        state = {
            "status": "failed",
            "lastError": {"stage": "prepare", "message": "old"},
            "stages": {
                "prepare": {
                    "status": "failed",
                    "error": {"type": "HTTPError", "message": "old"},
                }
            },
        }
        with tempfile.TemporaryDirectory() as directory:
            state_file = Path(directory) / "state.json"
            mark_stage_succeeded(state, state_file, "prepare")

        self.assertEqual(state["status"], "success")
        self.assertNotIn("lastError", state)
        self.assertNotIn("error", state["stages"]["prepare"])

    def test_retry_start_then_success_replaces_stale_error(self):
        state = {
            "status": "failed",
            "lastError": {"stage": "prepare", "message": "old"},
            "stages": {
                "prepare": {
                    "status": "failed",
                    "error": {"type": "HTTPError", "message": "old"},
                }
            },
        }
        with tempfile.TemporaryDirectory() as directory:
            state_file = Path(directory) / "state.json"
            mark_stage_started(state, state_file, "prepare")
            mark_stage_succeeded(state, state_file, "prepare")

        self.assertEqual(state["stages"]["prepare"]["status"], "success")
        self.assertNotIn("error", state["stages"]["prepare"])
        self.assertNotIn("lastError", state)

    def test_stage_name_containing_token_is_not_redacted(self):
        state = {
            "stages": {
                "generatePlatformToken": {
                    "status": "success",
                    "platformTokenFile": "/tmp/token.env",
                }
            }
        }

        redacted = redact_obj(state)

        self.assertIsInstance(redacted["stages"]["generatePlatformToken"], dict)
        self.assertEqual(
            redacted["stages"]["generatePlatformToken"]["platformTokenFile"],
            REDACTED,
        )

    def test_signed_url_query_is_redacted(self):
        text = (
            "download https://example.invalid/pkg.tar?download=1&"
            "X-Amz-Credential=marker&X-Amz-Signature=signature&safe=value"
        )

        redacted = redact_text(text)

        self.assertIn("download=1", redacted)
        self.assertIn("safe=value", redacted)
        self.assertNotIn("marker", redacted)
        self.assertNotIn("signature", redacted)
        self.assertGreaterEqual(redacted.count(REDACTED), 2)

    def test_secure_write_creates_and_replaces_as_0600(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "secret.env"
            path.write_text("old", encoding="utf-8")
            path.chmod(0o644)

            write_text_0600(path, "new")

            self.assertEqual(path.read_text(encoding="utf-8"), "new")
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)


if __name__ == "__main__":
    unittest.main()
