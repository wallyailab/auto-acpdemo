import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock
import yaml

from placement import choose
from reconcile import reserve_once, reuse_group
from run_progress import monitor, read, write, stage


class Placement(unittest.TestCase):
    def setUp(self):
        self.policy = yaml.safe_load((Path(__file__).resolve().parents[1] / "series/4.4/demo.yaml").read_text())["prometheus"]
        self.rows = [dict(privateIP=str(i), instanceName=f"global-worker-0{i}") for i in (4, 1)]
        self.nodes = {r["privateIP"]: dict(metadata={}, spec={}, status=dict(
            conditions=[dict(type="Ready", status="True")], allocatable=dict(cpu="2", memory="3Gi"))) for r in self.rows}

    def select(self, pinned=None, pods=None, disk=lambda ip: 35):
        return choose(self.rows, self.nodes, pods or [], self.policy, disk, pinned)

    def test_order_and_capacity(self):
        self.assertEqual(self.select(), "4")
        self.assertEqual(self.select(disk=lambda ip: 34 if ip == "4" else 40), "1")
        self.nodes["4"]["spec"]["taints"] = [dict(effect="NoSchedule")]
        self.assertEqual(self.select(), "1")
        with self.assertRaises(ValueError):
            self.select("4")
        self.policy["placement"]["allowFallback"] = False
        with self.assertRaises(ValueError):
            self.select()

    def test_requests_limit(self):
        pod = dict(spec=dict(nodeName="4", containers=[dict(resources=dict(requests=dict(cpu="1600m")))]))
        self.assertEqual(self.select(pods=[pod]), "1")
        self.nodes["1"]["status"]["allocatable"]["memory"] = "512Mi"
        with self.assertRaises(ValueError):
            self.select(pods=[pod])


class Recovery(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)

    def test_reservation_retry(self):
        record = dict(regionID="r", vpcID="v", subnetID="s", status="READY", ip="192.0.2.5")
        request = Mock(side_effect=lambda stream: json.dump(record, stream))
        args = self.dir, ("r", "v", "s"), dict(account="a", run="test"), request
        with self.assertRaises(TimeoutError):
            reserve_once(*args, Mock(side_effect=TimeoutError))
        self.assertFalse((self.dir / "reservation.json").exists())
        verify = Mock()
        self.assertEqual(reserve_once(*args, verify), record)
        verify.assert_called_once_with(record)
        self.assertEqual(request.call_count, 1)

    def test_incomplete_lease(self):
        (self.dir / "reservation.pending").touch()
        request = Mock()
        with self.assertRaises(ValueError):
            reserve_once(self.dir, (), dict(run="test"), request, Mock())
        request.assert_not_called()

    def test_group_recovery(self):
        rows = [dict(instanceID="i", instanceName="worker", networkCardID="e",
                     runId="run", creatorCredentialFingerprint="a")]
        live = [dict(instanceID="i", instanceName="worker", instanceStatus="running",
                     networkCardList=[dict(networkCardID="e")])]
        reuse_group(rows, 1, "run", "a", lambda _: live)
        for count, owner, remote in [(2, "a", live), (1, "other", live), (1, "a", [])]:
            with self.assertRaises(ValueError):
                reuse_group(rows, count, "run", owner, lambda _: remote)

    def test_reports_and_interrupted_health(self):
        job = self.dir / "job"
        write(job / "job-state.json", dict(status="success", stages={"global": dict(status="success",
              startedAt="2026-01-01T01:00:00Z", finishedAt="2026-01-01T01:03:02Z")}))
        seen = threading.Event()
        def poll(_):
            seen.set()
            raise TimeoutError
        with monitor(self.dir, job, poll, interval=.01):
            with stage(self.dir, "jobs"):
                self.assertTrue(seen.wait(3))
        self.assertEqual(read(self.dir / "progress.json")["health"]["acceptance"], "BLOCKED")
        self.assertEqual(read(self.dir / "stage-timings.json")["jobs"]["status"], "PASS")
        self.assertIn("03:02", (self.dir / "progress.md").read_text())

    def test_parallel_worker_exclusion(self):
        from run_progress import exclusive
        with exclusive(self.dir):
            with self.assertRaises(RuntimeError), exclusive(self.dir):
                self.fail("second worker acquired the lock")
        with exclusive(self.dir):
            pass

    def test_lost_cloud_response_requires_unique_match(self):
        owner = {"run": "demo", "account": "account"}
        write(self.dir / "reservation-owner.json", owner)
        (self.dir / "reservation.pending").touch()
        item = dict(description="ACP demo MetalLB", regionID="r", vpcID="v", subnetID="s",
                    ip="192.0.2.7", state="leased")
        request = Mock()
        args = self.dir, ("r","v","s"), owner, request, Mock()
        with self.assertRaises(ValueError):
            reserve_once(*args, lookup=lambda: {"ips":[item,item]})
        result = reserve_once(*args, lookup=lambda: {"ips":[item]})
        self.assertEqual(result["ip"], item["ip"])
        request.assert_not_called()


class LoginReport(unittest.TestCase):
    def test_access_during_demo(self):
        from run_progress import render
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)/"submissions"/"test"
            job = Path(tmp)/"job"
            write(job/"job-state.json",dict(status="running",stages={
                "deploy-global":{"status":"success"},"deploy-demo":{"status":"running"}}))
            write(job/"global-state.json",dict(status="success",stages={
                "verify":{"status":"success","consoleUrl":"https://example.test"}}))
            f=job/"platform-access.txt"
            f.write_text("Password: fixture-must-not-appear")
            f.chmod(0o600)
            with monitor(folder,job,interval=300):
                for name in ["progress.md","progress.json"]:
                    body=(folder/name).read_text()
                    self.assertIn("https://example.test",body)
                    self.assertIn("platform-access.txt",body)
                    self.assertNotIn("fixture-must-not-appear",body)

class DriverRecovery(unittest.TestCase):
    def test_transient(self):
        from container.storage import wait_drivers
        lookup=Mock(side_effect=[{'spec':{'drivers':None}}, {}, {'spec':{'drivers':[{'name':'topolvm.cybozu.com'}]}}])
        wait_drivers(lookup,['worker'],attempts=3,delay=0)
        self.assertEqual(lookup.call_count,3)

    def test_absent(self):
        from container.storage import wait_drivers
        with self.assertRaisesRegex(TimeoutError,'worker'):
            wait_drivers(lambda _: {'spec':{'drivers':None}},['worker'],attempts=2,delay=0)
