#!/usr/bin/env python3
"""Plan and verify the documented Envoy Gateway + MetalLB demo.

The command deliberately separates CTYUN address reservation from Kubernetes
resource application. A reservation response is required before an address
pool can be rendered; a node IP or guessed CIDR is rejected.
"""
from __future__ import annotations

import argparse
import ipaddress
import json
import os
import subprocess
import sys
from pathlib import Path

import yaml

BASE = Path(__file__).resolve().parents[1]
INSTANCE_MANAGER = BASE / "instance-manager"
sys.path.insert(0, str(INSTANCE_MANAGER))
from ctyun_instance_manager import CtyunRelayClient  # noqa: E402


def reservation_ip(payload: dict) -> str:
    item = payload.get("returnObj") if isinstance(payload, dict) else None
    item = item if isinstance(item, dict) else payload
    value = str((item or {}).get("ip") or (item or {}).get("ipAddress") or "").strip()
    try:
        return str(ipaddress.ip_address(value))
    except ValueError as exc:
        raise ValueError("CTYUN reservation response does not contain a valid IP") from exc


def reserve(args: argparse.Namespace) -> dict:
    ak = os.getenv("CTYUN_RELAY_AK", "").strip()
    sk = os.getenv("CTYUN_RELAY_SK", "").strip()
    if not ak or not sk:
        raise ValueError("missing CTYUN_RELAY_AK/CTYUN_RELAY_SK")
    client = CtyunRelayClient(args.endpoint, ak, sk)
    response = client.ip_reserve(region_id=args.region_id, vpc_id=args.vpc_id, subnet_id=args.subnet_id, family=args.family, description=args.description)
    ip = reservation_ip(response)
    result = {"status": "READY", "ip": ip, "regionID": args.region_id, "vpcID": args.vpc_id, "subnetID": args.subnet_id}
    item = response.get("returnObj") if isinstance(response, dict) else {}
    if isinstance(item, dict):
        for key in ("leaseExpireAt", "reservationID", "id", "state", "cidr"):
            if item.get(key) not in (None, ""):
                result[key] = item[key]
    return result


def render(args: argparse.Namespace) -> dict:
    reservation = json.loads(Path(args.reservation).read_text())
    ip = reservation_ip(reservation)
    if str(reservation.get("subnetID") or "") != args.subnet_id:
        raise ValueError("reservation subnetID does not match requested target subnet")
    network = ipaddress.ip_network(args.pool_cidr, strict=False)
    if ipaddress.ip_address(ip) not in network:
        raise ValueError("reserved IP is outside the requested MetalLB pool CIDR")
    ns = args.namespace
    # ACP's Alauda Envoy operator creates one controller GatewayClass per
    # EnvoyGatewayCtl.  The class/controller pair is deterministic for the
    # built-in cpaas-default instance and must be used by the Gateway.
    controller_class = "envoy-gateway-operator-cpaas-default"
    docs = [
        {"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": "envoy-gateway-operator"}},
        {"apiVersion": "metallb.io/v1beta1", "kind": "IPAddressPool", "metadata": {"name": args.pool_name, "namespace": "metallb-system"}, "spec": {"addresses": [args.pool_cidr]}},
        {"apiVersion": "metallb.io/v1beta1", "kind": "L2Advertisement", "metadata": {"name": args.pool_name, "namespace": "metallb-system"}, "spec": {"ipAddressPools": [args.pool_name]}},
        {"apiVersion": "envoy-gateway.alauda.io/v1", "kind": "EnvoyGatewayCtl", "metadata": {"name": "cpaas-default", "namespace": "envoy-gateway-operator"}, "spec": {"config": {"envoyGateway": {"provider": {"kubernetes": {"deploy": {"type": "ControllerNamespace"}}, "type": "Kubernetes"}}}, "deployment": {"replicas": 1, "resources": {"limits": {"cpu": "1", "memory": "1024Mi"}, "requests": {"cpu": "100m", "memory": "256Mi"}}}}},
        # GatewayClass is created by EnvoyGatewayCtl.  Do not pre-create it:
        # the operator Helm release must own the object, otherwise it refuses
        # to import it and Gateway remains Waiting for controller.
        {"apiVersion": "gateway.networking.k8s.io/v1", "kind": "Gateway", "metadata": {"name": args.gateway_name, "namespace": ns}, "spec": {"gatewayClassName": controller_class, "listeners": [{"name": "http", "protocol": "HTTP", "port": 80, "allowedRoutes": {"namespaces": {"from": "Same"}}}]}},
        {"apiVersion": "gateway.networking.k8s.io/v1", "kind": "HTTPRoute", "metadata": {"name": args.route_name, "namespace": ns}, "spec": {"parentRefs": [{"name": args.gateway_name}], "rules": [{"matches": [{"path": {"type": "PathPrefix", "value": "/"}}], "backendRefs": [{"name": args.backend_name, "port": 80}]}]}},
    ]
    if not getattr(args, "reuse_backend_service", False):
        docs.insert(5, {"apiVersion": "apps/v1", "kind": "Deployment", "metadata": {"name": args.backend_name, "namespace": ns, "labels": {"app.kubernetes.io/managed-by": "acp-autodemo", "acp.autodemo/demo-id": "service-exposure", "app": args.backend_name}}, "spec": {"replicas": 1, "selector": {"matchLabels": {"app": args.backend_name}}, "template": {"metadata": {"labels": {"app.kubernetes.io/managed-by": "acp-autodemo", "acp.autodemo/demo-id": "service-exposure", "app": args.backend_name}}, "spec": {"containers": [{"name": "app", "image": args.image, "ports": [{"containerPort": 80}]}]}}}})
        docs.insert(6, {"apiVersion": "v1", "kind": "Service", "metadata": {"name": args.backend_name, "namespace": ns, "labels": {"app.kubernetes.io/managed-by": "acp-autodemo", "acp.autodemo/demo-id": "service-exposure"}}, "spec": {"selector": {"app": args.backend_name}, "ports": [{"port": 80, "targetPort": 80}]}})
    out = Path(args.output); out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("---\n".join(yaml.safe_dump(doc, sort_keys=False) for doc in docs), encoding="utf-8")
    return {"status": "READY", "reservation": {"ip": ip, "subnetID": reservation.get("subnetID")}, "manifest": str(out), "resources": len(docs), "backend": {"service": args.backend_name, "reused": bool(getattr(args, "reuse_backend_service", False))}, "loadBalancer": {"serviceType": "LoadBalancer", "pool": args.pool_name}}


def verify(args: argparse.Namespace) -> dict:
    checks = []
    commands = [["get", "subscription.operators.coreos.com", "-n", "envoy-gateway-system", "envoy-gateway-operator-subs", "-o", "json"], ["get", "metallb.metallb.io", "-n", "metallb-system", "metallb", "-o", "json"], ["get", "gatewayclass", args.gateway_class, "-o", "json"], ["get", "ipaddresspools.metallb.io", "-n", "metallb-system", args.pool_name, "-o", "json"], ["get", "l2advertisement.metallb.io", "-n", "metallb-system", args.pool_name, "-o", "json"], ["get", "gateway", "-n", args.namespace, args.gateway_name, "-o", "json"], ["get", "httproute", "-n", args.namespace, args.route_name, "-o", "json"], ["get", "svc", "-n", args.namespace, args.backend_name, "-o", "json"], ["get", "svc", "-n", "envoy-gateway-operator", "-l", f"gateway.envoyproxy.io/owning-gateway-name={args.gateway_name}", "-o", "json"]]
    for command in commands:
        result = subprocess.run([args.kubectl, *command], capture_output=True, text=True)
        item = {"command": " ".join(command), "status": "PASS" if result.returncode == 0 else "FAIL", "detail": (result.stdout or result.stderr).strip()[-500:]}
        if result.returncode == 0:
            try:
                item["object"] = json.loads(result.stdout)
            except json.JSONDecodeError:
                item["status"] = "FAIL"
                item["detail"] = "kubectl -o json returned invalid JSON"
        checks.append(item)
    gateway = next((x.get("object", {}) for x in checks if "get gateway " in x["command"]), {})
    route = next((x.get("object", {}) for x in checks if "get httproute " in x["command"]), {})
    lb_service = next((x.get("object", {}) for x in checks if "get svc envoy-gateway-system" in x["command"]), {})
    for check in checks[:2]:
        if check["status"] == "PASS":
            check["detail"] = "Operator Subscription exists; CSV/Deployment readiness is checked by cluster_extensions wait/verify"
    def condition_true(obj: dict, types: set[str], *, route: bool = False) -> bool:
        if route:
            parents = obj.get("status", {}).get("parents", [])
            conditions = (parents[0].get("conditions", []) if parents else [])
        else:
            conditions = obj.get("status", {}).get("conditions", [])
        states = {c.get("type"): c.get("status") for c in conditions}
        return all(states.get(item) == "True" for item in types)
    checks.append({"command": "Gateway conditions", "status": "PASS" if condition_true(gateway, {"Accepted", "Programmed"}) else "BLOCKED", "detail": "Gateway Accepted and Programmed" if condition_true(gateway, {"Accepted", "Programmed"}) else "Gateway not yet Accepted/Programmed"})
    checks.append({"command": "HTTPRoute conditions", "status": "PASS" if condition_true(route, {"Accepted", "ResolvedRefs"}, route=True) else "BLOCKED", "detail": "HTTPRoute Accepted and ResolvedRefs" if condition_true(route, {"Accepted", "ResolvedRefs"}, route=True) else "HTTPRoute not yet ready"})
    ingress = (lb_service.get("status", {}).get("loadBalancer", {}) or {}).get("ingress", [])
    external = (ingress[0].get("ip") or ingress[0].get("hostname")) if ingress else ""
    checks.append({"command": "Envoy LoadBalancer external address", "status": "PASS" if external else "BLOCKED", "detail": external or "Service has no external address"})
    if args.external_url:
        result = subprocess.run([args.curl, "--fail", "--silent", "--show-error", "--max-time", str(args.timeout), args.external_url], capture_output=True, text=True)
        checks.append({"command": f"GET {args.external_url}", "status": "PASS" if result.returncode == 0 else "BLOCKED", "detail": (result.stdout or result.stderr).strip()[-500:]})
    else:
        checks.append({"command": "external HTTP request", "status": "BLOCKED", "detail": "external-url is required for service-exposure acceptance"})
    return {"status": "PASS" if all(x["status"] == "PASS" for x in checks) else "BLOCKED", "externalAddress": external, "checks": checks}


def apply_manifest(args: argparse.Namespace) -> dict:
    result = subprocess.run([args.kubectl, "apply", "--server-side", "-f", args.manifest], capture_output=True, text=True)
    return {"status": "PASS" if result.returncode == 0 else "FAIL", "manifest": args.manifest, "detail": (result.stdout or result.stderr).strip()[-2000:]}


def main() -> int:
    ap = argparse.ArgumentParser(); sub = ap.add_subparsers(dest="command", required=True)
    r = sub.add_parser("reserve"); r.add_argument("--endpoint", default="https://relay.invalid"); r.add_argument("--region-id", required=True); r.add_argument("--vpc-id", required=True); r.add_argument("--subnet-id", required=True); r.add_argument("--family", default=""); r.add_argument("--description", default="ACP Envoy Gateway MetalLB pool")
    x = sub.add_parser("render"); x.add_argument("--reservation", required=True); x.add_argument("--subnet-id", required=True); x.add_argument("--pool-cidr", required=True); x.add_argument("--output", required=True); x.add_argument("--namespace", default="acp-demo"); x.add_argument("--pool-name", default="acp-demo-pool"); x.add_argument("--gateway-class", default="envoy-gateway"); x.add_argument("--gateway-name", default="acp-demo-gateway"); x.add_argument("--route-name", default="acp-demo-route"); x.add_argument("--backend-name", default="acp-demo-web"); x.add_argument("--image", default="docker.io/library/nginx:1.27-alpine"); x.add_argument("--reuse-backend-service", action="store_true")
    a = sub.add_parser("apply"); a.add_argument("--manifest", required=True); a.add_argument("--kubectl", default="kubectl")
    v = sub.add_parser("verify"); v.add_argument("--kubectl", default="kubectl"); v.add_argument("--curl", default="curl"); v.add_argument("--timeout", type=int, default=15); v.add_argument("--external-url", default=""); v.add_argument("--namespace", default="acp-demo"); v.add_argument("--pool-name", default="acp-demo-pool"); v.add_argument("--gateway-class", default="envoy-gateway-operator-cpaas-default"); v.add_argument("--gateway-name", default="acp-demo-gateway"); v.add_argument("--route-name", default="acp-demo-route"); v.add_argument("--backend-name", default="acp-demo-web")
    args = ap.parse_args(); result = reserve(args) if args.command == "reserve" else render(args) if args.command == "render" else apply_manifest(args) if args.command == "apply" else verify(args); print(json.dumps(result, ensure_ascii=False, indent=2)); return 0 if result.get("status") in {"READY", "PASS"} else 2


if __name__ == "__main__":
    raise SystemExit(main())
