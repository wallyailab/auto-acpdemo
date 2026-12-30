#!/usr/bin/env python3
"""Run only the ACP 4.5.1 logging rehearsal. No job, credentials or network required."""
from pathlib import Path
import sys
from unittest.mock import Mock, patch
import yaml

CLI = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(CLI / "demo-kit/logging"))
import simulate as sim
from run_progress import write, read
from acp_deploy_common.scenario_policy import resolve
from packages import selection, guard, policy45
import ck452

resolve_source = guard.resolve


class Logging451(sim.Rehearsal):
    version = "4.5.1"
    explicit_trial = False
    mirror = "192.0.2.25"

    def setUp(self):
        super().setUp()
        j = self.job
        self.mirror_checks = []
        self.targets = []
        self.disk_ok = True
        j.push_env = Mock(wraps=type(j).push_env.__get__(j))
        self.values = j.job / f"global-values-{j.run}.yaml"
        self.values.write_text(yaml.safe_dump(dict(
            installerHost=dict(ip=j.master, mirror=dict(privateIP=self.mirror, instanceID="offline-mirror")),
            **{"global": dict(admin=dict(username="mock", password="offline-platform"),
                             registry=dict(domain=self.mirror, username="test-registry"))})))
        (j.job / "registry-password").write_text("offline-registry")
        rows = [dict(groupKey="global-master",instanceName="global-master-01",
                     privateIP=j.master,instanceID="master"),
                dict(groupKey="global-registry",instanceName="global-registry-01",
                     privateIP=self.mirror,instanceID="offline-mirror")]
        rows.extend(dict(groupKey="global-worker",instanceName=f"global-worker-{n:02d}",
                         privateIP=f"192.0.2.{8+n}",instanceID=f"worker-{n}") for n in range(1,5))
        write(j.job / "instances-state.json",dict(instances=rows))

    def ssh(self,cmd,host=None):
        if host:
            self.assertEqual(host,self.mirror)
            self.assertIn("mountpoint -q /cpaas/registry",cmd)
            self.assertIn("/dev/vdb",cmd)
            self.assertIn("4096",cmd)
            self.mirror_checks.append(host)
            if not self.disk_ok:
                raise ValueError("模拟仓库磁盘不符")
            return ""
        self.assertNotIn("/cpaas/minio",cmd)
        return super().ssh(cmd)

    def dispatch(self,argv,**opts):
        if "--step" in argv:
            config = yaml.safe_load(Path(argv[argv.index("--values")+1]).read_text())
            self.assertEqual(config["acpVersion"],self.version)
            self.assertEqual(config["registry"]["address"], self.mirror)
            self.assertEqual(config["global"]["host"]["ip"],self.job.master)
            self.assertNotIn(":11443",str(config))
            self.assertNotIn("offline-registry",str(config))
            self.assertEqual(opts["env"]["ACP_REGISTRY_USERNAME"],"test-registry")
            self.assertEqual(opts["env"]["ACP_REGISTRY_PASSWORD"],"offline-registry")
            self.assertEqual(opts["env"]["ACP_TRANSFER_LIMIT"],"2")
            self.targets.append(self.mirror)
        return super().dispatch(argv,**opts)

    def test_intranet_prefetch_and_push_overlap(self):
        # Each pair must reach the same barrier before either can finish.
        import threading
        job = self.job
        download, upload = job.download, job.upload
        start = threading.Barrier(2, timeout=5)
        push = threading.Barrier(2, timeout=5)
        def prefetch(name):
            if name in (ck452.NAME, "log-api"):
                start.wait()
            return download(name)
        def publish(name, path, env):
            if name in (ck452.NAME, "log-api"):
                push.wait()
            return upload(name, path, env)
        with patch.object(job, "download", side_effect=prefetch):
            self.prepare()
        self.assertEqual(read(self.tmp/"clickhouse-operator.sha256.json")["source"], "mirror")
        self.assertFalse(self.targets)
        with patch.object(job, "upload", side_effect=publish):
            job.prepare("push", sim.UID)
        self.assertEqual(read(self.tmp/"clickhouse-operator.sha256.json")["source"], "mirror")
        self.assertEqual(self.catalog, set(sim.EXPECTED))
        self.assertNotIn("q-signature", "".join(p.read_text() for p in self.tmp.glob("*.json")))

    def test_default_logging_scope(self):
        raw = dict(workflowKind="scenario-workflow",acpVersion=self.version)
        for modules in (["container"],["container","devops"]):
            spec = resolve(dict(raw,demoModules=modules))
            self.assertTrue(spec["loggingDeploy"] and spec["loggingPackages"])
        self.assertFalse(resolve(dict(raw,demoModules=["devops"])).get("loggingDeploy"))
        self.assertFalse(resolve(dict(raw,loggingDeploy=False)).get("loggingDeploy"))
        self.assertFalse(resolve(raw,submitted=True).get("loggingDeploy"))

    def test_full(self):
        super().test_full()
        self.assertEqual(self.targets,[self.mirror]*5)
        self.assertEqual(self.mirror_checks,[self.mirror])
        self.assertEqual(read(self.tmp/"logging-node.json")["ip"],"192.0.2.11")
        self.assertEqual(read(self.tmp/"push.json")["acpVersion"],self.version)

    def test_registry_is_not_master(self):
        conf = yaml.safe_load(self.values.read_text())
        conf["global"]["registry"]["domain"]=self.job.master
        self.values.write_text(yaml.safe_dump(conf))
        with self.assertRaisesRegex(ValueError,"独立仓库"):
            self.call("install")
        self.assertFalse(self.targets or self.pv)

    def test_wrong_registry_disk_blocks_push(self):
        self.disk_ok=False
        with self.assertRaisesRegex(ValueError,"仓库磁盘"):
            self.call("install")
        self.assertFalse(self.targets or self.pv)

    def test_log_mirror_listing(self):
        for spec in self.job.specs.values():
            app, archive = spec["appID"], spec["archive"]
            series = "v4.5" if app == ck452.NAME else "v4.4"
            folder = f"/example-bucket/{app}/{series}/"
            self.assertEqual(guard.resolver.package_prefix(archive), f"{app}/{series}/")
            url = folder + archive
            page = f'<a href="{url}.sig"></a><a href="{url}"></a>'
            with patch.object(guard.resolver.urllib.request, "urlopen",
                              side_effect=lambda *a, **kw: sim.io.BytesIO(page.encode())):
                entry = resolve_source([app], self.tmp/(app+".source.json"), self.job.inv)[app]
            self.assertEqual(entry["url"], guard.BASE.rstrip("/") + url + "?download=1")

    def test_signature_only_is_not_archive(self):
        archive = ck452.ARCHIVE
        url = f"/example-bucket/{ck452.NAME}/v4.5/{archive}"
        for suffix in (".sig", ".sha256", ".old"):
            page = f'<a href="{url}{suffix}"></a>'
            with self.assertRaises(ValueError):
                guard.resolver.find_archive(page, archive, guard.BASE)

    def test_material_lock(self):
        self.assertFalse(any(n.startswith("log-quickstart.") for n in self.job.inv.files))
        for archive in sim.EXPECTED.values():
            inv = guard.Inventory(self.version)
            inv.files = set(inv.files) - {archive}
            with self.assertRaises(ValueError):
                selection(inv)
        inv = guard.Inventory(self.version)
        inv.files = set(inv.files) | {ck452.ARCHIVE.replace("4.5.2","4.5.1")}
        with self.assertRaises(ValueError):
            selection(inv)

    def test_quickstart_fingerprint(self):
        with self.assertRaisesRegex(ValueError,"Quickstart"):
            policy45().validate(self.job.inv,sim.qs.LOCAL_BUNDLE.name,"0"*64)

    def test_job_default_bundle(self):
        run = self.job.run
        job = self.tmp / "global-orchestrator/jobs" / run
        job.mkdir(parents=True)
        (self.tmp / ".ssh").mkdir(mode=0o700)
        (self.tmp / ".ssh/id_rsa").touch(mode=0o600)  # Offline path check only
        (job / "spec.yaml").write_text(yaml.safe_dump(dict(runId=run, acpVersion=self.version,
                                              scenarioKey="quick-create-democluster")))
        write(job / "instances-state.json", read(self.tmp / "instances-state.json"))
        with patch.object(sim.pk, "CLI", self.tmp), patch.object(sim.pk, "transport"):
            actual = type(self.job)(run)
            self.assertEqual(actual.master, self.job.master)
            self.assertEqual(actual.specs, self.job.specs)
            self.assertIsNone(actual.bundle)
            actual.stage_bundle()
            self.assertEqual((actual.out / sim.qs.LOCAL_BUNDLE.name).read_bytes(),
                             sim.qs.LOCAL_BUNDLE.read_bytes())
        self.job.bundle = None
        self.prepare()
        with patch.object(sys, "argv", ["quickstart.py", "install", "--run-id", run,
                                        "--job-access", "--yes"]):
            old = sim.os.umask(0o077)
            try:
                sim.qs.main()
            finally:
                sim.os.umask(old)
        self.assertEqual(read(self.tmp/"logging-acceptance.json")["status"], "PASS")

    def test_push_failure_then_resume(self):
        self.prepare()
        upload = self.job.upload
        def fail_agent(name, path, env):
            if name == "logagent":
                raise RuntimeError("模拟推送失败")
            return upload(name, path, env)
        with patch.object(self.job, "upload", side_effect=fail_agent):
            with self.assertRaisesRegex(RuntimeError, "logagent"):
                self.call("install")
        self.assertEqual(read(self.tmp/"push.json")["status"], "BLOCKED")
        self.assertEqual(self.catalog, set(sim.EXPECTED) - {"logagent"})
        self.assertFalse(self.modules or self.pv)
        with patch.object(self.job, "upload", wraps=upload) as retry:
            self.call("install")
            retry.assert_called_once()
            self.assertEqual(retry.call_args.args[0], "logagent")

    def test_forward_blocks_agent(self):
        self.prepare()
        def unready(kind, *args):
            if kind == "platformlogforward":
                return dict(status=dict(conditions=[]), spec=dict(output=dict(type="clickhouse")))
            return self.query(kind, *args)
        with patch.object(sim.qs, "get", side_effect=unready):
            with self.assertRaisesRegex(ValueError, "日志转发"):
                self.call("install")
        self.assertIn("install.sh", self.events)
        self.assertNotIn("logagent", self.events)
        self.assertFalse((self.tmp/"logging-acceptance.json").exists())

    def test_unready_collector_blocks_acceptance(self):
        self.prepare()
        def unready(kind, *args):
            if kind == "pod":
                return dict(items=[dict(status=self.ready),dict(status=dict(conditions=[]))])
            return self.query(kind, *args)
        with patch.object(sim.qs, "get", side_effect=unready):
            with self.assertRaisesRegex(ValueError, "采集 Pod"):
                self.call("install")
        self.assertIn("logagent", self.events)
        self.assertFalse((self.tmp/"logging-acceptance.json").exists())

    def test_catalog_push_route(self):
        name = ck452.NAME
        item=dict(name=name,channel="stable",targetCluster="global",namespace="cpaas-system",
                  trialCK452=True,package=dict(appID=name,appVersion="v4.5.2"),
                  apply=dict(enabled=False),push=dict(enabled=True))
        values=dict(acpVersion=self.version,extensions=dict(operators=[item]))
        def lookup(target,cmd,timeout):
            return self.query(*cmd[1:])
        with patch.object(sim.qs.ce,"kubectl_get_json",side_effect=lookup):
            self.assertTrue(sim.qs.ce.route_extensions(values,{"global":{}},"push"))
            self.assertEqual(item["_archive"],ck452.ARCHIVE)
            self.catalog.add(name)
            self.assertFalse(sim.qs.ce.route_extensions(values,{"global":{}},"push"))


if __name__=="__main__":
    sim.main()
