import sys
import hashlib
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from servicemesh import demo, packages
from modules import plan

sys.path.insert(0, str(demo.CLI / "global-orchestrator"))
import global_orchestrator as global_flow


class MeshTests(unittest.TestCase):
    def test_versions(self):
        for version, tag in [("4.4.1", "v4.4.3"), ("4.4.2", "v4.4.11"), ("4.5.2", "v4.5.12")]:
            result = plan("servicemesh", version)
            self.assertEqual(result["entry"], "servicemesh/demo.py")
            self.assertEqual(result["servicemesh"]["packages"]["multus"]["version"], tag)
            self.assertNotIn("defaultDemoLogging", result)
        self.assertEqual(plan("servicemesh", "4.5.1")["status"], "BLOCKED")

    @patch("servicemesh.packages.time.sleep")
    def test_catalog_registration(self, sleep):
        tag = "v2.2.0-r1"
        entry = {"metadata": {"name": "other"}, "status": {"catalogSource": "platform"}}
        rows = []
        def query(resource, *args):
            if resource == "catalogsource":
                return {"status": {"connectionState": {"lastObservedState": "READY"}}}
            return {"items": rows}
        with self.assertRaises(ValueError):
            packages.catalog_ready(query, tag)
        self.assertEqual(sleep.call_count, 11)
        rows.append(entry)
        self.assertFalse(packages.catalog_ready(query, tag))
        entry["metadata"]["name"] = packages.OP
        entry["status"].update(catalogSourceNamespace="cpaas-system",
                               channels=[{"name": "stable", "currentCSV": packages.OP + "." + tag}])
        self.assertTrue(packages.catalog_ready(query, tag))
        with self.assertRaises(ValueError):
            packages.catalog_ready(query, "v2.1.0")

    @patch("servicemesh.packages.time.sleep")
    def test_catalog_recovery(self, sleep):
        tag = "v2.2.0-r1"
        with patch.object(packages, "catalog_snapshot", side_effect=[
                RuntimeError('server doesn\'t have a resource type "packagemanifest"'),
                ValueError("Operator 目录数据不完整"), True]):
            self.assertTrue(packages.catalog_ready(Mock(), tag))
            self.assertEqual(sleep.call_count, 2)
        with patch.object(packages, "catalog_snapshot", side_effect=ValueError("来源冲突")):
            with self.assertRaisesRegex(ValueError, "来源冲突"):
                packages.catalog_ready(Mock(), tag)
            self.assertEqual(sleep.call_count, 2)

    def test_parallel_transfers(self):
        for publish in (False, True):
            gate = threading.Barrier(4, timeout=3)
            def transfer(values, folder, push):
                self.assertEqual(push, publish)
                packages.parallel(lambda name: gate.wait(), ["multus", packages.OP, packages.KIALI])
            action = "run_bootstrap_packages" if publish else "run_download_installer"
            with patch.object(packages, "stage_packages", transfer), patch.object(
                    global_flow, action, side_effect=lambda *args: gate.wait()):
                global_flow.with_mesh_packages({}, {}, Path("state"), None, publish)

    def test_failed_transfer(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(packages, "stage_packages", side_effect=ValueError), \
                patch.object(global_flow, "run_bootstrap_packages"):
            state = {}
            with self.assertRaises(ValueError):
                global_flow.with_mesh_packages({}, state, Path(tmp)/"state", None, True)
            self.assertEqual(state["stages"]["bootstrapPackages"]["status"], "failed")

    def test_ready_order(self):
        m = object.__new__(demo.Mesh)
        m.packages = packages.selection("4.4.2")
        m.values = {"installerHost": {"demoMesh": True}}
        m.get = Mock(return_value={"status":{"conditions":[{"type":"Health","status":"True"}],
                                             "charts":{"acp/chart-kube-ovn":{"installedRevision":"v4.4.17"}}}})
        m.install = Mock()
        m.sail = Mock()
        m.kube = Mock()
        m.control_plane()
        self.assertEqual([c.args[0] for c in m.install.call_args_list], ["multus",packages.OP])
        self.assertEqual([c.args[0] for c in m.sail.call_args_list], ["IstioCNI", "Istio"])
        m.sail = Mock(side_effect=RuntimeError)
        with self.assertRaises(RuntimeError):
            m.control_plane()
        self.assertEqual(m.sail.call_count, 1)

    def test_injection_and_routing(self):
        m = object.__new__(demo.Mesh)
        m.run = "test"
        m.ensure_project = Mock()
        pods = [dict(metadata=dict(name=v, labels=dict(version=v)),
                     status=dict(containerStatuses=[dict(name="istio-proxy", ready=True)]))
                for v in ("v1", "v2", "client")]
        m.get = lambda kind, *args: {"items":pods} if kind=="pods" else {}
        def kube(*args, data=None):
            if data:
                meta = data["metadata"]
                self.assertEqual(meta.get("namespace", meta["name"]), "acp-mesh")
                if data["kind"] == "Namespace":
                    self.assertEqual(meta["labels"]["istio-injection"], "enabled")
                    self.assertEqual(meta["labels"]["cpaas.io/project"], "acp-demo-project")
            return "v2" if "--header" in args else "v1"
        m.kube = kube
        self.assertEqual(m.demo()["routes"], ["v1","v2"] * 3)
        pods[1]["status"]["containerStatuses"] = []
        with self.assertRaisesRegex(RuntimeError, "Sidecar"):
            m.demo()
        m.get = Mock(return_value={"metadata":{"labels":{}}})
        with self.assertRaisesRegex(RuntimeError, "拒绝接管"):
            m.demo()

    def test_wire_transfer(self):
        from servicemesh.transfer_node import send
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / "test.tgz"
            src.write_bytes(b"transfer" * 500000)
            digest = hashlib.sha256(src.read_bytes()).hexdigest()
            addr = "127.0.0.1"
            target = root / "plugins" / src.name
            receiver = Path(__file__).with_name("transfer_node.py")
            with subprocess.Popen([sys.executable,receiver,"receive",addr,addr,
                                   root / "cache",target], stdout=subprocess.PIPE, text=True) as server:
                port, pin = server.stdout.readline().split()
                send(addr,port,pin,src)
                self.assertEqual(server.wait(timeout=15),0)
            self.assertEqual(target.read_bytes(),src.read_bytes())

    def test_cloud_download(self):
        import cloud_archive
        content = b"unit test"
        url = "https://packages.invalid/example-bucket/test/test.tgz"
        origin = "http://object-internal.invalid/example-bucket/test/test.tgz"
        headers = ('content-length: 9\netag: "' + hashlib.md5(content).hexdigest() + '"').encode()
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp)/"test.tgz"
            dest.write_bytes(content)
            with patch.object(subprocess,"check_output",side_effect=[origin.encode(),b""]):
                cloud_archive.fetch(url,dest)
            for redirect in ("https://other.invalid/archive", origin+"x"):
                with patch.object(subprocess,"check_output",side_effect=[redirect.encode()]):
                    with self.assertRaisesRegex(ValueError,"redirect"):
                        cloud_archive.fetch(url,dest)

    def test_same_csv_multiple_channels(self):
        from package_guard import package_actions, Inventory
        name = packages.OP
        channels = [dict(tag="v2.2.0-r1", channel=c, artifactStatus="Ready") for c in ("stable-2.2","stable")]
        base = dict(status=dict(artifacts=[dict(name=name, channels=channels)]))
        def actions():
            return package_actions([name],base,[],[],inventory=Inventory("4.4.2"))
        self.assertEqual(actions()[name],"ready")
        channels[1]["artifactStatus"] = "Absent"
        self.assertEqual(actions()[name],"upload")
        channels[0]["channel"] = "stable"
        with self.assertRaises(ValueError):
            actions()

class KialiTests(unittest.TestCase):
    def test_versions_and_operator(self):
        for version in packages.VERSIONS:
            pkg = packages.selection(version)[packages.KIALI]
            self.assertEqual(pkg["archive"], "kiali-operator.stable.amd64.v2.27.1-r0.tgz")
            cfg = demo.extension(packages.KIALI,pkg["version"],"127.0.0.1",version,Path("."),"/tmp/a")
            self.assertEqual(cfg["extensions"]["operators"][0]["namespace"],"kiali-operator")

    def test_parallel_kiali(self):
        from servicemesh import kiali
        mesh = object.__new__(demo.Mesh)
        mesh.values = {"installerHost":{"demoMesh":True}}
        first = threading.Barrier(4,timeout=3)
        last = threading.Barrier(2,timeout=3)
        mesh.install = lambda name: first.wait()
        mesh.control_plane = mesh.images = first.wait
        mesh.demo = lambda: (last.wait(),{"routes":[]})[1]
        with tempfile.TemporaryDirectory() as folder, patch.object(kiali,"monitoring",lambda mesh:first.wait()), \
                patch.object(kiali,"deploy",lambda *args:(last.wait(),"console")[1]), patch.object(kiali,"traffic",return_value={}):
            mesh.folder = Path(folder)
            self.assertEqual(mesh.deploy()["kialiURL"],"console")

    def test_config(self):
        from servicemesh import kiali
        m = Mock(run="example")
        info = dict(clusterName="global",platformURL="https://example.org",oidcClientSecretRef="oidc",
                    oidcIssuer="https://example.org/dex",systemAlbIngressClassName="alb")
        data = {"cm":{"data":info},"secret":{"data":{"client-id":"YQ==","client-secret":"Yg==",
                "ca.crt":"Yw==","username":"ZA==","password":"ZQ=="}}}
        m.get.side_effect=lambda kind,*args: {} if "--ignore-not-found" in args else data[kind]
        kiali.monitors(m)
        url=kiali.configure(m,dict(address="https://metrics",basicAuth=dict(secretName="monitor")))
        self.assertEqual(url,"https://example.org/clusters/global/kiali")
        spec=m.kube.call_args.kwargs["data"]["spec"]
        self.assertEqual(spec["auth"]["strategy"],"openid")
        self.assertEqual(spec["external_services"]["prometheus"]["url"],"https://metrics")
        self.assertNotIn("ZQ==",str(spec))
        m.get.side_effect=None
        m.get.return_value={"metadata":{"labels":{}}}
        with self.assertRaises(RuntimeError):
            kiali.monitors(m)

    def test_generated_traffic(self):
        from servicemesh import kiali
        client = next(item for item in demo.workloads() if item["metadata"]["name"]=="client")
        cmd = client["spec"]["template"]["spec"]["containers"][0]["command"]
        subprocess.run(["sh","-n","-c",cmd[2]],check=True)
        self.assertIn("x-demo: canary",cmd[2])
        self.assertIn("1 2 3 4",cmd[2])
        rows = [dict(metric=dict(source_workload="client",destination_workload="echo-"+v,
                        response_code=code),value=[0,r]) for v,code,r in
                [("v1","200","0.8"),("v2","500","1"),("v2","200","0.2")]]
        self.assertEqual(kiali.rates(rows[:2])["echo-v2"],0)
        self.assertEqual(kiali.rates(rows),{"echo-v1":0.8,"echo-v2":0.2})
