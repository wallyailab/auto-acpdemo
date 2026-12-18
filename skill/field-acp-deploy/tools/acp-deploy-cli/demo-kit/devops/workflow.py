"""Dependencies for the 4.4.2 workload-1 deployment."""
NETWORK = ("metallb-operator", "metallb", "envoy-gateway-operator")
TOOLS = ("gitlab-ce-operator", "harbor-ce-operator", "sonarqube-ce-operator",
         "nexus-ce-operator", "tektoncd-operator")


def graph(full_container=True, apps_only=False):
    if apps_only:
        steps = {"shared.workspace": []}
    else:
        steps = {"shared.prepare": [], "shared.inventory": []}
        dependencies = {
            "nfs": ["shared.prepare"],
            "application-services-core": [],
            "rds-operator": ["ext.application-services-core"],
            "postgres-operator": ["ext.rds-operator"],
            "redis-operator": ["ext.rds-operator"],
            **{tool: [] for tool in TOOLS},
        }
        if full_container:
            dependencies.update({"metallb-operator": [], "metallb": ["ext.metallb-operator"],
                                 "envoy-gateway-operator": []})
        for name, needs in dependencies.items():
            steps["ext." + name] = ["shared.inventory", *needs]
        steps["shared.workspace"] = ["ext.nfs"]
    web = "container.apps" if full_container else "container.backend"
    steps[web] = ["shared.workspace"]
    steps["devops.services"] = ["shared.workspace"]
    steps["devops.tekton"] = ["shared.workspace"]
    if not apps_only:
        if full_container:
            steps[web] += ["ext.metallb", "ext.envoy-gateway-operator"]
        steps["devops.services"] += ["ext.postgres-operator", "ext.redis-operator"]
        steps["devops.services"] += ["ext." + tool for tool in TOOLS if tool != "tektoncd-operator"]
        steps["devops.tekton"].append("ext.tektoncd-operator")
        if full_container:
            steps["container.verify"] = [web]
        steps.update({
            "devops.seed": ["devops.services"],
            "devops.push": ["devops.seed"],
            "devops.smoke": [web, "devops.tekton", "devops.seed"],
            "devops.health": ["devops.smoke"],
            "devops.delivery": ["devops.push", "devops.health"],
            "devops.access": ["devops.delivery"],
        })
    return steps
