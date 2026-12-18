import os
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import scenario_workflow as flow


class DemoHooks(unittest.TestCase):
    def test_allocation_and_order(self):
        for enabled, fail in [(True, False), (False, False), (True, True)]:
            with self.subTest(enabled=enabled), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                (root / ".configured").touch()
                run = "demo-20261215-120000-abcd"
                spec = flow.validate_spec({"workflowKind": "scenario-workflow", "acpVersion": "4.4.2"}, run)
                job = root / "global-orchestrator/jobs" / run
                job.mkdir(parents=True)
                folder = root / "submissions" / run
                folder.mkdir(parents=True)
                (root / "series/4.4").mkdir(parents=True)
                (root / "series/4.4/demo.yaml").touch()
                if enabled:
                    (folder / "default-demo.enabled").touch()
                calls = []

                def command(cmd, **kw):
                    if "deploy" in cmd:
                        calls.append("deploy-demo")
                        state = json.loads((job / "job-state.json").read_text())
                        self.assertEqual(state["status"], "running")
                        self.assertEqual(state["stages"]["deploy-global"]["status"], "success")
                        self.assertEqual(state["stages"]["deploy-demo"]["status"], "running")
                        self.assertNotIn("--background", cmd)
                        if fail:
                            return 1
                        (folder / "acceptance.json").write_text(json.dumps(dict(
                            status="PASS", run=run, url="http://192.0.2.10/")))
                        return 0
                    action = cmd[-1]
                    calls.append(action)
                    return 0

                with patch.dict(os.environ, CTYUN_RELAY_AK="fixture", CTYUN_RELAY_SK="fixture"), \
                     patch.object(sys, "path", [str(flow.ACP_DIR / "demo-kit"), *sys.path]), \
                     patch.object(flow, "ACP_DIR", root), \
                     patch.object(flow, "resolve_path", return_value=Path(__file__)), \
                     patch.object(flow, "create_group", return_value=(0, root / "fixture")), \
                     patch.object(flow, "instances_for_groups", return_value=[dict(privateIP=f"192.0.2.{i}") for i in range(1,6)]), \
                     patch.object(flow.subprocess, "check_output", return_value="ubuntu 22.04 5.15.0-56-generic x86_64"), \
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
                    self.assertEqual(calls[4:-1], ["prefetch", "--yes"])
                    self.assertEqual(calls[-1], "deploy-demo")
                    self.assertEqual(state["stages"]["deploy-demo"]["status"], "success")
                else:
                    self.assertEqual(calls, ["plan-only", "--yes"])

    def test_reject_image_overrides_before_orders(self):
        spec = flow.validate_spec({"workflowKind": "scenario-workflow", "acpVersion": "4.4.2"}, "demo-test")
        flow.validate_default_demo(spec)
        cloud = spec["cloudInstances"]
        cloud["images"] = {"acpNodes": {"imageName": "unexpected"}}
        with self.assertRaisesRegex(ValueError, "镜像"):
            flow.validate_default_demo(spec)
        del cloud["images"]
        cloud["image"]["imageID"] = "override"
        with self.assertRaisesRegex(ValueError, "镜像"):
            flow.validate_default_demo(spec)
