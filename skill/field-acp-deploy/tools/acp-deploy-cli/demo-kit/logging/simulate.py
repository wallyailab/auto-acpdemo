#!/usr/bin/env python3
"""Offline-only integration rehearsal. Never reads an actual job, kubeconfig or password."""
import contextlib
import io
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch, Mock

import yaml
import quickstart as qs
import packages as pk
import ck452
from run_progress import write, read

UID = "11111111-2222-3333-4444-555555555555"
BASH = shutil.which("bash")
RUN = subprocess.run
EXPECTED = {
    "log-api": "log-api.amd64.v4.4.6.tgz",
    "logagent": "log-agent.amd64.v4.4.8.tgz",
    "strimzi-kafka-operator": "strimzi-kafka-operator.stable.amd64.v4.4.3.tgz",
    "log-storage-operator": "log-storage-operator.alpha.amd64.v4.4.12.tgz",
    ck452.NAME: ck452.ARCHIVE,
}
# Only the pinned, unmodified ck-single shell scripts run as children. PATH contains
# offline text utilities and this strict stateful stub, no ssh, curl, or real kubectl.
KUBECTL = r'''#!/bin/bash
set -eu
ns=""
if [[ $1 == -n ]]; then ns="$2"; shift 2; fi
case "$1" in
 apply) cat > "apply-$(( $(cat count) + 1 )).yaml"
        echo $(( $(cat count) + 1 )) >count ;;
 wait|rollout) exit 0 ;;
 exec) [[ "$*" == *"CREATE DATABASE IF NOT EXISTS observability"* ]] || exit 27
       echo created > db ;;
 get)
  case "$2" in
   csv) case "$ns" in
      cpaas-logging) echo clickhouse-operator.v4.5.2=Succeeded ;;
      kafka-system) echo strimzi-kafka-operator.v4.4.3=Succeeded ;;
      cpaas-system) echo log-storage-operator.v4.4.12=Succeeded ;;
      *) exit 29 ;;
    esac ;;
   deploy) if [[ "$3" == clickhouse-operator ]]; then echo example.invalid/db:v26; else echo True; fi ;;
   chi) echo Completed ;;
   pod) if [[ "$*" == *'phase!='* ]]; then exit 0; fi; echo simulated-pod ;;
   rdstopic) echo Ready ;;
   secret) if [[ "$3" == *cluster-ca-cert ]]; then echo c2ltdWxhdGVk; fi ;;
   plf) [[ -e db ]] || exit 1
        if [[ $# == 3 ]]; then exit 1; fi; echo True ;;
   job) if [[ -z "${MISSING_JOB:-}" ]]; then echo job/schema-migrations; fi ;;
   job/schema-migrations) echo True ;;
   *) echo unsupported >> rejected; exit 31 ;;
  esac ;;
 *) echo unsupported >> rejected; exit 32 ;;
esac
'''


def offline_shell(folder, script, env_file, missing_job=False):
    tools = folder / "offline-bin"
    tools.mkdir(exist_ok=True)
    for name in "awk base64 basename cat cut dirname envsubst grep sed sha256sum wc mkdir".split():
        tool = shutil.which(name)
        if not tool:
            raise RuntimeError(f"缺少本地命令 {name}")
        dest = tools / name
        if not dest.exists():
            dest.symlink_to(tool)
    fake = tools / "kubectl"
    fake.write_text(KUBECTL)
    fake.chmod(0o700)
    if script == "install.sh":
        (folder / "count").write_text("0\n")
    env = dict(PATH=str(tools), HOME=str(folder), KUBECONFIG=os.devnull, LC_ALL="C")
    if missing_job:
        env["MISSING_JOB"] = "1"
    r = RUN([BASH, script, "./" + env_file], cwd=folder, env=env, text=True,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=20)
    if (folder / "rejected").exists() or r.returncode:
        raise RuntimeError("模拟脚本失败 " + script + "\n" + r.stdout[-550:])
    return r.stdout


def query_matches(status, payload, marker, namespace, pod):
    # Synthetic response contract only. A 200, a query echo or kubectl logs is not a result.
    return (status == 200 and isinstance(payload, dict) and isinstance(payload.get("items"), list)
            and any(isinstance(x, dict) and x.get("namespace") == namespace and x.get("pod") == pod
                    and x.get("message") == marker for x in payload["items"]))


class Rehearsal(unittest.TestCase):
    version = "4.4.2"
    explicit_trial = True

    def setUp(self):
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        self.tmp = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        self.events = []
        self.catalog = set()
        self.modules = {}
        self.pv = []
        self.sc = []
        self.stage = False
        self.cached = {}
        self.agent_disconnect = False
        self.ready = {"conditions": [dict(type="Ready", status="True")]}
        self.job = j = object.__new__(pk.Packages)
        j.inv = pk.guard.Inventory(self.version)
        j.specs = pk.selection(j.inv, trial=self.explicit_trial)
        self.assertEqual({n: s["archive"] for n,s in j.specs.items()}, EXPECTED)
        j.run = "offline-" + self.version.replace(".", "")
        j.out = j.folder = j.shared = j.job = self.tmp
        j.master = "192.0.2.1"
        j.bundle = qs.LOCAL_BUNDLE
        j.access = dict(host=dict(ip=j.master), applyMode="ssh")
        j.get = self.query
        j.push_env = Mock(return_value={})
        j.ssh = self.ssh
        write(j.job/"job-state.json", dict(stages={"deploy-global":dict(status="success")}))
        write(j.job/"global-state.json", dict(status="success", stages=dict(verify=dict(status="success"))))
        (j.job/f"global-values-{j.run}.yaml").write_text("installerHost: {ip: 192.0.2.1}")
        write(j.job/"instances-state.json", dict(instances=[dict(instanceName="global-worker-03",
            instanceID="offline-node",privateIP="192.0.2.11")]))
        self.stack.enter_context(patch.dict(os.environ, {"HOME":str(self.tmp), "KUBECONFIG":os.devnull}))
        self.stack.enter_context(patch.object(Path,"home",return_value=self.tmp))
        self.stack.enter_context(patch.object(qs,"ACCESS",{},create=True))
        self.stack.enter_context(patch.object(pk,"Packages",return_value=j))
        self.stack.enter_context(patch.object(qs,"get",side_effect=self.query))
        self.stack.enter_context(patch.object(qs,"resource_names",return_value=""))
        self.stack.enter_context(patch.object(qs,"vendor",side_effect=self.vendor))
        self.stack.enter_context(patch.object(pk.guard,"resolve",side_effect=self.resolve))
        self.stack.enter_context(patch.object(qs.ce,"ssh_command",side_effect=lambda a,cmd:["offline",cmd]))
        self.stack.enter_context(patch.object(qs.ce,"kubectl_command",return_value=["offline-create"]))
        self.stack.enter_context(patch.object(qs.ce,"run_checked",side_effect=self.create))
        self.stack.enter_context(patch.object(qs.ce,"build_plan",side_effect=self.plan))
        self.stack.enter_context(patch.object(qs.ce,"apply_grouped",side_effect=self.apply))
        self.stack.enter_context(patch.object(qs.ce,"verify_plugin",side_effect=self.verify))
        self.stack.enter_context(patch.object(subprocess,"run",side_effect=self.dispatch))
        self.stack.enter_context(patch.object(subprocess,"check_output",return_value=str(35*1024**2)))
        self.stack.enter_context(patch.object(time,"sleep",side_effect=AssertionError("unexpected wait")))

    def resolve(self, names, *args, **kwargs):
        app, = names
        archive = pk.guard.pinned(app, self.job.inv)
        prefix = pk.guard.resolver.package_prefix(archive)
        return {app:dict(url=pk.guard.BASE + "example-bucket/" + prefix + archive + "?download=1")}

    def ssh(self,cmd):
        if cmd.startswith("set -e; for t") or cmd=="true":
            return ""
        name = next(n for n,a in EXPECTED.items() if a in cmd)
        if "curl " in cmd:
            self.assertIn(pk.guard.BASE + "example-bucket/", cmd)
            self.assertNotIn("myqcloud.com", cmd)
            self.cached[name] = ck452.SHA if name == ck452.NAME else "a"*64
        return self.cached.get(name,"")

    def dispatch(self,argv,**opts):
        if "--step" in argv:
            config=yaml.safe_load(Path(argv[argv.index("--values")+1]).read_text())
            item,=next(iter(config["extensions"].values()))
            name=item["name"]
            self.assertEqual(Path(item["packagePath"]).name,EXPECTED[name])
            self.assertEqual(item["package"]["appVersion"], self.job.specs[name]["version"])
            self.assertEqual(argv[-3:],["--step","push","--yes"])
            self.assertIn(name,self.cached)
            if name == ck452.NAME:
                self.assertTrue(item["trialCK452"])
            self.catalog.add(name)
        else:
            self.assertEqual(Path(argv[2]).name,"packages.py")
            self.assertEqual("--trial-ck452" in argv,self.explicit_trial)
            self.assertIn(UID,argv)
            self.job.prepare("push",UID)
            self.events.append("push")
    def query(self,kind,*a):
        if kind=="namespace":
            return dict(metadata=dict(uid=UID))
        if kind=="productbase":
            return dict(spec=dict(version=self.version),status=dict(artifacts=[
                dict(name=n,channels=[dict(tag="v4.1.3",artifactStatus="Absent")]) for n in EXPECTED]))
        if kind in ("moduleplugin","packagemanifest"):
            name=a[0]
            if name not in self.catalog:
                raise RuntimeError(f'(NotFound) "{name}" not found')
            tag=self.job.specs[name]["version"]
            if kind=="moduleplugin":
                return dict(spec=dict(appReleases=[dict(chartVersions=[dict(version=tag)])]))
            return dict(status=dict(catalogSource="platform",catalogSourceNamespace=qs.NS,
                channels=[dict(name=pk.CHANNELS[name],currentCSV=name+"."+tag)]))
        if kind=="moduleconfig":
            return dict(metadata=dict(name=a[0]))
        if kind=="moduleinfo":
            return dict(items=[v for n,v in self.modules.items()
                        if "module-name=" not in str(a) or "module-name="+n+"," in str(a)])
        if kind=="csv" and a[0]!="-A":
            self.assertTrue(self.stage)
            return dict(status=dict(phase="Succeeded"))
        if kind in ("subscriptions.operators.coreos.com","csv","pvc","pods"):
            return dict(items=[])
        if kind=="nodes":
            return dict(items=[dict(metadata=dict(name="worker",uid="offline-node",labels={"kubernetes.io/hostname":"worker"}),
                        spec={},status=dict(addresses=[dict(type="InternalIP",address="192.0.2.11")],
                        conditions=self.ready["conditions"],allocatable=dict(cpu="8",memory="16Gi")))])
        if kind=="storageclass":
            return dict(items=self.sc)
        if kind=="pv":
            return dict(items=self.pv)
        if kind=="platformlogforward":
            self.assertTrue(self.stage)
            return dict(status=self.ready,spec=dict(output=dict(type="clickhouse")))
        if kind=="pod":
            self.assertIn("logagent",self.modules)
            return dict(items=[dict(status=self.ready)])
        raise AssertionError(kind)

    def create(self,cmd,*args,**kwargs):
        self.assertEqual(cmd,["offline-create"])
        obj=yaml.safe_load(kwargs["input_text"])
        (self.pv if obj["kind"]=="PersistentVolume" else self.sc).append(obj)

    def plan(self,values,**kwargs):
        item,=values["extensions"]["plugins"]
        if item["name"]=="logagent":
            self.assertTrue(self.stage)
            self.assertEqual(item["config"]["storage"]["type"],"Standard")
            self.assertTrue(item["config"]["dataSource"]["workload"])
            self.assertEqual(item["config"]["crossClusterDependency"]["logstorage"],"global")
        return dict(plugins=[item])

    def apply(self,plan,**kwargs):
        item,=plan["plugins"]
        name=item["name"]
        self.events.append(name)
        self.modules[name]=dict(metadata=dict(name="generated-"+name,labels={
            "cpaas.io/module-name":name,"cpaas.io/cluster-name":"global"}),
            spec=dict(version=item["version"],config=item.get("config",{})),status=dict(phase="Running"))

    def verify(self,plan,item):
        if self.agent_disconnect and item["name"]=="logagent":
            raise subprocess.CalledProcessError(255,["offline-ssh"])
        return dict(phase="Running",version=item["version"])

    def vendor(self,folder,script,env_file):
        self.events.append(script)
        if script=="install.sh":
            self.assertIn("log-api",self.modules)
            self.assertEqual(len(self.catalog),5)
            self.assertEqual(len(self.sc),1)
            self.assertEqual(len(self.pv),4)
            result=offline_shell(folder,script,env_file)
            self.assertIn("ALL STAGES PASS",result)
            kinds={}
            for path in folder.glob("apply-*.yaml"):
                for obj in yaml.safe_load_all(path.read_text()):
                    if obj:
                        kinds.setdefault(obj["kind"],[]).append(obj)
            self.assertEqual(len(kinds["Subscription"]),3)
            self.assertEqual(len(kinds["RdsTopic"]),3)
            self.assertEqual(len(kinds["PlatformLogForward"]),1)
            self.assertEqual(kinds["StatefulSet"][0]["spec"]["replicas"],1)
            kafka=kinds["RdsKafka"][0]["spec"]
            self.assertEqual(kafka["replicas"],1)
            chi=kinds["ClickHouseInstallation"][0]["spec"]
            layout=chi["configuration"]["clusters"][0]["layout"]
            self.assertEqual((layout["shardsCount"],layout["replicasCount"]),(1,1))
            sizes=[]
            def claims(obj):
                if isinstance(obj,dict):
                    if obj.get("storageClassName")=="acp-log-local":
                        sizes.append(obj["resources"]["requests"]["storage"])
                    if obj.get("class")=="acp-log-local":
                        sizes.append(obj["size"])
                    for v in obj.values():
                        claims(v)
                elif isinstance(obj,list):
                    for v in obj:
                        claims(v)
            claims(kinds)
            self.assertCountEqual(sizes,["2Gi","2Gi","6Gi","10Gi"])
            self.assertCountEqual(sizes,[v["spec"]["capacity"]["storage"] for v in self.pv])
            for v in self.pv:
                v.update(status=dict(phase="Bound"))
                v["spec"]["claimRef"]=dict(namespace=qs.NS)
            self.stage=True
        else:
            self.assertEqual(script,"check.sh")
            self.assertTrue(self.stage)
            # A read-only resume uses a new, isolated shell directory.
            (folder/"db").touch()
            self.assertIn("ALL PASS",offline_shell(folder,script,env_file))

    def call(self,action):
        args=["quickstart.py",action,"--run-id",self.job.run,"--job-access",
              "--bundle",str(self.job.bundle)]
        if self.explicit_trial:
            args.append("--trial-ck452")
        if action=="install":
            args.append("--yes")
        old=os.umask(0o077)
        try:
            with patch.object(sys,"argv",args):
                qs.main()
        finally:
            os.umask(old)

    def prepare(self):
        self.job.prepare("prefetch")
        self.assertEqual(len(self.cached),5)
        self.assertEqual(read(self.tmp/"prefetch.json")["status"],"PASS")
        self.events.append("prefetch")

    def mirror_shell(self, dest):
        tools = self.tmp / "mock-bin"
        tools.mkdir()
        for name in "cat cut mkdir mktemp mv rm tar sha256sum".split():
            (tools/name).symlink_to(shutil.which(name))
        for name, script in {
            "flock":"exit 0",
            "curl":"""while [[ "$1" != -o ]]; do shift; done
out=$2
if [[ "${!#}" == - ]]; then
    read -r url
    [[ "$url" == *"$REDIRECT"* ]] || exit 19
    cat "$FIXTURE" > "$out"
else
    [[ "${!#}" == https://packages.invalid/* ]] || exit 22
    echo "$REDIRECT"
fi""",
        }.items():
            stub=tools/name
            stub.write_text("#!/bin/bash\n"+script+"\n")
            stub.chmod(0o700)
        def run(cmd):
            test=self.tmp/"material.sh"
            test.write_text(cmd.replace("/root/acp-extensions/"+self.job.run, str(self.tmp)))
            return RUN([BASH,"material.sh"],cwd=self.tmp,
                       env=dict(HOME=str(self.tmp),PATH=str(tools),FIXTURE=str(qs.LOCAL_BUNDLE),REDIRECT=dest),
                       stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True,timeout=8,check=True).stdout.strip()
        with patch.object(self.job,"ssh",side_effect=run):
            self.job.download(ck452.NAME)

    def test_redirect_exact_object(self):
        with patch.object(ck452,"SHA",qs.SHA256):
            self.mirror_shell("https://object-public.invalid/example-bucket/clickhouse-operator/v4.5/"
                              +ck452.ARCHIVE+"?token=offline&part=1")
        self.assertEqual(read(self.tmp/(ck452.NAME+".sha256.json"))["source"],"mirror")

    def test_redirect_reject_other_host(self):
        with self.assertRaisesRegex(ValueError,"返回码 23"):
            self.mirror_shell("https://other.invalid/example-bucket/clickhouse-operator/v4.5/"+ck452.ARCHIVE)
        self.assertFalse((self.tmp/(ck452.NAME+".sha256.json")).exists())

    def test_bad_mirror_hash_not_published(self):
        with self.assertRaisesRegex(ValueError,"返回码 24"):
            self.mirror_shell("https://object-public.invalid/example-bucket/clickhouse-operator/v4.5/"+ck452.ARCHIVE)
        self.assertFalse((self.tmp/"logging"/ck452.NAME/ck452.ARCHIVE).exists())

    def test_full(self):
        self.prepare()
        self.call("install")
        self.assertEqual(self.events,["prefetch","push","log-api","install.sh","logagent","check.sh"])
        self.assertEqual(read(self.tmp/"logging-acceptance.json")["scope"],"components")

    def test_disconnect_then_check(self):
        self.prepare()
        self.agent_disconnect=True
        with self.assertRaises(subprocess.CalledProcessError) as caught:
            self.call("install")
        self.assertEqual(caught.exception.returncode,255)
        self.assertFalse((self.tmp/"logging-acceptance.json").exists())
        before=self.events.copy()
        self.call("check")
        self.assertEqual(self.events,before+["check.sh"])
        self.assertEqual(read(self.tmp/"logging-acceptance.json")["status"],"PASS")

    def test_missing_mirror_ignores_other_sources(self):
        # Old task receipts, misplaced files and local downloads never authorize use.
        for folder in (self.tmp, self.tmp/"Downloads", self.tmp/".config/acp-deploy/4.5.1/logging"):
            folder.mkdir(parents=True, exist_ok=True)
            (folder/ck452.ARCHIVE).write_bytes(b"local")
            (folder/(ck452.ARCHIVE+".sig")).write_bytes(b"local")
            (folder/"clickhouse-portal.txt").write_text("invalid")
        self.cached[ck452.NAME] = ck452.SHA
        write(self.tmp/(ck452.NAME+".sha256.json"),
              dict(archive=ck452.ARCHIVE,sha256=ck452.SHA,source="portal"))
        def absent(names,*args,**kwargs):
            if names == [ck452.NAME]:
                raise ValueError("404")
            return self.resolve(names,*args,**kwargs)
        with patch.object(pk.guard, "resolve", side_effect=absent):
            with self.assertRaisesRegex(ValueError,ck452.ARCHIVE):
                self.call("install")
        self.assertEqual(read(self.tmp/"push.json")["failedArchives"], [ck452.ARCHIVE])
        self.assertFalse(self.catalog or self.modules or self.pv)

    def test_missing_agent_stops_before_any_push(self):
        real = self.job.download
        def download(name):
            if name == "logagent":
                raise ValueError("缺少 log-agent")
            return real(name)
        self.job.download = download
        with self.assertRaisesRegex(ValueError, "缺少 log-agent"):
            self.call("install")
        self.assertEqual(read(self.job.out/"push.json")["missing"], ["logagent"])
        self.job.push_env.assert_not_called()
        self.assertFalse(self.catalog or self.modules or self.pv)
        self.job.download = real
        self.job.prepare("push",UID)
        self.assertEqual(self.catalog,set(EXPECTED))

    def test_wrong_quickstart_stops_before_push(self):
        self.job.bundle=self.tmp/"wrong.tgz"
        self.job.bundle.write_bytes(b"not the single-node tgz")
        with self.assertRaisesRegex(ValueError,"SHA256"):
            self.call("install")
        self.assertFalse(self.catalog or self.modules or self.pv)

    def test_reuse_catalog_without_urls(self):
        self.catalog.update(EXPECTED)
        self.job.prepare("push",UID)
        self.job.push_env.assert_not_called()
        self.assertFalse(self.cached)
        self.assertEqual(read(self.job.out/"push.json")["status"],"PASS")

    def test_forbid_external_url(self):
        with patch.object(pk.guard, "resolve", return_value={ck452.NAME:dict(url="https://other.invalid/"+ck452.ARCHIVE)}):
            with self.assertRaisesRegex(ValueError, ck452.ARCHIVE):
                self.job.download(ck452.NAME)
        self.assertFalse(self.cached)

    def test_no_public_quickstart_fallback(self):
        with patch.object(qs, "LOCAL_BUNDLE", self.tmp/"missing.tgz"):
            with self.assertRaisesRegex(ValueError,"Quickstart"):
                qs.bundle_bytes(None)

    def test_all_failed_archives_listed(self):
        with patch.object(pk.guard, "resolve", side_effect=ValueError("missing")):
            with self.assertRaises(RuntimeError):
                self.job.prepare("push",UID)
        self.assertCountEqual(read(self.tmp/"push.json")["failedArchives"], EXPECTED.values())
        self.assertFalse(self.catalog)

    def test_no_untrusted_listing_redirect(self):
        with self.assertRaises(ValueError):
            pk.NoListingRedirect().redirect_request(None, None, 302, "", {}, "https://example.invalid")

    def test_corrupt_cache(self):
        self.prepare()
        self.cached[ck452.NAME]="b"*64
        with self.assertRaisesRegex(ValueError,"缓存摘要冲突"):
            self.call("install")
        self.assertFalse(self.catalog or self.pv)

    def test_wrong_catalog(self):
        self.prepare()
        self.catalog.update(EXPECTED)
        inv=pk.guard.Inventory(self.version)
        inv.trial_ck452=True
        self.job.specs[ck452.NAME]["version"]="v4.5.1"
        with self.assertRaisesRegex(ValueError,"stable"):
            qs.operators(inv)

    def test_schema_job_required(self):
        self.prepare()
        self.call("install")
        folder=self.tmp/"negative"
        folder.mkdir()
        qs.unpack(self.job.bundle,folder)
        (folder/"check.env").write_text("NAMESPACE=cpaas-system\n")
        (folder/"db").touch()
        with self.assertRaisesRegex(RuntimeError,"schema-migrations"):
            offline_shell(folder,"check.sh","check.env",missing_job=True)

    def test_query_contract(self):
        marker,ns,pod="acplog-"+self.job.run,"acp-demo-workloads","offline-emitter"
        result=dict(items=[dict(message=marker,namespace=ns,pod=pod)])
        self.assertTrue(query_matches(200,result,marker,ns,pod))
        for status,data in [(404,result),(200,dict(q=marker)),(200,dict(items=[])),
                            (200,dict(items=[dict(message=marker,namespace=ns,pod="other")]))]:
            self.assertFalse(query_matches(status,data,marker,ns,pod))


def main():
    if not __debug__:
        raise SystemExit("Run without -O")
    def guard(event,args):
        if event in ("socket.connect","socket.getaddrinfo","os.system","os.exec","os.posix_spawn"):
            raise AssertionError("offline: "+event)
        if event=="subprocess.Popen":
            if args[0]!=BASH or args[1][1] not in ("install.sh","check.sh","material.sh"):
                raise AssertionError("unexpected executable")
    sys.addaudithook(guard)
    with contextlib.redirect_stdout(io.StringIO()):
        unittest.main(verbosity=2)



if __name__ == "__main__":
    main()
