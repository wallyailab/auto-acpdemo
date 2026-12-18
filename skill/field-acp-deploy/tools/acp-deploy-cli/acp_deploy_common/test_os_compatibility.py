#!/usr/bin/env python3
import sys
import unittest
from pathlib import Path

ACP_DEPLOY_DIR = Path(__file__).resolve().parent.parent
if str(ACP_DEPLOY_DIR) not in sys.path:
    sys.path.insert(0, str(ACP_DEPLOY_DIR))

from acp_deploy_common.os_compatibility import (
    default_os_image_for_scenario,
    rule_for_acp_version,
    validate_scenario_default_os,
    validate_os_for_acp,
)


class OsCompatibilityTests(unittest.TestCase):
    def test_44_and_newer_use_strict_rule(self):
        self.assertEqual(rule_for_acp_version("4.4.0")["id"], "acp-4.4-and-newer")
        self.assertEqual(rule_for_acp_version("4.5.3")["id"], "acp-4.5-and-newer")
        self.assertEqual(rule_for_acp_version("4.3.12")["id"], "acp-before-4.4")

    def test_44_allow_kylin_v11_and_ubuntu_2204(self):
        validate_os_for_acp("4.4.1", os_family="KylinOS", os_version="V11")
        validate_os_for_acp("4.4.1", os_family="Ubuntu", os_version="22.04")
        validate_os_for_acp("4.5.0", os_family="Ubuntu", os_version="24.04")

    def test_44_and_newer_reject_kylin_v10_and_old_ubuntu(self):
        for family, version in (
            ("KylinOS", "V10 SP3"),
            ("KylinOS", "V12"),
            ("Ubuntu", "20.04"),
            ("Ubuntu", "26.04"),
        ):
            with self.subTest(family=family, version=version):
                with self.assertRaises(ValueError):
                    validate_os_for_acp("4.4.1", os_family=family, os_version=version)

    def test_44_and_newer_reject_other_os(self):
        with self.assertRaises(ValueError):
            validate_os_for_acp("4.4.1", os_family="openEuler", os_version="24.03")

    def test_pre_44_default_rule_uses_kylin_v10_sp3(self):
        self.assertEqual(
            rule_for_acp_version("4.3.12")["defaultImage"],
            "Kylin-Server_V10_SP3_2403-x86_64",
        )

    def test_scenario_defaults_change_at_44(self):
        self.assertEqual(
            default_os_image_for_scenario("4.3.1", "quick-create-acp"),
            "Kylin-Server_V10_SP3_2403-x86_64",
        )
        self.assertEqual(
            default_os_image_for_scenario("4.3.1", "global-ha-environment"),
            "Kylin-Server_V10_SP3_2403-x86_64",
        )
        self.assertEqual(
            default_os_image_for_scenario("4.0.12", "quick-create-global"),
            "Kylin-Server_V10_SP3_2403-x86_64",
        )
        self.assertEqual(
            default_os_image_for_scenario("4.4.1", "quick-create-global"),
            "Kylin-Server_V11-x86_64",
        )
        with self.assertRaises(ValueError):
            validate_scenario_default_os("4.0.12", "quick-create-global", "Kylin-Server_V11-x86_64")
        self.assertEqual(
            default_os_image_for_scenario("4.4.1", "quick-create-acp"),
            "Kylin-Server_V11-x86_64",
        )
        self.assertEqual(
            default_os_image_for_scenario("4.4.1", "global-ha-environment"),
            "Kylin-Server_V11-x86_64",
        )


if __name__ == "__main__":
    unittest.main()
