import json
import unittest
from pathlib import Path
from unittest.mock import patch

import yaml
from acp_demo.client import MemoryClient, ApiError
from acp_demo.config import Environment
from acp_demo.engine import apply, verify_applications, destroy, plan
from acp_demo.catalog import DEMO_CATALOG


class ApplicationsTest(unittest.TestCase):
    def setUp(self):
        cfg = Path(__file__).resolve().parents[1] / "references/env.example.yaml"
        self.env = Environment(yaml.safe_load(cfg.read_text()), cfg)
        self.env.acp.update(cluster="global", project="demo", namespace="demo")
        self.client = MemoryClient()
        self.client.wait = unittest.mock.Mock()
        self.ids = "web-basic,config-secret,jobs,stateful-storage,hpa"

    def test_lifecycle(self):
        c, e = self.client, self.env
        with patch.object(c, "request", wraps=c.request) as req:
            result = apply(c, e, self.ids)
            self.assertEqual(result["status"], "APPLIED")
            self.assertEqual(req.call_count, 10)
            for call in req.call_args_list:
                if call.args[0] == "GET":
                    continue
                self.assertEqual(call.args, ("POST", "/acp/v1/kubernetes/global/namespaces/demo/applications"))
                self.assertTrue(call.kwargs["json"]["spec"]["componentTemplates"])
            from acp_demo.catalog import _demo_value
            self.assertNotIn(_demo_value(e), json.dumps([plan(e, self.ids), result]))
            self.assertEqual(verify_applications(c, e, self.ids)["status"], "PASS")
            self.assertEqual(apply(c, e, self.ids)["status"], "APPLIED")
            self.assertEqual(sum(x.args[0] == "POST" for x in req.call_args_list), 5)
            destroy(c, e, self.ids)
            self.assertFalse(c.resources)

    def test_no_fallback(self):
        with patch.object(self.client, "request", side_effect=ApiError("unsupported", 400)):
            self.assertEqual(apply(self.client, self.env, "web-basic")["status"], "FAIL")
            self.assertFalse(self.client.resources)

    def test_orphan_and_missing_component(self):
        c, e = self.client, self.env
        apply(c, e, "web-basic")
        c.delete_resource(DEMO_CATALOG["web-basic"].build(e)[0])
        self.assertEqual(verify_applications(c, e, "web-basic")["status"], "BLOCKED")
        self.assertEqual(apply(c, e, "web-basic")["status"], "FAIL")
        orphan = MemoryClient()
        orphan.apply_resource(DEMO_CATALOG["web-basic"].build(e)[0])
        self.assertEqual(apply(orphan, e, "web-basic")["status"], "FAIL")

    def test_drift_blocks_reuse(self):
        c, e = self.client, self.env
        apply(c, e, "web-basic")
        deployment = next(x for x in c.resources.values() if x["kind"] == "Deployment")
        deployment["spec"]["replicas"] = 99
        self.assertEqual(apply(c, e, "web-basic")["status"], "FAIL")
        self.assertEqual(verify_applications(c, e, "web-basic")["status"], "BLOCKED")
        self.assertEqual(deployment["spec"]["replicas"], 99)

    def test_secret_diff_reports_only_path(self):
        from acp_demo.drift import differences
        obj = dict(kind="Secret", metadata=dict(name="example"), stringData=dict(key="fixture"))
        self.assertEqual(differences(obj, {"data": {"key": "wrong"}}), ["Secret/example.data.key"])
        self.assertFalse(differences(obj, {"data": {"key": "Zml4dHVyZQ=="}}))

    def test_lost_application_response_reconciles_once(self):
        c = self.client
        request = c.request
        posted = []
        def lost(method, path, **kw):
            result = request(method, path, **kw)
            if method == "POST":
                posted.append(path)
                raise ApiError("response lost", 504)
            return result
        with patch.object(c, "request", lost):
            result = apply(c, self.env, "web-basic")
        self.assertEqual(result["demo_results"][0]["detail"], "RECONCILED")
        self.assertEqual(len(posted), 1)

    def test_eventual_association_and_one_post(self):
        c = self.client
        request = c.request
        seen = []
        def delayed(method, path, **kw):
            seen.append(method)
            if method == "GET":
                if seen.count("GET") == 1:
                    raise ApiError("pending", 404)
                if seen.count("GET") == 2:
                    return []
            return request(method, path, **kw)
        with patch.object(c, "request", delayed):
            self.assertEqual(apply(c, self.env, "web-basic")["status"], "APPLIED")
        self.assertEqual(seen, ["POST", "GET", "GET", "GET"])
        self.assertEqual(c.wait.call_count, 2)

    def test_parallel_checks_and_permanent_errors(self):
        import threading
        c = self.client
        apply(c, self.env, self.ids)
        gate = threading.Barrier(5, timeout=3)
        request = c.request
        def concurrent(*a, **kw):
            gate.wait()
            return request(*a, **kw)
        with patch.object(c, "request", concurrent):
            self.assertEqual(verify_applications(c, self.env, self.ids)["status"], "PASS")
        with patch.object(c, "request", side_effect=ApiError("denied", 403)):
            self.assertEqual(verify_applications(c, self.env, "jobs")["status"], "BLOCKED")
        c.wait.assert_not_called()
        with patch.object(c, "request", return_value=[]):
            self.assertEqual(verify_applications(c, self.env, "jobs")["status"], "BLOCKED")
        self.assertEqual(c.wait.call_count, 30)
