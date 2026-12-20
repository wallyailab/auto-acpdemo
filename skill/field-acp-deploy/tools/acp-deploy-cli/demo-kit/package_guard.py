"""ACP 4.4 package sources and violet show --all evidence."""
from pathlib import Path
from urllib.parse import urlsplit
import json
import re
import sys

KIT = Path(__file__).resolve().parent
CLI = KIT.parent
sys.path.insert(0, str(CLI / "package-resolver"))
import package_resolver as resolver
sys.path.insert(0, str(CLI))
from acp_deploy_common.series_plan import exact_packages, preflight as platform_preflight
from acp_deploy_common.series_contract import resolve_exact_manifest
import yaml

BASE = "https://packages.invalid/"
REFS = CLI.parents[1] / "references"
DEFAULT_VERSION = "4.4.2"
FOUNDATION_PACKAGES = ["local-storage-operator", "csi-snapshot-operator"]
STORAGE = ["acp-storage-operator", *FOUNDATION_PACKAGES, "topolvm-operator"]
NETWORK = ["gatewayapi-plugin", "metallb-operator", "metallb", "envoy-gateway-operator"]


def validate(name, package, url, inventory=None):
    path = urlsplit(url)
    if (not url.startswith(BASE) or not path.path.startswith("/example-bucket/" + name + "/")
        or not path.path.endswith("/" + package) or ".." in path.path or "%" in path.path
        or not re.fullmatch(r"[a-zA-Z0-9./_-]+", path.path)
        or not re.fullmatch(re.escape(name) + r"\.[a-zA-Z0-9.-]+\.tgz", package)):
        raise ValueError("非对应的内网安装包 " + name)
    if package != pinned(name, inventory):
        raise ValueError("安装包与目标补丁核验版本不一致 " + name)


def versions(names, inventory=None):
    inventory = inventory or Inventory(DEFAULT_VERSION)
    return exact_packages(inventory.files, names, inventory.version)


def pinned(name, inventory=None):
    return versions([name], inventory)[name]


def resolve(names, file, inventory=None):
    inventory = inventory or Inventory(DEFAULT_VERSION)
    if set(names) & set(inventory.core):
        raise ValueError("Core 组件不单独下载")
    selected = versions(names, inventory)
    entries = json.loads(file.read_text()) if file.exists() else {}
    for name in names:
        if name not in entries:
            archive = selected[name]
            _, url = resolver.resolve_one(archive, BASE)
            entries[name] = dict(archive=archive, url=url)
        validate(name, entries[name]["archive"], entries[name]["url"], inventory)
    file.write_text(json.dumps(entries, indent=2))
    return entries





class Inventory:
    def __init__(self, version):
        self.version = version.lstrip("v")
        if not re.fullmatch(r"\d+\.\d+\.\d+", self.version):
            raise ValueError("请指定精确 acpVersion")
        path = KIT / f"core-{self.version}.json"
        index = json.loads(path.read_text()) if path.exists() else {}
        if index and index["productVersion"] != "v" + self.version:
            raise ValueError("Core 版本不匹配")
        self.indexed = bool(index)
        self.core = index.get("components", {})
        self.catalog = {**index.get("catalog", {}), **self.core}
        try:
            manifest = resolve_exact_manifest(self.version, REFS)
        except FileNotFoundError:
            manifest = None
        self.files = resolver.manifest_names(manifest) if manifest else []
        if self.files:
            exact_packages(self.files, [], self.version)

    def select(self, name, app, channels, explicit=""):
        if name in self.core or app in self.core:
            return (self.core.get(name) or self.core[app])["version"], ""
        candidates = [f for f in self.files if f.startswith(app + ".") and ".amd64.v" in f and f.endswith(".tgz")]
        if explicit and len(candidates) > 1:
            candidates = [f for f in candidates if f.endswith(".amd64.v" + explicit.lstrip("v") + ".tgz")]
        if len(candidates) == 1:
            archive, = candidates
            return archive.split(".amd64.")[-1][:-4], archive
        defaults = [c["tag"] for c in channels if c.get("tag") and (c.get("default") or len(channels)==1)]
        version = explicit or (defaults[0] if len(defaults)==1 else self.catalog.get(name, {}).get("version"))
        if not version:
            raise ValueError(name + " 无法确认目标版本，请核对安装文档和平台渠道")
        return version, ""


def demo_inventory(version):
    checked = platform_preflight(version)
    series = checked["version"].rsplit(".", 1)[0]
    folder = CLI / "series" / series
    policy = yaml.safe_load((folder / "demo.yaml").read_text())
    if policy["series"] != series or policy["scenario"] != "quick-create-democluster":
        raise ValueError("Demo 系列策略不匹配")
    inv = Inventory(checked["version"])
    if not inv.indexed:
        raise ValueError(f"缺少 ACP {inv.version} Core 产品索引，请从对应安装包的 product.yaml 生成")
    inv.prometheus_template = folder / policy["prometheusTemplate"]
    if not inv.prometheus_template.is_file():
        raise ValueError("缺少系列监控模板")
    versions([n for n in STORAGE + NETWORK + ["prometheus"] if n not in inv.core], inv)
    return inv


def expected_version(name, inventory=None):
    return (inventory or Inventory(DEFAULT_VERSION)).select(name, name, [])[0]


def inventory_command():
    """Only send fields used by package_actions across the SSH link."""
    import shlex
    script = """
import json,subprocess
def get(*args):
    return json.loads(subprocess.check_output(['kubectl','get',*args,'-o','json']))
product=get('productbase','base')
modules=get('moduleinfo')['items']
csvs=get('csv','-A','-l','!olm.copiedFrom')['items']
print(json.dumps([
    dict(status=dict(artifacts=[dict(name=a['name'],channels=a.get('channels',[]))
        for a in product['status']['artifacts']])),
    dict(items=[dict(metadata=dict(labels=m['metadata'].get('labels',{})),
        spec=dict(version=m['spec'].get('version')),status=dict(
            phase=m.get('status',{}).get('phase',m.get('status',{}).get('status')),
            conditions=m.get('status',{}).get('conditions',[]))) for m in modules]),
    dict(items=[dict(metadata=dict(name=c['metadata']['name'],labels=c['metadata'].get('labels',{})),
        status=dict(phase=c.get('status',{}).get('phase'))) for c in csvs])
]))
"""
    return "python3 -c " + shlex.quote(script)


def package_actions(names, productbase, moduleinfos, csvs, cluster="global", *,
                    inventory=None, specs=None, selections=None):
    inventory = inventory or Inventory(DEFAULT_VERSION)
    artifacts = {a["name"]: a for a in productbase.get("status", {}).get("artifacts", [])}
    actions = {}
    for name in names:
        spec = (specs or {}).get(name, {})
        app = spec.get("appID") or name
        core = name in inventory.core or app in inventory.core
        channels = (artifacts.get(name) or artifacts.get(app) or {}).get("channels", [])
        version, archive = inventory.select(name, app, channels, spec.get("version") or "")
        if spec.get("version") and version.lstrip("v") != spec["version"].lstrip("v"):
            raise ValueError(name + " 配置版本与清单不一致")
        if selections is not None:
            selections[name] = (version, archive)
        plugin = spec.get("plugin", inventory.catalog.get(name, {}).get("kind") == "ModulePlugin")
        installed = False
        if plugin:
            for obj in moduleinfos:
                labels = obj["metadata"].get("labels", {})
                if labels.get("cpaas.io/cluster-name") != cluster or labels.get("cpaas.io/module-name") != name:
                    continue
                if obj["spec"].get("version") != version:
                    raise ValueError(name + " 现有 ModuleInfo 版本不符，请核对目标集群")
                state = obj.get("status", {})
                installed = state.get("phase",state.get("status")) == "Running" or any(
                    c["type"] == "Ready" and c["status"] == "True" for c in state.get("conditions", []))
                if not installed:
                    raise ValueError(name + " 已创建但未就绪，请检查 ModuleInfo")
        else:
            for obj in csvs:
                meta = obj["metadata"]
                if not meta["name"].startswith(name + ".") or "olm.copiedFrom" in meta.get("labels", {}):
                    continue
                if obj.get("status", {}).get("phase") != "Succeeded":
                    continue
                if not (meta["name"] == name+"."+version or
                        (name == "metallb-operator" and meta["name"].endswith("."+version))):
                    raise ValueError(name + " 已安装版本与目标版本不符")
                installed = True
        if installed:
            actions[name] = "installed"
            continue
        if name == "metallb-operator":
            actions[name] = "plugin-managed"
            continue
        matches = [c for c in channels if str(c.get("tag","")).lstrip("v") == version.lstrip("v")]
        if not matches:
            matches = [c for c in channels if not c.get("tag") and (c.get("default") or len(channels) == 1)]
        # Only explicitly pinned, separately shipped packages can fill a stale catalog.
        if (not matches and spec.get("pinnedDevOps") and not core and inventory.indexed
                and archive and archive == pinned(name, inventory)
                and all(c.get("tag") for c in channels)):
            actions[name] = "upload"
            continue
        if not matches and not channels and (core or name in inventory.catalog or spec.get("version")):
            # Some Core entries are only exposed via ModulePlugin or PackageManifest.
            actions[name] = "catalog"
            continue
        if len(matches) != 1:
            raise ValueError(f"{name} {version} 在 ProductBase 中无法唯一确认，检查市场状态")
        state = str(matches[0].get("artifactStatus","")).lower()
        if state == "ready":
            actions[name] = "ready"
        elif state == "absent":
            if core:
                raise ValueError(f"{name} {version} 属于 Core，但平台显示 Absent，请检查本次 Core 安装及同步状态")
            if not inventory.indexed or not archive:
                raise ValueError(name + " Absent，缺少对应版本的 Core 索引或唯一独立包，请核对文档，禁止猜包")
            actions[name] = "upload"
        else:
            raise ValueError(f"{name} {version} 状态未确认 {state}，禁止猜测补包")
    return actions


def preflight(folder, version=DEFAULT_VERSION):
    inv = demo_inventory(version)
    if folder is not None:
        folder.mkdir(parents=True, exist_ok=True)
    for name in STORAGE + NETWORK + ["prometheus"]:
        print(name, expected_version(name, inv), "Core" if name in inv.core else "AC", "安装时核对平台状态")


if __name__ == "__main__":
    try:
        preflight(Path(sys.argv[1]), sys.argv[2] if len(sys.argv) > 2 else DEFAULT_VERSION)
    except (ValueError, OSError) as error:
        raise SystemExit(str(error))
