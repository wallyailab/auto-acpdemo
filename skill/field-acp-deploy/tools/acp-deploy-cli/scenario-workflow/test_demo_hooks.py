import os
import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch
import scenario_workflow as flow


class DemoHooks(unittest.TestCase):
    def test_allocation_and_overlap(self):
        for enabled, fail, combined in [(True, False, False), (False, False, False), (True, True, False), (True, True, True)]:
            with self.subTest(enabled=enabled), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                (root / ".configured").touch()
                run = "demo-20261215-120000-abcd"
                spec = flow.validate_spec({"workflowKind": "scenario-workflow", "acpVersion": "4.4.2"}, run)
                if combined:
                    spec["demoModules"] = ["container","devops"]
                job = root / "global-orchestrator/jobs" / run
                job.mkdir(parents=True)
                folder = root / "submissions" / run
                folder.mkdir(parents=True)
                (root / "series/4.4").mkdir(parents=True)
                (root / "series/4.4/demo.yaml").touch()
                if enabled:
                    (folder / "default-demo.enabled").touch()
                calls = []
                gate = threading.Barrier(2, timeout=3)

                def command(cmd, **kw):
                    if "deploy" in cmd:
                        calls.append("deploy-demo")
                        state = json.loads((job / "job-state.json").read_text())
                        self.assertEqual(state["status"], "running")
                        self.assertEqual(state["stages"]["deploy-global"]["status"], "success")
                        self.assertEqual(state["stages"]["deploy-demo"]["status"], "running")
                        self.assertNotIn("--background", cmd)
                        self.assertEqual("devops/demo.py" in cmd[2],combined)
                        if combined:
                            report=dict(status="PASS",run=run,steps={"devops.delivery":{"url":"http://192.0.2.1:30085/"}})
                            (folder / "module-status.json").write_text(json.dumps(report))
                        if fail:
                            return 1
                        (folder / "acceptance.json").write_text(json.dumps(dict(
                            status="PASS", run=run, url="http://192.0.2.10/")))
                        return 0
                    action = cmd[-1]
                    if action == "--yes": self.assertIn("--resume",cmd)
                    calls.append(action)
                    if enabled and action in ("--yes", "prefetch"):
                        gate.wait()
                    return 0

                with patch.dict(os.environ, CTYUN_RELAY_AK="fixture", CTYUN_RELAY_SK="fixture"), \
                     patch.object(sys, "path", [str(flow.ACP_DIR / "demo-kit"), *sys.path]), \
                     patch.object(flow, "ACP_DIR", root), \
                     patch.object(flow, "resolve_path", return_value=Path(__file__)), \
                     patch.object(flow, "create_group", return_value=(0, root / "fixture")), \
                     patch.object(flow, "instances_for_groups", return_value=[{}]*5), \
                     patch.object(flow, "render_global_values", return_value=root / "global.yaml"), \
                     patch.object(flow, "run_command", side_effect=command):
                    if fail:
                        with self.assertRaisesRegex(RuntimeError, "Demo"):
                            flow.execute(spec, job)
                        state = json.loads((job / "job-state.json").read_text())
                        self.assertEqual(state["stages"]["deploy-demo"]["status"], "failed")
                        fail = False
                        flow.execute(spec, job, resume=True)
                        self.assertEqual(calls.pop(), "deploy-demo")
                    else:
                        flow.execute(spec, job)
                    state = json.loads((job / "job-state.json").read_text())
                    self.assertEqual(state["status"], "success")
                if enabled:
                    self.assertEqual(calls[:4], ["reserve", "allocate", "reserve", "plan-only"])
                    self.assertCountEqual(calls[4:-1], ["prefetch", "--yes"])
                    self.assertEqual(calls[-1], "deploy-demo")
                    self.assertEqual(state["stages"]["deploy-demo"]["status"], "success")
                else:
                    self.assertEqual(calls, ["plan-only", "--yes"])
