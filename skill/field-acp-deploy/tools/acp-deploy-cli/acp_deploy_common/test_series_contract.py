import tempfile
import unittest
from pathlib import Path

from acp_deploy_common.series_contract import exact_manifest_candidates, resolve_exact_manifest


class SeriesContractTests(unittest.TestCase):
    def test_patch_versions_have_independent_manifest_paths(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "acp-4.4.2-download.txt").write_text("x.amd64.v4.4.2.tgz\n")
            self.assertEqual(resolve_exact_manifest("v4.4.2", root).name, "acp-4.4.2-download.txt")
            with self.assertRaises(FileNotFoundError):
                resolve_exact_manifest("4.4.1", root)

    def test_candidates_are_patch_specific(self):
        self.assertTrue(all("4.4.2" in str(v) for v in exact_manifest_candidates("4.4.2", "/tmp")))





class LocalPlanTests(unittest.TestCase):
    def test_every_profile(self):
        from acp_deploy_common.series_plan import ROOT, plan
        profiles = sorted((ROOT / "profiles/acp").glob("*.yaml"))
        self.assertEqual({p.stem for p in profiles}, {f"4.{n}" for n in range(6)})
        for p in profiles:
            with self.subTest(series=p.stem):
                flow = plan(p.stem)
                self.assertEqual(p.stem, flow["series"])
                self.assertEqual(len(flow["required"]), 8 if p.stem in ("4.4","4.5") else 0)
                self.assertEqual(flow["deliveryPatches"], {"4.4":["4.4.1","4.4.2"],"4.5":["4.5.1"]}.get(p.stem,[]))

    def test_exact(self):
        from acp_deploy_common.series_plan import preflight
        real = preflight("v4.4.2", delivery=True)
        self.assertEqual(real["packages"]["metallb"], "")
        self.assertEqual(real["packages"]["envoy-gateway-operator"], "")
        preflight("4.4.1")
        preflight("4.4.1", delivery=True)
        preflight("4.5.1", delivery=True)
        for n in range(4):
            with self.assertRaises(ValueError):
                preflight(f"4.{n}.1")
        with self.assertRaises(ValueError):
            preflight("4.4")
        with self.assertRaises(FileNotFoundError):
            preflight("4.4.999")
        with self.assertRaises(ValueError):
            preflight("4.4.1", preflight("4.4.2")["manifest"])

    def test_no_fallback(self):
        from acp_deploy_common.series_plan import plan
        with self.assertRaises(FileNotFoundError):
            plan("4.6.1")


if __name__ == "__main__":
    unittest.main()
