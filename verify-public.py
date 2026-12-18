"""Fail closed on private deployment outputs and unconfigured publishing mistakes."""
import hashlib
import json
from pathlib import Path
import re
import subprocess as sp

def git(*args):
    return sp.check_output(["git", *args])

files = git("ls-files", "-z").decode().strip("\0").split("\0")
allowed = set(json.loads(Path("skill-files.json").read_text()))
if allowed != {n for n in files if n.startswith("skill/")}:
    raise SystemExit("Review changes to skill-files.json")
blocked = re.compile(r"(^|/)(jobs|submissions|state|output|offline|work|reports|\.venv|__pycache__)(/|$)|(^|/)(site\.json|config\.json|\.configured|\.env.*|known_hosts|id_rsa.*)$|(-access\.txt|\.log|\.pem|\.bundle|\.key|\.env|-manifest\.yaml)$")
for name in files:
    if blocked.search(name) or Path(name).is_symlink():
        raise SystemExit("Private output or symlink: " + name)
    if name.startswith("assets/"):
        continue
    body = Path(name).read_bytes()
    if re.search(rb"-----BEGIN (?:OPENSSH |RSA |EC )?PRIVATE KEY-----|(?:gh[pousr]_|github_pat_)[A-Za-z0-9_]{30,}|https?://[^/\s]+:[^/\s]+@|(?:registryPassword|privateKey):\s*[a-zA-Z0-9+/]{20,}",body):
        raise SystemExit("Credential pattern in " + name)
kit = Path("skill/field-acp-deploy/tools/acp-deploy-cli/demo-kit")
lock = json.loads((kit/"resources-4.4.2.json").read_text())
def check(path, expected):
    if hashlib.sha256(Path(path).read_bytes()).hexdigest() != expected:
        raise SystemExit("Hash mismatch: " + str(path))
check("manifest.json", lock["manifestSha256"])
for path, sha in lock["config"].items():
    check(path, sha)
assets = json.loads(Path("manifest.json").read_text())["files"].values()
if {r["path"] for r in assets} != {n for n in files if n.startswith("assets/")}:
    raise SystemExit("Unexpected asset")
for r in assets:
    check(r["path"], r["sha256"])
for key, marker in json.loads(Path("config.example.json").read_text()).items():
    if not (marker.endswith(".invalid") or marker == "example-bucket" or re.fullmatch(r"[0-2-]{32,36}",marker)):
        raise SystemExit("Non-template value in " + key)
print("Public files and checksums verified")
