#!/usr/bin/env python3
"""清理 field-acp-deploy 本地运行产物。"""

from __future__ import annotations

import argparse
import fnmatch
import json
import shutil
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

BASE_DIR = Path(__file__).resolve().parent
ACP_DEPLOY_DIR = BASE_DIR.parent
SKILL_DIR = ACP_DEPLOY_DIR.parent.parent
if str(ACP_DEPLOY_DIR) not in sys.path:
    sys.path.insert(0, str(ACP_DEPLOY_DIR))

from acp_deploy_common.timeutil import now_iso  # noqa: E402


@dataclass(frozen=True)
class CleanupPattern:
    scope: str
    pattern: str


@dataclass
class CleanupTarget:
    path: Path
    relative_path: str
    scope: str
    pattern: str
    kind: str
    mtime: float


ALLOWLIST: tuple[CleanupPattern, ...] = (
    CleanupPattern("root-output", "output"),
    # The shared ownership ledger is required for later inventory and recovery.
    CleanupPattern("instance-manager", "tools/acp-deploy-cli/instance-manager/create-result-*.json"),
    CleanupPattern("instance-manager", "tools/acp-deploy-cli/instance-manager/*result*.json"),
    CleanupPattern("acp-verify", "tools/acp-deploy-cli/acp-verify/state"),
    CleanupPattern("global", "tools/acp-deploy-cli/global-orchestrator/state"),
    CleanupPattern("global", "tools/acp-deploy-cli/global-orchestrator/values/values.yaml"),
    CleanupPattern("global", "tools/acp-deploy-cli/global-orchestrator/values/values-*.yaml"),
    CleanupPattern("global", "tools/acp-deploy-cli/global-orchestrator/values/values*.yaml"),
    CleanupPattern("node-init", "tools/acp-deploy-cli/node-initializer/state"),
    CleanupPattern("node-init", "tools/acp-deploy-cli/node-initializer/values/values*.yaml"),
    CleanupPattern("node-init", "tools/acp-deploy-cli/node-initializer/values/generated-*.yaml"),
    CleanupPattern("platform-install", "tools/acp-deploy-cli/platform-installer/state"),
    CleanupPattern("platform-install", "tools/acp-deploy-cli/platform-installer/values/values*.yaml"),
    CleanupPattern("platform-install", "tools/acp-deploy-cli/platform-installer/values/generated-*.yaml"),
    CleanupPattern("workload", "tools/acp-deploy-cli/workload-cluster/output"),
    CleanupPattern("workload", "tools/acp-deploy-cli/workload-cluster/state"),
    CleanupPattern("workload", "tools/acp-deploy-cli/workload-cluster/values/values*.yaml"),
    CleanupPattern("workload", "tools/acp-deploy-cli/workload-cluster/values/generated-*.yaml"),
    CleanupPattern("extensions", "tools/acp-deploy-cli/cluster-extensions/output"),
    CleanupPattern("extensions", "tools/acp-deploy-cli/cluster-extensions/state"),
    CleanupPattern("extensions", "tools/acp-deploy-cli/cluster-extensions/values/values*.yaml"),
    CleanupPattern("extensions", "tools/acp-deploy-cli/cluster-extensions/values/generated-*.yaml"),
    CleanupPattern("acp-test", "tools/acp-deploy-cli/acp-test/output"),
    CleanupPattern("acp-test", "tools/acp-deploy-cli/acp-test/state"),
    CleanupPattern("acp-test", "tools/acp-deploy-cli/acp-test/values/values*.yaml"),
    CleanupPattern("acp-test", "tools/acp-deploy-cli/acp-test/values/generated-*.yaml"),
    CleanupPattern("notifier", "tools/acp-deploy-cli/notifier/output"),
    CleanupPattern("notifier", "tools/acp-deploy-cli/notifier/state"),
)

VALID_SCOPES = tuple(sorted({item.scope for item in ALLOWLIST}))
EXCLUDED_DIR_PARTS = {"templates", "profiles", "catalog", "references"}
EXCLUDED_FILE_NAMES = {"README.md", "SKILL.md", "CLAUDE.md"}


class CleanupSafetyError(ValueError):
    pass


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="清理 field-acp-deploy 本地运行产物；默认 dry-run，不删除文件")
    parser.add_argument(
        "--scope",
        action="append",
        default=None,
        help=f"清理范围，可重复或逗号分隔；支持 all,{','.join(VALID_SCOPES)}；默认 all",
    )
    parser.add_argument("--yes", action="store_true", help="确认删除匹配到的本地运行产物")
    parser.add_argument("--older-than-days", type=float, default=None, help="只清理 mtime 早于指定天数的目标")
    parser.add_argument("--keep-latest", type=int, default=0, help="每个 allowlist pattern 保留最新 N 个匹配目标")
    parser.add_argument("--json", action="store_true", help="只输出 JSON 摘要")
    return parser.parse_args()


def split_scopes(raw_scopes: list[str] | None) -> set[str]:
    if not raw_scopes:
        return set(VALID_SCOPES)
    scopes: set[str] = set()
    for raw in raw_scopes:
        for token in str(raw).split(","):
            value = token.strip()
            if not value:
                continue
            if value == "all":
                scopes.update(VALID_SCOPES)
                continue
            if value not in VALID_SCOPES:
                raise ValueError(f"不支持的 scope: {value}；支持 all,{','.join(VALID_SCOPES)}")
            scopes.add(value)
    return scopes or set(VALID_SCOPES)


def lexical_resolve(path: Path) -> Path:
    return path.parent.resolve() / path.name


def is_relative_to(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def ensure_allowed_path(path: Path) -> Path:
    lexical_path = lexical_resolve(path)
    allowed_roots = (ACP_DEPLOY_DIR.resolve(), (SKILL_DIR / "output").resolve())
    if not any(is_relative_to(lexical_path, root) for root in allowed_roots):
        raise CleanupSafetyError(f"拒绝清理 allowlist 根目录之外的路径：{path}")
    return lexical_path


def relative_to_skill(path: Path) -> str:
    return str(path.relative_to(SKILL_DIR.resolve()))


def is_excluded(path: Path) -> bool:
    lexical_path = ensure_allowed_path(path)
    try:
        relative_parts = lexical_path.relative_to(SKILL_DIR.resolve()).parts
    except ValueError:
        return True
    if any(part in EXCLUDED_DIR_PARTS for part in relative_parts):
        return True
    if lexical_path.name in EXCLUDED_FILE_NAMES:
        return True
    if fnmatch.fnmatch(lexical_path.name, "*example*.yaml"):
        return True
    if fnmatch.fnmatch(lexical_path.name, "*template*.yaml"):
        return True
    return False


def target_kind(path: Path) -> str:
    if path.is_symlink():
        return "symlink"
    if path.is_dir():
        return "directory"
    return "file"


def discover_pattern(pattern: CleanupPattern) -> list[CleanupTarget]:
    matches = list(SKILL_DIR.glob(pattern.pattern))
    targets: list[CleanupTarget] = []
    for match in matches:
        if not match.exists() and not match.is_symlink():
            continue
        if is_excluded(match):
            continue
        lexical_path = ensure_allowed_path(match)
        stat_result = match.lstat() if match.is_symlink() else match.stat()
        targets.append(
            CleanupTarget(
                path=match,
                relative_path=relative_to_skill(lexical_path),
                scope=pattern.scope,
                pattern=pattern.pattern,
                kind=target_kind(match),
                mtime=stat_result.st_mtime,
            )
        )
    return targets


def is_older_than(target: CleanupTarget, older_than_days: float | None) -> bool:
    if older_than_days is None:
        return True
    cutoff = time.time() - older_than_days * 86400
    return target.mtime < cutoff


def remove_nested_targets(targets: list[CleanupTarget]) -> list[CleanupTarget]:
    sorted_targets = sorted(targets, key=lambda item: (len(Path(item.relative_path).parts), item.relative_path))
    kept: list[CleanupTarget] = []
    kept_dirs: list[Path] = []
    for target in sorted_targets:
        rel = Path(target.relative_path)
        if any(is_relative_to(rel, directory) and rel != directory for directory in kept_dirs):
            continue
        kept.append(target)
        if target.kind == "directory":
            kept_dirs.append(rel)
    return kept


def apply_filters(targets: list[CleanupTarget], older_than_days: float | None, keep_latest: int) -> tuple[list[CleanupTarget], list[dict[str, Any]]]:
    skipped: list[dict[str, Any]] = []
    filtered = []
    for target in targets:
        if is_older_than(target, older_than_days):
            filtered.append(target)
        else:
            skipped.append(target_record(target, action="skipped", reason=f"not older than {older_than_days} days"))

    if keep_latest <= 0:
        return remove_nested_targets(filtered), skipped

    kept_by_pattern: dict[tuple[str, str], list[CleanupTarget]] = {}
    for target in filtered:
        kept_by_pattern.setdefault((target.scope, target.pattern), []).append(target)

    candidates: list[CleanupTarget] = []
    for group in kept_by_pattern.values():
        group_sorted = sorted(group, key=lambda item: item.mtime, reverse=True)
        for target in group_sorted[:keep_latest]:
            skipped.append(target_record(target, action="skipped", reason=f"keep latest {keep_latest}"))
        candidates.extend(group_sorted[keep_latest:])
    return remove_nested_targets(candidates), skipped


def collect_targets(scopes: set[str], older_than_days: float | None, keep_latest: int) -> tuple[list[CleanupTarget], list[dict[str, Any]]]:
    by_path: dict[str, CleanupTarget] = {}
    skipped: list[dict[str, Any]] = []
    for pattern in ALLOWLIST:
        if pattern.scope not in scopes:
            continue
        for target in discover_pattern(pattern):
            current = by_path.get(target.relative_path)
            if current is None or len(target.pattern) < len(current.pattern):
                by_path[target.relative_path] = target
    return apply_filters(list(by_path.values()), older_than_days, keep_latest)


def delete_target(target: CleanupTarget) -> None:
    path = target.path
    ensure_allowed_path(path)
    if is_excluded(path):
        raise CleanupSafetyError(f"拒绝清理受保护路径：{target.relative_path}")
    if path.is_symlink() or path.is_file():
        path.unlink(missing_ok=True)
        return
    if path.is_dir():
        shutil.rmtree(path)
        return
    if path.exists():
        raise CleanupSafetyError(f"不支持的路径类型：{target.relative_path}")


def target_record(target: CleanupTarget, action: str, reason: str = "") -> dict[str, Any]:
    record = {
        "path": target.relative_path,
        "scope": target.scope,
        "pattern": target.pattern,
        "kind": target.kind,
        "mtime": int(target.mtime),
        "action": action,
    }
    if reason:
        record["reason"] = reason
    return record


def build_summary(args: argparse.Namespace, scopes: set[str], targets: list[CleanupTarget], skipped: list[dict[str, Any]], deleted: list[dict[str, Any]], errors: list[dict[str, Any]]) -> dict[str, Any]:
    status = "failed" if errors else "success"
    return {
        "schemaVersion": "acp-cleanup-result/v1",
        "tool": "acp-cleanup",
        "status": status,
        "mode": "delete" if args.yes else "dry-run",
        "generatedAt": now_iso(),
        "scopes": sorted(scopes),
        "olderThanDays": args.older_than_days,
        "keepLatest": args.keep_latest,
        "plannedCount": len(targets),
        "deletedCount": len(deleted),
        "skippedCount": len(skipped),
        "errorCount": len(errors),
        "planned": [target_record(target, action="delete" if args.yes else "dry-run") for target in targets],
        "deleted": deleted,
        "skipped": skipped,
        "errors": errors,
    }


def print_human(summary: dict[str, Any]) -> None:
    print(f"ACP runtime cleanup mode={summary['mode']} scopes={','.join(summary['scopes'])}")
    print(f"planned={summary['plannedCount']} skipped={summary['skippedCount']} deleted={summary['deletedCount']} errors={summary['errorCount']}")
    if summary["planned"]:
        print("待清理目标：")
        for item in summary["planned"]:
            print(f"- {item['kind']} {item['path']} [{item['scope']}]")
    else:
        print("没有匹配到需要清理的运行产物。")
    if summary["skipped"]:
        print("跳过目标：")
        for item in summary["skipped"]:
            print(f"- {item['path']}：{item.get('reason', 'skipped')}")
    if summary["errors"]:
        print("清理错误：", file=sys.stderr)
        for item in summary["errors"]:
            print(f"- {item['path']}：{item['error']}", file=sys.stderr)
    if summary["mode"] == "dry-run" and summary["planned"]:
        print("当前为 dry-run；确认删除请追加 --yes。")


def main() -> int:
    args = parse_args()
    try:
        if args.older_than_days is not None and args.older_than_days < 0:
            raise ValueError("--older-than-days 不能小于 0")
        if args.keep_latest < 0:
            raise ValueError("--keep-latest 不能小于 0")
        scopes = split_scopes(args.scope)
        targets, skipped = collect_targets(scopes, args.older_than_days, args.keep_latest)
        deleted: list[dict[str, Any]] = []
        errors: list[dict[str, Any]] = []
        if args.yes:
            for target in targets:
                try:
                    delete_target(target)
                    deleted.append(target_record(target, action="deleted"))
                except Exception as exc:  # noqa: BLE001
                    errors.append({**target_record(target, action="failed"), "error": str(exc)})
        summary = build_summary(args, scopes, targets, skipped, deleted, errors)
        if args.json:
            print(json.dumps(summary, ensure_ascii=False, indent=2))
        else:
            print_human(summary)
        return 1 if errors else 0
    except Exception as exc:  # noqa: BLE001
        summary = {
            "schemaVersion": "acp-cleanup-result/v1",
            "tool": "acp-cleanup",
            "status": "failed",
            "mode": "delete" if args.yes else "dry-run",
            "generatedAt": now_iso(),
            "error": {"type": exc.__class__.__name__, "message": str(exc)},
        }
        if args.json:
            print(json.dumps(summary, ensure_ascii=False, indent=2))
        else:
            print(f"错误：{exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
