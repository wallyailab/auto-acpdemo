#!/usr/bin/env python3
import sys
import tempfile
import unittest
from pathlib import Path

ACP_DEPLOY_DIR = Path(__file__).resolve().parent.parent
if str(ACP_DEPLOY_DIR) not in sys.path:
    sys.path.insert(0, str(ACP_DEPLOY_DIR))

from acp_deploy_common.version_profile import (
    acp_version_series,
    normalize_acp_version,
    profile_path_for_version,
    resolve_acp_profile,
)


class VersionProfileTests(unittest.TestCase):
    def test_patch_versions_share_major_minor_profile(self):
        profiles_dir = ACP_DEPLOY_DIR / "profiles" / "acp"
        self.assertEqual(
            profile_path_for_version(profiles_dir, "4.3.1"),
            profiles_dir / "4.3.yaml",
        )
        self.assertEqual(
            profile_path_for_version(profiles_dir, "v4.3.12"),
            profiles_dir / "4.3.yaml",
        )

    def test_resolve_keeps_full_version_in_runtime_fields(self):
        profiles_dir = ACP_DEPLOY_DIR / "profiles" / "acp"
        profile = resolve_acp_profile("v4.3.12", profiles_dir)

        self.assertEqual(profile["profile"]["series"], "4.3")
        self.assertEqual(profile["profile"]["acpVersion"], "4.3.12")
        self.assertEqual(profile["profile"]["platformVersion"], "v4.3.12")
        self.assertEqual(
            profile["installer"]["archiveNameTemplate"],
            "installer-core-v4.3.12-x86.tar",
        )

    def test_40_to_43_series_use_legacy_ait_version_repositories(self):
        for version_name in ("4.0.12", "4.1.9", "4.2.12", "4.3.12"):
            with self.subTest(version=version_name):
                profile = resolve_acp_profile(version_name)
                version = profile["kubernetes"]["global"]
                self.assertEqual(version["kubernetesRepository"], "ait/kube-node")
                self.assertEqual(version["criRepository"], "ait/cri-containerd")
        self.assertEqual(
            resolve_acp_profile("4.0.12")["profile"]["versionRepositoryPolicy"],
            "legacy-ait",
        )

    def test_44_and_later_series_use_acp_version_repositories(self):
        for version_name in ("4.4.12", "4.5.12"):
            with self.subTest(version=version_name):
                profile = resolve_acp_profile(version_name)
                version = profile["kubernetes"]["global"]
                self.assertEqual(version["kubernetesRepository"], "acp/kube-node")
                self.assertEqual(version["criRepository"], "acp/cri-containerd")

    def test_workload_uses_same_dynamic_version_policy_as_global(self):
        for version_name in ("4.0.12", "4.1.9", "4.2.12", "4.3.12", "4.4.12", "4.5.12"):
            with self.subTest(version=version_name):
                kubernetes = resolve_acp_profile(version_name)["kubernetes"]
                self.assertEqual(kubernetes["workload"], kubernetes["global"])
                self.assertEqual(kubernetes["workload"]["kubernetes"], "latest")
                self.assertEqual(kubernetes["workload"]["cri"], "latest")

    def test_resolved_version_fields_keep_full_version(self):
        profiles_dir = ACP_DEPLOY_DIR / "profiles" / "acp"
        profile = resolve_acp_profile("v4.3.12", profiles_dir)
        self.assertEqual(
            profile["installer"]["packagePathTemplate"],
            "/root/installer-core-v4.3.12-x86.tar",
        )
        self.assertEqual(
            profile["extensions"]["violet"]["platformVersion"],
            "v4.3.12",
        )

    def test_default_profile_directory_is_available(self):
        profile = resolve_acp_profile("4.2.12")
        self.assertEqual(profile["profile"]["series"], "4.2")
        self.assertEqual(profile["profile"]["platformVersion"], "v4.2.12")

    def test_compatibility_series_resolve_with_full_version(self):
        expectations = {
            "4.0.12": ("4.0", "4.2"),
            "4.1.9": ("4.1", "4.2"),
            "4.5.3": ("4.5", "4.4"),
        }
        for version, (series, based_on) in expectations.items():
            with self.subTest(version=version):
                profile = resolve_acp_profile(version)
                self.assertEqual(profile["profile"]["series"], series)
                self.assertEqual(profile["profile"]["basedOnSeries"], based_on)
                self.assertEqual(
                    profile["profile"]["validationStatus"],
                    "pending-real-world-test",
                )
                self.assertEqual(
                    profile["installer"]["archiveNameTemplate"],
                    f"installer-core-v{version}-x86.tar",
                )

    def test_normalize_and_series(self):
        self.assertEqual(normalize_acp_version("v4.0.12"), "4.0.12")
        self.assertEqual(normalize_acp_version("V4.0.12"), "4.0.12")
        self.assertEqual(acp_version_series("4.0.1"), "4.0")
        self.assertEqual(acp_version_series("4.0.12"), "4.0")

    def test_missing_series_does_not_fallback(self):
        profiles_dir = ACP_DEPLOY_DIR / "profiles" / "acp"
        with self.assertRaises(FileNotFoundError) as context:
            resolve_acp_profile("4.6.9", profiles_dir)
        self.assertIn("4.6.yaml", str(context.exception))

    def test_invalid_version_is_rejected(self):
        for value in ("4", "latest", "v4.x.1", ""):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    normalize_acp_version(value)

    def test_profile_series_must_match_filename(self):
        with tempfile.TemporaryDirectory() as directory:
            profile_path = Path(directory) / "4.0.yaml"
            profile_path.write_text(
                "schemaVersion: 1\n"
                "profile:\n"
                "  series: '4.1'\n"
                "  versionPolicy: major-minor-series\n",
                encoding="utf-8",
            )
            with self.assertRaises(ValueError) as context:
                resolve_acp_profile("4.0.12", directory)
            self.assertIn("profile.series", str(context.exception))


if __name__ == "__main__":
    unittest.main()
