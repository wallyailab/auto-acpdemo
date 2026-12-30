import json
from pathlib import Path
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from devops.demo import Cluster
from devops import verification as verify
from devops.catalog_sync import hashes, sync_tree
from devops.pipeline import resources
from devops.workflow import graph
from batches import ready_extensions, web_inputs
from run_progress import begin_attempt, read, write, milestones, current
from acp_deploy_common.scenario_policy import resolve
from acp_deploy_common.series_plan import preflight

VERSIONS = ("4.4.1", "4.4.2", "4.5.1")
REV = "a" * 40
DIGEST = "sha256:" + "c" * 64


class Review(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.folder = Path(t.name)
        self.c = Mock(
            folder=self.folder,
            container=True,
            run=self.folder.name,
            attempt=begin_attempt(self.folder),
            workers=["a", "b", "c", "d"],
            full=False,
        )
        self.c.tasks, self.c.pipeline, self.c.runobj = resources(
            "registry", "git", "harbor", "node", "main"
        )

    @patch("devops.verification.time.sleep")
    def test_read_only_retry(self, sleep):
        remote = Mock()
        remote.ssh.side_effect = [subprocess.CalledProcessError(255,"ssh"), '{"metadata":{"uid":"same"}}']
        self.assertEqual(verify.get_run(remote,"test-run")["metadata"]["uid"],"same")
        self.assertEqual(remote.ssh.call_count,2)
        self.assertEqual(*remote.ssh.call_args_list)
        self.assertIn("get pipelinerun test-run ",remote.ssh.call_args.args[0])
        remote.ssh.side_effect = subprocess.CalledProcessError(1,"kubectl")
        with self.assertRaises(subprocess.CalledProcessError):
            verify.get_run(remote,"test-run")
        self.assertEqual(remote.ssh.call_count,3)

    def test_routes_and_topology(self):
        for version in VERSIONS:
            with self.subTest(version=version):
                preflight(version, delivery=True)
                default = resolve(dict(acpVersion=version))
                self.assertEqual(resolve(default), default)
                self.assertEqual(default["demoModules"], ["container", "devops"] + (["servicemesh"] if version.startswith("4.4.") else []))
                self.assertEqual(
                    list(graph(True, version).items()), list(graph().items())
                )
                for value, want in [
                    (["devops", "container"], ["container", "devops"]),
                    (["devops"], ["devops"]),
                    (["container"], ["container"]),
                ]:
                    self.assertEqual(
                        resolve(dict(acpVersion=version, demoModules=value))[
                            "demoModules"
                        ],
                        want,
                    )
                for bad in ([], None, ["other"], "container"):
                    with self.assertRaises(ValueError):
                        resolve(dict(acpVersion=version, demoModules=bad))
                worker = default["cloudInstances"]["groups"][1]
                worker.update(count=2)
                with self.assertRaisesRegex(ValueError, "count"):
                    resolve(default)
                worker.update(
                    count=4,
                    flavorName="s2.xlarge.2",
                    resources=dict(cpu=4, memoryGiB=8),
                )
                self.assertEqual(
                    resolve(default)["cloudInstances"]["groups"][1]["resources"]["cpu"],
                    4,
                )
                worker["attachDataDisks"][0]["sizeGiB"] = 40
                with self.assertRaisesRegex(ValueError, "attachDataDisks"):
                    resolve(default)

    def test_no_old_success(self):
        for item in ("web-ready", "java-acceptance", "acceptance"):
            write(
                self.folder / (item + ".json"),
                dict(run=self.folder.name, status="PASS", attemptId=self.c.attempt),
            )
        self.assertEqual(len(milestones(self.folder)), 3)
        new = begin_attempt(self.folder)
        write(
            self.folder / "module-status.json",
            dict(attemptId=new, steps={"devops.delivery": {"status": "FAILED"}}),
        )
        self.assertEqual(list(milestones(self.folder)), ["module/devops.delivery"])

    def test_storage_failure_or_ready(self):
        write(
            self.folder / "storage-state.json",
            dict(attemptId=self.c.attempt, status="FAILED"),
        )
        self.c.ssh.side_effect = subprocess.CalledProcessError(1, "probe")
        with patch("time.sleep", side_effect=AssertionError):
            with self.assertRaisesRegex(RuntimeError, "终止"):
                Cluster.storage(self.c)
        self.c.ssh.side_effect = None
        Cluster.storage(self.c)
        self.assertEqual(
            current(self.folder, self.folder / "storage-verified.json")["status"],
            "PASS",
        )

    def test_storage_patch_conflict(self):
        from container import storage
        versions=iter(["1","2","3","4"])
        def get(name):
            if name.startswith("packagemanifest"):
                pkg=name.split()[1]
                channel="alpha" if pkg=="topolvm-operator" else "stable"
                return {"status":{"channels":[{"name":channel,"currentCSV":pkg+".v1"}]}}
            return {"metadata":{"resourceVersion":next(versions)},"spec":{"operators":[{"name":"existing","enabled":True}]}}
        ssh=Mock(side_effect=[subprocess.CalledProcessError(1,"patch"),None])
        with patch.object(storage,"ready",return_value=True),patch("time.sleep"):
            storage.enable(get,ssh,lambda name:"v1")
        self.assertEqual(ssh.call_count,2)
        self.assertIn("existing",ssh.call_args.args[0])
        self.assertIn('"resourceVersion": "3"',ssh.call_args.args[0])

    def test_shared_cache(self):
        import demo_resources as r

        image = self.folder / "sample.tar"
        image.write_bytes(b"correct")
        pair = (image, r.digest(image))
        with (
            patch.object(r, "targets", return_value={"sample": pair}),
            patch.object(r, "ensure") as fetch,
        ):
            web_inputs(self.folder)
            web_inputs(self.folder)
            self.assertEqual(fetch.call_count, 1)
            image.write_bytes(b"bad")
            web_inputs(self.folder)
            self.assertEqual(fetch.call_count, 1)
            with tempfile.TemporaryDirectory() as other:
                image.write_bytes(b"correct")
                web_inputs(Path(other))
                self.assertEqual(fetch.call_count, 2)

    def test_no_head_of_line_wait(self):
        gate = threading.Event()
        order = []

        def prepare(name):
            if name == "gatewayapi-plugin":
                self.assertTrue(gate.wait(3))
            return name

        def install(name):
            order.append(name)
            if name == "metallb":
                gate.set()

        ready_extensions(
            ["gatewayapi-plugin", "envoy-gateway-operator", "metallb"],
            prepare,
            install,
            [],
        )
        self.assertEqual(
            order, ["metallb", "gatewayapi-plugin", "envoy-gateway-operator"]
        )

    def test_catalog_diff(self):
        api = Mock(return_value={"commit": {"id": REV}})
        with patch(
            "devops.catalog_sync.snapshot", return_value=hashes({"owned": "file"})
        ):
            result = sync_tree(api, "/project", {"owned": "file"}, False, {})
            self.assertEqual(result["commit"], REV)
            with self.assertRaisesRegex(RuntimeError, "未确认"):
                sync_tree(api, "/project", {"owned": "changed"}, False, {})
        self.assertTrue(all(a.args[0] == "GET" for a in api.call_args_list))

    def test_recover_lost_create_response(self):
        key = "a" * 24
        state = {}

        def ssh(cmd, data=None):
            if "create -f" in cmd:
                state.update(json.loads(data))
                state["metadata"]["uid"] = "kubernetes-uid"
                raise subprocess.CalledProcessError(1, "lost-response")
            return json.dumps(state)

        self.c.ssh.side_effect = ssh
        path = self.folder / "intent.json"
        with self.assertRaises(subprocess.CalledProcessError):
            verify.direct(self.c, "direct", REV, key, path)
        self.assertEqual(read(path)["status"], "CREATING")
        live = verify.direct(self.c, "direct", REV, key, path)
        self.assertEqual(live["metadata"]["uid"], read(path)["uid"])
        self.assertEqual(
            sum("create -f" in a.args[0] for a in self.c.ssh.call_args_list), 1
        )
        state["metadata"]["uid"] = "other"
        with self.assertRaisesRegex(RuntimeError, "替换"):
            verify.direct(self.c, "direct", REV, key, path)

    def test_acceptance_modes(self):
        for full in (False, True):
            self.c.full = full

            def run(c, mode, *args):
                return dict(
                    metadata=dict(name=mode, uid="test"),
                    status=dict(
                        conditions=[dict(type="Succeeded", status="True")],
                        results=[
                            dict(name="revision", value=REV),
                            dict(name="digest", value=DIGEST),
                        ],
                    ),
                )

            with (
                patch.object(verify, "direct", run),
                patch.object(verify, "triggered", run),
                patch.object(verify, "live_digest", return_value=DIGEST),
            ):
                verify.check(self.c, REV, "test")
            checks = read(self.folder / "java-acceptance.json")["checks"]
            self.assertEqual(
                sum(v["status"] == "PASS" for v in checks.values()), 4 if full else 1
            )
            self.c.attempt = begin_attempt(self.folder)
            self.c.full = False
            with (
                patch.object(verify, "direct", run),
                patch.object(verify, "live_digest", return_value="wrong"),
            ):
                with self.assertRaisesRegex(RuntimeError, "摘要"):
                    verify.check(self.c, REV, "test")
            self.assertNotIn("java-acceptance", milestones(self.folder))

    def test_remote_scripts_compile(self):
        self.c.git = "http://git.invalid"
        self.c.harbor = "harbor.invalid"
        self.c.registry = "registry.invalid"
        self.c.ssh.return_value = "deployment/java-board"

        def run(code, payload):
            compile(code, "remote", "exec")
            return REV

        self.c.python.side_effect = run
        with patch.object(verify, "check", return_value="url"):
            self.assertEqual(Cluster.deliver(self.c), "url")
        self.assertEqual(self.c.python.call_count, 2)

    def test_existing_managed_catalog_can_advance(self):
        old = "b" * 40
        first = {"path": "old"}
        desired = {"path": "new"}
        previous = dict(commit=old, files=hashes(first))

        def api(method, path, **body):
            if method == "POST":
                self.assertEqual(body["actions"][0]["last_commit_id"], old)
                return {"id": REV}
            if "/repository/files/" in path:
                return {"last_commit_id": old}
            return {"commit": {"id": next(heads)}}

        heads = iter([old, old, REV])
        with patch(
            "devops.catalog_sync.snapshot", side_effect=[hashes(first), hashes(desired)]
        ):
            self.assertEqual(
                sync_tree(api, "/project", desired, False, previous)["commit"], REV
            )

    def test_trigger_resume_does_not_fire_twice(self):
        for mode in ("schedule", "webhook"):
            path = self.folder / (mode + ".json")
            self.c.reset_mock()
            key = "a" * 24

            def ssh(command):
                if "get pipelineruns " not in command:
                    return ""
                token = read(path)["token"]
                return json.dumps(
                    {
                        "items": [
                            {
                                "metadata": {
                                    "name": "pr",
                                    "uid": "one",
                                    "labels": {
                                        "demo.acp/source": mode,
                                        "demo.acp/build": key,
                                        "demo.acp/check": token,
                                    },
                                },
                                "spec": {
                                    "pipelineRef": {"name": "java-board"},
                                    "params": [
                                        {
                                            "name": "revision",
                                            "value": REV
                                            if mode == "webhook"
                                            else "main",
                                        }
                                    ],
                                },
                            }
                        ]
                    }
                )

            self.c.ssh.side_effect = ssh
            self.c.python.side_effect = lambda code, data: compile(
                code, "webhook", "exec"
            )
            for _ in range(2):
                verify.triggered(self.c, mode, REV, key, path)
            self.assertEqual(self.c.python.call_count, int(mode == "webhook"))
            if mode == "webhook":
                self.assertIn("str(hook['id'])+'/test/push_events'", self.c.python.call_args.args[0])
            self.assertEqual(
                sum("create job" in a.args[0] for a in self.c.ssh.call_args_list),
                int(mode == "schedule"),
            )

    def test_actual_digest_and_page(self):
        self.c.harbor = "harbor.invalid"
        self.c.python.side_effect = lambda code, data: (
            compile(code, "digest", "exec") and DIGEST
        )
        self.c.ssh.return_value = json.dumps({"commit": REV})
        self.assertEqual(verify.live_digest(self.c, "http://test/", REV), DIGEST)
        with self.assertRaisesRegex(RuntimeError, "页面版本"):
            verify.live_digest(self.c, "http://test/", "b" * 40)
