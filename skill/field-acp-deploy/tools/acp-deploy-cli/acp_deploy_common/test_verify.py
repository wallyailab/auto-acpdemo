#!/usr/bin/env python3
import json
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import MagicMock, patch

ACP_DEPLOY_DIR = Path(__file__).resolve().parent.parent
if str(ACP_DEPLOY_DIR) not in sys.path:
    sys.path.insert(0, str(ACP_DEPLOY_DIR))

from acp_deploy_common.verify import check_installer_progress, check_productbase_artifacts, global_checks, persisted_installer_success, check_pods, check_required_modules, check_console, kubectl_get_json


class VerifyTests(unittest.TestCase):
    @patch("acp_deploy_common.verify.run_checked")
    def test_json_is_parsed_before_any_log_redaction(self, run):
        run.return_value.stdout = json.dumps({"metadata": {"annotation": "privateKey: value\nnext line"}})
        self.assertEqual(kubectl_get_json({}, ["get", "pods"], 3)["metadata"]["annotation"], "privateKey: value\nnext line")
        self.assertFalse(run.call_args.kwargs["redact_capture"])

    @patch("acp_deploy_common.verify.kubectl_get_json")
    def test_running_pod_without_ready_condition_fails(self, get_json):
        get_json.return_value = {"items": [{"metadata": {"name": "frontend"}, "status": {"phase": "Running", "conditions": [{"type": "Ready", "status": "False"}]}}]}
        self.assertEqual(check_pods({}, 3)["status"], "failed")

    @patch("acp_deploy_common.verify.kubectl_get_json")
    def test_required_module_missing_or_wrong_version_cannot_pass(self, get_json):
        get_json.return_value = {"items": [{"metadata": {"labels": {"cpaas.io/module-name": "console"}}, "status": {"phase": "Running", "version": "v4.4.11"}}]}
        result = check_required_modules({}, 3, {"console": "v4.4.12", "acp-business": "v4.4.27"})
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["items"][1]["phase"], "Missing")

    @patch("acp_deploy_common.verify.urllib.request.urlopen")
    def test_console_404_is_not_success(self, urlopen):
        urlopen.side_effect = urllib.error.HTTPError("https://console/", 404, "missing", {}, None)
        self.assertEqual(check_console("https://console/", 3)["status"], "failed")

    def result_payload(self, endpoint: str, values_file: str) -> dict:
        return {
            "schemaVersion": "acp-deploy-result/v1",
            "tool": "platform-installer",
            "status": "success",
            "valuesFile": values_file,
            "endpoint": endpoint,
            "progress": {"type": "Complete", "status": "Success"},
        }

    def test_persisted_installer_result_requires_same_run_inputs(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "result.json"
            path.write_text(
                json.dumps(self.result_payload("http://10.0.0.10:8080", "generated-run.yaml")),
                encoding="utf-8",
            )

            result = persisted_installer_success(
                path,
                "http://10.0.0.10:8080",
                "generated-run.yaml",
            )
            mismatch = persisted_installer_success(
                path,
                "http://10.0.0.11:8080",
                "generated-run.yaml",
            )

        self.assertTrue(result["ready"])
        self.assertFalse(mismatch["ready"])
        self.assertFalse(mismatch["checks"]["endpoint"])

    @patch("acp_deploy_common.verify.urllib.request.urlopen")
    def test_endpoint_unavailable_uses_valid_persisted_result(self, urlopen):
        urlopen.side_effect = urllib.error.URLError("connection refused")
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "result.json"
            path.write_text(
                json.dumps(self.result_payload("http://10.0.0.10:8080", "generated-run.yaml")),
                encoding="utf-8",
            )

            result = check_installer_progress(
                "http://10.0.0.10:8080",
                3,
                True,
                path,
                "generated-run.yaml",
            )

        self.assertEqual(result["status"], "success")
        self.assertEqual(result["source"], "persisted-result")

    @patch("acp_deploy_common.verify.urllib.request.urlopen")
    def test_live_failed_status_is_not_replaced_by_persisted_success(self, urlopen):
        response = MagicMock()
        response.read.return_value = b'{"type":"Complete","status":"Failed"}'
        response.__enter__.return_value = response
        response.__exit__.return_value = False
        urlopen.return_value = response
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "result.json"
            path.write_text(
                json.dumps(self.result_payload("http://10.0.0.10:8080", "generated-run.yaml")),
                encoding="utf-8",
            )

            result = check_installer_progress(
                "http://10.0.0.10:8080",
                3,
                True,
                path,
                "generated-run.yaml",
            )

        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["source"], "live-endpoint")
        self.assertEqual(result["progressStatus"], "Failed")

    @patch("acp_deploy_common.verify.kubectl_get_json")
    def test_productbase_classifies_required_l4_artifacts(self, get_json):
        get_json.return_value = {
            "status": {
                "artifacts": [
                    {"name": "console", "channels": [{"default": True, "artifactStatus": "Ready"}]},
                    {"name": "i18n-zh", "channels": [{"default": True, "artifactStatus": "Absent"}]},
                    {"name": "web-cli", "channels": [{"default": True, "artifactStatus": "Ready"}]},
                ],
            },
        }
        result = check_productbase_artifacts(
            {"name": "global"},
            3,
            ["console", "i18n-zh", "gatewayapi-plugin", "web-cli"],
        )
        self.assertEqual(result["missing"], ["i18n-zh", "gatewayapi-plugin"])
        self.assertEqual(result["unknown"], [])
        self.assertEqual([item["name"] for item in result["items"]], ["console", "i18n-zh", "gatewayapi-plugin", "web-cli"])

    @patch("acp_deploy_common.verify.check_aligned_modules_from_productbase", return_value={"name": "required-modules", "status": "success"})
    @patch("acp_deploy_common.verify.check_console", return_value={"name": "console", "status": "success"})
    @patch("acp_deploy_common.verify.check_appreleases", return_value={"name": "appreleases", "status": "success"})
    @patch("acp_deploy_common.verify.check_clustermodule", return_value={"name": "clustermodule", "status": "success"})
    @patch("acp_deploy_common.verify.check_pods")
    @patch("acp_deploy_common.verify.check_nodes")
    @patch("acp_deploy_common.verify.check_installer_progress")
    def test_global_checks_cannot_hide_unready_nodes_behind_installer_success(self, installer, nodes, pods, cm, ar, console, aligned):
        installer.return_value = {"name": "installer-progress", "status": "success"}
        nodes.return_value = {"name": "nodes", "status": "failed"}
        pods.return_value = {"name": "pods", "status": "failed"}

        result = global_checks({}, 3, installer_endpoint="http://installer:8080")

        self.assertEqual(result["status"], "failed")
        self.assertTrue(result["kubernetesChecksIncluded"])
        installer.assert_called_once()
        nodes.assert_called_once()
        pods.assert_called_once()

    @patch("acp_deploy_common.verify.urllib.request.urlopen")
    def test_endpoint_unavailable_rejects_mismatched_result(self, urlopen):
        urlopen.side_effect = urllib.error.URLError("connection refused")
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "result.json"
            path.write_text(
                json.dumps(self.result_payload("http://10.0.0.11:8080", "generated-run.yaml")),
                encoding="utf-8",
            )

            with self.assertRaisesRegex(RuntimeError, "同 run"):
                check_installer_progress(
                    "http://10.0.0.10:8080",
                    3,
                    True,
                    path,
                    "generated-run.yaml",
                )


if __name__ == "__main__":
    unittest.main()
