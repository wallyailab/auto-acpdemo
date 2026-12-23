"""Plan or dispatch demo modules on an existing ACP job. No cloud allocation."""
import argparse
import json
from pathlib import Path
import re
import subprocess
import sys

import yaml

from devops.workflow import graph
from scheduler import validate

KIT = Path(__file__).resolve().parent
CLI = KIT.parent
NAMES = ("container", "devops", "servicemesh", "ai")


def registry():
    result = {}
    for key in NAMES:
        item = yaml.safe_load((KIT/key/"module.yaml").read_text())
        if item["key"] != key:
            raise ValueError("模块定义不匹配 " + key)
        result[key] = item
    return result


def plan(requested, version):
    specs = registry()
    selected = list(dict.fromkeys(x.strip().lower() for x in requested.split(",")))
    unknown = set(selected) - set(specs)
    if unknown:
        raise ValueError("未知模块 " + ", ".join(sorted(unknown)))
    reasons = [name + " 尚未提供部署实现" for name in selected
               if specs[name]["status"] != "available" or name not in ("container", "devops")]
    target = "quick-create-democluster"
    if not (re.fullmatch(r"4\.4\.\d+", version) or version == "4.5.1") or ("devops" in selected and version not in ("4.4.1","4.4.2","4.5.1")):
        reasons.append("所选模块不支持该版本")
    result = dict(modules=selected, acpVersion=version, scenario=target, blockers=reasons)
    if not reasons:
        if "devops" in selected:
            sys.path.insert(0, str(CLI))
            from acp_deploy_common.series_plan import preflight
            preflight(version, delivery=True)
            result["steps"] = graph("container" in selected,version)
            validate(result["steps"])
        else:
            import package_guard
            package_guard.preflight(None, version)
            result["entry"] = "container/quick_demo.py"
    result["status"] = "BLOCKED" if reasons else "READY"
    return result


def dispatch(action, spec, run):
    if not run or not re.fullmatch(r"[a-z0-9-]+", run):
        raise ValueError("请提供原任务号")
    job = CLI/"global-orchestrator/jobs"/run
    platform = yaml.safe_load((job/"spec.yaml").read_text())
    scenario = platform.get("scenario", {}).get("key") or platform.get("scenarioKey")
    if scenario != spec["scenario"] or platform["acpVersion"].removeprefix("v") != spec["acpVersion"]:
        raise ValueError("任务拓扑或版本与所选模块不匹配")
    state = json.loads((job/"job-state.json").read_text())
    if "devops" in spec["modules"]:
        if action == "status":
            return subprocess.run([sys.executable,KIT/"devops/demo.py","status",run],cwd=CLI).returncode
        if state["status"] != "success":
            raise ValueError("请先完成目标平台验收")
        command = [KIT/"devops/demo.py", "deploy", run]
        if spec.get("fullAcceptance"):
            command.append("--full-acceptance")
        if "container" not in spec["modules"]:
            command.append("--devops-only")
    else:
        command = [KIT/"container/quick_demo.py", action, "--run-id", run]
        if action == "deploy":
            if "deploy-demo" in state.get("stages", {}):
                raise ValueError("本任务已由任务管理器接管，请查询 status 或按手册恢复")
            command.append("--yes")
    return subprocess.run([sys.executable, *command],cwd=CLI).returncode


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["list","plan","deploy","status"])
    parser.add_argument("--modules", default="container,devops")
    parser.add_argument("--version", default="4.4.2")
    parser.add_argument("--run-id")
    parser.add_argument("--full-acceptance",action="store_true",help="额外触发 Webhook、CronJob 模板和 Hub 流水线")
    parser.add_argument("--yes", action="store_true")
    args = parser.parse_args()
    if args.action == "list":
        print(json.dumps({k:v["status"] for k,v in registry().items()}))
        return 0
    try:
        spec = plan(args.modules, args.version)
        if args.full_acceptance:
            if "devops" not in spec["modules"]:
                raise ValueError("完整验收需要 DevOps")
            spec["fullAcceptance"]=True
            if "steps" in spec:
                spec["steps"]["devops.delivery"].append("catalog")
        if args.action == "plan" or spec["blockers"]:
            print(json.dumps(spec,ensure_ascii=False,indent=2))
            return 2 if spec["blockers"] else 0
        if args.action == "deploy" and not args.yes:
            parser.error("部署需要 --yes")
        return dispatch(args.action, spec, args.run_id)
    except (ValueError, KeyError, OSError, yaml.YAMLError) as error:
        parser.error("BLOCKED " + str(error))


if __name__ == "__main__":
    sys.exit(main())
