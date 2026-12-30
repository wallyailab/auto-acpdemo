import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

CLI = Path(__file__).resolve().parent
REF = CLI.parents[1] / "references"


class DemoSelectionTest(unittest.TestCase):
    def plan(self, *names):
        lines = (REF / "demo-selection.md").read_text().splitlines()
        if names:
            for i, line in enumerate(lines):
                if line.startswith(("| 0 |", "| 1 |")):
                    lines[i] = "| " + str(int(line.split("|")[3].strip() in names)) + line[3:]
        with tempfile.TemporaryDirectory() as tmp:
            selection = Path(tmp) / "selection.md"
            output = Path(tmp) / "plan.json"
            selection.write_text("\n".join(lines))
            subprocess.run([sys.executable, str(CLI / "demo-plan.py"),
                            "--catalog", str(REF / "demo-catalog.yaml"),
                            "--selection", str(selection), "--output", str(output)],
                           stdout=subprocess.DEVNULL, check=True)
            plan = json.loads(output.read_text())
            self.assertEqual(plan["executionStatus"], "READY")
            return plan

    def test_app_only(self):
        plan = self.plan("应用部署")
        self.assertEqual([row["key"] for row in plan["selected"]], ["app-deploy"])
        self.assertTrue({"Deployment", "ConfigMap", "Secret", "PVC"} <= set(plan["selected"][0]["includes"]))
        self.assertEqual(plan["containerDemoIds"], ["web-basic", "config-secret", "stateful-storage", "hpa", "jobs"])
        self.assertNotIn("ctyun-ip-reservation", plan["dependencySet"])

    def test_exposure(self):
        plan = self.plan("服务暴露")
        self.assertTrue(plan["selected"][-1]["autoSelected"])
        self.assertEqual(plan["containerDemoIds"], self.plan()["containerDemoIds"])

    def test_all(self):
        plan = self.plan("应用部署", "服务暴露", "安全与可观测性", "发布与回滚")
        self.assertEqual(len(set(plan["containerDemoIds"])), 9)
        self.assertEqual(len(plan["containerDemoIds"]), 9)

    def test_default_gates(self):
        plan = self.plan()
        self.assertEqual(plan["deploymentStatus"], "NOT_RUN")
        self.assertEqual(plan["scenarioOverrides"]["demoModules"], ["container","devops","servicemesh"])
        self.assertTrue({"verify-storage","verify-network","verify-hpa","verify-live-commit"} <= set(plan["requiredChecks"]))
        self.assertTrue({"acp-storage-operator", "topolvm-operator", "metrics-server", "metallb-operator", "metallb", "envoy-gateway-operator"} <= set(plan["dependencySet"]))
        self.assertNotIn("verify-network", self.plan("应用部署")["requiredChecks"])

    def test_mesh(self):
        plan = self.plan("网格流量治理")
        self.assertEqual(plan["scenarioOverrides"]["demoModules"], ["servicemesh"])
        self.assertEqual(plan["namespace"], "acp-mesh")
        self.assertEqual(plan["containerDemoIds"], [])
        self.assertIn("mesh-routing", plan["requiredChecks"])

    def test_java_board(self):
        plan = self.plan('Java 发布看板')
        self.assertEqual(plan['modules'], ['devops'])
        self.assertEqual(plan['namespace'], 'acp-java')
        self.assertEqual(plan['containerDemoIds'], [])
        self.assertEqual(plan['selected'][0]['execution']['workflow'], 'java-board')
        self.assertEqual(plan['scenarioOverrides']['demoModules'],['devops'])
        self.assertEqual(self.plan('应用部署')['scenarioOverrides']['demoModules'],['container'])
        self.assertEqual(set(plan['fullChecks']),{'verify-webhook','verify-schedule','verify-hub'})
        self.assertNotIn('verify-hub',plan['requiredChecks'])
        self.assertIn('verify-live-commit',plan['requiredChecks'])

    def test_java_and_container(self):
        plan = self.plan('服务暴露','Java 发布看板')
        self.assertEqual(plan['modules'], ['container','devops'])
        self.assertIn('verify-network',plan['requiredChecks'])
        self.assertIn('verify-quality-gate',plan['requiredChecks'])
        self.assertEqual(plan['moduleNamespaces']['devops'], 'acp-java')
        self.assertEqual(plan['scenarioOverrides']['demoModules'], ['container','devops'])
