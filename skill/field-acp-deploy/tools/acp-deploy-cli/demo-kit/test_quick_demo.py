"""Run the default orchestration against synthetic platform and SSH responses."""

import json
import os
from pathlib import Path
import subprocess
import shutil
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch
import quick_demo as q


class DemoFlow(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.run = "demo-test"
        job = self.root / "global-orchestrator/jobs" / self.run
        job.mkdir(parents=True)
        self.out = self.root / "submissions" / self.run
        self.nodes = [f"192.0.2.{i}" for i in range(1, 6)]
        rows = [
            dict(
                instanceName="global-worker-" + str(i) if i else "global-master-01",
                privateIP=ip,
            )
            for i, ip in enumerate(self.nodes)
        ]
        for filename, obj in {
            "job-state.json": dict(status="success"),
            "spec.yaml": dict(
                acpVersion="4.4.2", scenario=dict(key="quick-create-democluster")
            ),
            "instances-state.json": dict(instances=rows),
            "global-values-demo-test.yaml": {
                "global": {"admin": dict(username="test", password="fixture")}
            },
        }.items():
            (job / filename).write_text(json.dumps(obj))
        self.plan = q.generate(self.root, self.nodes[0], self.nodes[1:])
        self.calls = []
        self.vip = "192.0.2.10"

    def simulate(self, fail=False, healthy=True):
        def remote(args, **kwargs):
            cmd = args[-1]
            if "kubectl -n acp-demo-workloads wait" in cmd:
                self.assertNotIn("&&", cmd)
                self.assertGreater(kwargs["timeout"], 370)
            if cmd.startswith("kubectl get nodes"):
                return "\n".join(self.nodes)
            if cmd.startswith("kubectl get project."):
                return '{"spec":{"clusters":[{"name":"global"}]}}'
            if cmd.startswith("kubectl get namespace"):
                return '{"metadata":{"labels":{"cpaas.io/project":"acp-demo-project"}}}'
            if cmd.startswith("set -e; kubectl -n acp-storage"):
                from container.storage import PACKAGES
                from package_guard import expected_version
                def csv(n):
                    return n + "." + expected_version(n)
                ops = [dict(name=k, phase="Ready", subscription=dict(installedCSV=csv(v))) for k,v in PACKAGES.items()]
                nodes = [dict(name=n, phase="Ready", volumeGroup="vg", devices=[dict(name="/dev/vdb", state="Online")]) for n in self.nodes[1:]]
                status = dict(phase="Ready", operand=dict(ready=True), topolvm=dict(deviceClasses=[dict(nodes=nodes)]))
                return "\n".join([csv("acp-storage-operator"), csv("topolvm-operator"),
                    json.dumps(dict(status=dict(phase="Ready", operators=ops))), json.dumps(dict(status=status))])
            if cmd.startswith("set -e; types="):
                return '{"items":[]}'
            return ""

        job_verified = threading.Event()
        def invoke(*args, **kwargs):
            if "apply" in args:
                self.assertEqual(prep.call_count, 5)
            if "verify" in args and args[-1] == "jobs":
                job_verified.set()
            self.calls.append(args)
            if args[-1] == "deploy":
                gate = Path(kwargs["env"]["ACP_DEMO_IMAGE_GATE"])
                self.assertTrue(job_verified.is_set(), "基础应用必须先验收")
                self.assertTrue(gate.exists())
                (self.out / "dependencies").mkdir()
                (self.out / "dependencies/reservation.json").write_text(
                    json.dumps({"ip": self.vip})
                )
            if fail and args[-1] == "deploy":
                raise subprocess.CalledProcessError(1, "verify-network")

        with (
            patch.object(q, "CLI", self.root),
            patch.object(q, "transport"),
            patch("batches.health_report", return_value={"acceptance": "PASS" if healthy else "BLOCKED"}),
            patch.object(q, "prepare") as prep,
            patch.object(q, "preflight"),
            patch("demo_resources.ensure"),
            patch.object(q, "invoke", invoke),
            patch.object(q.sp, "check_output", remote),
            patch.dict(os.environ, CTYUN_RELAY_AK="fixture", CTYUN_RELAY_SK="fixture"),
            patch.object(
                sys, "argv", ["quick_demo", "deploy", "--run-id", self.run, "--yes"]
            ),
        ):
            for f in ["plan.yaml", "env.yaml"]:
                shutil.copyfile(self.root / f, self.root / (f + ".fixture"))

            def generate(dest, *args):
                for f in ["plan.yaml", "env.yaml"]:
                    (dest / f).write_bytes((self.root / (f + ".fixture")).read_bytes())
                return self.plan

            with patch.object(q, "generate", generate):
                q.main()
                self.assertEqual([c.args for c in prep.call_args_list], [([ip], q.WEB) for ip in self.nodes])

    def test_failed_snapshot_blocks_delivery(self):
        with self.assertRaisesRegex((ValueError, RuntimeError, SystemExit), "实时验收"):
            self.simulate(healthy=False)
        self.assertEqual(q.load(self.out / "acceptance.json")["status"], "BLOCKED")

    def test_all_default_apps_and_url(self):
        self.simulate()
        result = q.load(self.out / "acceptance.json")
        self.assertEqual(
            (result["status"], result["url"]), ("PASS", "http://192.0.2.10/")
        )
        self.assertEqual([call[-1] for call in self.calls if "apply" in call], ["web-basic", "config-secret", "jobs"])
        self.assertTrue(any("verify-applications" in call for call in self.calls))
        self.assertEqual(len(result["applications"]), 5)
        self.assertEqual(q.load(self.out / "stage-timings.json")["jobs"]["status"], "PASS")
        self.assertEqual(
            q.load(self.out / "env.yaml")["acp"]["namespace"], self.plan["namespace"]
        )

    def test_unreachable_gateway_blocks_delivery(self):
        with self.assertRaises(subprocess.CalledProcessError):
            self.simulate(True)
        self.assertEqual(q.load(self.out / "acceptance.json")["status"], "BLOCKED")

    def test_managed_demo_before_job_success(self):
        path = self.root / "global-orchestrator/jobs" / self.run / "job-state.json"
        path.write_text(json.dumps({"status": "running", "stages": {
            "deploy-global": {"status":"success"}, "collect-summary": {"status":"success"},
            "deploy-demo": {"status":"running"}}}))
        self.simulate()
        self.assertEqual(q.load(self.out / "acceptance.json")["status"], "PASS")

    def test_contract_ignores_addresses_and_inventory_order(self):
        def sample(prefix):
            rows = q.ordered_instances([
                dict(instanceName="global-worker-%02d" % i if i else "global-master-01",
                     privateIP=f"{prefix}.{i+1}", instanceID=prefix+str(i))
                for i in (4, 3, 1, 0, 2)])
            env = q.config(self.plan, rows[0]["privateIP"], [r["privateIP"] for r in rows[1:]])
            self.assertEqual(env["exposure"]["node_address"], prefix + ".2")
            return q.deployment_contract("4.4.2", self.plan, env, rows)
        self.assertEqual(sample("192.0.2"), sample("198.51.100"))

    def test_changed_content_blocks_before_application(self):
        env = q.load(self.root / "env.yaml")
        env["defaults"]["storage_size"] = "2Gi"
        with self.assertRaisesRegex(ValueError, "environment"):
            q.deployment_contract("4.4.2", self.plan, env, [])

    def test_stop_after_failed_dependency(self):
        from demo_checks import ordered_checks
        groups = q.stages(self.plan)
        calls = []
        report = {"checks": {}}
        def run(key):
            calls.append(key)
            report["checks"][key] = {"status": "BLOCKED" if key == "verify-hpa" else "PASS"}
        ordered_checks(groups, run, report)
        self.assertEqual(calls, ["verify-storage", "verify-hpa"])

    def test_vip_and_inventory_order_do_not_change_contract(self):
        self.simulate()
        expected = q.load(self.out / "deployment-contract.json")
        self.out = self.root / "submissions" / "demo-second"
        self.run = "demo-second"
        job = self.root / "global-orchestrator/jobs"
        shutil.copytree(job / "demo-test", job / self.run)
        folder = job / self.run
        (folder / "global-values-demo-test.yaml").rename(folder / "global-values-demo-second.yaml")
        path = folder / "instances-state.json"
        rows = q.load(path)["instances"]
        path.write_text(json.dumps({"instances": rows[::-1]}))
        self.vip = "192.0.2.11"
        self.simulate()
        self.assertEqual(q.load(self.out / "deployment-contract.json"), expected)
        self.assertEqual(q.load(self.out / "acceptance.json")["url"], "http://192.0.2.11/")
