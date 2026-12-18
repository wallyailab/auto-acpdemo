#!/usr/bin/env python3
"""Prepare only the documented aligned extensions before installer setup.

Versions come from the exact Core product.yaml and must also exist in the
user's version-specific download manifest. No marketplace login is needed.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import shlex
import subprocess
import sys
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
from package_resolver import archive_metadata, manifest_names, resolve

ACP_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ACP_DIR))
from acp_deploy_common.secure_write import write_json_0600
from acp_deploy_common.series_plan import preflight
from acp_deploy_common.version_profile import resolve_acp_profile


def bootstrap_spec(values: dict) -> dict:
    version = str(values.get("global", {}).get("version", {}).get("acpVersion") or
                  values.get("global", {}).get("version", {}).get("platformVersion") or
                  values.get("installerHost", {}).get("ctyunRepository", {}).get("platformVersion") or
                  values.get("installerHost", {}).get("violetAc", {}).get("ac", {}).get("platformVersion") or
                  values.get("installerHost", {}).get("violetAc", {}).get("platformVersion") or "").lstrip("v")
    explicit = values.get("installerHost", {}).get("bootstrap", {}) or {}
    override = str(explicit.get("manifest") or "").strip()
    path = Path(override).expanduser() if override else None
    if path and not path.is_absolute():
        path = ACP_DIR.parent.parent / path
    checked = preflight(version, path)
    if checked["bootstrap"] == "profile":
        if explicit.get("requiredComponents"):
            raise ValueError("该系列未定义预装扩展，不能静默忽略 requiredComponents")
        return {}
    profile = resolve_acp_profile(version)
    spec = dict(profile["installer"]["bootstrap"])
    spec.update({k: v for k, v in explicit.items() if k not in {"requiredComponents", "version", "arch"}})
    spec.update(version=checked["version"], manifest=checked["manifest"],
                requiredComponents=checked["required"], contractLogicVersion=checked["logicVersion"])
    return spec


def select_required(product: dict, names: set[str], spec: dict) -> list[dict]:
    if str(product.get("productVersion", "")).lstrip("v") != spec["version"]:
        raise ValueError("Core productVersion 与目标 ACP 完整版本不一致")
    components = {v["name"]: v for v in product.get("components", [])}
    selected = []
    for name in spec["requiredComponents"]:
        channels = components.get(name, {}).get("channels", [])
        defaults = [c for c in channels if c.get("defaultChannel") is True]
        if len(defaults) != 1:
            raise ValueError(f"{name}: Core 中没有唯一 defaultChannel")
        channel = defaults[0]
        version = channel["version"]
        matches = []
        for archive in names:
            meta = archive_metadata(archive)
            if meta.get("name") == name and meta.get("arch") == spec.get("arch", "amd64") and "v" + meta.get("version", "") == version:
                matches.append(archive)
        if len(matches) != 1:
            raise ValueError(f"{name} {version}: 版本清单中没有唯一匹配包，禁止 latest/跨版本回退")
        selected.append({"name": name, "version": version, "archive": matches[0]})
    return selected


def ssh_args(values: dict) -> list[str]:
    defaults = values.get("ssh", {})
    host = values["installerHost"]
    args = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", "-o", "StrictHostKeyChecking=no", "-o", "UserKnownHostsFile=/dev/null", "-p", str(host.get("port") or defaults.get("port", 22))]
    key = host.get("keyFile") or defaults.get("keyFile")
    if key:
        args.extend(["-i", str(Path(key).expanduser())])
    args.append(f"{host.get('username') or defaults.get('username', 'root')}@{host['ip']}")
    return args


def remote(ssh: list[str], command: str, timeout: int = 120) -> str:
    result = subprocess.run([*ssh, command], capture_output=True, text=True, timeout=timeout)
    if result.returncode:
        raise RuntimeError(f"SSH command failed ({result.returncode}): {result.stderr[-1000:]}")
    return result.stdout


def prepare(values: dict, apply: bool, output: Path) -> dict:
    spec = bootstrap_spec(values)
    if not spec:
        result = {"status": "skipped", "reason": "series has no documented bootstrap contract"}
        write_json_0600(output, result)
        return result
    host = values["installerHost"]
    setup = str(host.get("setupDir") or str(Path(host.get("extractDir", "/root")) / "installer"))
    ssh = ssh_args(values)
    # Read raw machine data internally; never apply text redaction before YAML/JSON parsing.
    product_text = remote(ssh, "cat " + shlex.quote(setup + "/res/product.yaml"))
    product = yaml.safe_load(product_text)
    selected = select_required(product, manifest_names(Path(spec["manifest"])), spec)
    resolved = resolve([v["archive"] for v in selected], spec["repositoryBase"])
    by_archive = {v["archive"]: v for v in resolved["archives"]}
    result = {"status": "planned", "platformVersion": "v" + spec["version"], "architecture": spec.get("arch", "amd64"), "manifestSHA256": hashlib.sha256(Path(spec["manifest"]).read_bytes()).hexdigest(), "directory": setup + "/plugins", "packages": []}
    for item in selected:
        entry = {**item, "url": by_archive[item["archive"]]["url"]}
        if apply:
            destination = setup + "/plugins/" + item["archive"]
            qpath, qurl = shlex.quote(destination), shlex.quote(entry["url"])
            script = f"""set -eu
mkdir -p {shlex.quote(setup + '/plugins')}
if ! test -s {qpath} || ! tar -tzf {qpath} >/dev/null 2>&1; then
  curl --fail --location --retry 3 --connect-timeout 15 --max-time 900 --silent --show-error {qurl} -o {qpath}.part
  tar -tzf {qpath}.part >/dev/null
  mv {qpath}.part {qpath}
fi
sha256sum {qpath}
"""
            entry["sha256"] = remote(ssh, script, 1200).split()[0]
        result["packages"].append(entry)
        print(f"{'STAGED' if apply else 'PLAN'}: {item['name']} {item['version']} -> plugins/{item['archive']}", flush=True)
        write_json_0600(output, result)
    result["status"] = "success" if apply else "planned"
    write_json_0600(output, result)
    return result


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--values", required=True)
    ap.add_argument("--output", required=True)
    ap.add_argument("--yes", action="store_true")
    args = ap.parse_args()
    result = prepare(yaml.safe_load(Path(args.values).read_text()), args.yes, Path(args.output))
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
