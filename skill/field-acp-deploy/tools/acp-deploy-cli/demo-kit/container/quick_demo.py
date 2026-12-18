"""ACP 4.4.x default Global demo. Offline plan or deploy against an existing job."""

import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import argparse
import hashlib
from batches import transport
from run_progress import monitor, stage
from image_prep import prepare, preflight, WEB
import ipaddress
import json
import os
from pathlib import Path
import re
import subprocess as sp
import sys
import tempfile
from datetime import datetime, timezone
import yaml
from demo_checks import require, stages, ordered_instances

KIT = Path(__file__).resolve().parents[1]
CLI = KIT.parent
APP = CLI.parents[2] / "acp-container-demo-automation"
REF = CLI.parents[1] / "references"
PROJECT = "acp-demo-project"
NS = "acp-demo-workloads"
BASE = ["web-basic", "config-secret", "jobs"]


def load(p):
    return yaml.safe_load(p.read_text())


def config(plan, master, workers):
    require(
        plan["executionStatus"] == "READY"
        and set(plan["containerDemoIds"]) == set(BASE + ["hpa", "stateful-storage"])
        and set(stages(plan)) == {"verify-network", "verify-storage", "verify-hpa"},
        "快速入口只接受默认应用部署和服务暴露，其他选择请按专项流程处理",
    )
    require(
        len(workers) == 4 and len(set([master, *workers])) == 5,
        "需要一主四 Worker 且地址唯一",
    )
    for ip in [master, *workers]:
        ipaddress.IPv4Address(ip)
    env = load(APP / "references/env.example.yaml")
    env["acp"].update(
        endpoint="https://" + master,
        cluster="global",
        deployment_mode="applications",
        namespace=plan["namespace"],
        project=plan["project"],
    )
    env["registry"]["preloaded"] = True
    env["exposure"] = dict(mode="nodeport", node_address=workers[0])
    env["demos"] = {
        "selected": plan["containerDemoIds"],
        "web_basic": dict(replicas=1, live_backend=True),
        "hpa": env["demos"]["hpa"],
    }
    env["defaults"].update(storage_size="1Gi", storage_class="")
    return env


def deployment_contract(version, plan, env, rows):
    # Only persist digests of configuration. Runtime addresses stay in env.yaml.
    def digest(value):
        return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()

    normalized = json.loads(json.dumps(env))
    normalized["acp"]["endpoint"] = "https://master"
    normalized["exposure"]["node_address"] = "worker-1"
    series = KIT.parent / "series" / version.rsplit(".", 1)[0]
    files = [KIT / "resources-4.4.2.json", series / "demo.yaml", series / "prometheus.yaml",
             KIT / "container/quick_demo.py", KIT / "container/global-demo.py",
             KIT / "demo_checks.py", KIT / "placement.py", KIT / "package_guard.py",
             KIT.parent / "scenarios/quick-create-democluster.yaml",
             KIT.parent / "acp_deploy_common/scenario_policy.py",
             KIT.parent / "scenario-workflow/scenario_workflow.py",
             *sorted((KIT / "templates").glob("*.yaml")),
             *sorted((KIT / "container/templates").glob("*.*")),
             *sorted((APP / "scripts/acp_demo").glob("*.py"))]
    content = dict(version=version, roles=[r["instanceName"] for r in rows],
                   plan=digest(plan), environment=digest(normalized),
                   sources=[hashlib.sha256(p.read_bytes()).hexdigest() for p in files],
                   order=["node-images", *BASE, *[cmd for group in stages(plan).values()
                                                   for cmd in group],
                          "verify-applications", "live-health"])
    baseline = load(series / "default-demo.json")
    for field in ("plan", "environment", "order"):
        require(content[field] == baseline[field], f"默认 Demo {field} 与发布基线不一致")
    return dict(content, sha256=digest(content))


def invoke(*parts, **kw):
    return sp.run([sys.executable, *parts], check=True, **kw)


def generate(target, master, workers):
    planfile = target / "plan.yaml"
    invoke(
        CLI / "demo-plan.py",
        "--catalog",
        REF / "demo-catalog.yaml",
        "--selection",
        REF / "demo-selection.md",
        "--project",
        PROJECT,
        "--namespace",
        NS,
        "--output",
        planfile,
        stdout=sp.DEVNULL,
    )
    plan = load(planfile)
    env = config(plan, master, workers)
    cfg = target / "env.yaml"
    cfg.write_text(yaml.safe_dump(env))
    invoke(
        APP / "scripts/acp_demo.py",
        "plan",
        "--config",
        cfg,
        "--demo",
        "configured",
        stdout=sp.DEVNULL,
    )
    return plan


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["plan", "deploy", "status"])
    parser.add_argument("--run-id")
    parser.add_argument("--version", help="完整 ACP 补丁版本，部署时以 spec 为准")
    parser.add_argument("--background", action="store_true", help="后台执行 deploy 并写入 progress.md")
    parser.add_argument("--yes", action="store_true")
    args = parser.parse_args()
    os.umask(0o077)
    if args.background and args.action != "deploy":
        parser.error("--background 仅用于 deploy")
    if args.action == "plan":
        import package_guard
        version = args.version or package_guard.DEFAULT_VERSION
        try:
            package_guard.preflight(None, version)
        except (ValueError, OSError, KeyError) as error:
            parser.error(f"BLOCKED {error}")
        with tempfile.TemporaryDirectory() as temp:
            plan = generate(
                Path(temp), "192.0.2.1", [f"192.0.2.{i}" for i in range(2, 6)]
            )
            contract = deployment_contract(version, plan, load(Path(temp) / "env.yaml"), [])
            print("Demo 执行顺序", " → ".join(contract["order"]))
            sys.path.insert(0, str(CLI))
            from acp_deploy_common.os_compatibility import default_os_image_for_scenario
            print("节点镜像", default_os_image_for_scenario(version, "quick-create-democluster"))
            print(f"{version} Global | 44 CPU / 88 GiB / 600 GiB |", PROJECT, NS)
            print("ACP Applications", ", ".join("acp-demo-" + n for n in BASE + ["stateful-storage", "hpa"]))
            print("验收项目", *stages(plan), "| 仅本地计划，未创建资源")
        return
    run = args.run_id
    if (args.action == "deploy" and not args.yes) or not run or not re.fullmatch("[a-z0-9-]+", run):
        parser.error("deploy 需要 --run-id 和 --yes")
    job = CLI / "global-orchestrator/jobs" / run
    spec = load(job / "spec.yaml")
    version = spec["acpVersion"].removeprefix("v")
    if args.version and args.version.removeprefix("v") != version:
        parser.error("指定版本与平台任务不一致")
    state = load(job / "job-state.json")
    deployment = state["status"]
    phases = state.get("stages", {})
    if "deploy-demo" in phases:
        # The enclosing job remains running until the Demo itself passes.
        deployment = phases.get("deploy-global", {}).get("status")
        if args.action == "deploy":
            require(phases.get("collect-summary", {}).get("status") == "success"
                    and phases["deploy-demo"]["status"] == "running" and state["status"] == "running",
                    "请通过任务管理器启动或恢复 Demo 阶段")
    require(
        spec["scenario"]["key"] == "quick-create-democluster"
        and (args.action == "status" or deployment == "success"),
        "部署演示需要成功的默认集群任务",
    )
    if args.action == "status" and deployment != "success":
        print(json.dumps(dict(run=run, deploymentStatus=deployment, liveHealth="UNKNOWN", acceptance="BLOCKED")))
        return
    rows = ordered_instances(load(job / "instances-state.json")["instances"])
    (master,) = [
        x["privateIP"] for x in rows if x["instanceName"].startswith("global-master")
    ]
    workers = [
        x["privateIP"] for x in rows if x["instanceName"].startswith("global-worker")
    ]
    target = CLI / "submissions" / run
    target.mkdir(exist_ok=True, parents=True)
    if args.background:
        with (target / "demo-worker.log").open("a") as log:
            proc = sp.Popen([sys.executable, "-u", str(KIT / "quick_demo.py"), "deploy", "--run-id", run,
                             "--version", version, "--yes"], stdin=sp.DEVNULL, stdout=log, stderr=sp.STDOUT,
                            start_new_session=True)
        print(json.dumps(dict(run=run, pid=proc.pid, status="SUBMITTED", log=log.name)))
        return
    transport(target)

    def remote(cmd, data=None, host=master, timeout=640):
        return sp.check_output(
            [
                "ssh",
                "-o",
                "BatchMode=yes",
                "-o",
                "ConnectTimeout=12",
                "-o",
                "StrictHostKeyChecking=accept-new",
                "-i",
                str(Path.home() / ".ssh/id_rsa"),
                "root@" + host,
                cmd,
            ],
            input=data,
            text=True,
            timeout=timeout,
        ).strip()

    result = target / "acceptance.json"

    def current_health(recorded):
        from batches import health_report
        kinds = "applications.app.k8s.io,deploy,job,cronjob,sts,pvc,hpa,gateways.gateway.networking.k8s.io"
        command = ("set -e; types=" + kinds.split(",gateways")[0] +
                   "; gw=$(kubectl get crd gateways.gateway.networking.k8s.io -o name --ignore-not-found); if test -n \"$gw\"; "
                   "then types=$types,gateways.gateway.networking.k8s.io; fi; "
                   f"kubectl -n {NS} get $types -o json")
        items = json.loads(remote(command, timeout=40))["items"]
        deps = target / "dependencies/result.json"
        checks = load(deps)["checks"] if deps.exists() else {}
        summary = health_report(items, BASE + ["stateful-storage", "hpa"], recorded, checks, deployment)
        if summary["acceptance"] == "PASS":
            from container.storage import console_ready
            from package_guard import demo_inventory, expected_version
            inv = demo_inventory(version)
            summary["storageNodes"] = console_ready(remote, workers, lambda name: expected_version(name, inv))
        summary.update(run=run, acpVersion=version,
                       branches={k: [v["status"], (v["stages"] or [{}])[-1].get("command")]
                                 for k, v in checks.items()})
        return summary

    if args.action == "status":
        try:
            summary = current_health(load(result) if result.exists() else {})
            if "deploy-demo" in phases and phases["deploy-demo"]["status"] != "success":
                summary["acceptance"] = ("RUNNING" if state["status"] == "running" else "BLOCKED")
        except (sp.SubprocessError, OSError, ValueError, KeyError):
            print(json.dumps(dict(run=run, liveHealth="UNKNOWN", acceptance="BLOCKED")))
            raise SystemExit(2)
        print(json.dumps(summary, indent=2))
        return

    def record(status, **extra):
        tmp = result.with_suffix(".tmp")
        tmp.write_text(
            json.dumps(
                dict(
                    run=run,
                    status=status,
                    updated=datetime.now(timezone.utc).isoformat(),
                    **extra,
                ),
                ensure_ascii=False,
                indent=2,
            )
        )

        tmp.replace(result)

    from run_progress import exclusive
    final_snapshot = None

    def report_health(recorded):
        if final_snapshot is not None and recorded.get("status") == "PASS":
            return dict(final_snapshot, lastAcceptedAt=recorded.get("updated"))
        return dict(acceptance=recorded.get("status", "RUNNING"))

    with exclusive(target), monitor(target, job, report_health):
        from run_progress import read, write
        prior = read(result)
        if prior.get("run") == run and prior.get("status") == "BLOCKED":
            history = target / "attempts" / datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
            for path in [result, target / "dependencies/result.json", *(target / "timings").glob("*.json")]:
                if path.exists():
                    write(history / path.relative_to(target), read(path))
        record("RUNNING")
        try:
            require(
                all(os.getenv(k) for k in ("CTYUN_RELAY_AK", "CTYUN_RELAY_SK")),
                "缺少 Relay 环境变量",
            )
            invoke(KIT / "package_guard.py", target / "dependencies", version)
            from demo_resources import ensure
            def fetch():
                ensure(profile="web")
                preflight()

            def check_nodes():
                require(set(remote("kubectl get nodes -o name | cut -d/ -f2").split())
                        == set([master, *workers]), "集群节点与台账不一致")
            with tempfile.TemporaryDirectory() as tmp:
                plan = generate(Path(tmp), master, workers)
                for name in ["env.yaml", "plan.yaml"]:
                    dest = target / name
                    src = Path(tmp) / name
                    if dest.exists():
                        require(
                            load(dest) == load(src), f"保留已有配置 {dest}，请按分阶段流程继续"
                        )
                    else:
                        dest.write_bytes(src.read_bytes())

            contract = deployment_contract(version, plan, load(target / "env.yaml"), rows)
            contract_path = target / "deployment-contract.json"
            if contract_path.exists():
                require(read(contract_path) == contract, "部署内容或顺序变化，禁止沿用原任务")
            else:
                write(contract_path, contract)

            check_nodes()
            fetch()
            for filename, resource in [
                ("project", "project.auth.alauda.io " + PROJECT),
                ("namespace", "namespace " + NS),
            ]:
                doc = load(KIT / f"templates/{filename}.yaml")
                if filename == "project":
                    doc["spec"]["clusters"][0]["name"] = "global"
                current = remote("kubectl get " + resource + " --ignore-not-found -o json")
                if not current:
                    remote("kubectl create -f -", yaml.safe_dump(doc))
                live = json.loads(remote("kubectl get " + resource + " -o json"))
                if filename == "project":
                    require(
                        any(c["name"] == "global" for c in live["spec"]["clusters"]),
                        "项目未绑定 global",
                    )
                else:
                    require(
                        live["metadata"]["labels"].get("cpaas.io/project") == PROJECT,
                        "命名空间归属不符",
                    )
            require(set(load(target / "env.yaml")["registry"]["images"].values()) == set(WEB), "镜像清单与锁定版本不符")

            creds = os.environ.copy()
            creds.pop("ACP_TOKEN", None)
            admin = load(job / f"global-values-{run}.yaml")["global"]["admin"]
            for key in ("username", "password"):
                creds["ACP_" + key.upper()] = admin[key]

            def app(phase, ids):
                reports = target / "reports" / ids[0]
                reports.mkdir(parents=True, exist_ok=True)
                invoke(
                    APP / "scripts/acp_demo.py",
                    phase,
                    "--config",
                    target / "env.yaml",
                    "--demo",
                    ",".join(ids),
                    cwd=reports,
                    env=creds,
                )

            fingerprint = dict(contract=contract, run=run, version=version, plan=plan, namespace=NS,
                               project=PROJECT, spec=state.get("specHash"),
                               nodes=[(r["instanceName"], r["privateIP"], r.get("instanceID")) for r in rows],
                               resources=load(KIT / "resources-4.4.2.json")["commit"])
            identity = hashlib.sha256(json.dumps(fingerprint, sort_keys=True).encode()).hexdigest()

            def submit(name, reuse):
                receipt = target / "timings" / (name + ".json")
                saved = read(receipt)
                if reuse and saved.get("identity") == identity and saved.get("status") == "PASS":
                    print("沿用本次应用验收", name, flush=True)
                    return True
                with stage(target, name):
                    # apply runs its own preflight.
                    app("apply", [name])
                    if name == "jobs":
                        jobs()
                    elif name == "config-secret":
                        app("verify", [name])
                    else:
                        remote(f"kubectl -n {NS} rollout status deployment/acp-demo-web --timeout=360s")

                write(receipt, dict(read(receipt), identity=identity))
                return False

            def dependencies():
                # Reapplying any prerequisite invalidates previous dependency receipts.
                completed = [read(target / "timings" / (name + ".json"))["finished"] for name in BASE]
                scope = hashlib.sha256(json.dumps([identity, completed]).encode()).hexdigest()
                invoke(KIT / "global-demo.py", run, "deploy",
                       env=dict(os.environ, ACP_DEMO_IMAGE_GATE=str(gate), ACP_DEMO_IDENTITY=scope))

            def workloads():
                with stage(target, "node-images"):
                    for node in [master, *workers]:
                        prepare([node], WEB)
                gate.touch()
                reuse = True
                for name in BASE:
                    reuse = submit(name, reuse)

            def jobs():
                remote(
                    f"kubectl -n {NS} wait --for=condition=complete job/acp-demo-job --timeout=360s"
                )
                remote(
                    f"kubectl -n {NS} wait --for=jsonpath='{{.status.lastSuccessfulTime}}' cronjob/acp-demo-cron --timeout=370s"
                )
                app("verify", ["jobs"])

            with tempfile.TemporaryDirectory(dir=target) as attempt:
                gate = Path(attempt) / "images-ready"
                workloads()
                dependencies()
            vip = load(target / "dependencies/reservation.json")["ip"]
            url = "http://" + str(ipaddress.IPv4Address(vip)) + "/"
            candidate = dict(status="PASS", url=url, applications=["acp-demo-" + x for x in plan["containerDemoIds"]],
                             demos=plan["containerDemoIds"], checks=plan["requiredChecks"])
            app("verify-applications", plan["containerDemoIds"])
            summary = current_health(candidate)
            require(summary["acceptance"] == "PASS", "实时验收未通过 " + json.dumps(summary))
            final_snapshot = summary
            record(**candidate)
            print(url)
        except BaseException:
            record("BLOCKED")
            raise


if __name__ == "__main__":
    main()
