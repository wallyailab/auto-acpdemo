#!/usr/bin/env python3
"""Execute selected Field Demo dependencies and verify the user-facing result.

The service-exposure workflow is intentionally fail-closed: a selected exposure
Demo must install the exact Gateway API/Envoy Gateway/MetalLB packages, reserve
an address, apply the generated resources, and perform the external check. A
plan or an API apply response alone never becomes a successful Demo result.
"""
from __future__ import annotations

import argparse
import ipaddress
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import yaml


BASE = Path(__file__).resolve().parent
EXTENSIONS = BASE / "cluster-extensions" / "cluster_extensions.py"
EXPOSURE = BASE / "service-exposure" / "service_exposure.py"


def load_json(path: Path) -> dict[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError(f"{path} must contain a JSON object")
    return value


def run(command: list[str], cwd: Path = BASE) -> dict[str, Any]:
    result = subprocess.run(command, cwd=cwd, text=True, capture_output=True)
    return {"command": " ".join(command), "returnCode": result.returncode, "stdout": result.stdout[-4000:], "stderr": result.stderr[-4000:]}


def selected(plan: dict[str, Any], key: str) -> dict[str, Any] | None:
    return next((item for item in plan.get("selected", []) if item.get("key") == key), None)


def validate_extension_values(path: Path) -> list[str]:
    values = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    names: list[str] = []
    for section in ("plugins", "operators"):
        for item in (values.get("extensions", {}).get(section, []) or []):
            name = str(item.get("name") or "")
            if name:
                names.append(name)
    required = {"envoy-gateway-operator", "metallb"}
    missing = sorted(required - set(names))
    if missing:
        raise ValueError("service-exposure extensions values missing: " + ", ".join(missing))
    for section in ("plugins", "operators"):
        for item in values.get("extensions", {}).get(section, []) or []:
            if item["name"] in required | {"metallb-operator"} and item.get("push", {}).get("enabled", True):
                raise ValueError("Core 组件不单独上传，请设置 push.enabled=false")
    return names


def reservation_ip(path: Path) -> str:
    payload = load_json(path)
    item = payload.get("returnObj") if isinstance(payload.get("returnObj"), dict) else payload
    value = str(item.get("ip") or item.get("ipAddress") or "").strip()
    try:
        return str(ipaddress.ip_address(value))
    except ValueError as exc:
        raise ValueError("reservation file does not contain a valid IP") from exc


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--plan", required=True)
    ap.add_argument("--extensions-values", required=True)
    ap.add_argument("--reservation", default="")
    ap.add_argument("--ctyun-endpoint", default="https://relay.invalid")
    ap.add_argument("--region-id", default="")
    ap.add_argument("--vpc-id", default="")
    ap.add_argument("--subnet-id", default="")
    ap.add_argument("--pool-cidr", default="")
    ap.add_argument("--namespace", default="")
    ap.add_argument("--manifest", required=True)
    ap.add_argument("--kubectl", default="kubectl")
    ap.add_argument("--external-url", default="")
    ap.add_argument("--skip-extension-install", action="store_true")
    args = ap.parse_args()

    plan = load_json(Path(args.plan))
    exposure = selected(plan, "service-exposure") or selected(plan, "gateway-routing")
    if not exposure:
        print(json.dumps({"status": "SKIPPED", "reason": "service-exposure not selected"}, ensure_ascii=False, indent=2))
        return 0
    if plan.get("executionStatus") == "BLOCKED":
        print(json.dumps({"status": "BLOCKED", "reason": "demo plan is blocked", "plan": plan}, ensure_ascii=False, indent=2))
        return 2

    stages: list[dict[str, Any]] = []
    try:
        extension_names = validate_extension_values(Path(args.extensions_values))
        reservation_path = Path(args.reservation) if args.reservation else Path(args.manifest).with_suffix(".reservation.json")
        if not reservation_path.exists():
            if not all((args.region_id, args.vpc_id, args.subnet_id)):
                raise ValueError("reservation file is absent; regionID/vpcID/subnetID are required to reserve a CTYUN address")
            reservation_path.parent.mkdir(parents=True, exist_ok=True)
            reserve = run([sys.executable, str(EXPOSURE), "reserve", "--endpoint", args.ctyun_endpoint, "--region-id", args.region_id, "--vpc-id", args.vpc_id, "--subnet-id", args.subnet_id])
            stages.append(reserve)
            if reserve["returnCode"] != 0:
                print(json.dumps({"status": "BLOCKED", "stage": "ctyun-ip-reservation", "detail": reserve}, ensure_ascii=False, indent=2))
                return 2
            reservation_path.write_text(reserve["stdout"], encoding="utf-8")
        ip = reservation_ip(reservation_path)
        pool = args.pool_cidr.strip() or f"{ip}/32"
        namespace = args.namespace.strip() or str(plan.get("namespace") or "")
        if not namespace:
            raise ValueError("service-exposure namespace is required")
    except (OSError, ValueError, json.JSONDecodeError, yaml.YAMLError) as exc:
        print(json.dumps({"status": "BLOCKED", "reason": str(exc)}, ensure_ascii=False, indent=2))
        return 2

    if not args.skip_extension_install:
        stages.append(run([sys.executable, str(EXTENSIONS), "--values", str(Path(args.extensions_values)), "--step", "all", "--yes"]))
        if stages[-1]["returnCode"] != 0:
            print(json.dumps({"status": "FAIL", "stage": "cluster-extensions", "required": extension_names, "stages": stages}, ensure_ascii=False, indent=2))
            return 1

    reservation = load_json(reservation_path)
    subnet = str(reservation.get("subnetID") or "").strip()
    if not subnet:
        print(json.dumps({"status": "BLOCKED", "stage": "render", "reason": "reservation.subnetID is required", "stages": stages}, ensure_ascii=False, indent=2))
        return 2
    render_cmd = [sys.executable, str(EXPOSURE), "render", "--reservation", str(reservation_path), "--subnet-id", subnet, "--pool-cidr", pool, "--output", str(Path(args.manifest)), "--namespace", namespace]
    if selected(plan, "app-deploy"):
        render_cmd.extend(["--backend-name", "acp-demo-web", "--reuse-backend-service"])
    render = run(render_cmd)
    stages.append(render)
    if render["returnCode"] != 0:
        print(json.dumps({"status": "FAIL", "stage": "render", "stages": stages}, ensure_ascii=False, indent=2))
        return 1

    stages.append(run([sys.executable, str(EXPOSURE), "apply", "--manifest", str(Path(args.manifest)), "--kubectl", args.kubectl]))
    if stages[-1]["returnCode"] != 0:
        print(json.dumps({"status": "FAIL", "stage": "apply", "stages": stages}, ensure_ascii=False, indent=2))
        return 1
    verify_cmd = [sys.executable, str(EXPOSURE), "verify", "--kubectl", args.kubectl, "--namespace", namespace]
    if args.external_url:
        verify_cmd.extend(["--external-url", args.external_url])
    stages.append(run(verify_cmd))
    verify_ok = stages[-1]["returnCode"] == 0
    result = {"status": "PASS" if verify_ok else "BLOCKED", "completion": verify_ok, "reservationIP": ip, "poolCIDR": pool, "namespace": namespace, "stages": stages}
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if verify_ok else 2


if __name__ == "__main__":
    raise SystemExit(main())
