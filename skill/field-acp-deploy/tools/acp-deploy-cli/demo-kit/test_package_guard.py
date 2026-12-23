import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import package_guard as g
from demo_checks import stages


class PackageGuardTests(unittest.TestCase):
    def test_patch_isolation(self):
        for patch_version, tag in [("4.4.1", "v4.4.10"), ("4.4.2", "v4.4.28")]:
            self.assertEqual(g.expected_version("prometheus", g.demo_inventory(patch_version)), tag)

    def test_core_and_extensions(self):
        with tempfile.TemporaryDirectory() as d, patch.object(g.resolver, "resolve_one") as lookup:
            g.preflight(Path(d))
            self.assertEqual(g.expected_version("metallb"), "v4.4.13")
            self.assertEqual(g.expected_version("envoy-gateway-operator"), "v1.8.4-build.20261130183036")
            with self.assertRaisesRegex(ValueError, "Core"):
                g.resolve(["metallb"],Path(d)/"test.json")
            lookup.assert_not_called()

    def test_ready_absent_installed(self):
        def actions(name, state, moduleinfos=[]):
            channel = dict(default=True,artifactStatus=state,tag=g.expected_version(name))
            base = dict(status=dict(artifacts=[dict(name=name,channels=[channel])]))
            return g.package_actions([name],base,moduleinfos,[])[name]
        self.assertEqual(actions("metallb","Ready"),"ready")
        self.assertEqual(actions("topolvm-operator","Absent"),"upload")
        self.assertEqual(actions("acp-storage-operator","Ready"),"ready")
        with self.assertRaisesRegex(ValueError,"Core"):
            actions("metallb","Absent")
        module = dict(metadata=dict(labels={"cpaas.io/cluster-name":"global","cpaas.io/module-name":"gatewayapi-plugin"}),
                      spec=dict(version="v4.4.13"),status=dict(phase="Running"))
        self.assertEqual(actions("gatewayapi-plugin","Ready",[module]),"installed")

    def test_complete_ready_inventory(self):
        for version, count in (("4.4.1",128),("4.4.2",129)):
            inventory = g.Inventory(version)
            self.assertEqual(len(inventory.catalog),count)
            for name in inventory.catalog:
                with self.subTest(version=version,name=name):
                    tag, archive = inventory.select(name,name,[])
                    channel = dict(tag=tag,artifactStatus="Ready")
                    base = dict(status=dict(artifacts=[dict(name=name,channels=[channel])]))
                    actions = g.package_actions([name],base,[],[],inventory=inventory)
                    self.assertIn(actions[name], ("ready","plugin-managed"))
                    if name in inventory.core:
                        self.assertFalse(archive)

    def test_storage_order(self):
        order = stages(dict(selected=[dict(execution=dict(demoIds=["stateful-storage"]))]))
        self.assertEqual(order["verify-storage"][:3], ["disks","operators acp-storage-operator topolvm-operator","storage"])

    def test_orchestration(self):
        import json, os, runpy, shutil, sys, yaml
        old = Path.cwd()
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            kit = base / "demo-kit"
            kit.mkdir()
            script = kit / "container/global-demo.py"
            script.parent.mkdir()
            shutil.copyfile(g.KIT / "container" / script.name, script)
            shutil.copytree(g.KIT / "templates", kit / "templates")
            job = base / "global-orchestrator/jobs/demo-test"
            job.mkdir(parents=True)
            out = base / "submissions/demo-test"
            out.mkdir(parents=True)
            (out / "env.yaml").write_text("acp: {namespace: demo}")
            (job / "spec.yaml").write_text("acpVersion: 4.4.2")
            (job / "global-values-demo-test.yaml").write_text("global: {admin: {username: test, password: fixture}}")
            (job / "instances-state.json").write_text(json.dumps({"instances":[dict(instanceID=str(i), privateIP=f"192.0.2.{i}", instanceName="global-master" if i==1 else f"global-worker-{i-1:02d}") for i in range(1,6)]}))
            calls = []
            packages = {}
            names = g.STORAGE + g.NETWORK + ["prometheus"]
            for name in names:
                archive = name + ".amd64." + g.expected_version(name) + ".tgz"
                packages[name] = dict(archive=archive, url="https://example.invalid/"+archive)
            def shell(args, **kwargs):
                cmd = args[-1]
                if "df -Pk" in cmd:
                    self.assertTrue(args[-2].startswith("root@192.0.2."))
                    return str(36*1024**2)
                if cmd == "kubectl get nodes -o json":
                    return json.dumps({"items": [dict(metadata=dict(name=f"192.0.2.{i}"), spec={},
                        status=dict(conditions=[dict(type="Ready", status="True")],
                                    allocatable=dict(cpu="8", memory="16Gi"))) for i in range(2,6)]})
                if cmd == "kubectl get pods -A -o json":
                    return '{"items":[]}'
                if cmd == g.inventory_command():
                    product=dict(status=dict(artifacts=[dict(name=n,channels=[dict(
                        default=True,tag=g.expected_version(n),artifactStatus="Absent" if n in g.STORAGE else "Ready")]) for n in names]))
                    return json.dumps([product,{"items":[]},{"items":[]}])
                if "get secret" in cmd:
                    return '{"data":{"username":"dGVzdA==","password":"dGVzdA=="}}'
                for n in names:
                    csv = n+"."+packages[n]["archive"].split(".amd64.")[-1][:-4]
                    if cmd.startswith("kubectl get packagemanifest "+n+" "):
                        return json.dumps(dict(status=dict(channels=[dict(name="alpha" if n=="topolvm-operator" else "stable",currentCSV=csv)])))
                    if (n+"-subs" in cmd or ("subscription.operators.coreos.com acp-storage-operator " in cmd and n=="acp-storage-operator")) and "--ignore-not-found" not in cmd:
                        return csv
                return ""
            import threading
            simultaneous = threading.Barrier(2,timeout=5)
            def execute(args, **kwargs):
                item = yaml.safe_load(Path(args[3]).read_text())
                data = item["extensions"]
                obj, = data["plugins"] + data["operators"]
                name = obj["name"]
                if args[-2]=="push":
                    self.assertEqual(kwargs["env"]["ACP_TRANSFER_LIMIT"], "2")
                    self.assertTrue(item["violet"]["workingDirectory"].endswith("/demo-test/"+name))
                    self.assertEqual(item["run"]["pollIntervalSeconds"],5)
                    if name in ("topolvm-operator","acp-storage-operator"):
                        simultaneous.wait()
                calls.append((name,args[-2]))
                self.assertEqual(bool(data["plugins"]), name in ["metallb","gatewayapi-plugin","prometheus"])
                self.assertEqual(obj["targetCluster"],"global")
                if name=="prometheus":
                    storage = obj["config"]["storage"]
                    self.assertEqual((storage["nodes"],storage["capacity"]),(["192.0.2.5"],30))
                if name=="topolvm-operator":
                    self.assertEqual(obj["subscriptionName"],name)
                    self.assertFalse(obj["verifyPods"]["enabled"])
                if name=="acp-storage-operator":
                    self.assertEqual((obj["channel"],obj["namespace"],obj["subscriptionName"]),("stable","acp-storage","acp-storage-operator"))
            try:
                with patch.object(sys,"argv",[str(script),"demo-test","operators"]), patch.object(g,"resolve",return_value=packages), patch("subprocess.check_output",shell), patch("subprocess.run",execute):
                    runpy.run_path(str(script),run_name="__main__")
            finally:
                os.chdir(old)
            self.assertCountEqual([x for x in calls if x[1]=="push"], [(n,"push") for n in g.STORAGE])
            for i,(name,phase) in enumerate(calls):
                if phase=="apply" and name in g.STORAGE:
                    self.assertIn((name,"push"),calls[:i])
            self.assertCountEqual([x for x in calls if x[1]!="push"], [(n,s) for n in names if n not in g.FOUNDATION_PACKAGES + ["topolvm-operator","metallb-operator"] for s in ("apply","wait","verify")])
