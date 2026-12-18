import threading
import unittest
from pathlib import Path
import yaml
from batches import parallel, snapshot
from demo_checks import stages
from package_guard import expected_version


class Batches(unittest.TestCase):
    def test_overlap_and_drain_after_failure(self):
        gate = threading.Barrier(3, timeout=3)
        finished = []

        def task(i):
            gate.wait()
            if i == 0:
                raise ValueError("failed")
            finished.append(i)

        with self.assertRaisesRegex(ValueError, "failed"):
            parallel([lambda i=i: task(i) for i in range(3)])
        self.assertEqual(sorted(finished), [1, 2])

    def test_image_gate(self):
        import subprocess, tempfile
        from unittest.mock import patch
        from batches import wait_for_images
        with tempfile.TemporaryDirectory() as tmp:
            gate = Path(tmp) / "images-ready"
            for command in ("hpa", "pvc", "verify-network"):
                with patch("batches.time.sleep", side_effect=lambda _: gate.touch()) as sleep:
                    wait_for_images(gate, "operators prometheus")
                    sleep.assert_not_called()
                    wait_for_images(gate, command)
                    sleep.assert_called_once_with(2)
                    gate.unlink()
            gate.with_suffix(".failed").touch()
            with self.assertRaises(subprocess.CalledProcessError):
                wait_for_images(gate, "pvc")

    def test_resume_only_matching_successful_prefix(self):
        from demo_checks import completed_prefix
        commands = ["operators prometheus", "metrics", "hpa", "verify-hpa"]
        rows = [dict(command=x, status="PASS", finished="done") for x in commands]
        previous = dict(run="demo", identity="a", checks={"hpa": dict(stages=rows)})
        def reuse(run="demo", identity="a"):
            return completed_prefix(previous, run, identity, "hpa", commands)
        self.assertEqual(reuse(), rows)
        self.assertFalse(reuse(run="another"))
        self.assertFalse(reuse(identity="b"))
        self.assertFalse(reuse(identity=""))
        rows[2]["status"] = "BLOCKED"
        self.assertEqual(reuse(), rows[:2])
        rows[0]["command"] = "different"
        self.assertFalse(reuse())

    def test_dependency_order(self):
        plan = {"selected": [{"execution": {"demoIds": ["stateful-storage", "hpa"],
                                             "workflow": "service-exposure"}}]}
        branches = stages(plan)
        self.assertEqual(branches["verify-hpa"], ["operators prometheus", "metrics", "hpa", "verify-hpa"])
        self.assertEqual(expected_version("prometheus"), "v4.4.28")
        cfg = yaml.safe_load((Path(__file__).resolve().parents[1] / "series/4.4/prometheus.yaml").read_text())
        self.assertEqual(cfg["storage"]["capacity"], 30)
        self.assertEqual(branches["verify-storage"][2:], ["storage", "default", "pvc", "persistence", "verify-storage"])
        self.assertEqual(branches["verify-network"][0], "reserve")

    def test_snapshot_does_not_treat_absent_or_failed_as_ready(self):
        def obj(kind, name, **status):
            return dict(kind=kind, metadata=dict(name=name), status=status)
        data = snapshot([
            obj("Job", "acp-demo-job", conditions=[dict(type="Failed", status="True")]),
            obj("HorizontalPodAutoscaler", "acp-demo-hpa",
                currentMetrics=[{"resource": {"current": {"averageUtilization": 0}}}]),
            obj("Deployment", "acp-demo-web", readyReplicas=0),
        ])
        self.assertEqual(len(data), 9)
        self.assertEqual(data["jobs"], "FAILED")
        self.assertEqual(data["hpa"], "READY")
        self.assertEqual(data["web-basic"], "WAITING")
        self.assertEqual(data["gateway"], "PENDING")

    def test_live_health_overrides_history(self):
        from batches import health_report
        from unittest.mock import patch
        name = "acp-demo-jobs"
        labels = {"app.kubernetes.io/managed-by": "acp-autodemo", "acp.autodemo/demo-id": "jobs"}
        items = [dict(kind="Application", metadata=dict(name=name, labels=labels), status=dict(state="Empty"))]
        checks = {"verify-" + k: dict(status="PASS") for k in ("storage", "network", "hpa")}
        def report():
            return health_report(items, ["jobs"], dict(status="PASS", applications=[name]), checks, "success")
        self.assertEqual(report()["acceptance"], "BLOCKED")
        with patch("batches.snapshot", return_value={"jobs": "READY"}):
            self.assertEqual(report()["acceptance"], "PASS")
            items.clear()
            self.assertEqual(report()["acceptance"], "BLOCKED")
            self.assertEqual(report()["lastRecordedStatus"], "PASS")

    def test_suspended_cron_and_old_gateway_generation(self):
        condition = dict(type="Programmed", status="True", observedGeneration=1)
        gateway = dict(kind="Gateway", metadata=dict(name="acp-demo-gateway", generation=2),
                       status=dict(conditions=[condition]))
        cron = dict(kind="CronJob", metadata=dict(name="acp-demo-cron"),
                    spec=dict(suspend=True), status=dict(lastSuccessfulTime="2026-01-01T00:00:00Z"))
        def statuses():
            data = snapshot([cron, gateway])
            return data["cron"], data["gateway"]
        self.assertEqual(statuses(), ("WAITING", "WAITING"))
        condition["observedGeneration"] = 2
        cron["spec"]["suspend"] = False
        self.assertEqual(statuses(), ("READY", "READY"))
