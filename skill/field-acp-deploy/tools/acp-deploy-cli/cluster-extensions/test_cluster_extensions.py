#!/usr/bin/env python3
import importlib.util
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ACP_DEPLOY_DIR = Path(__file__).resolve().parent.parent
if str(ACP_DEPLOY_DIR) not in sys.path:
    sys.path.insert(0, str(ACP_DEPLOY_DIR))

MODULE_PATH = Path(__file__).with_name("cluster_extensions.py")
SPEC = importlib.util.spec_from_file_location("cluster_extensions_under_test", MODULE_PATH)
assert SPEC and SPEC.loader
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


class ReadRetryTests(unittest.TestCase):
    def test_mesh_recheck_catalog_outage(self):
        plan=dict(acpVersion="4.4.2",targetClusters={"global":{}},timeout=90)
        op=dict(packageName="mesh",namespace="sail",startingCSV="mesh.v1",channel="stable",
                sourceNamespace="cpaas-system",targetCluster="global",subscriptionName="mesh",_lastRecheck=0)
        sub=dict(spec=dict(name="mesh",source="platform",sourceNamespace="cpaas-system",startingCSV="mesh.v1",channel="stable"),
                 status=dict(conditions=[dict(reason="ConstraintsNotSatisfiable",status="True",message="no operators found in package mesh in catalog")]))
        with patch.object(MODULE,"resource_command",return_value=[]),patch.object(MODULE,"run_checked") as run,patch.object(MODULE.time,"monotonic",return_value=60):
            run.side_effect=RuntimeError("unable to handle the request (get packagemanifests.packages.operators.coreos.com mesh)")
            MODULE.recheck_subscription(plan,op,sub)
            self.assertEqual(op["_lastRecheck"],60)
            op["_lastRecheck"]=0
            run.side_effect=RuntimeError("permission denied")
            with self.assertRaises(RuntimeError):
                MODULE.recheck_subscription(plan,op,sub)

    def test_json_capture_private_and_unmodified(self):
        with patch.object(MODULE,"run_streaming_command") as run:
            run.return_value.as_completed_process.return_value.returncode=0
            MODULE.run_checked(["kubectl","get"],10,print_output=False,json_read=True)
            self.assertFalse(run.call_args.kwargs["redact_capture"])
            with self.assertRaises(ValueError):
                MODULE.run_checked(["kubectl","get"],10,json_read=True)
            MODULE.run_checked(["kubectl","get"],10,print_output=False)
            self.assertTrue(run.call_args.kwargs["redact_capture"])

    def test_retry_json_read_only(self):
        from types import SimpleNamespace
        bad = SimpleNamespace(stdout='{"status":')
        good = SimpleNamespace(stdout='{"status":"Running"}')
        with patch.object(MODULE, "resource_command", return_value=["kubectl", "get"]), patch.object(
                MODULE.time, "sleep"), patch.object(MODULE, "run_checked") as query:
            query.side_effect = [bad, good]
            self.assertEqual(MODULE.kubectl_get_json({}, ["get"], 10)["status"], "Running")
            self.assertEqual(query.call_count, 2)
            query.side_effect = [bad] * 3
            with self.assertRaisesRegex(ValueError, "连续三次"):
                MODULE.kubectl_get_json({}, ["get"], 10)
            query.side_effect = RuntimeError("Forbidden")
            with self.assertRaisesRegex(RuntimeError, "Forbidden"):
                MODULE.kubectl_get_json({}, ["get"], 10)
            self.assertEqual(query.call_count, 6)


class StorageSubscriptionTests(unittest.TestCase):
    def test_console_names(self):
        for name, ns, channel in [("acp-storage-operator", "acp-storage", "stable"),
                                  ("topolvm-operator", "nativestor-system", "alpha")]:
            raw = dict(name=name, namespace=ns, channel=channel, targetCluster="global")
            op = MODULE.validate_operator(raw, 0, {"global": {}}, False, False)
            resource = MODULE.operator_subscription_resource(op)
            self.assertEqual(resource["metadata"]["name"], name)
            if ns == "acp-storage":
                self.assertEqual(resource["spec"]["installPlanApproval"], "Manual")
            with self.assertRaisesRegex(ValueError, "控制台"):
                MODULE.validate_operator(dict(raw, subscriptionName=name+"-subs"), 0, {"global": {}}, False, False)


class PackageVersionResolutionTests(unittest.TestCase):
    def test_table_output_does_not_match_identifier_prefix(self):
        stdout = "\n".join(
            [
                "| console-central | Web Console Central | v4.4.29 | console-central.amd64.v4.4.29.tgz |",
                "| console          | Web Console         | v4.4.12 | console.amd64.v4.4.12.tgz |",
            ]
        )

        self.assertEqual(
            MODULE.resolve_app_version_from_packages(stdout, "console"),
            "v4.4.12",
        )
        self.assertEqual(
            MODULE.resolve_app_version_from_packages(stdout, "console-central"),
            "v4.4.29",
        )

    def test_json_output_requires_exact_app_id(self):
        stdout = (
            '[{"appID":"console-central","appVersion":"v4.4.29"}, '
            '{"appID":"console","appVersion":"v4.4.12"}]'
        )

        self.assertEqual(
            MODULE.resolve_app_version_from_packages(stdout, "console"),
            "v4.4.12",
        )

    def test_hyphenated_identifier_is_not_confused_with_prefix(self):
        stdout = "| web-cli-pro | Web CLI Pro | v4.4.99 | web-cli-pro.tgz |"

        self.assertEqual(
            MODULE.resolve_app_version_from_packages(stdout, "web-cli"),
            "",
        )


class PluginVerificationTests(unittest.TestCase):
    @patch.object(MODULE, "kubectl_get_json")
    def test_ready_version_mismatch_matches_existing_module_info(self, kubectl_get_json):
        existing = {
            "metadata": {"name": "global-web-cli"},
            "spec": {"version": "v4.2.12"},
            "status": {"phase": "Ready"},
        }
        kubectl_get_json.return_value = {"items": [existing]}
        plan = {"global": {}, "timeout": 30}
        plugin = {
            "name": "web-cli",
            "targetCluster": "global",
            "version": "v4.2.5",
        }

        self.assertEqual(MODULE.matching_module_info(plan, plugin), existing)

    @patch.object(MODULE, "kubectl_get_json")
    def test_ready_version_mismatch_is_warning_not_failure(self, kubectl_get_json):
        kubectl_get_json.return_value = {
            "items": [
                {
                    "metadata": {"name": "global-web-cli"},
                    "spec": {"version": "v4.2.12"},
                    "status": {"phase": "Ready"},
                }
            ]
        }
        plan = {
            "global": {},
            "timeout": 30,
            "plugins": [
                {
                    "name": "web-cli",
                    "targetCluster": "global",
                    "version": "v4.2.5",
                }
            ],
            "operators": [],
            "storagePreflights": [],
            "runName": "test-run",
        }

        result = MODULE.verify_extensions(plan)

        self.assertTrue(result["allReady"])
        self.assertTrue(result["items"][0]["ready"])
        self.assertIn("期望 v4.2.5，实际 v4.2.12", result["items"][0]["warning"])
        self.assertEqual(len(result["warnings"]), 1)



class PackagePolicyTests(unittest.TestCase):
    def test_version(self):
        self.assertFalse(MODULE.violet_compatible("v4.2.12"))
        self.assertTrue(MODULE.violet_compatible("version v4.2.13"))
        self.assertTrue(MODULE.violet_compatible("v4.4.0"))

    def test_install_plan(self):
        operator = dict(startingCSV="op.v4.4.2")
        MODULE.require_pinned_plan(operator, dict(spec=dict(clusterServiceVersionNames=["op.v4.4.2"])))
        with self.assertRaises(ValueError):
            MODULE.require_pinned_plan(operator, dict(spec=dict(clusterServiceVersionNames=["op.v4.4.9"])))
        self.assertIsNone(MODULE.find_install_plan([dict(metadata=dict(name="unrelated"))], {}, operator))


class LiveExtensionPolicyTests(unittest.TestCase):
    def route(self, item, responses, plugin=True, step="all"):
        values = {"acpVersion":"4.4.2", "extensions":{"plugins" if plugin else "operators":[item]}}
        with patch.object(MODULE, "kubectl_get_json", side_effect=responses):
            return MODULE.route_extensions(values, {"global":{}}, step)

    def base(self, name, tag, state):
        return dict(status=dict(artifacts=[dict(name=name,channels=[dict(tag=tag,artifactStatus=state)])]))

    @patch.object(MODULE.time, "sleep")
    def test_empty_state_during_import(self, sleep):
        item = dict(name="prometheus", targetCluster="global")
        stale = self.base("prometheus", "v4.4.28", "")
        stale["status"]["artifacts"].append(dict(name="other", channels=[dict(artifactStatus="Ready")]))
        ready = self.base("prometheus", "v4.4.28", "Ready")
        self.assertFalse(self.route(item, [stale, ready, dict(items=[])]))
        sleep.assert_called_once_with(2)
        self.assertFalse(item["push"]["enabled"])

    @patch.object(MODULE.time, "sleep")
    def test_persistent_empty_state_stops(self, sleep):
        stale = self.base("prometheus", "v4.4.28", "")
        with self.assertRaisesRegex(ValueError, "状态未确认"):
            self.route(dict(name="prometheus", targetCluster="global"), [stale]*11 + [dict(items=[])])
        self.assertEqual(sleep.call_count, 10)

    def test_ready_unlisted_future_plugin(self):
        item = dict(name="future", targetCluster="global")
        self.assertFalse(self.route(item, [self.base("future","v5.2.1","Ready"),dict(items=[])]))
        self.assertEqual(item["version"], "v5.2.1")
        self.assertFalse(item["push"]["enabled"])

    def test_absent_unlisted_never_uploads(self):
        with self.assertRaisesRegex(ValueError,"独立包"):
            self.route(dict(name="future",targetCluster="global"),
                       [self.base("future","v5.2.1","Absent"),dict(items=[])])

    def test_ready_operator_uses_manifest_version(self):
        name = "gitlab-ce-operator"
        item = dict(name=name,targetCluster="global",namespace="gitlab-ce",channel="stable")
        csv = name + ".v18.8.2"
        catalog = dict(status=dict(channels=[dict(name="stable",currentCSV=csv)]))
        self.assertFalse(self.route(item,[self.base(name,"v18.8.2","Ready"),dict(items=[]),catalog],False))
        self.assertEqual(item["startingCSV"],csv)

    def test_existing_nfs(self):
        item = dict(name="nfs",targetCluster="global")
        labels = {"cpaas.io/cluster-name":"global","cpaas.io/module-name":"nfs"}
        module = dict(metadata=dict(labels=labels),spec=dict(version="v4.4.23"),status=dict(phase="Running"))
        self.assertFalse(self.route(item,[{},dict(items=[module])]))
        self.assertTrue(item["_reuse"])

    def test_absent_listed(self):
        item = dict(name="prometheus",targetCluster="global")
        self.assertTrue(self.route(item,[self.base("prometheus","v4.4.28","Absent"),dict(items=[])]))
        self.assertEqual(item["_archive"],"prometheus.amd64.v4.4.28.tgz")

    def test_trial_clickhouse_stale_catalog(self):
        name = "clickhouse-operator"
        item = dict(name=name, targetCluster="global", apply=dict(enabled=False),
                    namespace="cpaas-system", channel="stable", trialCK452=True,
                    package=dict(appID=name,appVersion="v4.5.2"),push=dict(enabled=True))
        absent = self.base(name,"v4.1.3","Absent")
        missing = RuntimeError('(NotFound) "clickhouse-operator" not found')
        self.assertTrue(self.route(item,[absent,dict(items=[]),missing],False,"push"))
        self.assertEqual(item["_archive"], "clickhouse-operator.stable.amd64.v4.5.2.tgz")
        catalog=dict(status=dict(catalogSource="platform",catalogSourceNamespace="cpaas-system",
                                channels=[dict(name="stable",currentCSV=name+".v4.5.2")]))
        with patch.object(MODULE, "kubectl_get_json", side_effect=[absent,catalog]):
            MODULE.wait_uploaded(dict(waitTimeout=5,timeout=5,pollInterval=0,**{"global":{}}),[item])
        item.pop("trialCK452")
        with self.assertRaises(ValueError):
            self.route(item,[absent,dict(items=[])],False,"push")

    def test_logging_wait_on_exact_catalog_version(self):
        item = dict(name="log-api", targetCluster="global", _archive="log-api.amd64.v4.4.6.tgz",
                    package=dict(appID="log-api",appVersion="v4.4.6"))
        with patch.object(MODULE, "kubectl_get_json", side_effect=[
                self.base("log-api","v4.3.1","Absent"),
                dict(spec=dict(appReleases=[dict(chartVersions=[dict(version="v4.4.6")])])),
                dict(metadata=dict(name="log-api-v4.4.6"))]) as query:
            MODULE.wait_uploaded(dict(waitTimeout=5,timeout=5,pollInterval=0,**{"global":{}}),[item])
            self.assertEqual(query.call_count,3)

    def test_wait_for_exact_uploaded_version(self):
        item = dict(name="nfs",_archive="test",package=dict(appID="nfs",appVersion="v4.4.23"))
        with patch.object(MODULE, "kubectl_get_json", side_effect=[
                self.base("nfs","v4.4.20","Ready"), self.base("nfs","v4.4.23","Ready")]) as query:
            MODULE.wait_uploaded(dict(waitTimeout=5,timeout=5,pollInterval=0,**{"global":{}}),[item])
            self.assertEqual(query.call_count,2)

    def test_logging_prerequisites(self):
        with self.assertRaisesRegex(ValueError,"log-storage-operator"):
            self.route(dict(name="logclickhouse",targetCluster="global"),[{}])
        config = dict(storage=dict(type="Standard"),crossClusterDependency=dict(logstorage="global"))
        item = dict(name="logagent",targetCluster="global",config=config,package=dict(appID="log-agent"))
        with self.assertRaisesRegex(ValueError,"PlatformLogForward"):
            self.route(item,[{},dict(status=dict(conditions=[]))])
        condition = dict(type="Ready",status="True")
        self.assertFalse(self.route(item,[self.base("log-agent","v4.4.8","Ready"),
            dict(status=dict(conditions=[condition])),dict(items=[]),{}]))
        self.assertEqual(item["version"],"v4.4.8")

    def test_logagent_asset_before_forward(self):
        item = dict(name="logagent", targetCluster="global", package=dict(appID="log-agent"))
        base = self.base("log-agent", "v4.4.8", "Absent")
        self.assertTrue(self.route(item, [base, dict(items=[])], step="push"))
        self.assertEqual(item["_archive"], "log-agent.amd64.v4.4.8.tgz")
        with self.assertRaisesRegex(ValueError, "Standard"):
            self.route(item, [base], step="apply")

class CompletedPodTests(unittest.TestCase):
    def test_completed_and_running(self):
        op = {"verifyPods": {"enabled": True, "namespaces": ["demo"], "labelSelector": "", "required": True}}
        for phase, ready, expected in [("Succeeded", False, True), ("Running", False, False), ("Running", True, True), ("Failed", False, False)]:
            pod = {"status": {"phase": phase, "containerStatuses": [{"ready": ready}]}}
            with patch.object(MODULE, "kubectl_get_json", return_value={"items": [pod]}):
                self.assertEqual(MODULE.verify_pods({}, op, 10)["ready"], expected)


if __name__ == "__main__":
    unittest.main()
