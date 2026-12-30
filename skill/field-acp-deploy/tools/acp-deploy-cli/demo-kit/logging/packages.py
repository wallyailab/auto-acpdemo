"""Stage ACP logging packages for one existing Global job, without installing instances."""
from __future__ import annotations

import argparse
import base64
import fcntl
import hashlib
import ipaddress
import os
from pathlib import Path
from urllib.request import HTTPRedirectHandler, build_opener
import re
import shlex
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

import yaml
import ck452

from quickstart import LOCAL_BUNDLE, SHA256, bundle_bytes, compatible_clickhouse, require
import cluster_extensions as ce
import package_guard as guard
from batches import transport
from run_progress import read, write, stage
from transfer import slot

KIT = Path(__file__).resolve().parents[1]
CLI = KIT.parent
PLUGINS = {"log-api": "log-api", "logagent": "log-agent"}
CHANNELS = {"strimzi-kafka-operator": "stable", "log-storage-operator": "alpha", "clickhouse-operator": "stable"}


class NoListingRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        raise ValueError("内网日志包目录禁止重定向")


def policy45():
    path = str(CLI / "series/4.5")
    if path not in sys.path:
        sys.path.insert(0, path)
    import logging45
    return logging45


def selection(inv, trial=False):
    if inv.version == "4.5.1":
        policy45().validate(inv, LOCAL_BUNDLE.name, SHA256)
        trial = True  # Exact, managed PoC profile only
    else:
        require(inv.version in ("4.4.1", "4.4.2") and inv.indexed and inv.files,
                "缺少支持的日志补丁索引或安装清单")
        require(guard.pinned("log-quickstart", inv) == "log-quickstart.amd64.v4.4.0.tgz",
                "Quickstart 版本与已核对的官方脚本不匹配")
    if trial:
        require(inv.version in ("4.4.2", "4.5.1") and guard.pinned(ck452.NAME, inv) == ck452.ARCHIVE,
                "试验要求精确清单中的 clickhouse-operator v4.5.2")
    specs = {}
    for name in [*PLUGINS, *CHANNELS]:
        app = PLUGINS.get(name, name)
        tag, archive = inv.select(name, app, [])
        if name == "clickhouse-operator" and not trial and not compatible_clickhouse(tag):
            continue  # Never replace a compatible platform catalog with a newer, unvalidated operator.
        specs[name] = dict(trialCK452=trial and name == ck452.NAME, plugin=name in PLUGINS, appID=app, version=tag, archive=archive)
    return specs


class Packages:
    def __init__(self, run, bundle=None, trial=False):
        require(re.fullmatch("[a-z0-9-]+", run), "无效任务号")
        self.run = run
        self.bundle = bundle
        self.job = CLI / "global-orchestrator/jobs" / run
        spec = yaml.safe_load((self.job / "spec.yaml").read_text())
        require(spec.get("runId", run) == run and
                (spec.get("scenarioKey") or ce.get(spec, "scenario.key")) == "quick-create-democluster",
                "需要原 Global Demo 任务")
        self.inv = guard.Inventory(spec["acpVersion"])
        self.specs = selection(self.inv, trial)
        rows = read(self.job / "instances-state.json")["instances"]
        master, = [r["privateIP"] for r in rows if r["instanceName"].startswith("global-master")]
        self.master = str(ipaddress.IPv4Address(master))
        self.folder = CLI / "submissions" / run
        self.shared = self.folder / "dependencies"
        self.out = self.shared / "logging"
        self.out.mkdir(parents=True, exist_ok=True)
        transport(self.folder)
        self.access = ce.validate_access(dict(applyMode="ssh", kubeconfig="/root/.kube/config",
                                              host=dict(ip=self.master, username="root", strictHostKeyChecking="accept-new",
                                                        knownHostsFile=str(self.folder / "known_hosts"))), "global", True)

    def ssh(self, cmd, host=None):
        access = self.access if host is None else dict(self.access, host=dict(self.access["host"], ip=host))
        return subprocess.check_output(ce.ssh_command(access, cmd), text=True, timeout=1050).strip()

    def get(self, *args):
        return ce.kubectl_get_json(self.access, ["get", *args], 90)

    def verified_target(self, uid):
        job = read(self.job / "job-state.json")
        platform = read(self.job / "global-state.json")
        verify = ce.get(platform, "stages.verify", {})
        require(ce.get(job, "stages.deploy-global.status") == "success" and platform.get("status") == "success"
                and verify.get("status") == "success" and not verify.get("dryRun"), "请先完成 Global 实际验收")
        values = yaml.safe_load((self.job / f"global-values-{self.run}.yaml").read_text())
        require(ce.get(values, "installerHost.ip") == self.master, "Global 节点和任务台账不一致")
        if uid:
            require(self.get("namespace", "kube-system")["metadata"]["uid"] == uid, "KUBECONFIG 与任务集群不同")
        base = guard.read_inventory(lambda: self.get("productbase", "base"), set(self.specs) | set(guard.LOGGING_APPS.values()))
        require(guard.product_version(base) == self.inv.version, "平台与任务补丁版本不一致")
        modules = self.get("moduleinfo")["items"]
        csvs = self.get("csv", "-A", "-l", "!olm.copiedFrom")["items"]
        return guard.package_actions(self.specs, base, modules, csvs, inventory=self.inv, specs=self.specs,
                                     catalog_query=self.get)

    def stage_bundle(self):
        # log-quickstart is a script bundle, not an OLM subscription or a ModuleInfo.
        target = self.out / LOCAL_BUNDLE.name
        if self.bundle or not target.exists() or hashlib.sha256(target.read_bytes()).hexdigest() != SHA256:
            blob = bundle_bytes(self.bundle or (LOCAL_BUNDLE if LOCAL_BUNDLE.is_file() else None))
            temp = target.with_suffix(".part")
            temp.write_bytes(blob)
            temp.replace(target)
        return "sha256-verified"

    def download(self, name):
        spec = self.specs[name]
        app, archive = spec["appID"], spec["archive"]
        require(archive and archive == guard.pinned(app, self.inv), "无唯一独立安装包 " + name)
        remote = f"/root/acp-extensions/{self.run}/logging/{name}"
        receipt = self.out / (name + ".sha256.json")
        fast = self.inv.version in ("4.4.1", "4.4.2") and archive != ck452.ARCHIVE
        if fast:
            receipt = self.out / (name + ".download.json")
            if read(receipt).get("archive") == archive:
                return remote + "/" + archive
        previous = read(receipt) if not fast else {}
        # A pre-migration package (including a portal copy) is never a mirror cache hit.
        digest = ""
        if previous.get("archive") == archive and previous.get("source") == "mirror":
            digest = previous.get("sha256", "")
            require(re.fullmatch("[0-9a-f]{64}", digest), name + " 缓存回执摘要无效")
        expected = ck452.SHA if archive == ck452.ARCHIVE else digest
        require(not digest or digest == expected, name + " 缓存摘要冲突")
        with slot(self.shared, name, "prepare", 4):
            if digest:
                have = self.ssh(f"if test -s {remote}/{archive}; then sha256sum {remote}/{archive} | cut -d' ' -f1; fi")
                require(not have or have == digest, name + " 缓存摘要冲突，与本任务首次下载内容不一致")
                if have:
                    return remote + "/" + archive
            try:
                entry = guard.resolve([app], self.out / (name + ".source.json"), self.inv,
                                      open_listing=build_opener(NoListingRedirect).open)[app]
                url = entry["url"]
                guard.validate(app, archive, url, self.inv)
                require("#" not in url and url.partition("?")[2] in ("", "download=1"),
                        "内网仓库地址参数异常")
            except (ValueError, OSError, KeyError) as exc:
                raise ValueError(f"内网仓库无法解析 {archive}，请核对目录及文件名") from exc

            if fast:
                helper = (KIT / "cloud_archive.py").read_text()
                self.ssh(f"""set -eu
umask 077
mkdir -p {remote}
cd {remote}
exec 9>.download.lock
flock -w 90 9
part=$(mktemp .download.XXXXXXXX)
trap 'rm -f "$part"' EXIT
python3 -c {shlex.quote(helper)} {shlex.quote(url)} "$part"
mv "$part" {archive}""")
                write(receipt,dict(archive=archive,source="mirror"))
                return remote + "/" + archive
            # The internal package browser redirects once to its own object store.
            # Keep the signed redirect out of argv and pin it to this exact object.
            target = "https://object-public.invalid/" + url[len(guard.BASE):].split("?")[0]
            internal = "http://object-internal.invalid/" + url[len(guard.BASE):].split("?")[0]
            helper = (KIT / "cloud_archive.py").read_text()
            allow_internal = "true" if self.inv.version in ("4.4.1", "4.4.2") else "false"
            fetch_script = fr"""next=$(fetch {shlex.quote(url)})
if {allow_internal} && test "${{next%%\?*}}" = {shlex.quote(internal)}; then
    python3 -c {shlex.quote(helper)} {shlex.quote(url)} "$part"
elif test -n "$next"; then
    test "${{next%%\?*}}" = {shlex.quote(target)} || exit 23
    case "$next" in *[!a-zA-Z0-9/:?=._%+\&~-]*) exit 23;; esac
    more=$(printf 'url = "%s"\n' "$next" | fetch -K -)
    test -z "$more" || exit 23
fi"""
            try:
                actual = self.ssh(fr"""set -eu
umask 077
mkdir -p {remote}
cd {remote}
exec 9>.download.lock
flock -w 90 9
part=$(mktemp .download.XXXXXXXX)
trap 'rm -f "$part"' EXIT
fetch() {{
    curl -q -fsS --proto '=https' --retry 2 --max-time 850 -o "$part" -w '%{{redirect_url}}' "$@"
}}
{fetch_script}
tar tzf "$part" >/dev/null
hash=$(sha256sum "$part" | cut -d' ' -f1)
test -z '{expected}' || test "$hash" = '{expected}' || exit 24
mv "$part" {archive}
echo "$hash" """)
            except subprocess.CalledProcessError as exc:
                raise ValueError(f"内网下载或校验失败 {archive}，返回码 {exc.returncode}") from None
            require(re.fullmatch("[0-9a-f]{64}", actual), name + " 未取得 SHA256")
            require(not expected or actual == expected, name + " 与固定摘要或首次下载不一致")
            write(receipt, dict(archive=archive, sha256=actual, source="mirror"))
        return remote + "/" + archive

    def upload(self, name, path, env):
        spec = self.specs[name]
        item = dict(name=name, targetCluster="global", packagePath=path, push=dict(enabled=True),
                    package=dict(appID=spec["appID"], appVersion=spec["version"]))
        if spec.get("trialCK452"):
            item["trialCK452"] = True
        if spec["plugin"]:
            item.update(version=spec["version"], moduleInfoName="global-" + name)
        else:
            item.update(apply=dict(enabled=False), namespace="cpaas-system", source="platform", channel=CHANNELS[name])
        # The same template and transfer locks as the container branch. No apply or wait for instances.
        template = (KIT / "templates/values-envoy-gateway-operator.yaml").read_text()
        values = yaml.safe_load(template.replace("__GLOBAL__", self.master))
        values.update(acpVersion=self.inv.version, targetClusters=[],
                      extensions={"plugins" if spec["plugin"] else "operators": [item]})
        values["global"]["host"] = self.access["host"]
        if self.inv.version == "4.5.1":
            values["registry"]["address"] = self.registry_host
        values["run"].update(name=f"logging-{name}-{self.run}", pollIntervalSeconds=5)
        values["violet"]["workingDirectory"] = path.rsplit("/", 1)[0]
        values["output"] = {k: str(self.out / v.split("/")[-1].replace("envoy-gateway-operator", name))
                            for k, v in values["output"].items()}
        config = self.out / (name + ".yaml")
        write(config, yaml.safe_dump(values))
        subprocess.run([sys.executable, "-u", CLI / "cluster-extensions/cluster_extensions.py",
                        "--values", config, "--step", "push", "--yes"], cwd=CLI, env=env, check=True)

    def push_env(self):
        values = yaml.safe_load((self.job / f"global-values-{self.run}.yaml").read_text())
        admin = values["global"]["admin"]
        if self.inv.version == "4.5.1":
            policy = policy45()
            self.registry_host, auth = policy.registry(self.job, values, read(self.job / "instances-state.json")["instances"])
            self.ssh(policy.DISK_CHECK, host=self.registry_host)
            registry = dict(zip(("username", "password"), auth))
        else:
            data = self.get("secret", "registry-admin", "-n", "cpaas-system")["data"]
            registry = {key: base64.b64decode(data[key]).decode() for key in ("username", "password")}
        env = dict(os.environ, ACP_TRANSFER_DIR=str(self.shared), ACP_TRANSFER_LIMIT="2")
        for key in ("username", "password"):
            env["ACP_PLATFORM_" + key.upper()] = admin[key]
            env["ACP_REGISTRY_" + key.upper()] = registry[key]
        return env

    def wait_catalog(self, name):
        """ProductBase Ready can precede ModuleConfig or OLM catalog propagation."""
        tag = self.specs[name]["version"]
        for attempt in range(61):
            try:
                if name in PLUGINS:
                    config = self.get("moduleconfig", name + "-" + tag)
                    if config["metadata"]["name"] == name + "-" + tag:
                        return
                else:
                    status = self.get("packagemanifest", name, "-n", "cpaas-system")["status"]
                    heads = [c.get("currentCSV") for c in status.get("channels", [])
                             if c["name"] == CHANNELS[name]]
                    if (status.get("catalogSource") == "platform" and
                            status.get("catalogSourceNamespace", "cpaas-system") == "cpaas-system" and
                            heads == [name + "." + tag]):
                        return
            except RuntimeError as exc:
                if "NotFound" not in str(exc):
                    raise
            if attempt < 60:
                time.sleep(5)
        raise ValueError(f"目录尚未就绪 {name} {tag}")

    def prepare(self, action, uid=None):
        if action == "push":
            actions = self.verified_target(uid)
        else:
            actions = {n: "download" if s["archive"] else "core" for n, s in self.specs.items()}
            for attempt in range(30):
                try:
                    self.ssh("true")
                    break
                except subprocess.CalledProcessError:
                    if attempt == 29:
                        raise
                    time.sleep(6)
        report = dict(run=self.run, acpVersion=self.inv.version, action=action, items={})
        if "clickhouse-operator" not in actions:
            tag = guard.expected_version("clickhouse-operator", self.inv)
            report["items"]["clickhouse-operator"] = "excluded " + tag
            print("跳过未经验证的 clickhouse-operator", tag, "安装时另核对平台目录", flush=True)

        # Stage all missing archives and the official bundle before the first push.
        # A partial cache is safe to resume. A partial catalog is harder to recover.
        staged = {}
        needs = [name for name, decision in actions.items() if decision in ("upload", "download")]
        failures = {}
        # Reserve an early download slot for the large signed package, even on cold starts.
        if self.inv.version == "4.5.1":
            needs.sort(key=lambda n: n != ck452.NAME)
        with ThreadPoolExecutor(max_workers=4) as pool:
            tasks = {pool.submit(self.download, n): n for n in needs}
            tasks[pool.submit(self.stage_bundle)] = "log-quickstart"
            for task in as_completed(tasks):
                name = tasks[task]
                try:
                    if name == "log-quickstart":
                        report["items"][name] = task.result()
                    else:
                        staged[name] = task.result()
                        report["items"][name] = "downloaded"
                except Exception as exc:
                    failures[name] = exc
                    report["items"][name] = "BLOCKED"
        if failures:
            archives = [LOCAL_BUNDLE.name if n == "log-quickstart" else self.specs[n]["archive"]
                        for n in sorted(failures)]
            report.update(status="BLOCKED", phase="prepare", missing=sorted(failures), failedArchives=archives)
            write(self.out / (action + ".json"), report)
            first = failures[sorted(failures)[0]]
            if len(failures) == 1 and isinstance(first, ValueError):
                raise first
            raise RuntimeError("推送前物料未齐 " + ", ".join(archives)) from first

        env = self.push_env() if "upload" in actions.values() else None

        def one(name):
            decision = actions[name]
            if decision == "download":
                return "downloaded"
            if decision == "upload":
                self.upload(name, staged[name], env)
                decision = "ready"
            if action == "push":
                self.wait_catalog(name)
            return decision

        errors = []
        with ThreadPoolExecutor(max_workers=4) as pool:
            order = list(actions)
            if self.inv.version == "4.5.1":
                order.sort(key=lambda n: n != ck452.NAME)
            tasks = {pool.submit(one, n): n for n in order}
            for future in as_completed(tasks):
                name = tasks[future]
                try:
                    result = future.result()
                except Exception as exc:
                    result = "BLOCKED"
                    errors.append((name, exc))
                report["items"][name] = result
                print(name, result, flush=True)
        report["status"] = "BLOCKED" if errors else "PASS"
        write(self.out / (action + ".json"), report)
        if errors:
            raise RuntimeError("日志包准备失败 " + ", ".join(n for n, _ in errors)) from errors[0][1]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["prefetch", "push"])
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--cluster-uid")
    parser.add_argument("--bundle", type=Path, help="本地官方 Quickstart v4.4.0 脚本包")
    parser.add_argument("--yes", action="store_true", required=True)
    parser.add_argument("--trial-ck452", action="store_true", help="只对本任务试验 4.4.2 清单的 v4.5.2")
    args = parser.parse_args()
    os.umask(0o077)
    job = Packages(args.run_id, args.bundle, args.trial_ck452)
    with (job.out / "packages.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        path = job.out / (args.action + ".json")
        row = dict(run=job.run, action=args.action, acpVersion=job.inv.version, status="RUNNING")
        write(path, row)
        try:
            with stage(job.folder, "logging-" + args.action):
                job.prepare(args.action, args.cluster_uid)
        except Exception:
            if read(path).get("status") == "RUNNING":
                write(path, dict(row, status="BLOCKED"))
            raise


if __name__ == "__main__":
    main()
