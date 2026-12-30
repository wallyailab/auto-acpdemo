"""Included in the remote GitLab client. Compare exact trees before changing owned files."""

import hashlib
from urllib.parse import quote


def hashes(files):
    return {
        name: hashlib.sha256(body.encode()).hexdigest() for name, body in files.items()
    }


def snapshot(api, path, sha):
    tree = api("GET", path + "/repository/tree?recursive=true&per_page=100&ref=" + sha)
    if not isinstance(tree, list) or len(tree) >= 100:
        raise RuntimeError("无法完整核对目录")
    result = {}
    for row in tree:
        if row["type"] == "tree":
            continue
        if row.get("mode") != "100644":
            raise RuntimeError("目录含非托管文件")
        name = row["path"]
        meta = api(
            "GET", path + "/repository/files/" + quote(name, safe="") + "?ref=" + sha
        )
        result[name] = meta["content_sha256"]
    return result


def sync_tree(api, path, files, empty, previous):
    desired = hashes(files)

    def head():
        return api("GET", path + "/repository/branches/main")["commit"]["id"]

    old = None if empty else head()
    actual = {} if empty else snapshot(api, path, old)
    # Keep the previous managed Task for existing consumers during upgrades.
    for name,digest in actual.items():
        if name.startswith("task/java-delivery/1.0/") and previous.get("files",{}).get(name)==digest:
            desired.setdefault(name,digest)
    if actual != desired:
        if not empty and (
            previous.get("commit") != old or previous.get("files") != actual
        ):
            raise RuntimeError("目录存在未确认的改动，保留用户文件并停止同步")
        actions = []
        for name, content in files.items():
            if actual.get(name) == desired[name]:
                continue
            action = dict(action="create", file_path=name, content=content)
            if name in actual:
                action.update(
                    action="update",
                    last_commit_id=api(
                        "GET",
                        path
                        + "/repository/files/"
                        + quote(name, safe="")
                        + "?ref="
                        + old,
                    )["last_commit_id"],
                )
            actions.append(action)
        if actual.keys() - desired.keys():
            raise RuntimeError("模板已移除文件，保留旧文件等待核对")
        if old and head() != old:
            raise RuntimeError("目录同步期间分支发生变化")
        old = api(
            "POST",
            path + "/repository/commits",
            branch="main",
            commit_message="Sync Java delivery catalog",
            actions=actions,
        )["id"]
        if snapshot(api, path, old) != desired or head() != old:
            raise RuntimeError("目录提交校验失败")
    return dict(commit=old, files=desired)
