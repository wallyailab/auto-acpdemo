#!/usr/bin/env python3
import importlib.util
import unittest
from pathlib import Path


MODULE_PATH = Path(__file__).with_name("global_orchestrator.py")
SPEC = importlib.util.spec_from_file_location("global_orchestrator_under_test", MODULE_PATH)
assert SPEC and SPEC.loader
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


class CtyunRepositoryDownloadTests(unittest.TestCase):
    def values(self, **overrides):
        installer = {
            "ip": "10.0.0.10",
            "packagePath": "/root/installer-core-v4.3.1-x86.tar",
            "ctyunRepository": {
                "listingUrl": "https://packages.invalid/?bucket=example-bucket&prefix=acp%2f",
                "platformVersion": "v4.3.1",
                "arch": "x86",
            },
        }
        installer.update(overrides)
        return {
            "installerHost": installer,
            "ssh": {"username": "root", "port": 22, "keyFile": "~/.ssh/id_rsa"},
            "global": {"version": {"platformVersion": "v4.3.1"}},
        }

    def test_repository_spec_enters_major_version_directory(self):
        spec = MODULE.ctyun_repository_spec(self.values())
        self.assertEqual(spec["versionDirectory"], "v4.3")
        self.assertEqual(spec["directoryPrefix"], "acp/v4.3/")
        self.assertEqual(spec["archiveName"], "installer-core-v4.3.1-x86.tar")
        self.assertIn("prefix=acp%2Fv4.3%2F", spec["listingUrl"])

    def test_html_selects_only_exact_x86_archive(self):
        spec = MODULE.ctyun_repository_spec(self.values())
        html = """
        <a href="/example-bucket/acp/v4.3/installer-core-v4.3-x86.tar">major</a>
        <a href="/example-bucket/acp/v4.3/installer-core-v4.3.0-x86.tar">old</a>
        <a href="/example-bucket/acp/v4.3/installer-core-v4.3.1-hicampus-x86.tar">variant</a>
        <a href="/example-bucket/acp/v4.3/installer-core-v4.3.1-x86.tar.checksum">checksum</a>
        <a href="/example-bucket/acp/v4.3/installer-core-v4.3.1-x86.tar">exact</a>
        """
        self.assertEqual(
            MODULE.parse_ctyun_repository_html(html, spec),
            "/example-bucket/acp/v4.3/installer-core-v4.3.1-x86.tar",
        )

    def test_html_rejects_missing_or_duplicate_exact_archive(self):
        spec = MODULE.ctyun_repository_spec(self.values())
        with self.assertRaisesRegex(ValueError, "未找到精确文件"):
            MODULE.parse_ctyun_repository_html("<a href='installer-core-v4.3-x86.tar'>old</a>", spec)
        duplicate = "".join(
            f"<a href='/example-bucket/acp/v4.3/installer-core-v4.3.1-x86.tar?copy={i}'>x</a>"
            for i in range(2)
        )
        self.assertEqual(MODULE.parse_ctyun_repository_html(duplicate, spec), "/example-bucket/acp/v4.3/installer-core-v4.3.1-x86.tar")

    def test_html_ignores_other_host(self):
        spec = MODULE.ctyun_repository_spec(self.values())
        html = '<a href="https://other.example/example-bucket/acp/v4.3/installer-core-v4.3.1-x86.tar">wrong</a>'
        with self.assertRaisesRegex(ValueError, "未找到精确文件"):
            MODULE.parse_ctyun_repository_html(html, spec)

    def test_object_url_only_uses_download_flag(self):
        spec = MODULE.ctyun_repository_spec(self.values())
        url = MODULE.ctyun_repository_object_url(spec, "/example-bucket/acp/v4.3/installer-core-v4.3.1-x86.tar")
        self.assertEqual(
            url,
            "https://packages.invalid/example-bucket/acp/v4.3/installer-core-v4.3.1-x86.tar?download=1",
        )
        self.assertNotIn("X-Amz-Signature", url)

    def test_download_mode_defaults_to_repository_and_url_overrides(self):
        self.assertEqual(MODULE.installer_download_mode(self.values(downloadMode="auto")), "ctyun-repository")
        self.assertEqual(MODULE.installer_download_mode(self.values(downloadMode="ctyun-repository")), "ctyun-repository")
        self.assertEqual(MODULE.installer_download_mode(self.values(downloadMode="auto", downloadUrl="https://example.invalid/pkg.tar")), "url")
        self.assertEqual(MODULE.installer_download_mode(self.values(downloadMode="violet-ac")), "violet-ac")
        self.assertEqual(MODULE.installer_download_mode(self.values(downloadMode="skip", downloadUrl="https://example.invalid/pkg.tar")), "skip")

    def test_repository_requires_x86_and_exact_package_path(self):
        with self.assertRaisesRegex(ValueError, "仅支持 x86"):
            MODULE.ctyun_repository_spec(self.values(ctyunRepository={"platformVersion": "v4.3.1", "arch": "arm64"}))
        with self.assertRaisesRegex(ValueError, "文件名必须与目标包一致"):
            MODULE.ctyun_repository_spec(self.values(packagePath="/root/other.tar"))


if __name__ == "__main__":
    unittest.main()
