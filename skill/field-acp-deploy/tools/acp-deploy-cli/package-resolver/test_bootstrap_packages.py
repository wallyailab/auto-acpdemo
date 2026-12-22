import tempfile
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from bootstrap_packages import bootstrap_spec, select_required


class BootstrapPackagesTests(unittest.TestCase):
    def test_unsupported_series_and_missing_registry_are_blocked(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "manifest.txt"
            for n in (0, 1, 2, 3, 5):
                version = f"4.{n}.1"
                path.write_text(f"installer-core-v{version}-x86.tar\n")
                values = {"global": {"version": {"acpVersion": version}},
                          "installerHost": {"bootstrap": {"manifest": str(path)}}}
                with self.subTest(version=version):
                    with self.assertRaisesRegex(ValueError, "仅适配" if n < 4 else "Mirror Registry"):
                        bootstrap_spec(values)

    def test_external_registry_release(self):
        values = {"global": {"version": {"acpVersion": "4.5.1"}}}
        self.assertEqual(len(bootstrap_spec(values)["requiredComponents"]),8)

    def test_explicit_manifest_cannot_change_patch(self):
        values = {"global": {"version": {"acpVersion": "4.4.2"}}}
        self.assertEqual(len(bootstrap_spec(values)["requiredComponents"]), 8)
        values["installerHost"] = {"bootstrap": {"manifest": "references/acp-4.4.1-package-manifest.txt"}}
        with self.assertRaisesRegex(ValueError, "installer-core-v4.4.2"):
            bootstrap_spec(values)

    def setUp(self):
        self.product = {"productVersion": "v4.4.1", "components": [
            {"name": "console", "channels": [{"defaultChannel": True, "version": "v4.4.12"}]},
        ]}
        self.spec = {"version": "4.4.1", "arch": "amd64", "requiredComponents": ["console"]}

    def test_exact_core_version_and_arch_only(self):
        result = select_required(self.product, {"console.amd64.v4.4.12.tgz", "console.arm64.v4.4.12.tgz", "console.amd64.v4.4.13.tgz", "prometheus.amd64.v4.4.10.tgz"}, self.spec)
        self.assertEqual([v["archive"] for v in result], ["console.amd64.v4.4.12.tgz"])

    def test_missing_matching_manifest_entry_blocks_setup(self):
        with self.assertRaisesRegex(ValueError, "版本清单"):
            select_required(self.product, {"console.amd64.v4.4.13.tgz"}, self.spec)

    def test_wrong_core_or_missing_required_component_blocks_setup(self):
        with self.assertRaisesRegex(ValueError, "productVersion"):
            select_required({**self.product, "productVersion": "v4.4.2"}, set(), self.spec)
        self.spec["requiredComponents"].append("application-catalog")
        with self.assertRaisesRegex(ValueError, "defaultChannel"):
            select_required(self.product, {"console.amd64.v4.4.12.tgz"}, self.spec)


if __name__ == "__main__":
    unittest.main()
