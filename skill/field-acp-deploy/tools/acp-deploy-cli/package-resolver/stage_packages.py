#!/usr/bin/env python3
"""Stage resolver-selected archives on the Global node for violet push."""
from __future__ import annotations

import argparse
import json
import shlex
import subprocess
from pathlib import Path


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--resolution", required=True, help="package_resolver JSON output")
    ap.add_argument("--host", required=True)
    ap.add_argument("--user", default="root")
    ap.add_argument("--key", required=True)
    ap.add_argument("--directory", default="/root/acp-extensions")
    ap.add_argument("--archive", action="append", default=[])
    ap.add_argument("--insecure", action="store_true", help="允许内网仓库自签名证书")
    args = ap.parse_args()
    payload = json.loads(Path(args.resolution).read_text(encoding="utf-8"))
    entries = list(payload.get("archives") or []) + list(payload.get("capabilityArchives") or [])
    wanted = set(args.archive)
    if wanted:
        entries = [item for item in entries if item.get("archive") in wanted]
    if not entries:
        raise SystemExit("resolution 中没有可 staging 的 archive")
    ssh = ["ssh", "-o", "StrictHostKeyChecking=accept-new", "-i", args.key, f"{args.user}@{args.host}"]
    commands = [f"set -eu; mkdir -p {shlex.quote(args.directory)}"]
    for item in entries:
        archive = str(item.get("archive") or "").strip()
        url = str(item.get("url") or "").strip()
        if not archive or not url or "/" in archive or ".." in archive:
            raise SystemExit("resolution archive/url 无效，拒绝 staging")
        curl = ["curl", "--fail", "--location", "--silent", "--show-error"]
        if args.insecure:
            curl.append("--insecure")
        curl.extend([url, "-o", f"{args.directory.rstrip('/')}/{archive}"])
        commands.append(" ".join(shlex.quote(x) for x in curl))
    command = " && ".join(commands)
    result = subprocess.run([*ssh, command], capture_output=True, text=True)
    if result.returncode:
        raise SystemExit((result.stderr or result.stdout).strip()[-2000:])
    print(json.dumps({"status": "PASS", "host": args.host, "directory": args.directory, "archives": [item["archive"] for item in entries]}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
