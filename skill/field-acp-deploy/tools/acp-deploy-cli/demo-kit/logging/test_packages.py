"""Offline only. Transport, credentials and cluster responses are simulated."""
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch, Mock

import yaml
import packages as logs


class LoggingTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        job = self.job = object.__new__(logs.Packages)
        job.inv = logs.guard.Inventory("4.4.2")
        job.specs = logs.selection(job.inv)
        job.shared = job.out = job.job = Path(tmp.name)
        job.run = "offline"
        job.master = "192.0.2.1"
        job.access = {"host": {"ip": job.master}}
        job.stage_bundle = Mock(return_value="sha256-verified")
        job.ssh = Mock()
        job.get = Mock()
        job.push_env = Mock(return_value={})

    def test_supported_manifests(self):
        for version in ("4.4.1", "4.4.2"):
            specs = logs.selection(logs.guard.Inventory(version))
            self.assertEqual(set(specs), {"log-api", "logagent", "log-storage-operator", "strimzi-kafka-operator"})
            self.assertEqual(specs["logagent"]["archive"], "log-agent.amd64.v4.4.8.tgz")

    def test_product_version(self):
        for spec in ({"version":"v4.4.2"}, {"productVersion":"v4.4.2"},
                     {"version":"4.4.2", "productVersion":"v4.4.2"}):
            self.assertEqual(logs.guard.product_version({"spec":spec}), "4.4.2")
        for spec in ({}, {"productVersion":"v4.4.1","version":"v4.4.2"}):
            with self.assertRaises(ValueError):
                logs.guard.product_version({"spec":spec})

    def test_absent_catalog_requires_live_confirmation(self):
        job = self.job
        def check(name, channels, lookup):
            base = {"status":{"artifacts":[dict(name=name, channels=channels)]}}
            return logs.guard.package_actions([name], base, [], [], inventory=job.inv,
                                              specs=job.specs, catalog_query=lookup)[name]
        for name in job.specs:
            missing = Mock(side_effect=RuntimeError(f'Error from server (NotFound): "{name}" not found'))
            stale = [dict(tag="v4.1.0", artifactStatus="Absent")]
            self.assertEqual(check(name, stale, missing), "upload")
            self.assertEqual(check(name, [], missing), "upload")
            with self.assertRaises(RuntimeError):
                check(name, stale, Mock(side_effect=RuntimeError("Forbidden")))
            with self.assertRaises(ValueError):
                check(name, stale, Mock(return_value={}))
            with self.assertRaises(ValueError):
                check(name, [dict(tag="v4.1.0", artifactStatus="Ready")], missing)
            self.assertEqual(missing.call_count, 3)
            tag = job.specs[name]["version"]
            if name in logs.PLUGINS:
                catalog = Mock(side_effect=[dict(spec=dict(appReleases=[dict(chartVersions=[dict(version=tag)])])),
                                            dict(metadata=dict(name=name + "-" + tag))])
            else:
                catalog = Mock(return_value=dict(status=dict(catalogSource="platform",
                    catalogSourceNamespace="cpaas-system", channels=[dict(name=logs.CHANNELS[name],
                    currentCSV=name + "." + tag)])))
            self.assertEqual(check(name, stale, catalog), "ready")

    def test_prefetch_parallel_no_platform(self):
        job = self.job
        barrier = threading.Barrier(4, timeout=3)
        job.download = Mock(side_effect=lambda name: barrier.wait())
        job.prepare("prefetch")
        self.assertEqual(job.download.call_count, 4)
        job.push_env.assert_not_called()
        job.get.assert_not_called()

    def test_push_only_absent_parallel(self):
        job = self.job
        job.verified_target = Mock(return_value={"log-api": "installed", "logagent": "upload",
                                   "strimzi-kafka-operator": "ready", "log-storage-operator": "upload"})
        job.wait_catalog = Mock()
        job.download = Mock(side_effect=lambda n: "/remote/" + n + "/" + job.specs[n]["archive"])
        barrier = threading.Barrier(2, timeout=3)

        def fake_run(argv, **kwargs):
            self.assertEqual(argv[-3:], ["--step", "push", "--yes"])
            cfg = yaml.safe_load(Path(argv[argv.index("--values") + 1]).read_text())
            self.assertEqual(cfg["acpVersion"], "4.4.2")
            item, = next(iter(cfg["extensions"].values()))
            self.assertTrue(cfg["violet"]["workingDirectory"].endswith("/" + item["name"]))
            barrier.wait()
        with patch.object(logs.subprocess, "run", side_effect=fake_run) as runner:
            job.prepare("push")
            self.assertEqual(runner.call_count, 2)
        self.assertCountEqual([x.args[0] for x in job.download.call_args_list], ["logagent", "log-storage-operator"])
        self.assertEqual(job.wait_catalog.call_count, 4)

    def test_credential_env_and_limits(self):
        job = self.job
        del job.push_env
        job.get.return_value = {"data": {"username": "dGVzdA==", "password": "dGVzdA=="}}
        (job.job / "global-values-offline.yaml").write_text("global: {admin: {username: test, password: test}}")
        env = job.push_env()
        self.assertEqual(env["ACP_TRANSFER_LIMIT"], "2")
        self.assertEqual(env["ACP_TRANSFER_DIR"], str(job.shared))

    def test_download_receipt_and_missing_gate(self):
        job = self.job
        with self.assertRaisesRegex(ValueError, "Global"):
            job.prepare("push")
        job.ssh.assert_not_called()
        job.get.assert_not_called()
        name = "log-api"
        job.ssh.side_effect = ["a"*64, "b"*64]
        url = logs.guard.BASE + "example-bucket/log-api/v4.4/" + job.specs[name]["archive"]
        with patch.object(logs.guard, "resolve", return_value={name: {"url": url}}):
            job.download(name)
            job.download(name)
            self.assertEqual(job.ssh.call_count,1)
            self.assertNotIn("sha256sum",job.ssh.call_args.args[0])


if __name__ == "__main__":
    unittest.main()
