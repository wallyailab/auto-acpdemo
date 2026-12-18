"""Read-only application and component acceptance from one Kubernetes list."""
def snapshot(items):
    objects = {(obj["kind"], obj["metadata"]["name"]): obj for obj in items}

    def check(kind, name, predicate):
        obj = objects.get((kind, name))
        if obj is None:
            return "PENDING"
        if obj["metadata"].get("deletionTimestamp"):
            return "WAITING"
        status = obj.get("status", {})
        if kind == "CronJob" and obj.get("spec", {}).get("suspend"):
            return "WAITING"
        if kind == "Gateway":
            generation = obj["metadata"].get("generation", 0)
            status = dict(status, conditions=[c for c in status.get("conditions", [])
                                              if c.get("observedGeneration", 0) >= generation])
        if kind in ("Deployment", "StatefulSet"):
            desired = obj.get("spec", {}).get("replicas", 1)
            if (desired < 1 or status.get("readyReplicas", 0) < desired
                    or status.get("updatedReplicas", desired) < desired
                    or status.get("observedGeneration", 0) < obj["metadata"].get("generation", 0)):
                return "WAITING"
        for condition in status.get("conditions", []):
            if condition.get("type") in ("Failed", "ReplicaFailure") and condition.get("status") == "True":
                return "FAILED"
        return "READY" if predicate(status) else "WAITING"

    def ready(status):
        return status.get("readyReplicas", 0) > 0

    return {
        "web-basic": check("Deployment", "acp-demo-web", ready),
        "config-secret": check("Deployment", "acp-demo-config", ready),
        "jobs": check("Job", "acp-demo-job", lambda s: s.get("succeeded", 0) > 0),
        "cron": check("CronJob", "acp-demo-cron", lambda s: s.get("lastSuccessfulTime")),
        "stateful-storage": check("StatefulSet", "acp-demo-stateful", ready),
        "pvc": check("PersistentVolumeClaim", "data-acp-demo-stateful-0", lambda s: s.get("phase") == "Bound"),
        "hpa-workload": check("Deployment", "acp-demo-hpa", ready),
        "hpa": check("HorizontalPodAutoscaler", "acp-demo-hpa",
                     lambda s: any("averageUtilization" in m.get("resource", {}).get("current", {})
                                   for m in s.get("currentMetrics", []))),
        "gateway": check("Gateway", "acp-demo-gateway",
                         lambda s: any(c["type"] == "Programmed" and c["status"] == "True"
                                       for c in s.get("conditions", []))),
    }


def application_states(items, demo_ids):
    expected = {"acp-demo-" + demo for demo in demo_ids}
    apps = {obj["metadata"]["name"]: obj for obj in items if obj["kind"] == "Application"}
    states = {}
    for name in expected:
        obj = apps.get(name)
        if obj is None:
            states[name] = "MISSING"
            continue
        meta = obj["metadata"]
        labels = meta.get("labels", {})
        state = obj.get("status", {}).get("state") or "UNKNOWN"
        if meta.get("deletionTimestamp"):
            state = "DELETING"
        elif (labels.get("app.kubernetes.io/managed-by") != "acp-autodemo"
              or labels.get("acp.autodemo/demo-id") != name[len("acp-demo-"):]):
            state = "UNMANAGED"
        states[name] = state
    app_ok = all(state in ("Running", "Ready", "Succeeded", "Healthy")
                 or (name == "acp-demo-jobs" and state == "Empty")
                 for name, state in states.items())
    return states, app_ok
