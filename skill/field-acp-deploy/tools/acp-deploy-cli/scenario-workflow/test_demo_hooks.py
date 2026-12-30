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
    def test_logging_overlap(self):
        self.exercise_version("4.4.2", logging=True)

    def test_full_logging_overlap(self):
        self.exercise_version("4.4.1", logging="install")
        self.exercise_version("4.4.2", logging="install")

    def test_allocation_and_overlap(self):
        for version in ("4.4.1","4.4.2","4.5.1"):
            self.exercise_version(version)

    def test_452_trial_is_task_scoped(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(flow, "ACP_DIR", Path(tmp)):
            marker = Path(tmp) / "submissions" / "run-a" / "logging-ck452.trial"
            marker.parent.mkdir(parents=True)
            marker.write_text("run-a")
            for action in ("prefetch", "push", "install"):
                self.assertIn("--trial-ck452", flow.logging_command("run-a", action))
                self.assertNotIn("--trial-ck452", flow.logging_command("run-b", action))
            marker.write_text("run-b")
            with self.assertRaisesRegex(ValueError, "不符"):
                flow.logging_command("run-a", "install")

    def test_install_hold(self):
        self.exercise_version("4.4.2", logging="hold")

    def test_default_logging(self):
        from acp_deploy_common.scenario_policy import default_logging
        from unittest.mock import patch
        with patch.object(Path, "is_file", return_value=False):
            self.assertFalse(default_logging("4.4.2", ["container"]))
        with patch.object(Path, "is_file", return_value=True):
            self.assertFalse(default_logging("4.5.2", ["container"]))
            self.assertTrue(default_logging("4.4.2", ["container"]))

    def test_bundled_logging(self):
        from unittest.mock import patch
        original = Path.is_file
        with patch.object(Path, "is_file", lambda p: p.name == "alauda-log-quickstart-v4.4.0.tgz" or original(p)):
            self.check_bundled_versions()

    def check_bundled_versions(self):
        for version in ("4.4.1", "4.4.2", "4.5.1"):
            self.exercise_version(version, logging="default")

    def test_saved_scope_and_overrides(self):
        raw = dict(workflowKind="scenario-workflow", acpVersion="4.4.2")
        run = "demo-20261215-120000-abcd"
        self.assertNotIn("loggingDeploy", flow.validate_spec(raw, run, submitted=True))
        for inputs in (dict(loggingDeploy=False), dict(loggingPackages=True), dict(demoModules=["devops"])):
            spec = flow.validate_spec(dict(raw, inputs=inputs), run)
            self.assertFalse(spec.get("loggingDeploy"))
            self.assertEqual(bool(spec.get("loggingPackages")), bool(inputs.get("loggingPackages")))
        with self.assertRaises(ValueError):
            flow.validate_spec(dict(raw, loggingDeploy="false"), run)
        with self.assertRaises(ValueError):
            flow.validate_spec(dict(raw, acpVersion="4.5.0", loggingDeploy=True), run)

    def exercise_version(self,version,logging=False):
        requested = logging
        series=version.rsplit(".",1)[0]
        for enabled, fail, combined in [(True,False,"java"), (True,False,True), (True, False, False), (False, False, False), (True, True, False), (True, True, True)]:
            java_only=combined=="java"
            with self.subTest(enabled=enabled,combined=combined,version=version,fail=fail), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                (root / ".configured").touch()
                run = "demo-20261215-120000-abcd"
                raw = dict(workflowKind="scenario-workflow", acpVersion=version)
                if java_only:
                    raw["demoModules"] = ["devops"]
                elif not combined:
                    raw["demoModules"] = ["container"]
                logging = requested
                if requested == "hold":
                    if not enabled or fail or combined is not True:
                        continue
                    logging = True
                    raw["loggingDeploy"] = True
                elif requested == "default":
                    logging = "install" if not java_only else False
                elif requested == "install":
                    raw["loggingDeploy"] = True
                elif requested:
                    raw["loggingPackages"] = True
                else:
                    raw["loggingDeploy"] = False
                spec = flow.validate_spec(raw, run)
                self.assertEqual(bool(spec.get("loggingPackages")), bool(logging))
                self.assertEqual(bool(spec.get("loggingDeploy")), logging == "install" or requested == "hold")
                self.assertEqual(flow.validate_spec(spec, run, submitted=True), spec)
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
                prefetch = threading.Barrier(2, timeout=3)
                push = threading.Barrier(2, timeout=3)
                log_actions = []
                expected_attempts = 2 if fail else 1

                mesh_gate = threading.Barrier(2, timeout=4)
                def command(cmd, **kw):
                    if cmd[2].endswith("/servicemesh/demo.py"):
                        self.assertIn("servicemesh", spec["demoModules"])
                        self.assertEqual(cmd[3:], ["deploy", run])
                        mesh_gate.wait()
                        (folder / "mesh-acceptance.json").write_text(json.dumps(
                            dict(run=run, status="PASS", namespace="acp-mesh")))
                        return 0
                    if cmd[2].endswith("/logging/quickstart.py"):
                        self.assertEqual(logging, "install")
                        self.assertEqual(cmd[3:], ["install", "--run-id", run, "--job-access", "--yes"])
                        log_actions.append("install")
                        push.wait()
                        (folder / "logging-acceptance.json").write_text(json.dumps(dict(run=run, status="PASS")))
                        return 0
                    if cmd[2].endswith("/logging/packages.py"):
                        self.assertTrue(enabled and logging)
                        self.assertEqual(cmd[4:], ["--run-id", run, "--yes"])
                        log_actions.append(cmd[3])
                        if cmd[3] == "prefetch":
                            prefetch.wait()
                        else:
                            self.assertEqual(cmd[3], "push")
                            push.wait()
                        return 0
                    if "deploy" in cmd:
                        if "servicemesh" in spec["demoModules"]:
                            mesh_gate.wait()
                        if logging:
                            push.wait()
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
                    if enabled and logging and action == "--yes":
                        prefetch.wait()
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
                    if requested == "hold":
                        (folder / "logging-install.hold").touch()
                        with self.assertRaisesRegex(RuntimeError, "暂停"):
                            flow.execute(spec, job)
                        self.assertEqual(log_actions, ["prefetch", "push"])
                        self.assertFalse((folder / "logging-acceptance.json").exists())
                        continue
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
                if logging and enabled:
                    self.assertEqual(log_actions[0], "prefetch")
                    self.assertEqual(log_actions[1:], ["install" if logging == "install" else "push"] * expected_attempts)
                    if logging == "install":
                        self.assertEqual(state["stages"]["deploy-demo"]["result"]["logging"], "PASS")
                else:
                    self.assertEqual(log_actions, [])
                if java_only:
                    self.assertEqual(calls,["plan-only","--yes","deploy-demo"])
                elif enabled:
                    self.assertEqual(calls[:4], ["reserve", "allocate", "reserve", "plan-only"])
                    self.assertCountEqual(calls[4:-1], ["prefetch", "--yes"])
                    self.assertEqual(calls[-1], "deploy-demo")
                    self.assertEqual(state["stages"]["deploy-demo"]["status"], "success")
                else:
                    self.assertEqual(calls, ["plan-only", "--yes"])
