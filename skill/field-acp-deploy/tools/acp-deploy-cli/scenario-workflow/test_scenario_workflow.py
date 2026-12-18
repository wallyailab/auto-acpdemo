from __future__ import annotations

import importlib.util
import tempfile
import unittest
from pathlib import Path


MODULE_PATH = Path(__file__).with_name("scenario_workflow.py")
SPEC = importlib.util.spec_from_file_location("scenario_workflow", MODULE_PATH)
assert SPEC and SPEC.loader
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)

SCENARIO_DIR = MODULE.ACP_DIR / "scenarios"


class ScenarioWorkflowTest(unittest.TestCase):
    def test_password_is_unique_and_stable_on_resume(self):
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / "values.yaml"
            a,b,c = {},{},{}
            MODULE.ensure_job_credentials(a,dest)
            MODULE.ensure_job_credentials(b,dest)
            self.assertNotEqual(a,b)
            MODULE.write_yaml_0600(dest,a)
            MODULE.ensure_job_credentials(c,dest)
            self.assertEqual(a,c)
            self.assertTrue(a["global"]["admin"]["password"])

    def load(self, name: str, run_id: str = "test-20261118-120000-abcd") -> dict:
        value = MODULE.load_yaml(SCENARIO_DIR / f"{name}.yaml")
        value["runId"] = run_id
        value["acpVersion"] = "4.4.1"
        value.setdefault("cloudInstances", {}).setdefault("image", {})["imageID"] = "image-test"
        return value

    def test_demo_actual_node_os(self):
        from unittest.mock import patch
        import json
        spec = MODULE.validate_spec({"workflowKind":"scenario-workflow", "acpVersion":"4.4.2"},
                                    "demo-20261215-120000-abcd")
        nodes = [dict(privateIP=f"192.0.2.{i}") for i in range(1, 6)]
        with tempfile.TemporaryDirectory() as tmp, patch.object(MODULE, "instances_for_groups", return_value=nodes), patch.object(MODULE.subprocess, "check_output") as probe:
            probe.return_value = "ubuntu 22.04 5.15.0-170-generic x86_64"
            MODULE.check_demo_os(spec, Path(tmp))
            self.assertEqual(len(json.loads((Path(tmp)/"node-os.json").read_text())), 5)
            for wrong in ("kylin V11 6.6 x86_64", "ubuntu 22.04 6.8.0-10-generic x86_64",
                          "ubuntu 24.04 5.15.0-56-generic x86_64"):
                probe.return_value = wrong
                with self.assertRaises(ValueError):
                    MODULE.check_demo_os(spec, Path(tmp))

    def test_demo_version_routing(self):
        for version, modern in [("4.3.1", False), ("4.4.99", False), ("v4.5.0", True),
                                ("4.10.0", True), ("5.0.0", True)]:
            with self.subTest(version=version), tempfile.TemporaryDirectory() as tmp:
                spec = MODULE.validate_spec({"workflowKind":"scenario-workflow", "acpVersion":version},
                                            "demo-20261215-120000-abcd")
                self.assertEqual(spec, MODULE.resolve(spec))
                self.assertEqual(MODULE.check_quota(spec), {
                    "maxCpu":48 if modern else 44, "maxMemoryGiB":96 if modern else 88, "maxDiskGiB":600})
                groups = spec["cloudInstances"]["groups"]
                self.assertEqual([g["count"] for g in groups], [1,4,1] if modern else [1,4])
                hosts = []
                for group in groups:
                    self.assertEqual(group["systemDisk"]["sizeGiB"], 50)
                    self.assertEqual(group["attachDataDisks"][0]["sizeGiB"], 50 if modern else 70)
                    for _ in range(group["count"]):
                        hosts.append(dict(groupKey=group["key"], instanceID=str(len(hosts)),
                                          privateIP=f"10.0.0.{len(hosts)+1}"))
                if version in ("4.10.0", "5.0.0"):
                    continue
                job = Path(tmp)
                MODULE.save_state(job / "instances-state.json", {"instances":hosts})
                values = MODULE.load_yaml(MODULE.render_global_values(spec, job))
                self.assertEqual(values["installerHost"]["ip"], "10.0.0.6" if modern else "10.0.0.1")
                self.assertEqual(values["global"]["vip"]["address"], "10.0.0.1")
                self.assertEqual(len(values["global"]["nodes"]["workers"]), 4)
                groups[0]["attachDataDisks"].append({"sizeGiB":1})
                with self.assertRaisesRegex(ValueError, "超出个人配额"):
                    MODULE.check_quota(spec)

    def test_global_only_uses_master_ip_and_skips_havip_and_workload(self):
        value = self.load("quick-create-global")
        value["scenarioKey"] = value["scenario"]["key"]
        validated = MODULE.validate_spec(value, value["runId"])
        self.assertEqual(validated["global"]["vip"]["provider"], "node-ip")
        phases = MODULE.scenario_phase_order(validated)
        self.assertNotIn("create-global-havip", phases)
        self.assertNotIn("create-workload-instances", phases)
        stages = MODULE.initialize_phases(validated)
        self.assertEqual(stages["create-workload-instances"]["status"], "skipped")
        self.assertEqual(stages["create-workload-havip"]["status"], "skipped")

    def test_quick_acp_runs_full_background_flow_without_havip(self):
        value = self.load("quick-create-acp")
        value["scenarioKey"] = value["scenario"]["key"]
        validated = MODULE.validate_spec(value, value["runId"])
        self.assertEqual(validated["global"]["vip"]["provider"], "node-ip")
        self.assertEqual(validated["workload"]["apiServer"]["ha"]["provider"], "node-ip")
        phases = MODULE.scenario_phase_order(validated)
        for phase in ("create-global-instances", "create-workload-instances", "deploy-global", "render-workload-values", "create-workload-cluster"):
            self.assertIn(phase, phases)
        for phase in ("create-global-havip", "bind-global-havip", "create-workload-havip", "bind-workload-havip"):
            self.assertNotIn(phase, phases)

    def test_quick_acp_renders_master_ips_for_global_and_workload(self):
        value = self.load("quick-create-acp")
        value["scenarioKey"] = value["scenario"]["key"]
        validated = MODULE.validate_spec(value, value["runId"])
        with tempfile.TemporaryDirectory() as directory:
            job_dir = Path(directory)
            MODULE.save_state(job_dir / "instances-state.json", {
                "instances": [
                    {"instanceID": "i-global", "groupKey": "global-master", "privateIP": "10.0.0.10"},
                    {"instanceID": "i-workload", "groupKey": "workload-master", "privateIP": "10.0.0.20"},
                    {"instanceID": "i-worker-1", "groupKey": "workload-worker", "privateIP": "10.0.0.21"},
                    {"instanceID": "i-worker-2", "groupKey": "workload-worker", "privateIP": "10.0.0.22"},
                    {"instanceID": "i-worker-3", "groupKey": "workload-worker", "privateIP": "10.0.0.23"},
                ]
            })
            global_values = MODULE.load_yaml(MODULE.render_global_values(validated, job_dir))
            workload_values = MODULE.load_yaml(MODULE.render_workload_values(validated, job_dir))
            self.assertEqual(global_values["global"]["vip"]["address"], "10.0.0.10")
            self.assertEqual(global_values["global"]["vip"]["provider"], "node-ip")
            self.assertNotIn("workers", global_values["global"]["nodes"])
            self.assertEqual(workload_values["apiServer"]["endpoint"], "10.0.0.20")
            self.assertEqual(workload_values["apiServer"]["ha"]["provider"], "node-ip")
            self.assertEqual(len(workload_values["nodes"]["workers"]), 3)

    def test_missing_provider_fails_closed(self):
        value = self.load("quick-create-global")
        value["scenarioKey"] = value["scenario"]["key"]
        del value["global"]["vip"]["provider"]
        with self.assertRaisesRegex(ValueError, "provider"):
            MODULE.validate_spec(value, value["runId"])

    def test_haproxy_rejects_custom_install_command(self):
        value = self.load("global-ha-haproxy")
        value["scenarioKey"] = value["scenario"]["key"]
        value["cloudInstances"]["images"]["haproxy"]["imageID"] = "haproxy-image"
        value["cloudInstances"]["images"]["acpNodes"]["imageID"] = "acp-image"
        value["haproxy"]["install"]["command"] = "apt-get install -y haproxy; touch /tmp/pwned"
        with self.assertRaisesRegex(ValueError, "禁止自定义 Shell"):
            MODULE.validate_spec(value, value["runId"])

    def test_haproxy_scenario_skips_havip_and_renders_proxy_endpoint(self):
        value = self.load("global-ha-haproxy")
        value["scenarioKey"] = value["scenario"]["key"]
        value["cloudInstances"]["images"]["haproxy"]["imageID"] = "haproxy-image"
        value["cloudInstances"]["images"]["acpNodes"]["imageID"] = "acp-image"
        validated = MODULE.validate_spec(value, value["runId"])
        phases = MODULE.scenario_phase_order(validated)
        self.assertIn("create-haproxy-instance", phases)
        self.assertIn("render-haproxy-config", phases)
        self.assertIn("install-haproxy", phases)
        self.assertNotIn("create-global-havip", phases)
        with tempfile.TemporaryDirectory() as directory:
            job_dir = Path(directory)
            MODULE.save_state(job_dir / "instances-state.json", {
                "instances": [
                    {"instanceID": "i-proxy", "groupKey": "haproxy", "privateIP": "10.0.0.5"},
                    {"instanceID": "i-workload-proxy", "groupKey": "workload-haproxy", "privateIP": "10.0.0.6"},
                    {"instanceID": "i-global-1", "groupKey": "global-control-plane", "privateIP": "10.0.0.10"},
                    {"instanceID": "i-global-2", "groupKey": "global-control-plane", "privateIP": "10.0.0.11"},
                    {"instanceID": "i-global-3", "groupKey": "global-control-plane", "privateIP": "10.0.0.12"},
                    {"instanceID": "i-worker-1", "groupKey": "global-worker", "privateIP": "10.0.0.20"},
                    {"instanceID": "i-worker-2", "groupKey": "global-worker", "privateIP": "10.0.0.21"},
                    {"instanceID": "i-workload-1", "groupKey": "workload-control-plane", "privateIP": "10.0.0.30"},
                    {"instanceID": "i-workload-2", "groupKey": "workload-control-plane", "privateIP": "10.0.0.31"},
                    {"instanceID": "i-workload-3", "groupKey": "workload-control-plane", "privateIP": "10.0.0.32"},
                    {"instanceID": "i-workload-worker-1", "groupKey": "workload-worker", "privateIP": "10.0.0.40"},
                    {"instanceID": "i-workload-worker-2", "groupKey": "workload-worker", "privateIP": "10.0.0.41"},
                    {"instanceID": "i-workload-worker-3", "groupKey": "workload-worker", "privateIP": "10.0.0.42"},
                ]
            })
            rendered = MODULE.render_haproxy_values(validated, job_dir)
            rendered_proxy = MODULE.load_yaml(rendered["global"][0])
            rendered_workload_proxy = MODULE.load_yaml(rendered["workload"][0])
            self.assertEqual(rendered_proxy["global"]["listenAddress"], "10.0.0.5")
            self.assertEqual(rendered_proxy["global"]["controlPlanes"], ["10.0.0.10", "10.0.0.11", "10.0.0.12"])
            self.assertNotIn("workload", rendered_proxy)
            self.assertEqual(rendered_workload_proxy["workload"]["listenAddress"], "10.0.0.6")
            self.assertEqual(rendered_workload_proxy["workload"]["controlPlanes"], ["10.0.0.30", "10.0.0.31", "10.0.0.32"])
            workload_values = MODULE.load_yaml(MODULE.render_workload_values(validated, job_dir))
            self.assertEqual(workload_values["apiServer"]["endpoint"], "10.0.0.6")
            self.assertEqual(workload_values["apiServer"]["ha"]["provider"], "haproxy")
            self.assertEqual(len(workload_values["nodes"]["controlPlanes"]), 3)
            self.assertEqual(len(workload_values["nodes"]["workers"]), 3)
            global_values = MODULE.load_yaml(MODULE.render_global_values(validated, job_dir))
            self.assertEqual(global_values["global"]["vip"]["address"], "10.0.0.5")
            self.assertEqual(global_values["global"]["vip"]["provider"], "haproxy")
            self.assertEqual(
                [node["ip"] for node in global_values["global"]["nodes"]["workers"]],
                ["10.0.0.20", "10.0.0.21"],
            )

    def test_version_must_be_complete_numeric_version(self):
        value = self.load("quick-create-global")
        value["scenarioKey"] = value["scenario"]["key"]
        for version in ("", "<acpVersion>", "v4.4.1"):
            value["acpVersion"] = version
            with self.assertRaisesRegex(ValueError, "完整 acpVersion"):
                MODULE.validate_spec(value, value["runId"])

    def test_render_global_uses_concrete_ips_and_run_id_paths(self):
        value = self.load("quick-create-global")
        value["scenarioKey"] = value["scenario"]["key"]
        with tempfile.TemporaryDirectory() as directory:
            job_dir = Path(directory)
            MODULE.save_state(job_dir / "instances-state.json", {
                "instances": [{
                    "instanceID": "i-global", "groupKey": "global-master", "privateIP": "10.0.0.10",
                    "instanceStatus": "running", "lifecycle": "running", "networkCardID": "port-1",
                }]
            })
            output = MODULE.render_global_values(value, job_dir)
            rendered = MODULE.load_yaml(output)
            self.assertEqual(rendered["installerHost"]["ip"], "10.0.0.10")
            self.assertEqual(rendered["global"]["vip"]["address"], "10.0.0.10")
            self.assertEqual(rendered["global"]["vip"]["provider"], "node-ip")
            self.assertNotIn("workers", rendered["global"]["nodes"])
            self.assertIn(value["runId"], output.name)
            self.assertNotIn("<global-master-ip>", output.read_text(encoding="utf-8"))

    def test_render_global_renders_configured_workers(self):
        value = self.load("quick-create-global")
        value["scenarioKey"] = value["scenario"]["key"]
        value["global"]["workers"] = {"fromInstanceGroup": "global-worker"}
        with tempfile.TemporaryDirectory() as directory:
            job_dir = Path(directory)
            MODULE.save_state(job_dir / "instances-state.json", {
                "instances": [
                    {"instanceID": "i-global", "groupKey": "global-master", "privateIP": "10.0.0.10"},
                    {"instanceID": "i-worker", "groupKey": "global-worker", "privateIP": "10.0.0.11"},
                ]
            })
            output = MODULE.render_global_values(value, job_dir)
            rendered = MODULE.load_yaml(output)
            self.assertEqual(rendered["global"]["nodes"]["workers"][0]["ip"], "10.0.0.11")

    def test_workload_child_phase_contract(self):
        self.assertEqual(
            MODULE.WORKLOAD_CHILD_PHASES,
            ("render", "dry-run", "preflight-nodes", "apply", "wait", "ac-config-sync", "verify"),
        )


if __name__ == "__main__":
    unittest.main()
