import tempfile
import unittest
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).parent))
from package_resolver import find_archive, manifest_names, package_prefix, archive_metadata


class PackageResolverTest(unittest.TestCase):
    def test_manifest_and_exact_archive(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "manifest.txt"
            p.write_text("# x\nfoo.amd64.v1.tgz\nbar.tar\n", encoding="utf-8")
            self.assertEqual(manifest_names(p), {"foo.amd64.v1.tgz", "bar.tar"})
        html = '<a href="/?bucket=example-bucket&prefix=x/foo.amd64.v1.tgz">foo</a>'
        self.assertIn("foo.amd64.v1.tgz", find_archive(html, "foo.amd64.v1.tgz", "https://repo/"))

    def test_missing_or_duplicate_fails(self):
        with self.assertRaises(ValueError):
            find_archive("<a href='x.tgz'>x</a>", "missing.tgz", "https://repo/")
        with self.assertRaises(ValueError):
            find_archive("<a href='a.tgz'>1</a><a href='b/a.tgz'>2</a>", "a.tgz", "https://repo/")

    def test_versioned_prefix_and_build_metadata(self):
        self.assertEqual(package_prefix("gatewayapi-plugin.amd64.v4.4.5.tgz"), "gatewayapi-plugin/v4.4/")
        self.assertEqual(package_prefix("metallb.ALL.v4.4.1.tgz"), "metallb/v4.4/")
        metadata = archive_metadata("envoy-gateway-operator.stable.amd64.v1.8.1-build.20260806102755.tgz")
        self.assertEqual(metadata["name"], "envoy-gateway-operator")
        self.assertEqual(metadata["series"], "1.8")

    def test_object_and_download_links_normalize_to_one_url(self):
        html = ("<a href='/example-bucket/foo/v4.4/foo.amd64.v4.4.1.tgz'>foo</a>"
                "<a href='/example-bucket/foo/v4.4/foo.amd64.v4.4.1.tgz?download=1'>download</a>")
        self.assertEqual(
            find_archive(html, "foo.amd64.v4.4.1.tgz", "https://repo/"),
            "https://repo/example-bucket/foo/v4.4/foo.amd64.v4.4.1.tgz?download=1",
        )


if __name__ == "__main__":
    unittest.main()
