"""Synthetic inventory only. No calls to kubectl, SSH or the installer."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock
import quickstart as qs
import local_disk as disk
from run_progress import write


class LocalVolumes(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.cfg = qs.read_settings(qs.HERE / "poc.yaml")
        self.uid = "12345678-1111-2222-3333-000000000000"
        self.rows = [dict(privateIP=f"192.0.2.{i}", instanceID=f"vm-{i}", instanceName=f"global-worker-0{i}")
                     for i in (3, 4)]
        nodes = [dict(metadata=dict(name=r["privateIP"], uid=r["instanceID"], labels={"kubernetes.io/hostname": r["instanceID"]}),
                      spec={}, status=dict(addresses=[dict(type="InternalIP", address=r["privateIP"])],
                        conditions=[dict(type="Ready", status="True")], allocatable=dict(cpu="8", memory="16Gi")))
                 for r in self.rows]
        self.data = dict(nodes=nodes, pods=[], storageclass=[], pv=[])
        self.ssh = Mock(return_value=str(34*1024**2))
        self.create = Mock()

    def prepare(self, apply=True):
        disk.prepare(self.cfg, self.uid, self.folder, self.rows, lambda key, *args: {"items": self.data[key]},
                     self.ssh, self.create, apply)

    def test_independent_local_volumes(self):
        self.prepare(False)
        self.create.assert_not_called()
        self.assertFalse(list(self.folder.iterdir()))
        self.prepare()
        sc, *pvs = [c.args[0] for c in self.create.call_args_list]
        self.assertEqual(sc["provisioner"], "kubernetes.io/no-provisioner")
        self.assertEqual(sc["volumeBindingMode"], "WaitForFirstConsumer")
        self.assertEqual(len({v["spec"]["local"]["path"] for v in pvs}), 4)
        self.assertEqual(sum(int(v["spec"]["capacity"]["storage"][:-2]) for v in pvs), 20)
        for v in pvs:
            self.assertEqual(v["spec"]["persistentVolumeReclaimPolicy"], "Retain")
            self.assertEqual(v["spec"]["nodeAffinity"]["required"]["nodeSelectorTerms"][0]
                             ["matchExpressions"][0]["values"], ["vm-3"])
            v["status"] = {"phase": "Bound"}
            v["spec"]["claimRef"] = {"namespace": "cpaas-system"}
        self.data.update(storageclass=[sc], pv=pvs)
        self.create.reset_mock()
        self.prepare()
        self.create.assert_not_called()
        disk.verify(lambda k: {"items": self.data[k]}, self.uid)
        pvs[0]["status"]["phase"] = "Released"
        with self.assertRaises(ValueError):
            self.prepare()

    def test_no_monitor_collision(self):
        write(self.folder / "prometheus-node.json", {"ip": self.rows[0]["privateIP"]})
        self.prepare()
        self.assertEqual(self.ssh.call_args.args[0], self.rows[1]["privateIP"])

    def test_no_space_or_foreign_class(self):
        self.ssh.return_value = str(27*1024**2)
        with self.assertRaises(ValueError):
            self.prepare()
        self.ssh.return_value = str(34*1024**2)
        self.data["storageclass"] = [dict(kind="StorageClass", metadata=dict(name=disk.CLASS))]
        with self.assertRaises(ValueError):
            self.prepare()
        self.create.assert_not_called()

    def test_node_replacement_and_unsafe_adoption(self):
        self.prepare()
        self.data["nodes"][0]["metadata"]["uid"] = "replacement"
        with self.assertRaisesRegex(ValueError, "迁移"):
            self.prepare()

    def test_essentials_is_independent(self):
        from unittest.mock import patch
        from run_progress import read
        job = Mock(run="example", folder=self.folder)
        inv = qs.package_guard.Inventory("4.4.2")
        with patch.object(qs, "plugin") as apply, patch.object(qs, "get", return_value={"items": []}):
            job.verified_target.return_value = {"log-api": "upload"}
            with self.assertRaises(ValueError):
                qs.install_essentials(job, self.uid, inv, self.cfg)
            apply.assert_not_called()
            job.verified_target.return_value = {"log-api": "ready"}
            qs.install_essentials(job, self.uid, inv, self.cfg)
            apply.assert_called_once_with("log-api", inv, self.cfg)
        self.assertEqual(read(self.folder / "logging-essentials.json")["version"], "v4.4.6")
        self.assertFalse((self.folder / "logging-acceptance.json").exists())

    def test_dynamic_module_names(self):
        from unittest.mock import patch
        inv = qs.package_guard.Inventory("4.4.2")
        row = dict(metadata=dict(name="global-generated-id"), spec=dict(version="v4.4.6"), status=dict(phase="Running"))
        with patch.object(qs, "get", return_value={"items":[row]}):
            with self.assertRaisesRegex(ValueError, "logagent"):
                qs.verify_plugins(inv)
        with patch.object(qs, "get", return_value={"items":[row,row]}):
            with self.assertRaisesRegex(ValueError, "唯一"):
                qs.verify_plugins(inv)

    def test_missing_clickhouse_lists_exact_patch(self):
        from unittest.mock import patch
        for version, tag in (("4.4.1", "v4.5.1"), ("4.4.2", "v4.5.2")):
            with patch.object(qs, "resource_names", return_value=""), self.assertRaisesRegex(
                    ValueError, version + ".*" + tag + ".*停止新装"):
                qs.operators(qs.package_guard.Inventory(version))

    def test_catalog_cannot_substitute_an_unlisted_operator(self):
        from unittest.mock import patch
        inv = qs.package_guard.Inventory("4.4.2")
        def query(kind, *args):
            if kind == "subscriptions.operators.coreos.com":
                return dict(items=[])
            name = args[0]
            tag = "v4.4.0" if name == "clickhouse-operator" else qs.package_guard.expected_version(name, inv)
            return dict(status=dict(catalogSource="platform", channels=[
                dict(name=qs.OPERATORS[name][0], currentCSV=name + "." + tag)]))
        with patch.object(qs, "resource_names", return_value="found"), patch.object(qs, "get", side_effect=query):
            with self.assertRaisesRegex(ValueError, "禁止新装清单外"):
                qs.operators(inv)

    def test_job_preflight_never_pushes(self):
        import sys
        from unittest.mock import patch
        job = Mock(access=dict(applyMode="ssh"))
        data = dict(productbase=dict(spec=dict(version="v4.4.2")), namespace=dict(metadata=dict(uid=self.uid)))
        with patch.object(sys, "argv", ["quickstart.py", "preflight", "--job-access", "--run-id", "example"]), \
             patch("packages.Packages", return_value=job), patch.object(qs, "ACCESS", {}, create=True), \
             patch.object(qs.os, "umask"), patch.object(qs, "get", side_effect=lambda name,*args: data[name]), \
             patch.object(qs.subprocess, "run") as run, patch.object(qs, "resource_names", return_value=""), \
             patch.object(qs, "prepare_local") as prepare:
            with self.assertRaisesRegex(ValueError, "停止新装"):
                qs.main()
            job.verified_target.assert_called_once_with(self.uid)
            run.assert_not_called()
            prepare.assert_not_called()

    def test_managed_deployment_path(self):
        import sys
        from unittest.mock import patch
        from run_progress import read

        job = Mock(run="example", folder=self.folder, access=dict(applyMode="ssh"))
        steps = []
        heads = {"clickhouse-operator": "clickhouse-operator.v4.4.0"}
        ready = {"conditions": [dict(type="Ready", status="True")]}
        objects = dict(productbase=dict(spec=dict(productVersion="v4.4.2")),
                       namespace=dict(metadata=dict(uid=self.uid)), csv=dict(status=dict(phase="Succeeded")),
                       platformlogforward=dict(spec=dict(output=dict(type="clickhouse")), status=ready),
                       pod=dict(items=[dict(status=ready)]))
        def query(kind, *args):
            if kind != "moduleinfo":
                return objects[kind]
            self.assertEqual(args[0], "-l")
            version = "v4.4.6" if "module-name=log-api," in args[1] else "v4.4.8"
            return dict(items=[dict(metadata=dict(name="global-hash"), spec=dict(version=version),
                                    status=dict(phase="Running"))])
        def push(cmd, **kwargs):
            self.assertIn("push", cmd)
            self.assertIn(self.uid, cmd)
            steps.append("push")
        with patch.object(sys, "argv", ["quickstart.py", "install", "--job-access", "--run-id", "example",
                                         "--bundle", "offline.tgz", "--yes"]), \
             patch("packages.Packages", return_value=job), patch.object(qs, "ACCESS", {}, create=True), \
             patch.object(qs, "get", side_effect=query), \
             patch.object(qs.os, "umask"), patch.object(qs.subprocess, "run", side_effect=push), \
             patch.object(qs, "preflight", return_value=heads), patch.object(qs, "operators", return_value=heads), \
             patch.object(qs, "unpack"), patch.object(qs, "install_env"), \
             patch.object(qs, "prepare_local", side_effect=lambda *args: steps.append("local")), \
             patch.object(qs, "plugin", side_effect=lambda name, *args: steps.append(name)), \
             patch.object(qs, "vendor", side_effect=lambda _, name, env: steps.append(name)), \
             patch.object(disk, "verify", side_effect=lambda *args: steps.append("bound")):
            qs.main()
        self.assertEqual(steps, ["push", "local", "log-api", "install.sh", "logagent", "check.sh", "bound"])
        self.assertEqual(read(self.folder / "logging-acceptance.json")["status"], "PASS")
