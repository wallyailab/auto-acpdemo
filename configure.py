"""Create an isolated, private Skill installation from a public template."""
import json
import os
from pathlib import Path
import re
import sys

root = Path(__file__).resolve().parent
if len(sys.argv) != 3:
    raise SystemExit("python3 configure.py CONFIG.json NEW_DIRECTORY")
config, dest = (Path(v).expanduser().resolve() for v in sys.argv[1:])
for p in (config, dest):
    if root in p.parents or p == root or any((d / ".git").exists() for d in (p, *p.parents)):
        raise SystemExit("配置和目标目录必须位于 Git 仓库外")
sample = json.loads((root / "config.example.json").read_text())
values = json.loads(config.read_text())
# Existing site files remain usable for deployments without object-store redirects.
if isinstance(values, dict):
    for key in ("objectInternal", "objectPublic"):
        if key not in values:
            values[key] = sample[key]
            print("尚未配置对象存储跳转地址", key)
if not isinstance(values, dict) or values.keys() != sample.keys():
    raise SystemExit("配置字段必须与示例一致，禁止添加凭据")
for field, value in values.items():
    if field in ("objectInternal", "objectPublic"):
        if value == sample[field]:
            continue
        if isinstance(value, str) and value.startswith("[") and value.endswith("]"):
            import ipaddress
            ipaddress.IPv6Address(value[1:-1])
            continue
    pattern = {
        "bucket": r"[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]",
        "region": r"[a-zA-Z0-9-]{2,64}",
        "vpc": r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}",
    }
    rule = pattern.get("vpc" if field == "subnet" else field, r"[a-zA-Z0-9][a-zA-Z0-9.-]*(?::[0-9]{1,5})?")
    if (not isinstance(value, str) or not re.fullmatch(rule, value) or value in sample.values()
            or ".invalid" in value or ".." in value):
        raise SystemExit("请检查配置项 " + field)
os.umask(0o077)
dest.mkdir(mode=0o700, parents=True, exist_ok=False)
for relative in json.loads((root / "skill-files.json").read_text()):
    src = (root / relative).resolve()
    if not relative.startswith("skill/") or src != root / relative or ".." in Path(relative).parts:
        raise SystemExit("无效模板路径")
    target = dest / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    text = src.read_text(encoding="utf-8")
    for key, marker in sample.items():
        text = text.replace(marker, values[key])
    target.write_text(text, encoding="utf-8")
    target.chmod(0o700 if src.stat().st_mode & 0o111 else 0o600)
(dest / "SETUP.md").write_text((root / "SETUP.md").read_text())
(dest / ".gitignore").write_text("*\n")
(dest / "skill/field-acp-deploy/tools/acp-deploy-cli/.configured").touch()
print(dest / "skill")
