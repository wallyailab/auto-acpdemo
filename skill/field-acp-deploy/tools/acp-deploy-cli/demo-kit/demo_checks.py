"""Live acceptance checks shared by the Global demo stages and offline tests."""


def require(condition, message):
    if not condition:
        raise ValueError(message)


def ready(obj, name):
    return any(
        c["type"] == name
        and c["status"] == "True"
        and c.get("observedGeneration") == obj["metadata"]["generation"]
        for c in obj["status"]["conditions"]
    )


def network_ok(gw, route, services, announcements, vip):
    require(
        ready(gw, "Programmed")
        and vip in [a["value"] for a in gw["status"]["addresses"]],
        "Gateway unavailable",
    )
    (parent,) = [
        p
        for p in route["status"]["parents"]
        if p["parentRef"]["name"] == gw["metadata"]["name"]
    ]
    require(
        all(
            ready(dict(metadata=route["metadata"], status=parent), k)
            for k in ["Accepted", "ResolvedRefs"]
        ),
        "HTTPRoute rejected",
    )
    (svc,) = [
        s
        for s in services
        if s["spec"]["type"] == "LoadBalancer"
        and any(
            i.get("ip") == vip
            for i in s["status"].get("loadBalancer", {}).get("ingress", [])
        )
    ]
    require(
        svc["metadata"]["labels"].get("gateway.envoyproxy.io/owning-gateway-name")
        == gw["metadata"]["name"],
        "wrong LB owner",
    )
    require(
        any(
            a["status"].get("serviceName") == svc["metadata"]["name"]
            and a["status"].get("serviceNamespace") == svc["metadata"]["namespace"]
            and a["status"].get("node")
            for a in announcements
        ),
        "no MetalLB announcement",
    )


def storage_ok(nodes, workers, groups=None):
    online = {
        s["node"]
        for s in nodes
        if any(
            c["state"] == "Ready"
            and c.get("vgName") == (groups[s["node"]] if groups else "acp_demo_vg")
            and any(
                d["name"] == "/dev/vdb" and d["state"] == "Online"
                for d in c.get("deviceStates", [])
            )
            for c in s.get("successClasses", [])
        )
    }
    require(online and online == set(workers), "TopoLVM workers not ready")


def check_classes(classes):
    for sc in classes:
        meta = sc["metadata"]
        if meta["name"] == "topolvm":
            require(
                sc["provisioner"] == "topolvm.cybozu.com"
                and sc["volumeBindingMode"] == "WaitForFirstConsumer",
                "conflicting topolvm StorageClass",
            )
        elif any(
            k.endswith("/is-default-class") and v == "true"
            for k, v in meta.get("annotations", {}).items()
        ):
            raise ValueError("another default StorageClass exists")


def completed_prefix(previous, run, identity, check, commands):
    """Only reuse a contiguous successful prefix of this exact deployment."""
    if not identity or previous.get("run") != run or previous.get("identity") != identity:
        return []
    rows = previous.get("checks", {}).get(check, {}).get("stages", [])
    passed = []
    for command, row in zip(commands, rows):
        if row.get("command") != command or row.get("status") != "PASS" or not row.get("finished"):
            break
        passed.append(row)
    return passed


def stages(plan):
    ids = {i for row in plan["selected"] for i in row["execution"].get("demoIds", [])}
    result = {}
    if "stateful-storage" in ids:
        result["verify-storage"] = [
            "disks",
            "operators acp-storage-operator topolvm-operator",
            "storage",
            "default",
            "pvc",
            "persistence",
            "verify-storage",
        ]
    if "hpa" in ids:
        result["verify-hpa"] = ["operators prometheus", "metrics", "hpa", "verify-hpa"]
    if any(
        row["execution"].get("workflow") == "service-exposure"
        for row in plan["selected"]
    ):
        result["verify-network"] = [
            "reserve",
            "operators gatewayapi-plugin metallb-operator metallb envoy-gateway-operator",
            "network",
            "havip",
            "verify-network",
        ]
    require(set(result) == set(plan.get("requiredChecks", result)), "stale plan")
    return result


def ordered_instances(rows):
    """Cloud inventory order and assigned addresses must not select roles."""
    require(all(r.get("instanceName") for r in rows), "默认 Demo 台账缺少实例逻辑名称")
    selected = [r for r in rows if r["instanceName"].startswith(("global-master", "global-worker"))]
    names = [r["instanceName"] for r in selected]
    require(len(set(names)) == len(names), "实例逻辑名称重复")
    require(sum(n.startswith("global-master") for n in names) == 1
            and len(names) == 5 and len({r["privateIP"] for r in selected}) == 5,
            "默认 Demo 要求一主四 Worker，地址唯一")
    return sorted(rows, key=lambda r: r["instanceName"])


def ordered_checks(groups, branch, report):
    for key in groups:
        branch(key)
        if report["checks"][key]["status"] != "PASS":
            break
