#!/usr/bin/env python3
import importlib.util
import unittest
from pathlib import Path
from unittest.mock import patch


MODULE_PATH = Path(__file__).with_name("platform_install.py")
SPEC = importlib.util.spec_from_file_location("platform_install_under_test", MODULE_PATH)
assert SPEC and SPEC.loader
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


class BuildInstallerConfigTests(unittest.TestCase):
    def base_values(self):
        return {
            "admin": {"username": "admin", "password": "test-password"},
            "version": {"kubernetes": "1.31.14-2", "cri": "1.7.23-4"},
            "vip": {"address": "10.0.0.10", "selfVip": False},
            "console": {"platformDomain": "10.0.0.10"},
            "network": {},
            "nodes": {
                "controlPlanes": [{"ip": "10.0.0.10", "username": "root"}],
                "workers": [],
            },
        }

    def test_selected_products_are_submitted(self):
        values = self.base_values()
        values["installerConfig"] = {"product": ["base", "acp"]}

        config = MODULE.build_installer_config(values, "http://10.0.0.10:11443", 60)

        self.assertEqual(config["product"], ["base", "acp"])

    def test_product_requires_base_and_acp(self):
        values = self.base_values()
        values["installerConfig"] = {"product": ["base", "asm"]}

        with self.assertRaisesRegex(ValueError, "必须包含基础平台和容器平台"):
            MODULE.build_installer_config(values, "http://10.0.0.10:11443", 60)

    def test_product_rejects_duplicate_names(self):
        values = self.base_values()
        values["installerConfig"] = {"product": ["base", "acp", "acp"]}

        with self.assertRaisesRegex(ValueError, "不能包含重复产品名"):
            MODULE.build_installer_config(values, "http://10.0.0.10:11443", 60)

    def test_elasticsearch_disable_flags_are_submitted(self):
        values = self.base_values()
        values["installerConfig"] = {
            "elasticSearch": {"runOnMaster": False, "isUseDefault": False}
        }

        config = MODULE.build_installer_config(values, "http://10.0.0.10:11443", 60)

        self.assertEqual(
            config["elasticSearch"],
            {"runOnMaster": False, "isUseDefault": False},
        )

    def test_elasticsearch_is_disabled_without_profile_config(self):
        config = MODULE.build_installer_config(
            self.base_values(), "http://10.0.0.10:11443", 60
        )

        self.assertEqual(
            config["elasticSearch"],
            {"runOnMaster": False, "isUseDefault": False},
        )

    def test_elasticsearch_can_be_explicitly_enabled(self):
        values = self.base_values()
        values["installerConfig"] = {
            "elasticSearch": {"runOnMaster": True, "isUseDefault": True}
        }

        config = MODULE.build_installer_config(values, "http://10.0.0.10:11443", 60)

        self.assertEqual(
            config["elasticSearch"],
            {"runOnMaster": True, "isUseDefault": True},
        )

    def test_elasticsearch_is_rejected_from_extra_plugins(self):
        values = self.base_values()
        values["installerConfig"] = {
            "elasticSearch": {"runOnMaster": False, "isUseDefault": False}
        }
        values["extraPlugins"] = {
            "elasticSearch": {"runOnMaster": False, "isUseDefault": False}
        }

        with self.assertRaisesRegex(ValueError, "extraPlugins.elasticSearch 不受支持"):
            MODULE.build_installer_config(values, "http://10.0.0.10:11443", 60)


class ResolveVersionsTests(unittest.TestCase):
    @patch.object(MODULE, "fetch_latest_tags_with_wait")
    def test_latest_uses_acp_repositories(self, fetch_latest):
        fetch_latest.return_value = {
            "acp/kube-node": "v1.35.6-acp.9",
            "acp/cri-containerd": "2.2.8-3",
        }

        kubernetes, cri = MODULE.resolve_versions({"version": {}}, "http://10.0.0.10:11443", 60)

        self.assertEqual(kubernetes, "1.35.6-acp.9")
        self.assertEqual(cri, "containerd://2.2.8-3")
        self.assertEqual(
            fetch_latest.call_args.args[:2],
            ("http://10.0.0.10:11443", ["acp/kube-node", "acp/cri-containerd"]),
        )

    @patch.object(MODULE, "fetch_latest_tags_with_wait")
    def test_legacy_ait_repositories_can_be_resolved(self, fetch_latest):
        fetch_latest.return_value = {
            "ait/kube-node": "v1.31.14-2",
            "ait/cri-containerd": "1.7.23-4",
        }
        values = {
            "version": {
                "kubernetesRepository": "ait/kube-node",
                "criRepository": "ait/cri-containerd",
            }
        }
        kubernetes, cri = MODULE.resolve_versions(values, "http://10.0.0.10:11443", 60)
        self.assertEqual(kubernetes, "1.31.14-2")
        self.assertEqual(cri, "containerd://1.7.23-4")

    @patch.object(MODULE, "fetch_latest_tags_with_wait")
    def test_latest_repository_names_can_be_overridden(self, fetch_latest):
        fetch_latest.return_value = {
            "mirror/kube-node": "v1.34.5-acp.16",
            "mirror/cri-containerd": "2.2.8-3",
        }
        values = {
            "version": {
                "kubernetesRepository": "mirror/kube-node",
                "criRepository": "mirror/cri-containerd",
            }
        }

        kubernetes, cri = MODULE.resolve_versions(values, "http://registry.example", 60)

        self.assertEqual(kubernetes, "1.34.5-acp.16")
        self.assertEqual(cri, "containerd://2.2.8-3")

    @patch.object(MODULE, "fetch_latest_tags_with_wait")
    def test_empty_tags_are_retried_before_failure(self, fetch_latest):
        fetch_latest.side_effect = ValueError("acp/kube-node 返回空 tag 列表")
        values = {
            "version": {
                "latestMinWaitSeconds": 0,
                "latestMaxWaitSeconds": 0,
                "tagResolveRetries": 0,
            }
        }
        with self.assertRaises(ValueError) as context:
            MODULE.resolve_versions(values, "http://registry.example", 60)
        self.assertIn("acp/kube-node 返回空 tag 列表", str(context.exception))

    @patch.object(MODULE, "fetch_latest_tags_with_wait")
    def test_explicit_versions_do_not_query_registry(self, fetch_latest):
        values = {"version": {"kubernetes": "1.33.7-acp.17", "cri": "2.2.8-3"}}

        kubernetes, cri = MODULE.resolve_versions(values, "http://registry.example", 60)

        self.assertEqual(kubernetes, "1.33.7-acp.17")
        self.assertEqual(cri, "containerd://2.2.8-3")
        fetch_latest.assert_not_called()


if __name__ == "__main__":
    unittest.main()
