import json
import tempfile
import unittest
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).parent))
from service_exposure import render  # noqa: E402


class ServiceExposureTest(unittest.TestCase):
    def test_render_requires_matching_subnet_and_reserved_ip_in_pool(self):
        with tempfile.TemporaryDirectory() as directory:
            reservation = Path(directory) / "reservation.json"
            output = Path(directory) / "manifest.yaml"
            reservation.write_text(json.dumps({"ip": "10.0.0.20", "subnetID": "subnet-a"}), encoding="utf-8")
            args = type("Args", (), {"reservation": str(reservation), "subnet_id": "subnet-a", "pool_cidr": "10.0.0.20", "output": str(output), "namespace": "demo", "pool_name": "demo-pool", "gateway_class": "envoy-gateway", "gateway_name": "demo-gateway", "route_name": "demo-route", "backend_name": "demo-backend", "image": "nginx:1.27"})()
            result = render(args)
            self.assertEqual(result["status"], "READY")
            # GatewayClass is generated and owned by EnvoyGatewayCtl; the
            # rendered manifest intentionally contains seven resources.
            self.assertGreaterEqual(output.read_text().count("kind:"), 7)
            args.pool_cidr = "10.0.0.21"
            with self.assertRaises(ValueError):
                render(args)

    def test_render_can_reuse_managed_web_service(self):
        with tempfile.TemporaryDirectory() as directory:
            reservation = Path(directory) / "reservation.json"
            output = Path(directory) / "manifest.yaml"
            reservation.write_text(json.dumps({"ip": "10.0.0.20", "subnetID": "subnet-a"}), encoding="utf-8")
            args = type("Args", (), {"reservation": str(reservation), "subnet_id": "subnet-a", "pool_cidr": "10.0.0.20", "output": str(output), "namespace": "demo", "pool_name": "demo-pool", "gateway_class": "envoy-gateway", "gateway_name": "demo-gateway", "route_name": "demo-route", "backend_name": "acp-demo-web", "image": "nginx:1.27", "reuse_backend_service": True})()
            result = render(args)
            self.assertTrue(result["backend"]["reused"])
            text = output.read_text()
            self.assertNotIn("kind: Deployment", text)
            self.assertIn("name: acp-demo-web", text)

    def test_render_rejects_cross_subnet_reservation(self):
        with tempfile.TemporaryDirectory() as directory:
            reservation = Path(directory) / "reservation.json"
            reservation.write_text(json.dumps({"ip": "10.0.0.20", "subnetID": "subnet-a"}), encoding="utf-8")
            args = type("Args", (), {"reservation": str(reservation), "subnet_id": "subnet-b", "pool_cidr": "10.0.0.20", "output": str(Path(directory) / "manifest.yaml"), "namespace": "demo", "pool_name": "demo-pool", "gateway_class": "envoy-gateway", "gateway_name": "demo-gateway", "route_name": "demo-route", "backend_name": "demo-backend", "image": "nginx:1.27"})()
            with self.assertRaises(ValueError):
                render(args)


if __name__ == "__main__":
    unittest.main()
