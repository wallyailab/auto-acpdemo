from __future__ import annotations
from typing import Any
from .value_fields import get

def require_pinned_plan(operator, plan):
    expected = operator.get("startingCSV")
    if expected and set(get(plan, "spec.clusterServiceVersionNames", []) or []) != {expected}:
        raise ValueError("拒绝审批与已上传包不一致的 InstallPlan: " + expected)


def find_install_plan(plans: list[dict[str, Any]], subscription: dict[str, Any], operator: dict[str, Any]) -> dict[str, Any] | None:
    ref_name = get(subscription, "status.installPlanRef.name", "")
    if ref_name:
        for plan in plans:
            if get(plan, "metadata.name", "") == ref_name:
                return plan
    sub_uid = get(subscription, "metadata.uid", "")
    for plan in plans:
        for owner in get(plan, "metadata.ownerReferences", []) or []:
            if isinstance(owner, dict) and owner.get("uid") == sub_uid:
                return plan
    csv_candidates = {operator.get("startingCSV", ""), get(subscription, "status.currentCSV", ""), get(subscription, "status.installedCSV", "")}
    csv_candidates = {item for item in csv_candidates if item}
    for plan in plans:
        names = set(get(plan, "spec.clusterServiceVersionNames", []) or [])
        if names & csv_candidates:
            return plan
    return None


