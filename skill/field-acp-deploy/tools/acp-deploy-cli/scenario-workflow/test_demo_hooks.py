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
        for version in ("4.4.1","4.4.2","4.5.1"):
            self.exercise_version(version)

    def exercise_version(self,version):
        series=version.rsplit(".",1)[0]
        for enabled, fail, combined in [(True,False,"java"), (True,False,True), (True, False, False), (False, False, False), (True, True, False), (True, True, True)]:
            java_only=combined=="java"
            with self.subTest(enabled=enabled,combined=combined,version=version,fail=fail), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                (root / ".configured").touch()
                run = "demo-20261215-120000-abcd"
                spec = flow.validate_spec({"workflowKind": "scenario-workflow", "acpVersion": version}, run)
                if java_only:
                    spec["demoModules"]=["devops"]
                if not combined:
                    spec["demoModules"] = ["container"]
                job = root / "global-orchestrator/jobs" / run
                job.mkdir(parents=True)
                folder = root / "submissions" / run
                folder.mkdir(parents=True)
                (root / f"series/{series}").mkdir(parents=True)
                (root / f"series/{series}/demo.yaml").touch()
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
                        self.assertEqual("devops/demo.py" in cmd[2],bool(combined))
                        self.assertEqual("--devops-only" in cmd,java_only)
                        if combined:
                            report=dict(status="PASS",run=run,steps={"devops.delivery":{"url":"http://192.0.2.1:30085/"}})
                            (folder / "module-status.json").write_text(json.dumps(report))
                        if fail:
                            return 1
                        (folder / ("java-acceptance.json" if java_only else "acceptance.json")).write_text(json.dumps(dict(
                            status="PASS", run=run, url="http://192.0.2.10/")))
                        return 0
                    action = cmd[-1]
                    if action == "--yes": self.assertEqual("--resume" in cmd,series=="4.4")
                    calls.append(action)
                    if enabled and not java_only and action in ("--yes", "prefetch"):
                        gate.wait()
                    return 0

                with patch.dict(os.environ, CTYUN_RELAY_AK="fixture", CTYUN_RELAY_SK="fixture"), \
                     patch.object(sys, "path", [str(flow.ACP_DIR / "demo-kit"), *sys.path]), \
                     patch.object(flow, "ACP_DIR", root), \
                     patch.object(flow, "resolve_path", return_value=Path(__file__)), \
                     patch.object(flow, "create_group", return_value=(0, root / "fixture")), \
                     patch.object(flow, "instances_for_groups", return_value=[{}]*(6 if series=="4.5" else 5)), \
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
                if java_only:
                    self.assertEqual(calls,["plan-only","--yes","deploy-demo"])
                elif enabled:
                    self.assertEqual(calls[:4], ["reserve", "allocate", "reserve", "plan-only"])
                    self.assertCountEqual(calls[4:-1], ["prefetch", "--yes"])
                    self.assertEqual(calls[-1], "deploy-demo")
                    self.assertEqual(state["stages"]["deploy-demo"]["status"], "success")
                else:
                    self.assertEqual(calls, ["plan-only", "--yes"])
