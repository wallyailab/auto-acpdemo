import sys, unittest, yaml
from pathlib import Path

kit = Path(__file__).resolve().parent
sys.path.insert(0, str(kit))
from demo_checks import network_ok, storage_ok, check_classes, stages


class Acceptance(unittest.TestCase):
    def test_storage(self):
        sc = yaml.safe_load((kit / "container/templates/topolvm-default.yaml").read_text())
        self.assertEqual(
            sc["metadata"]["annotations"][
                "storageclass.kubernetes.io/is-default-class"
            ],
            "true",
        )
        check_classes([sc])
        sc["metadata"]["name"] = "other"
        with self.assertRaises(ValueError):
            check_classes([sc])

    def test_partial_storage(self):
        node = dict(
            node="worker",
            successClasses=[
                dict(
                    state="Ready",
                    vgName="acp_demo_vg",
                    deviceStates=[dict(name="/dev/vdb", state="Online")],
                )
            ],
        )
        storage_ok([node], ["worker"])
        with self.assertRaises(ValueError):
            storage_ok([node], ["worker", "missing"])

    def test_vip(self):
        vip = "10.1.2.3"

        def condition(k):
            return dict(type=k, status="True", observedGeneration=1)

        gw = dict(
            metadata=dict(generation=1, name="gateway"),
            status=dict(
                conditions=[condition("Programmed")], addresses=[dict(value=vip)]
            ),
        )
        parent = dict(
            parentRef=dict(name="gateway"),
            conditions=[condition("Accepted"), condition("ResolvedRefs")],
        )
        route = dict(metadata=dict(generation=1), status=dict(parents=[parent]))
        svc = dict(
            metadata=dict(
                name="envoy",
                namespace="controller",
                labels={"gateway.envoyproxy.io/owning-gateway-name": "gateway"},
            ),
            spec=dict(type="LoadBalancer"),
            status=dict(loadBalancer=dict(ingress=[dict(ip=vip)])),
        )
        l2 = dict(
            status=dict(
                serviceName="envoy", serviceNamespace="controller", node="worker"
            )
        )
        network_ok(gw, route, [svc], [l2], vip)
        with self.assertRaises(ValueError):
            network_ok(gw, route, [svc], [], vip)
        route["metadata"]["generation"] = 2
        with self.assertRaises(ValueError):
            network_ok(gw, route, [svc], [l2], vip)
        route["metadata"]["generation"] = 1
        svc["spec"]["type"] = "NodePort"
        with self.assertRaises(ValueError):
            network_ok(gw, route, [svc], [l2], vip)

    def test_scope(self):
        plan = dict(selected=[dict(execution=dict(demoIds=["stateful-storage"]))])
        self.assertEqual(list(stages(plan)), ["verify-storage"])
        plan["requiredChecks"] = []
        with self.assertRaises(ValueError):
            stages(plan)


class StorageManagement(unittest.TestCase):
    def test_missing_console_subscription(self):
        from container.storage import console_ready
        def missing(cmd, timeout):
            self.assertIn("subscription.operators.coreos.com acp-storage-operator ", cmd)
            self.assertNotIn("-subs", cmd)
            return "\ntopolvm-operator.v1\n{}\n{}"
        with self.assertRaisesRegex(ValueError, "acp-storage-operator"):
            console_ready(missing, ["worker"], lambda _: "v1")

    def test_missing_management_status(self):
        from container.storage import ready, groups, cluster
        self.assertFalse(ready({"status":{"phase":"Ready"}}, lambda _: "v1"))
        target = cluster(["worker"])
        self.assertEqual(target["kind"], "StorageCluster")
        self.assertEqual(target["spec"]["topolvm"]["managedResources"]["topoLVMCluster"]["reconcilePolicy"],"CreateOnce")
        with self.assertRaises(ValueError):
            groups(target, ["worker"])
