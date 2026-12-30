#!/usr/bin/env python3
"""ACP Global logging PoC. Keep the vendor's ck-single installer and templates intact."""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
from pathlib import Path
import re
import secrets
import shlex
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time

import yaml

HERE = Path(__file__).resolve().parent
EXT = HERE.parents[1] / "cluster-extensions"
sys.path[:0] = [str(EXT), str(HERE.parent)]
import cluster_extensions as ce
import package_guard
import local_disk
import ck452
from run_progress import read, write, now

LOCAL_BUNDLE = HERE / "alauda-log-quickstart-v4.4.0.tgz"
SHA256 = "df9d8d31ff07f9c06a8a9629d128d8384a3aed7fe70c5413212315702a6a5b14"
NS = "cpaas-system"
OPERATORS = {
    "clickhouse-operator": ("stable", "cpaas-logging"),
    "strimzi-kafka-operator": ("stable", "kafka-system"),
    "log-storage-operator": ("alpha", NS),
}
SIZES = local_disk.SIZES


def require(ok, message):
    if not ok:
        raise ValueError(message)


def get(*args):
    return ce.kubectl_get_json(ACCESS, ["get", *args], 60)


def read_settings(path):
    cfg = yaml.safe_load(path.read_text())
    require(isinstance(cfg, dict) and set(cfg) == {*SIZES, "STORAGE_CLASS", "KAFKA_RETENTION_MS", "KAFKA_SEGMENT_MS",
                         "collectorDataDir"}, "配置项请对照 poc.yaml")
    require(re.fullmatch(r"[a-z0-9][a-z0-9.-]*", cfg["STORAGE_CLASS"]), "StorageClass 名称无效")
    require(cfg["collectorDataDir"] in ("/cpaas/data/nevermore", "/var/cpaas/data/nevermore"),
            "请使用文档中的采集目录")
    for key in SIZES:
        require(re.fullmatch(r"[1-9][0-9]*Gi", str(cfg[key])), key + " 必须是正整数 Gi")
    segment, retention = cfg["KAFKA_SEGMENT_MS"], cfg["KAFKA_RETENTION_MS"]
    require(type(segment) is int and type(retention) is int and 0 < 2 * segment <= retention,
            "Kafka 分段时间应为正数且不超过保留时间的一半")
    print("PVC 申请合计", sum(int(cfg[k][:-2]) for k in SIZES), "GiB")
    return cfg


def bundle_bytes(bundle):
    path = bundle or LOCAL_BUNDLE
    require(path.is_file(), "缺少 Skill 随附的单节点 Quickstart 脚本包 " + path.name)
    blob = path.read_bytes()
    require(hashlib.sha256(blob).hexdigest() == SHA256, "Quickstart 包 SHA256 不匹配，请复核官方版本")
    return blob


def unpack(bundle, directory):
    blob = bundle_bytes(bundle)
    prefix = "alauda-log-quickstart/files/ck-single/"
    with tarfile.open(fileobj=io.BytesIO(blob), mode="r:gz") as archive:
        for member in archive:
            if member.isfile() and member.name.startswith(prefix):
                rel = Path(member.name[len(prefix):])
                require(not rel.is_absolute() and ".." not in rel.parts, "压缩包路径异常")
                dest = directory / rel
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(archive.extractfile(member).read())


def compatible_clickhouse(tag):
    return bool(re.fullmatch(r"v4\.(3\.\d+|4\.0)([-.][a-zA-Z0-9.-]+)?", tag))


def operators(inventory):
    # Stage 0 subscribes to channel heads, not necessarily the versions in the ACP archive.
    selected = {}
    name = "clickhouse-operator"
    pinned = package_guard.expected_version(name, inventory)
    if not compatible_clickhouse(pinned) and not getattr(inventory, "trial_ck452", False):
        require(resource_names("-n", NS, "get", "packagemanifest", name, "--ignore-not-found"),
                f"ACP {inventory.version} 清单中的 {name} {pinned} 超出日志 4.4 单节点验证范围"
                "（v4.3.x、v4.4.0）。平台未提供该组件，已停止新装，未替换清单包。")
    for name, (channel, ns) in OPERATORS.items():
        status = get("packagemanifest", name, "-n", NS)["status"]
        require(status.get("catalogSource") == "platform" and
                status.get("catalogSourceNamespace", NS) == NS, name + " 来源不是 cpaas-system/platform")
        heads = [c.get("currentCSV", "") for c in status["channels"] if c["name"] == channel]
        require(len(heads) == 1 and heads[0], f"{name} 缺少唯一的 {channel} currentCSV")
        csv = heads[0]
        print(ns, channel, csv, flush=True)
        if name == ck452.NAME and getattr(inventory, "trial_ck452", False):
            require(inventory.version in ("4.4.2", "4.5.1") and pinned == "v4.5.2" and csv == name + "." + pinned,
                    "试验要求对应补丁清单且 stable 必须是 clickhouse-operator.v4.5.2")
        elif name == "clickhouse-operator":
            for entry in status["channels"]:
                head = entry.get("currentCSV", "")
                match = re.match(r"clickhouse-operator\.v(\d+)\.(\d+)\.", head)
                require(not match or tuple(map(int, match.groups())) < (4, 5),
                        f"{head} 达到 4.5 或更高，请先与日志团队确认兼容目录")
            require(csv.startswith(name + ".") and compatible_clickhouse(csv.removeprefix(name + ".")),
                    f"{csv} 超出官方验证范围，请先确认兼容的 stable 渠道（4.3.x 或 4.4.0）")
        else:
            version = package_guard.expected_version(name, inventory)
            require(csv == name + "." + version, f"{name} 目录与 ACP {inventory.version} 清单 {version} 不符")
        selected[name] = csv
    existing_clickhouse = False
    for obj in get("subscriptions.operators.coreos.com", "-A")["items"]:
        spec, meta = obj["spec"], obj["metadata"]
        name = spec.get("name")
        if meta["name"] in selected and meta["namespace"] == OPERATORS[meta["name"]][1]:
            require(name == meta["name"], "同名 Subscription 所属包不符")
        if name in selected:
            channel, ns = OPERATORS[name]
            require((meta["name"], meta["namespace"], spec.get("channel"), spec.get("source"),
                     spec.get("sourceNamespace")) == (name, ns, channel, "platform", NS)
                    and obj.get("status", {}).get("installedCSV") in (None, "", selected[name]),
                    f"{name} 已有不同订阅或版本，不接管")
            if name == "clickhouse-operator" and obj.get("status", {}).get("installedCSV") == selected[name]:
                require(get("csv", selected[name], "-n", ns)["status"]["phase"] == "Succeeded",
                        "现有 ClickHouse Operator 未就绪")
                existing_clickhouse = True
    head = selected["clickhouse-operator"]
    require(existing_clickhouse or head == "clickhouse-operator." + pinned,
            f"ACP {inventory.version} 清单指定 clickhouse-operator {pinned}，禁止新装清单外的 {head}")
    return selected


def plugin(name, inventory, cfg):
    item = yaml.safe_load((EXT / "templates/cluster-plugins" / (name + ".yaml")).read_text())
    app = item["package"]["appID"]
    tag, _ = inventory.select(name, app, [])
    get("moduleconfig", name + "-" + tag)
    item.update(targetCluster="global", moduleInfoName="global-" + name, version=tag)
    if name == "logagent":
        config = item["config"]
        config["crossClusterDependency"]["logstorage"] = "global"
        config["components"]["nevermore"]["storageSpec"]["dataDir"] = cfg["collectorDataDir"]
    values = {"global": ACCESS, "acpVersion": inventory.version, "extensions": {"plugins": [item]}}
    plan = ce.build_plan(values, needs_kubectl=True, needs_push=False, live_step="apply")
    ce.apply_grouped(plan, server_dry_run=False)
    for _ in range(120):
        status = ce.verify_plugin(plan, plan["plugins"][0])
        require(not status.get("failure"), name + " 安装失败，请检查 ModuleInfo")
        if status.get("phase") == "Running" and status.get("version") == tag:
            print(name, tag, "Running", flush=True)
            return
        time.sleep(5)
    raise ValueError(name + " 未在 600 秒内进入 Running")


def verify_plugins(inventory):
    for name, app in (("log-api", "log-api"), ("logagent", "log-agent")):
        tag, _ = inventory.select(name, app, [])
        selector = f"cpaas.io/cluster-name=global,cpaas.io/module-name={name},cpaas.io/module-type=plugin"
        rows = get("moduleinfo", "-l", selector)["items"]
        require(len(rows) == 1 and ce.get(rows[0], "spec.version") == tag,
                f"{name} 未找到唯一匹配版本 {tag} 的 ModuleInfo")
        status = rows[0].get("status", {})
        require(status.get("phase", status.get("status", status.get("state"))) == "Running", name + " 未运行")


def resource_names(*args):
    return subprocess.check_output(ce.kubectl_command(ACCESS, [*args, "-o", "name"]), text=True).strip()


def check_fresh():
    # Quickstart uses server-side apply with force-conflicts. Never adopt old data.
    for kind, names in {
        "statefulset": ["keeper"], "secret": ["platform-default-ch-conn", "platform-default-mq-conn",
                                             "platform-logging-password", "platform-logging"],
    }.items():
        found = resource_names("-n", NS, "get", kind, *names, "--ignore-not-found")
        require(not found.strip(), f"发现已有日志 {kind}，请核对原部署和本机凭据")
    for pvc in get("pvc", "-n", NS)["items"]:
        labels = pvc["metadata"].get("labels", {})
        require(not (labels.get("app") == "keeper" or labels.get("strimzi.io/cluster") == "cpaas-kafka"
                     or labels.get("clickhouse.altinity.com/chi") == "cpaas-clickhouse"),
                "发现历史日志 PVC，停止新装")
    crds = resource_names("get", "crd")
    for crd in crds.splitlines():
        resource = crd.split("/")[-1]
        plural = resource.split(".")[0]
        names = {"platformlogforwards": ["platform-default"], "clickhouseinstallations": ["cpaas-clickhouse"],
                 "rdskafkas": ["cpaas-kafka"], "rdskafkausers": ["platform-logging"],
                 "rdstopics": ["alauda-log-topic", "alauda-event-topic", "alauda-audit-topic"]}.get(plural)
        if names:
            require(not resource_names("-n", NS, "get", resource, *names, "--ignore-not-found"),
                    f"发现已有 {resource}，停止新装")


def preflight(cfg, inventory, state, base):
    if cfg["STORAGE_CLASS"] != local_disk.CLASS:
        sc = get("storageclass", cfg["STORAGE_CLASS"])
        require(sc.get("provisioner") and sc["provisioner"] != "kubernetes.io/no-provisioner",
                "自定义存储类需要支持动态 RWO 卷")
    selected = operators(inventory)
    modules = get("moduleinfo", "-l", "cpaas.io/cluster-name=global")["items"]
    specs = {"log-api": {"plugin": True}, "logagent": {"plugin": True, "appID": "log-agent"},
             "strimzi-kafka-operator": {}, "log-storage-operator": {}}
    for name, spec in specs.items():
        spec["version"], _ = inventory.select(name, spec.get("appID", name), [])
    actions = package_guard.package_actions(specs, base, modules, [], inventory=inventory, specs=specs, catalog_query=get)
    for name, action in actions.items():
        require(action != "upload", name + " 尚未入库，请先按对应补丁准备扩展包")
    for obj in modules:
        name = obj["metadata"]["labels"].get("cpaas.io/module-name")
        require(name not in ("logclickhouse", "logcenter"), "发现旧日志插件，请按升级流程处理")
        if name == "logagent":
            spec = obj["spec"]["config"]
            require(ce.get(spec, "storage.type") == "Standard" and
                    ce.get(spec, "crossClusterDependency.logstorage") == "global" and
                    ce.get(spec, "components.nevermore.storageSpec.dataDir") == cfg["collectorDataDir"],
                    "已有采集器的存储或路径不同，停止")
    for name in ("log-api", "logagent"):
        get("moduleconfig", name + "-" + specs[name]["version"])
    if state.exists():
        require(json.loads(state.read_text())["settings"] == dict(config=cfg, operators=selected),
                "原安装配置或 Operator 版本变化，请先核对")
    else:
        check_fresh()
    return selected


def install_env(directory, cfg, state, selected):
    # Only random secrets persist. Never source a previously generated shell file.
    settings = dict(config=cfg, operators=selected)
    if not state.exists():
        state.parent.mkdir(parents=True, exist_ok=True)
        with state.open("x") as dest:
            json.dump(dict(settings=settings, kafka=secrets.token_hex(20), ck=secrets.token_hex(16)), dest)
    data = json.loads(state.read_text())
    require(data["settings"] == settings, "原安装配置或 Operator 版本变化，请先核对，拒绝覆盖")
    env = (directory / "install.env.example").read_text()
    values = {k: v for k, v in cfg.items() if k != "collectorDataDir"}
    values.update(KAFKA_SASL_PASSWORD=data["kafka"], CK_ADMIN_PASSWORD=data["ck"])
    for key, value in values.items():
        require(value, key + " 不能为空")
        env, count = re.subn("^" + key + "=.*$", key + "=" + shlex.quote(str(value)), env, flags=re.M)
        require(count == 1, "官方模板字段不匹配 " + key)
    (directory / "install.env").write_text(env)


def prepare_local(args, job, cfg, state, uid):
    if cfg["STORAGE_CLASS"] != local_disk.CLASS:
        return
    if job:
        rows = [r for r in read(job.job / "instances-state.json")["instances"]
                if r["instanceName"].startswith("global-worker")]
    else:
        require(args.worker_ip, "独立本地盘安装需通过 --worker-ip 指定目标 Worker 内网 IP")
        rows = [dict(instanceName="global-worker", privateIP=args.worker_ip, instanceID=args.worker_ip)]

    def ssh(ip, command):
        if job:
            access = dict(job.access, host=dict(job.access["host"], ip=ip))
            argv = ce.ssh_command(access, command)
        else:
            argv = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", "root@" + ip, command]
        return subprocess.check_output(argv, text=True, timeout=45).strip()

    def create(resource):
        cmd = ce.kubectl_command(ACCESS, ["create", "-f", "-"])
        ce.run_checked(cmd, 60, input_text=ce.dump_manifest([resource]))

    folder = job.shared if job else state.parent
    if args.action == "install":
        folder.mkdir(parents=True, exist_ok=True)
    local_disk.prepare(cfg, uid, folder, rows, get, ssh, create, args.action == "install")


def vendor(directory, script, env_file):
    if ACCESS["applyMode"] == "local":
        subprocess.run(["bash", script, "./" + env_file], cwd=directory, check=True)
        return
    # Send only the selected script, its private config and templates over stdin.
    stream = io.BytesIO()
    with tarfile.open(fileobj=stream, mode="w:gz") as tar:
        for entry in (script, env_file, "templates"):
            tar.add(directory / entry, arcname=entry)
    cmd = f"""set -eu
umask 077
export KUBECONFIG=/root/.kube/config
dir=$(mktemp -d /var/tmp/acp-logging.XXXXXXXX)
trap 'rm -rf -- "$dir"' EXIT
cd "$dir"
tar xzf -
bash {script} ./{env_file}"""
    subprocess.run(ce.ssh_command(ACCESS, cmd), input=stream.getvalue(), check=True)


def install_essentials(job, uid, inventory, cfg):
    # ACP Logging 4.4 §1 is independent of the storage backend. Never issue a
    # full logging acceptance receipt or invoke the storage installer here.
    actions = job.verified_target(uid)
    require(actions["log-api"] in ("ready", "installed", "catalog"), "请先准备 Log Essentials 安装包")
    modules = get("moduleinfo", "-l", "cpaas.io/cluster-name=global")["items"]
    for obj in modules:
        name = obj["metadata"].get("labels", {}).get("cpaas.io/module-name")
        require(name not in ("logclickhouse", "logcenter"), "发现旧日志插件，请按升级流程处理")
    plugin("log-api", inventory, cfg)
    tag = package_guard.expected_version("log-api", inventory)
    write(job.folder / "logging-essentials.json",
          dict(run=job.run, uid=uid, version=tag, status="PASS", scope="log-api", finished=now()))


def verify_storage(selected):
    for name, csv in selected.items():
        obj = get("csv", csv, "-n", OPERATORS[name][1])
        require(ce.get(obj, "status.phase") == "Succeeded", csv + " 未就绪")
    forward = get("platformlogforward", "platform-default")
    require(ce.condition_true(forward, {"Ready"}) and ce.get(forward, "spec.output.type") == "clickhouse",
            "日志转发尚未就绪或目标不是 ClickHouse")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["preflight", "install", "essentials", "check"])
    parser.add_argument("--run-id", help="预检或安装使用的原 Global 任务号")
    parser.add_argument("--job-access", action="store_true", help="通过原任务的 Global SSH 运行官方脚本")
    parser.add_argument("--worker-ip", help="独立模式本地盘 Worker IP")
    parser.add_argument("--config", type=Path, default=HERE / "poc.yaml")
    parser.add_argument("--bundle", type=Path, default=LOCAL_BUNDLE if LOCAL_BUNDLE.is_file() else None,
                        help="已下载的官方 v4.4.0 tgz")
    parser.add_argument("--yes", action="store_true", help="确认安装到指定 Global 集群")
    parser.add_argument("--trial-ck452", action="store_true", help="仅本次 4.4.2 单节点试验采用清单 v4.5.2")
    args = parser.parse_args()
    if args.trial_ck452 and not (args.run_id and args.job_access and args.action != "essentials"):
        parser.error("v4.5.2 试验需要明确指定任务和 --job-access")
    require(args.action not in ("install", "essentials") or args.yes, "安装需明确指定 --yes")
    if args.action == "essentials" and not (args.run_id and args.job_access):
        parser.error("essentials 需要 --run-id 和 --job-access")
    if args.run_id and (args.action not in ("preflight", "install", "essentials", "check") or not re.fullmatch("[a-z0-9-]+", args.run_id)):
        parser.error("请指定有效的原任务号")
    os.umask(0o077)
    require(not args.job_access or args.run_id, "--job-access 需要 --run-id")
    require(not (args.worker_ip and args.run_id), "任务模式从台账选择 Worker")
    job = None
    if args.run_id:
        from packages import Packages
        job = Packages(args.run_id, args.bundle, args.trial_ck452)
    if args.job_access:
        ACCESS.update(job.access)
        job.ssh("set -e; for t in kubectl bash envsubst base64 sha256sum tar; do command -v $t >/dev/null || { echo 缺少命令 $t >&2; exit 1; }; done")
    else:
        for tool in ("kubectl", "bash", "envsubst", "base64", "sha256sum"):
            require(shutil.which(tool), "缺少命令 " + tool)
        require(ACCESS["kubeconfig"] and ":" not in ACCESS["kubeconfig"], "请指定单个 Global KUBECONFIG 文件")
        os.environ["KUBECONFIG"] = str(Path(ACCESS["kubeconfig"]).resolve(strict=True))
        ACCESS["kubeconfig"] = os.environ["KUBECONFIG"]
    base = package_guard.read_inventory(lambda: get("productbase", "base"), set(package_guard.LOGGING_APPS.values()))
    version = package_guard.product_version(base)
    require(version in ("4.4.1", "4.4.2", "4.5.1"), "未适配的 ACP 日志版本")
    if version == "4.5.1":
        require(job and args.job_access and job.inv.version == version,
                "4.5.1 仅支持版本一致的 Global Demo 任务")
    inventory = package_guard.Inventory(version)
    require(inventory.indexed and inventory.files, "缺少对应补丁的产品索引或包清单")
    uid = get("namespace", "kube-system")["metadata"]["uid"]
    require(re.fullmatch(r"[0-9a-f-]{36}", uid), "无法确认集群 UID")
    state = Path.home() / ".local/state/acp-log-quickstart" / uid / "credentials.json"
    print("ACP", version, "Global", uid, flush=True)
    cfg = read_settings(args.config)
    if args.trial_ck452 or version == "4.5.1":
        require(version in ("4.4.2", "4.5.1") and cfg["STORAGE_CLASS"] == local_disk.CLASS,
                "试验只支持 ACP 4.4.2 或 4.5.1 本地盘")
        inventory.trial_ck452 = True
        print("单次兼容性试验，v4.5.2 超出官方验证范围")
    if args.action == "essentials":
        install_essentials(job, uid, inventory, cfg)
        return
    if args.run_id and args.action in ("preflight", "check"):
        job.verified_target(uid)
        if args.action == "check":
            if args.bundle is None:
                args.bundle = job.out / LOCAL_BUNDLE.name
            selected = operators(inventory)
            verify_storage(selected)
    elif args.run_id:
        command = [sys.executable, "-u", HERE / "packages.py", "push", "--run-id", args.run_id,
                   "--cluster-uid", uid, "--yes"]
        if args.trial_ck452:
            command.append("--trial-ck452")
        if args.bundle:
            command.extend(["--bundle", args.bundle])
        subprocess.run(command, check=True)
        if args.bundle is None:
            args.bundle = job.out / LOCAL_BUNDLE.name
        base = package_guard.read_inventory(lambda: get("productbase", "base"), set(package_guard.LOGGING_APPS.values()))
    if args.action != "check":
        selected = preflight(cfg, inventory, state, base)
        if args.action == "preflight":
            prepare_local(args, job, cfg, state, uid)
            print("只读预检完成。尚未创建资源或验证实际可分配容量。")
            return
    with tempfile.TemporaryDirectory(prefix="acp-ck-single-") as tmp:
        directory = Path(tmp)
        unpack(args.bundle, directory)
        if args.action == "install":
            prepare_local(args, job, cfg, state, uid)
            plugin("log-api", inventory, cfg)
            require(operators(inventory) == selected, "安装前目录版本发生变化")
            install_env(directory, cfg, state, selected)
            vendor(directory, "install.sh", "install.env")
            verify_storage(selected)
            plugin("logagent", inventory, cfg)
        # check.sh only reads resource names. Never pass it credentials.
        (directory / "check.env").write_text("NAMESPACE=cpaas-system\n")
        vendor(directory, "check.sh", "check.env")
        if cfg["STORAGE_CLASS"] == local_disk.CLASS:
            local_disk.verify(get, uid)
        verify_plugins(inventory)
        pods = get("pod", "-n", NS, "-l", "app.kubernetes.io/name=nevermore")["items"]
        require(pods and all(ce.condition_true(p, {"Ready"}) for p in pods), "采集 Pod 尚未全部 Ready")
        if job:
            write(job.folder / "logging-acceptance.json", dict(run=job.run, uid=uid, status="PASS",
                  storageClass=cfg["STORAGE_CLASS"], finished=now(), scope="components"))
        print("组件检查通过。请另行在控制台检索新日志，验证端到端链路。")


if __name__ == "__main__":
    ACCESS = {"kubectl": "kubectl", "applyMode": "local", "kubeconfig": os.environ.get("KUBECONFIG", "")}
    try:
        main()
    except (OSError, ValueError, RuntimeError, KeyError, subprocess.SubprocessError, tarfile.TarError, yaml.YAMLError) as exc:
        sys.exit(f"停止执行：{exc}")
