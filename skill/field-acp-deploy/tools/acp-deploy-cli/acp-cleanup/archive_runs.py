"""Move terminal local runs out of the skill. No remote calls, deletion or lock edits."""
import argparse
import hashlib
import json
import os
import re
import shutil
from datetime import datetime
from pathlib import Path

CLI = Path(__file__).resolve().parents[1]
SKILL = CLI.parents[1]
JOBS = CLI / "global-orchestrator/jobs"
RUN = re.compile(r"[a-z0-9][a-z0-9-]*-\d{8}-\d{6}-[a-f0-9]{4}")
ARCHIVES = SKILL.parents[1] / "work/skill-archives"


def terminal_runs():
    locked = {json.loads(p.read_text())["runId"] for p in (JOBS.parent / "locks").glob("*.lock")}
    for state in JOBS.glob("*/job-state.json"):
        job = state.parent
        if job.is_symlink() or not RUN.fullmatch(job.name) or job.name in locked:
            continue
        data = json.loads(state.read_text())
        if data.get("runId") == job.name and data.get("status") in {"success", "failed", "cancelled"}:
            yield job


def candidates(keep):
    jobs = sorted(terminal_runs(), key=lambda p: (p / "job-state.json").stat().st_mtime, reverse=True)
    archived = {job.name for job in jobs[keep:]}
    for job in jobs[keep:]:
        yield from job.rglob("*")
    for spec in (CLI / "scenarios").glob("spec-*.yaml"):
        name = spec.stem[5:]
        if name in archived and (JOBS/name/"spec.yaml").is_file():
            yield spec
    for pattern in ("demo-plan-*.json", "package-resolver/console-fix-*.json",
                    "*/values/*-*.yaml", "cluster-extensions/output/*", "cluster-extensions/state/*",
                    "cluster-extensions/cluster-extensions/*/*", "global-orchestrator/state/**/*",
                    "acp-verify/state/*", "instance-manager/instances-state-*.json",
                    "global-orchestrator/jobs/spec-*.yaml"):
        for file in CLI.glob(pattern):
            if not any(name in str(file) for name in archived):
                continue
            if not re.search(r"20\d{6}", str(file.relative_to(CLI))):
                continue
            if not file.name.startswith(('generated-', 'values-', 'spec-', 'demo-plan-', 'console-fix-', 'instances-state-', 'quick-capabilities-')) and 'state' not in file.parts:
                continue
            yield file


def archive(files, apply=False):
    os.umask(0o077)
    target = ARCHIVES / datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    index = {}
    for f in sorted(set(files)):
        if not f.is_file() or f.is_symlink() or f.resolve() != f.absolute():
            continue
        rel = str(f.relative_to(SKILL))
        index[rel] = hashlib.sha256(f.read_bytes()).hexdigest()
    print("files", len(index), "bytes", sum((SKILL/f).stat().st_size for f in index))
    if not apply:
        for rel in index:
            print(rel)
        return
    if not index:
        return
    target.mkdir(parents=True, exist_ok=False)
    (target/"index.json").write_text(json.dumps(index, indent=2))
    for rel, digest in index.items():
        src, dst = SKILL/rel, target/rel
        if hashlib.sha256(src.read_bytes()).hexdigest() != digest:
            raise RuntimeError("file changed: "+rel)
        dst.parent.mkdir(parents=True, exist_ok=True)
        src.rename(dst)
        dst.chmod(0o600)
    for folder in sorted({parent for f in index for parent in (SKILL/f).parents if JOBS in parent.parents}, reverse=True):
        if not any(folder.iterdir()):
            folder.rmdir()
    print(target)


def restore(name, apply=False):
    if not re.fullmatch(r"[0-9]{8}-[0-9]{6}-[0-9]{6}", name):
        raise ValueError("invalid archive ID")
    folder = ARCHIVES / name
    index = json.loads((folder/"index.json").read_text())
    pending = []
    for rel, digest in index.items():
        src, dst = folder/rel, SKILL/rel
        if not rel.startswith(("tools/acp-deploy-cli/", ".acp-demo/")) or ".." in Path(rel).parts:
            raise ValueError("unexpected path")
        if src.resolve() != src or dst.resolve() != dst:
            raise ValueError("symlink not allowed")
        if hashlib.sha256(src.read_bytes()).hexdigest() != digest:
            raise ValueError("archive checksum mismatch: "+rel)
        if dst.exists():
            if hashlib.sha256(dst.read_bytes()).hexdigest() != digest:
                raise FileExistsError(dst)
            continue
        pending.append((src, dst))
    print("restore files", len(pending))
    if apply:
        os.umask(0o077)
        for src, dst in pending:
            dst.parent.mkdir(parents=True, exist_ok=True)
            with src.open("rb") as reader, dst.open("xb") as writer:
                shutil.copyfileobj(reader, writer)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--yes", action="store_true")
    ap.add_argument("--keep", type=int, default=1)
    ap.add_argument("--restore", metavar="ARCHIVE_ID")
    args = ap.parse_args()
    if args.keep < 0:
        ap.error("keep must be nonnegative")
    if args.restore:
        restore(args.restore, args.yes)
    else:
        archive(candidates(args.keep), args.yes)
