#!/usr/bin/env python3
import sys
import unittest
from pathlib import Path

NODE_INITIALIZER_DIR = Path(__file__).resolve().parent
ACP_DEPLOY_DIR = NODE_INITIALIZER_DIR.parent
if str(ACP_DEPLOY_DIR) not in sys.path:
    sys.path.insert(0, str(ACP_DEPLOY_DIR))
if str(NODE_INITIALIZER_DIR) not in sys.path:
    sys.path.insert(0, str(NODE_INITIALIZER_DIR))

import node_init  # noqa: E402


class NodeInitTests(unittest.TestCase):
    def test_unique_targets_by_ip_keeps_first_target(self):
        targets = [
            {"ip": "10.0.0.10", "username": "root", "displayName": "control-plane"},
            {"ip": "10.0.0.10", "username": "root", "displayName": "worker"},
            {"ip": "10.0.0.11", "username": "root", "displayName": "worker-2"},
        ]

        unique = node_init.unique_targets_by_ip(targets)

        self.assertEqual([target["ip"] for target in unique], ["10.0.0.10", "10.0.0.11"])
        self.assertEqual(unique[0]["displayName"], "control-plane")

    def test_cleanup_kylin_runc_is_os_gated_and_idempotent(self):
        script = node_init.cleanup_kylin_runc_script()
        self.assertIn("*kylin*", script)
        self.assertIn("command -v runc", script)
        self.assertIn("rpm -qf", script)
        self.assertIn("dpkg-query -S", script)
        self.assertIn("rpm -q runc", script)
        self.assertIn("CLEANUP_KYLIN_RUNC_BINARY", script)
        self.assertIn("rm -f \"$runc_path\"", script)
        self.assertIn("CLEANUP_KYLIN_RUNC_SKIP", script)
        self.assertIn("CLEANUP_KYLIN_RUNC_NOOP", script)

    def test_cleanup_can_be_disabled(self):
        values = {"init": {"cleanupKylinRunc": False}}
        result = node_init.cleanup_kylin_runc(
            {"ip": "127.0.0.1", "username": "root", "port": 22, "keyFile": "", "password": ""},
            values,
            1,
        )
        self.assertEqual(result["status"], "skipped")


if __name__ == "__main__":
    unittest.main()
