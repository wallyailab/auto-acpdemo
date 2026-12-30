from __future__ import annotations

import importlib.util
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock


MODULE_PATH = Path(__file__).with_name("deployment_job_manager.py")
SPEC = importlib.util.spec_from_file_location("deployment_job_manager", MODULE_PATH)
assert SPEC and SPEC.loader
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


class DeploymentJobManagerTest(unittest.TestCase):
    def test_default_demo_submission(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "spec.yaml"
            for version, count in [("4.4.1", 5), ("4.4.2", 5), ("4.5.0", 6), ("4.5.1", 6), ("4.5.2", 6)]:
                path.write_text(f"workflowKind: scenario-workflow\nacpVersion: {version}\n")
                spec, _, identity = MODULE.inspect_scenario_spec(path, "demo-20261215-120000-abcd")
                self.assertEqual(identity, "scenario:quick-create-democluster")
                self.assertEqual(bool(spec.get("loggingDeploy")), version in ("4.4.1","4.4.2","4.5.1") and (Path(MODULE.ACP_DIR) / "demo-kit/logging/alauda-log-quickstart-v4.4.0.tgz").is_file())
                self.assertEqual(bool(spec.get("loggingPackages")), version in ("4.4.1","4.4.2","4.5.1") and (Path(MODULE.ACP_DIR) / "demo-kit/logging/alauda-log-quickstart-v4.4.0.tgz").is_file())
                image = spec["cloudInstances"]["image"]
                self.assertEqual(image["imageName"], "Kylin-Server_V11-x86_64")
                self.assertFalse(image.get("imageID"))
                self.assertEqual(sum(g["count"] for g in spec["cloudInstances"]["groups"]), count)
                self.assertEqual(MODULE.check_quota(spec)["maxDiskGiB"], 600)

    def test_missing_manifest_stops_before_job_creation(self):
        from types import SimpleNamespace
        args = SimpleNamespace(yes=True, run_id="quick-20261215-091010-abcd", spec="spec.yaml")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with mock.patch.object(MODULE, "JOBS_DIR", root), \
                 mock.patch.object(MODULE, "scenario_spec_path_from_arg", return_value=root/"spec.yaml"), \
                 mock.patch.object(MODULE, "inspect_scenario_spec", return_value=({"acpVersion":"4.4.999"}, "hash", "id")), \
                 mock.patch.object(MODULE, "start_scenario_worker") as worker:
                with self.assertRaisesRegex(FileNotFoundError, "4.4.999"):
                    MODULE.create_scenario_job(args)
                worker.assert_not_called()
                self.assertEqual(list(root.iterdir()), [])

    def test_run_id_validation(self):
        self.assertEqual(MODULE.valid_run_id("quick-20261110-201039-2733"), "quick-20261110-201039-2733")
        with self.assertRaises(ValueError):
            MODULE.valid_run_id("not-a-run-id")

    def test_inspect_values_requires_global(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "values.yaml"
            path.write_text("cluster:\n  name: workload\n  type: workload\ninstallerHost:\n  ip: 10.0.0.1\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                MODULE.inspect_values(path)

    def test_scenario_spec_path_accepts_run_specific_generated_name(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "spec-global-ha-20261118-222733-5f2c.yaml"
            path.write_text("workflowKind: scenario-workflow\n", encoding="utf-8")
            with mock.patch.object(MODULE, "input_path_from_arg", return_value=path):
                self.assertEqual(MODULE.scenario_spec_path_from_arg(str(path)), path)

    def test_inspect_scenario_spec_validates_before_job_creation(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "spec.yaml"
            path.write_text(
                "workflowKind: scenario-workflow\n"
                "scenario:\n  key: global-ha-environment\n"
                "cloudInstances:\n  groups: []\n",
                encoding="utf-8",
            )
            with self.assertRaisesRegex(ValueError, "完整 acpVersion"):
                MODULE.inspect_scenario_spec(path, "ha-20261118-120000-abcd")

    def test_quick_acp_phase_order_runs_instances_and_workload_without_havip(self):
        spec = {
            "scenarioKey": "quick-create-acp",
            "global": {"vip": {"provider": "node-ip"}},
            "workload": {
                "enabled": True,
                "apiServer": {"ha": {"provider": "node-ip"}},
            },
        }
        phases = MODULE.scenario_phase_order(spec)
        for phase in ("create-global-instances", "create-workload-instances", "deploy-global", "render-workload-values", "create-workload-cluster"):
            self.assertIn(phase, phases)
        for phase in ("create-global-havip", "bind-global-havip", "create-workload-havip", "bind-workload-havip"):
            self.assertNotIn(phase, phases)

    def test_inspect_haproxy_scenario_spec_rejects_custom_install_command(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "spec-haproxy.yaml"
            path.write_text(
                "workflowKind: scenario-workflow\n"
                "scenarioKey: global-ha-haproxy\n"
                "acpVersion: 4.4.1\n"
                "cloudInstances:\n"
                "  groups:\n"
                "    - key: haproxy\n"
                "    - key: global-control-plane\n"
                "global:\n"
                "  controlPlanes:\n"
                "    fromInstanceGroup: global-control-plane\n"
                "haproxy:\n"
                "  enabled: true\n"
                "  instanceGroup: haproxy\n"
                "  install:\n"
                "    command: 'apt-get install -y haproxy; touch /tmp/pwned'\n"
                "workload:\n"
                "  enabled: false\n",
                encoding="utf-8",
            )
            with self.assertRaisesRegex(ValueError, "禁止自定义 Shell"):
                MODULE.inspect_scenario_spec(path, "haproxy-20261118-120000-abcd")

    def test_inspect_haproxy_scenario_spec_accepts_proxy_without_havip_provider(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "spec-haproxy.yaml"
            path.write_text(
                "workflowKind: scenario-workflow\n"
                "scenarioKey: global-ha-haproxy\n"
                "acpVersion: 4.4.1\n"
                "runId: haproxy-20261118-120000-abcd\n"
                "cloudInstances:\n"
                "  groups:\n"
                "    - key: haproxy\n"
                "      role: load-balancer\n"
                "    - key: global-control-plane\n"
                "      role: global-control-plane\n"
                "global:\n"
                "  controlPlanes:\n"
                "    fromInstanceGroup: global-control-plane\n"
                "  vip:\n"
                "    externalProxy: true\n"
                "haproxy:\n"
                "  enabled: true\n"
                "  instanceGroup: haproxy\n"
                "workload:\n"
                "  enabled: false\n",
                encoding="utf-8",
            )
            spec, _, identity = MODULE.inspect_scenario_spec(path, "haproxy-20261118-120000-abcd")
            self.assertEqual(identity, "scenario:global-ha-haproxy")
            self.assertNotIn("create-global-havip", MODULE.scenario_phase_order(spec))
            self.assertIn("install-haproxy", MODULE.scenario_phase_order(spec))

    def test_inspect_scenario_spec_accepts_complete_version_before_job_creation(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "spec.yaml"
            path.write_text(
                "workflowKind: scenario-workflow\n"
                "scenarioKey: global-ha-environment\n"
                "acpVersion: 4.4.1\n"
                "runId: ha-20261118-120000-abcd\n"
                "cloudInstances:\n"
                "  groups:\n"
                "    - key: global-control-plane\n"
                "      role: global-control-plane\n"
                "    - key: workload-control-plane\n"
                "      role: workload-control-plane\n"
                "global:\n"
                "  controlPlanes:\n"
                "    fromInstanceGroup: global-control-plane\n"
                "  vip:\n"
                "    provider: ctyun-havip\n"
                "workload:\n"
                "  enabled: true\n"
                "  controlPlanes:\n"
                "    fromInstanceGroup: workload-control-plane\n"
                "  defaultClusterName: workload-1\n"
                "  apiServer:\n"
                "    ha:\n"
                "      provider: ctyun-havip\n",
                encoding="utf-8",
            )
            spec, digest, identity = MODULE.inspect_scenario_spec(
                path, "ha-20261118-120000-abcd"
            )
            self.assertEqual(spec["acpVersion"], "4.4.1")
            self.assertEqual(len(digest), 64)
            self.assertEqual(identity, "scenario:global-ha-environment")

    def test_inspect_values_returns_hash_and_cluster_identity(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "values.yaml"
            path.write_text("cluster:\n  name: global\n  type: global\ninstallerHost:\n  ip: 10.0.0.1\n", encoding="utf-8")
            values, digest, identity = MODULE.inspect_values(path)
            self.assertEqual(values["cluster"]["name"], "global")
            self.assertEqual(len(digest), 64)
            self.assertEqual(identity, "global:10.0.0.1")

    def test_reconcile_marks_lost_worker_unknown_and_releases_own_locks(self):
        with tempfile.TemporaryDirectory() as directory:
            job_dir = Path(directory)
            state_path = job_dir / "job-state.json"
            run_lock = job_dir / "run.lock"
            cluster_lock = job_dir / "cluster.lock"
            run_lock.write_text(json.dumps({"runId": "quick-20261110-201039-2733"}), encoding="utf-8")
            cluster_lock.write_text(json.dumps({"runId": "quick-20261110-201039-2733"}), encoding="utf-8")
            state = {
                "runId": "quick-20261110-201039-2733",
                "status": "running",
                "worker": {"pid": 999999},
                "locks": {"run": str(run_lock), "cluster": str(cluster_lock)},
            }
            with mock.patch.object(MODULE, "JOBS_DIR", job_dir.parent):
                result = MODULE.reconcile_state(job_dir, state)
            self.assertEqual(result["status"], "unknown")
            self.assertFalse(run_lock.exists())
            self.assertFalse(cluster_lock.exists())
            persisted = json.loads(state_path.read_text(encoding="utf-8"))
            self.assertEqual(persisted["status"], "unknown")

    def test_resume_allows_new_install_global_submission_when_health_is_200(self):
        with tempfile.TemporaryDirectory() as directory:
            values = Path(directory) / "values.yaml"
            values.write_text(
                "cluster:\n  name: global\n  type: global\ninstallerHost:\n  ip: 10.0.0.1\n",
                encoding="utf-8",
            )
            orchestrator_state = Path(directory) / "orchestrator-state.json"
            orchestrator_state.write_text(
                json.dumps({"stages": {
                    "downloadInstaller": {"status": "success"},
                    "installAcCli": {"status": "success"},
                    "initNodes": {"status": "success"},
                    "bootstrapPackages": {"status": "success"},
                    "setupInstaller": {"status": "success"},
                    "installGlobal": {"status": "failed"},
                }}),
                encoding="utf-8",
            )
            platform_state = Path(directory) / "platform-install-state.json"
            platform_state.write_text(json.dumps({"stages": {}}), encoding="utf-8")
            with (
                mock.patch.object(MODULE, "orchestrator_state_path", return_value=orchestrator_state),
                mock.patch.object(MODULE, "platform_install_state_path", return_value=platform_state),
                mock.patch.object(MODULE, "read_installer_health", return_value={"statusCode": 200, "healthy": True}),
            ):
                step, detail = MODULE.resume_step({}, values)

            self.assertEqual(step, "install-global")
            self.assertEqual(detail["installerHealthStatusCode"], 200)
            self.assertEqual(detail["reason"], "resume-install-global-without-previous-post-config")

    def test_existing_post_config_still_requires_explicit_failed_retry(self):
        with tempfile.TemporaryDirectory() as directory:
            values = Path(directory) / "values.yaml"
            values.write_text(
                "cluster:\n  name: global\n  type: global\ninstallerHost:\n  ip: 10.0.0.1\n",
                encoding="utf-8",
            )
            orchestrator_state = Path(directory) / "orchestrator-state.json"
            orchestrator_state.write_text(
                json.dumps({"stages": {
                    "downloadInstaller": {"status": "success"},
                    "installAcCli": {"status": "success"},
                    "initNodes": {"status": "success"},
                    "bootstrapPackages": {"status": "success"},
                    "setupInstaller": {"status": "success"},
                    "installGlobal": {"status": "failed"},
                }}),
                encoding="utf-8",
            )
            platform_state = Path(directory) / "platform-install-state.json"
            platform_state.write_text(
                json.dumps({"stages": {"postConfig": {"status": "success"}}}),
                encoding="utf-8",
            )
            with (
                mock.patch.object(MODULE, "orchestrator_state_path", return_value=orchestrator_state),
                mock.patch.object(MODULE, "platform_install_state_path", return_value=platform_state),
                mock.patch.object(MODULE, "read_installer_progress", return_value={"status": "Failed"}),
            ):
                with self.assertRaisesRegex(RuntimeError, "已有 /api/config 提交记录"):
                    MODULE.resume_step({}, values)

    def test_controlled_install_global_retry_requires_failed_installer_and_no_post_config(self):
        with tempfile.TemporaryDirectory() as directory:
            values = Path(directory) / "values.yaml"
            values.write_text(
                "cluster:\n  name: global\n  type: global\ninstallerHost:\n  ip: 10.0.0.1\n",
                encoding="utf-8",
            )
            orchestrator_state = Path(directory) / "orchestrator-state.json"
            orchestrator_state.write_text(
                json.dumps({"stages": {
                    "downloadInstaller": {"status": "success"},
                    "installAcCli": {"status": "success"},
                    "initNodes": {"status": "success"},
                    "bootstrapPackages": {"status": "success"},
                    "setupInstaller": {"status": "success"},
                    "installGlobal": {"status": "failed"},
                }}),
                encoding="utf-8",
            )
            platform_state = Path(directory) / "platform-install-state.json"
            platform_state.write_text(json.dumps({"stages": {}}), encoding="utf-8")
            with (
                mock.patch.object(MODULE, "orchestrator_state_path", return_value=orchestrator_state),
                mock.patch.object(MODULE, "platform_install_state_path", return_value=platform_state),
                mock.patch.object(MODULE, "read_installer_health", return_value={"statusCode": 200, "healthy": True}),
            ):
                step, detail = MODULE.resume_step({}, values, retry_install_global=True)

            self.assertEqual(step, "install-global")
            self.assertEqual(detail["installerHealthStatusCode"], 200)
            self.assertEqual(detail["postConfigStatus"], "not-recorded")

    def test_resume_rejects_new_install_global_submission_when_health_is_not_200(self):
        with tempfile.TemporaryDirectory() as directory:
            values = Path(directory) / "values.yaml"
            values.write_text(
                "cluster:\n  name: global\n  type: global\ninstallerHost:\n  ip: 10.0.0.1\n",
                encoding="utf-8",
            )
            orchestrator_state = Path(directory) / "orchestrator-state.json"
            orchestrator_state.write_text(
                json.dumps({"stages": {
                    "downloadInstaller": {"status": "success"},
                    "installAcCli": {"status": "success"},
                    "initNodes": {"status": "success"},
                    "bootstrapPackages": {"status": "success"},
                    "setupInstaller": {"status": "success"},
                    "installGlobal": {"status": "failed"},
                }}),
                encoding="utf-8",
            )
            platform_state = Path(directory) / "platform-install-state.json"
            platform_state.write_text(json.dumps({"stages": {}}), encoding="utf-8")
            with (
                mock.patch.object(MODULE, "orchestrator_state_path", return_value=orchestrator_state),
                mock.patch.object(MODULE, "platform_install_state_path", return_value=platform_state),
                mock.patch.object(MODULE, "read_installer_health", return_value={"statusCode": 503, "healthy": False}),
            ):
                with self.assertRaisesRegex(RuntimeError, "必须先确认 /health 返回 HTTP 200"):
                    MODULE.resume_step({}, values)

    def test_controlled_install_global_retry_rejects_unknown_installer_state(self):
        with tempfile.TemporaryDirectory() as directory:
            values = Path(directory) / "values.yaml"
            values.write_text(
                "cluster:\n  name: global\n  type: global\ninstallerHost:\n  ip: 10.0.0.1\n",
                encoding="utf-8",
            )
            orchestrator_state = Path(directory) / "orchestrator-state.json"
            orchestrator_state.write_text(
                json.dumps({"stages": {
                    "downloadInstaller": {"status": "success"},
                    "installAcCli": {"status": "success"},
                    "initNodes": {"status": "success"},
                    "bootstrapPackages": {"status": "success"},
                    "setupInstaller": {"status": "success"},
                    "installGlobal": {"status": "failed"},
                }}),
                encoding="utf-8",
            )
            platform_state = Path(directory) / "platform-install-state.json"
            platform_state.write_text(json.dumps({"stages": {}}), encoding="utf-8")
            with (
                mock.patch.object(MODULE, "orchestrator_state_path", return_value=orchestrator_state),
                mock.patch.object(MODULE, "platform_install_state_path", return_value=platform_state),
                mock.patch.object(MODULE, "read_installer_health", return_value={"statusCode": 503, "healthy": False}),
            ):
                with self.assertRaisesRegex(RuntimeError, "必须先确认 /health 返回 HTTP 200"):
                    MODULE.resume_step({}, values, retry_install_global=True)

    def test_controlled_install_global_retry_rejects_recorded_post_config(self):
        with tempfile.TemporaryDirectory() as directory:
            values = Path(directory) / "values.yaml"
            values.write_text(
                "cluster:\n  name: global\n  type: global\ninstallerHost:\n  ip: 10.0.0.1\n",
                encoding="utf-8",
            )
            orchestrator_state = Path(directory) / "orchestrator-state.json"
            orchestrator_state.write_text(
                json.dumps({"stages": {
                    "downloadInstaller": {"status": "success"},
                    "installAcCli": {"status": "success"},
                    "initNodes": {"status": "success"},
                    "bootstrapPackages": {"status": "success"},
                    "setupInstaller": {"status": "success"},
                    "installGlobal": {"status": "failed"},
                }}),
                encoding="utf-8",
            )
            platform_state = Path(directory) / "platform-install-state.json"
            platform_state.write_text(
                json.dumps({"stages": {"postConfig": {"status": "success"}}}),
                encoding="utf-8",
            )
            with (
                mock.patch.object(MODULE, "orchestrator_state_path", return_value=orchestrator_state),
                mock.patch.object(MODULE, "platform_install_state_path", return_value=platform_state),
            ):
                with self.assertRaisesRegex(RuntimeError, "已有 /api/config 提交记录"):
                    MODULE.resume_step({}, values, retry_install_global=False)

    def test_recorded_post_config_retry_requires_repaired_values_approval(self):
        with tempfile.TemporaryDirectory() as directory:
            values = Path(directory) / "values.yaml"
            values.write_text(
                "cluster:\n  name: global\n  type: global\ninstallerHost:\n  ip: 10.0.0.1\n",
                encoding="utf-8",
            )
            orchestrator_state = Path(directory) / "orchestrator-state.json"
            orchestrator_state.write_text(
                json.dumps({"stages": {
                    "downloadInstaller": {"status": "success"},
                    "installAcCli": {"status": "success"},
                    "initNodes": {"status": "success"},
                    "bootstrapPackages": {"status": "success"},
                    "setupInstaller": {"status": "success"},
                    "installGlobal": {"status": "failed"},
                }}),
                encoding="utf-8",
            )
            platform_state = Path(directory) / "platform-install-state.json"
            platform_state.write_text(
                json.dumps({"stages": {"postConfig": {"status": "success"}}}),
                encoding="utf-8",
            )
            with (
                mock.patch.object(MODULE, "orchestrator_state_path", return_value=orchestrator_state),
                mock.patch.object(MODULE, "platform_install_state_path", return_value=platform_state),
            ):
                with self.assertRaisesRegex(RuntimeError, "修复后的 values"):
                    MODULE.resume_step({}, values, retry_install_global=True)

    def test_recorded_post_config_retry_accepts_failed_installer_after_repair(self):
        with tempfile.TemporaryDirectory() as directory:
            values = Path(directory) / "values.yaml"
            values.write_text(
                "cluster:\n  name: global\n  type: global\ninstallerHost:\n  ip: 10.0.0.1\n",
                encoding="utf-8",
            )
            orchestrator_state = Path(directory) / "orchestrator-state.json"
            orchestrator_state.write_text(
                json.dumps({"stages": {
                    "downloadInstaller": {"status": "success"},
                    "installAcCli": {"status": "success"},
                    "initNodes": {"status": "success"},
                    "bootstrapPackages": {"status": "success"},
                    "setupInstaller": {"status": "success"},
                    "installGlobal": {"status": "failed"},
                }}),
                encoding="utf-8",
            )
            platform_state = Path(directory) / "platform-install-state.json"
            platform_state.write_text(
                json.dumps({"stages": {"postConfig": {"status": "success"}}}),
                encoding="utf-8",
            )
            state = {
                "specHash": "sha256:repaired",
                "specRepairApproved": {
                    "planOnlyStatus": "success",
                    "specHash": "sha256:repaired",
                },
            }
            with (
                mock.patch.object(MODULE, "orchestrator_state_path", return_value=orchestrator_state),
                mock.patch.object(MODULE, "platform_install_state_path", return_value=platform_state),
                mock.patch.object(MODULE, "read_installer_progress", return_value={"status": "Failed"}),
            ):
                step, detail = MODULE.resume_step(
                    state,
                    values,
                    retry_install_global=True,
                )

            self.assertEqual(step, "install-global")
            self.assertEqual(detail["reason"], "explicit-install-global-retry-after-failed-progress")

    def test_resume_command_runs_all_with_resume_flag(self):
        command = MODULE.command_for(Path("values.yaml"), "all", resume=True)
        self.assertIn("--step", command)
        self.assertIn("all", command)
        self.assertIn("--resume", command)
        self.assertNotIn("--retry-install-global", command)

    def test_resume_command_carries_controlled_install_global_retry(self):
        command = MODULE.command_for(
            Path("values.yaml"),
            "all",
            resume=True,
            retry_install_global=True,
        )
        self.assertIn("--resume", command)
        self.assertIn("--retry-install-global", command)

    def test_command_redaction_does_not_expose_token(self):
        command = MODULE.command_for(Path("values.yaml"), "all")
        self.assertNotIn("token", MODULE.command_text(command).lower())

    def test_save_state_redacts_sensitive_fields(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "job-state.json"
            MODULE.save_state(path, {"runId": "quick-20261110-201039-2733", "platformToken": "secret-token"})
            text = path.read_text(encoding="utf-8")
            self.assertNotIn("secret-token", text)
            self.assertIn("REDACTED", text)

    def test_load_json_returns_default_for_partial_write(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "state.json"
            path.write_text('{"status":', encoding="utf-8")
            self.assertEqual(MODULE.load_json(path, {}), {})

    def test_scenario_retry_requires_failed_stage_and_records_approval(self):
        with tempfile.TemporaryDirectory() as directory:
            job_dir = Path(directory)
            state = {
                "runId": "quick-20261110-201039-2733",
                "workflowKind": "scenario-workflow",
                "clusterIdentity": "scenario:quick-create-acp",
                "phaseOrder": ["credential-preflight", "create-global-havip", "bind-global-havip"],
                "stages": {
                    "credential-preflight": {"status": "success"},
                    "create-global-havip": {"status": "failed", "lastObservation": {"status": "absent"}},
                    "bind-global-havip": {"status": "pending"},
                },
                "status": "failed",
            }
            MODULE.save_state(job_dir / "job-state.json", state)
            MODULE.write_text_0600(job_dir / "events.jsonl", "")
            with mock.patch.object(MODULE, "pid_alive", return_value=False):
                updated = MODULE.scenario_prepare_retry(
                    job_dir, state, "create-global-havip",
                    reason="已确认上次资源未创建，可重试",
                )
            self.assertEqual(updated["status"], "queued")
            self.assertEqual(updated["retry"]["stage"], "create-global-havip")
            self.assertEqual(updated["stages"]["create-global-havip"]["status"], "pending")
            events = (job_dir / "events.jsonl").read_text(encoding="utf-8")
            self.assertIn("retry_requested", events)
            self.assertIn("retry_authorized", events)

    def test_scenario_retry_rejects_unknown_or_pending_stage(self):
        with tempfile.TemporaryDirectory() as directory:
            job_dir = Path(directory)
            state = {
                "runId": "quick-20261110-201039-2733",
                "workflowKind": "scenario-workflow",
                "phaseOrder": ["create-global-havip"],
                "stages": {"create-global-havip": {"status": "unknown"}},
            }
            MODULE.save_state(job_dir / "job-state.json", state)
            with mock.patch.object(MODULE, "pid_alive", return_value=False):
                with self.assertRaisesRegex(RuntimeError, "unknown"):
                    MODULE.scenario_prepare_retry(job_dir, state, "create-global-havip", reason="人工确认")

    def test_scenario_retry_rejects_global_only(self):
        with tempfile.TemporaryDirectory() as directory:
            job_dir = Path(directory)
            state = {"runId": "quick-20261110-201039-2733", "workflowKind": "global-only", "phaseOrder": ["x"], "stages": {"x": {"status": "failed"}}}
            MODULE.save_state(job_dir / "job-state.json", state)
            with self.assertRaisesRegex(ValueError, "scenario-workflow"):
                MODULE.scenario_prepare_retry(job_dir, state, "x", reason="人工确认")

    def test_stage_statuses_returns_compact_summary(self):
        result = MODULE.stage_statuses(
            {
                "stages": {
                    "installGlobal": {"status": "success", "stdoutTail": "large"},
                    "verify": {"status": "failed", "result": {"checks": []}},
                }
            }
        )
        self.assertEqual(result, {"installGlobal": "success", "verify": "failed"})


if __name__ == "__main__":
    unittest.main()


class GlobalAccessTest(unittest.TestCase):
    def test_wake_on_global_without_waiting_for_demo(self):
        import io
        from types import SimpleNamespace
        with tempfile.TemporaryDirectory() as tmp:
            job = Path(tmp)
            info = {"status":"success", "stages":{"verify":{"status":"success","consoleUrl":"https://example.test"}}}
            (job/"global-state.json").write_text(json.dumps(info))
            access = job/"platform-access.txt"
            access.write_text("Password: fixture-must-not-appear")
            access.chmod(0o600)
            state = dict(workflowKind="scenario-workflow", status="running", runId="test",
                         stages={"deploy-global":{"status":"running"}, "deploy-demo":{"status":"pending"}})
            def advance(_):
                state["stages"]["deploy-global"]["status"] = "success"
                state["stages"]["deploy-demo"]["status"] = "running"
            def query(seconds):
                with mock.patch.object(MODULE,"read_job",return_value=(job,state)), \
                     mock.patch.object(MODULE,"pid_alive",return_value=True), \
                     mock.patch.object(MODULE.time,"sleep",side_effect=advance) as sleep, \
                     mock.patch("sys.stdout",new_callable=io.StringIO) as output:
                    MODULE.command_status(SimpleNamespace(run_id="test",wait_global=seconds))
                    self.assertNotIn("fixture-must-not-appear",output.getvalue())
                    return json.loads(output.getvalue()),sleep
            before,wait = query(0)
            wait.assert_not_called()
            self.assertIsNone(before["globalAccess"])
            after,wait = query(300)
            wait.assert_called_once_with(2)
            self.assertEqual(after["demoStatus"],"running")
            self.assertEqual(after["globalAccess"],dict(consoleUrl="https://example.test",accessFile=str(access)))
            access.chmod(0o644)
            self.assertIsNone(query(300)[0]["globalAccess"]["accessFile"])
            info["stages"]["verify"]["status"]="failed"
            (job/"global-state.json").write_text(json.dumps(info))
            self.assertIsNone(query(0)[0]["globalAccess"])
