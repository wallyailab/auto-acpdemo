"""ACP 4.5.1 logging-only policy. Do not use the Global MinIO registry."""
from pathlib import Path
import yaml
from registry45 import external

HERE = Path(__file__).resolve().parent
VERSION = "4.5.1"
DISK_CHECK = """set -eu
mountpoint -q /cpaas/registry
test "$(findmnt -n -M /cpaas/registry -o SOURCE)" = /dev/vdb
test "$(df -Pm /cpaas/registry | tail -1 | awk '{print $4}')" -gt 4096"""


def validate(inv, filename, digest):
    from acp_deploy_common.series_plan import exact_packages
    policy = yaml.safe_load((HERE / "logging-4.5.1.yaml").read_text())
    required = {"log-api", "log-agent", "strimzi-kafka-operator",
                "log-storage-operator", "clickhouse-operator"}
    if (inv.version != VERSION or policy["version"] != VERSION or not inv.indexed
            or policy["architecture"] != "amd64" or policy["registry"] != "external"
            or policy["storageClass"] != "acp-log-local" or set(policy["packages"]) != required):
        raise ValueError("4.5.1 日志策略与目标补丁不符")
    actual = exact_packages(inv.files, required, VERSION)
    if actual != policy["packages"] or (required | {"logagent"}) & set(inv.core):
        raise ValueError("4.5.1 日志安装包与清单或 Core 索引不一致")
    if policy["quickstart"] != dict(filename=filename, sha256=digest, variant="ck-single"):
        raise ValueError("4.5.1 单节点 Quickstart 来源或摘要不匹配")
    return policy


def registry(job, values, rows):
    host, auth = external(job, values, rows)
    if host == values["installerHost"]["ip"]:
        raise ValueError("日志推送禁止使用 Master 作为 4.5.1 独立仓库")
    return host, auth
