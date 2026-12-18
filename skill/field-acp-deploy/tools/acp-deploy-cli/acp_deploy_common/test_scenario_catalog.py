#!/usr/bin/env python3
import unittest
from pathlib import Path

import yaml


ACP_DEPLOY_DIR = Path(__file__).resolve().parent.parent
SCENARIOS_DIR = ACP_DEPLOY_DIR / "scenarios"


def scenario_resource_totals(scenario):
    totals = {"cpu": 0, "memoryGiB": 0, "diskGiB": 0}
    for group in scenario.get("cloudInstances", {}).get("groups", []):
        count = int(group["count"])
        totals["cpu"] += count * int(group["resources"]["cpu"])
        totals["memoryGiB"] += count * int(group["resources"]["memoryGiB"])
        disk_per_instance = int(group["systemDisk"]["sizeGiB"])
        disk_per_instance += sum(
            int(disk["sizeGiB"]) for disk in group.get("attachDataDisks", [])
        )
        totals["diskGiB"] += count * disk_per_instance
    return totals


class ScenarioCatalogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.catalog = yaml.safe_load(
            (SCENARIOS_DIR / "catalog.yaml").read_text(encoding="utf-8")
        )

    def test_catalog_defaults_to_demo(self):
        routing = self.catalog["routing"]
        self.assertFalse(routing["requireExplicitScenarioKey"])
        self.assertEqual(routing["defaultScenarioKey"], "quick-create-democluster")
        self.assertEqual(
            routing["onAmbiguousScenario"]["action"],
            "return-catalog-and-stop",
        )
        self.assertFalse(
            routing["onAmbiguousScenario"]["askDeploymentParameters"]
        )
        self.assertTrue(routing["selectionBeforeProfile"])
        self.assertFalse(routing["profilePolicy"]["selectsScenario"])

    def test_built_in_catalog_lists_visible_scenarios_in_display_order(self):
        entries = self.catalog["builtInScenarios"]
        keys = [entry["key"] for entry in entries]
        self.assertEqual(
            keys,
            [
                "quick-create-democluster",
                "quick-create-global",
                "quick-create-acp",
                "global-ha-haproxy",
            ],
        )
        self.assertNotIn("os-adaptation", keys)
        self.assertNotIn("deploy-acp-with-plugins", keys)
        self.assertNotIn("global-ha-environment", keys)
        self.assertEqual(len(keys), len(set(keys)))

        scenario_files = {
            path.stem
            for path in SCENARIOS_DIR.glob("*.yaml")
            if path.name not in {"catalog.yaml", "os-compatibility.yaml"}
        }
        hidden_keys = {"deploy-acp-with-plugins", "global-ha-environment"}
        self.assertEqual(scenario_files - hidden_keys, set(keys))
        self.assertTrue(hidden_keys.issubset(scenario_files))
        hidden = self.catalog["hiddenScenarios"]
        self.assertEqual(
            [entry["key"] for entry in hidden],
            ["global-ha-environment", "deploy-acp-with-plugins"],
        )
        self.assertTrue(all(entry["acceptExplicitKey"] for entry in hidden))
        self.assertTrue(all(entry["visibility"] == "hidden" for entry in hidden))

        for entry in entries:
            with self.subTest(key=entry["key"]):
                scenario = yaml.safe_load(
                    (SCENARIOS_DIR / f"{entry['key']}.yaml").read_text(
                        encoding="utf-8"
                    )
                )
                short_prompt = scenario["shortPrompt"]
                self.assertEqual(scenario["scenario"]["key"], entry["key"])
                self.assertEqual(short_prompt["routing"], "default-or-explicit" if entry["key"] == "quick-create-democluster" else "explicit-key-only")
                self.assertEqual(
                    set(short_prompt["requiredInputs"]),
                    set(entry["requiredInputs"]),
                )
                self.assertTrue(
                    all(entry["key"] in pattern for pattern in short_prompt["patterns"])
                )
                self.assertTrue(entry.get("summary"))
                self.assertTrue(entry.get("copyExample"))
                self.assertTrue(entry.get("includes"))
                self.assertTrue(entry.get("excludes"))
                self.assertTrue(entry.get("machinePlan"))

    def test_personal_quota(self):
        quota = self.catalog["resourceQuota"]
        self.assertEqual(quota["maxCpu"], 48)
        self.assertEqual(quota["maxMemoryGiB"], 96)
        self.assertEqual(quota["maxDiskGiB"], 600)

        expected = {
            "quick-create-acp": {"cpu": 48, "memoryGiB": 96, "diskGiB": 450},
            "quick-create-global": {"cpu": 16, "memoryGiB": 32, "diskGiB": 50},
            "global-ha-environment": {"cpu": 48, "memoryGiB": 96, "diskGiB": 420},
            "deploy-acp-with-plugins": {"cpu": 48, "memoryGiB": 96, "diskGiB": 420},
            "global-ha-haproxy": {"cpu": 92, "memoryGiB": 184, "diskGiB": 1180},
        }
        for key, expected_totals in expected.items():
            with self.subTest(key=key):
                scenario = yaml.safe_load(
                    (SCENARIOS_DIR / f"{key}.yaml").read_text(encoding="utf-8")
                )
                totals = scenario_resource_totals(scenario)
                self.assertEqual(totals, expected_totals)
                budget = scenario["execution"]["resourceBudget"]
                from acp_deploy_common.scenario_policy import check_quota, QUOTA
                self.assertEqual(budget, QUOTA)
                if key == "global-ha-haproxy":
                    with self.assertRaisesRegex(ValueError, "超出个人配额"):
                        check_quota(scenario)
                    continue
                check_quota(scenario)
                self.assertLessEqual(totals["cpu"], budget["maxCpu"])
                self.assertLessEqual(totals["memoryGiB"], budget["maxMemoryGiB"])
                self.assertLessEqual(totals["diskGiB"], budget["maxDiskGiB"])
                self.assertLessEqual(totals["cpu"], quota["maxCpu"])
                self.assertLessEqual(totals["memoryGiB"], quota["maxMemoryGiB"])
                self.assertLessEqual(totals["diskGiB"], quota["maxDiskGiB"])
                self.assertEqual(budget["maxCpu"], quota["maxCpu"])
                self.assertEqual(budget["maxMemoryGiB"], quota["maxMemoryGiB"])
                self.assertEqual(budget["maxDiskGiB"], quota["maxDiskGiB"])

    def test_quick_create_global_uses_version_policy_defaults(self):
        policy = yaml.safe_load((SCENARIOS_DIR / "os-compatibility.yaml").read_text(encoding="utf-8"))
        defaults = policy["scenarioDefaults"]["quick-create-global"]
        self.assertEqual(defaults["before4.4"], "Kylin-Server_V10_SP3_2403-x86_64")
        self.assertEqual(defaults["from4.4"], "Kylin-Server_V11-x86_64")
        scenario = yaml.safe_load((SCENARIOS_DIR / "quick-create-global.yaml").read_text(encoding="utf-8"))
        self.assertEqual(
            scenario["shortPrompt"]["defaults"]["osImage"],
            "<resolve-from-os-compatibility>",
        )
        self.assertIn("<resolved-os-image>", scenario["execution"]["toolCommands"]["create-global-instance"]["command"])

    def test_workload_scenarios_inherit_global_versions(self):
        for key in ("quick-create-acp", "global-ha-environment", "deploy-acp-with-plugins", "global-ha-haproxy"):
            with self.subTest(key=key):
                scenario = yaml.safe_load(
                    (SCENARIOS_DIR / f"{key}.yaml").read_text(encoding="utf-8")
                )
                self.assertEqual(
                    scenario["workload"]["version"],
                    {"policy": "same-as-global", "source": "kubernetes.global"},
                )

    def test_quick_create_acp_has_one_master_three_workers(self):
        scenario = yaml.safe_load(
            (SCENARIOS_DIR / "quick-create-acp.yaml").read_text(encoding="utf-8")
        )
        groups = {
            group["key"]: group for group in scenario["cloudInstances"]["groups"]
        }
        self.assertEqual(groups["workload-master"]["count"], 1)
        self.assertEqual(groups["workload-worker"]["count"], 3)
        self.assertEqual(
            groups["workload-master"]["attachDataDisks"],
            [{"sizeGiB": 50, "type": "SATA"}],
        )
        self.assertEqual(
            groups["workload-worker"]["attachDataDisks"],
            [{"sizeGiB": 50, "type": "SATA"}],
        )

    def test_global_ha_scenario_uses_two_self_managed_vips(self):
        entry = next(
            item
            for item in self.catalog["hiddenScenarios"]
            if item["key"] == "global-ha-environment"
        )
        self.assertEqual(
            entry["requiredInputs"],
            ["acpVersion", "globalVip", "workloadVip"],
        )
        self.assertEqual(entry["visibility"], "hidden")
        self.assertTrue(entry["acceptExplicitKey"])

        scenario = yaml.safe_load(
            (SCENARIOS_DIR / "global-ha-environment.yaml").read_text(
                encoding="utf-8"
            )
        )
        groups = {group["key"]: group for group in scenario["cloudInstances"]["groups"]}
        self.assertEqual(set(groups), {"global-control-plane", "workload-control-plane"})
        for group in groups.values():
            self.assertEqual(group["count"], 3)
            self.assertEqual(group["resources"], {"cpu": 8, "memoryGiB": 16})
            self.assertEqual(group["systemDisk"]["sizeGiB"], 50)
            self.assertEqual(
                group["attachDataDisks"],
                [{"sizeGiB": 20, "type": "SATA"}],
            )
        self.assertTrue(scenario["global"]["vip"]["selfVip"])
        self.assertEqual(scenario["global"]["vip"]["vrid"], 137)
        self.assertFalse(scenario["workload"]["apiServer"]["keepalived"]["enabled"])
        self.assertEqual(scenario["workload"]["apiServer"]["keepalived"]["vrid"], 136)
        self.assertEqual(scenario["workload"]["apiServer"]["keepalived"]["type"], "external")
        self.assertEqual(scenario["workload"]["apiServer"]["ha"]["provider"], "ctyun-havip")

    def test_haproxy_scenario_has_minimal_trigger_and_fixed_ports(self):
        entry = next(
            item
            for item in self.catalog["builtInScenarios"]
            if item["key"] == "global-ha-haproxy"
        )
        self.assertEqual(entry["requiredInputs"], ["acpVersion"])
        self.assertEqual(
            entry["canonicalTrigger"],
            "使用内置场景 global-ha-haproxy：ACP <完整版本>",
        )
        self.assertFalse(entry["fixedBehavior"]["askUserForPorts"])
        self.assertEqual(entry["fixedBehavior"]["globalPorts"], [443, 6443, 11443])
        self.assertEqual(entry["fixedBehavior"]["workloadPorts"], [6443, 11780, 11781])

        scenario = yaml.safe_load(
            (SCENARIOS_DIR / "global-ha-haproxy.yaml").read_text(encoding="utf-8")
        )
        self.assertFalse(scenario["haproxy"]["requirements"]["askUserForPorts"])
        self.assertEqual(
            scenario["haproxy"]["listeners"]["global"]["addressFromInstanceGroup"],
            "haproxy",
        )
        self.assertEqual(
            scenario["haproxy"]["backends"]["global"]["controlPlanesFromInstanceGroup"],
            "global-control-plane",
        )
        groups = {group["key"]: group for group in scenario["cloudInstances"]["groups"]}
        self.assertEqual(groups["haproxy"]["systemDisk"]["sizeGiB"], 40)
        self.assertEqual(groups["global-worker"]["count"], 2)
        self.assertEqual(groups["global-worker"]["systemDisk"]["sizeGiB"], 50)
        self.assertEqual(groups["global-worker"]["attachDataDisks"], [{"sizeGiB": 50, "type": "SATA"}])
        self.assertEqual(groups["workload-control-plane"]["count"], 3)
        self.assertEqual(groups["workload-worker"]["count"], 3)
        self.assertEqual(groups["workload-control-plane"]["resources"], {"cpu": 8, "memoryGiB": 16})
        self.assertEqual(groups["workload-worker"]["resources"], {"cpu": 8, "memoryGiB": 16})
        self.assertEqual(groups["workload-control-plane"]["systemDisk"]["sizeGiB"], 50)
        self.assertEqual(groups["workload-worker"]["attachDataDisks"], [{"sizeGiB": 50, "type": "SATA"}])
        self.assertTrue(scenario["workload"]["enabled"])
        self.assertEqual(groups["workload-haproxy"]["count"], 1)
        self.assertEqual(groups["workload-haproxy"]["resources"], {"cpu": 2, "memoryGiB": 4})
        self.assertEqual(groups["workload-haproxy"]["systemDisk"]["sizeGiB"], 40)
        self.assertTrue(scenario["haproxy"]["listeners"]["workload"]["enabled"])
        self.assertEqual(scenario["haproxy"]["listeners"]["workload"]["addressFromInstanceGroup"], "workload-haproxy")
        self.assertEqual(scenario["haproxy"]["workloadInstanceGroup"], "workload-haproxy")
        self.assertNotEqual(scenario["haproxy"]["instanceGroup"], scenario["haproxy"]["workloadInstanceGroup"])
        self.assertFalse(entry["fixedBehavior"]["workloadProxyDeferredUntilWorkloadCreation"])

    def test_catalog_references_os_compatibility_policy(self):
        os_policy = self.catalog["osCompatibility"]
        self.assertTrue(os_policy["rejectUnsupportedCombination"])
        self.assertEqual(
            os_policy["policyFile"],
            "tools/acp-deploy-cli/scenarios/os-compatibility.yaml",
        )
        self.assertTrue((SCENARIOS_DIR / "os-compatibility.yaml").exists())

    def test_plugin_environment_scenario_declares_resources(self):
        scenario = yaml.safe_load(
            (SCENARIOS_DIR / "deploy-acp-with-plugins.yaml").read_text(
                encoding="utf-8"
            )
        )
        scope = scenario["deploymentScope"]
        self.assertTrue(any("Global 集群" in item for item in scope["resources"]))
        self.assertTrue(any("Workload 集群" in item for item in scope["resources"]))
        self.assertTrue(any("NFS" in item for item in scope["resources"]))
        self.assertTrue(any("monitoring" in item for item in scope["resources"]))
        self.assertTrue(any("logging" in item for item in scope["resources"]))
        self.assertNotIn("apiAutomation", scenario)
        self.assertNotIn("run-api-automation-test", scenario["execution"]["phaseOrder"])

    def test_custom_scenario_has_complete_example(self):
        custom = self.catalog["customScenario"]
        self.assertEqual(custom["key"], "custom")
        self.assertTrue(custom["canonicalTrigger"].startswith("使用自定义场景："))
        self.assertIn("ACP 4.3.12", custom["example"])
        self.assertEqual(len(custom["requiredIntentGroups"]), 6)

    def test_scenarios_do_not_declare_api_automation(self):
        catalog_text = (SCENARIOS_DIR / "catalog.yaml").read_text(encoding="utf-8")
        self.assertNotIn("apiAutomation", catalog_text)
        self.assertNotIn("API 自动化", catalog_text)

        for path in SCENARIOS_DIR.glob("*.yaml"):
            if path.name in {"catalog.yaml", "os-compatibility.yaml"}:
                continue
            with self.subTest(path=path.name):
                scenario = yaml.safe_load(path.read_text(encoding="utf-8"))
                self.assertNotIn("apiAutomation", scenario)
                serialized = path.read_text(encoding="utf-8")
                self.assertNotIn("run-api-automation-test", serialized)
                self.assertNotIn("API 自动化", serialized)


if __name__ == "__main__":
    unittest.main()
