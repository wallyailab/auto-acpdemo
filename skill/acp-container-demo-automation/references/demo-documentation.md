# Demo training and handoff documentation

Default to the [direct access link](../../field-acp-deploy/references/demo-handoff.md). The following [guide template](../assets/demo-guide.template.md) and instructions apply only when a training guide is explicitly requested.

## Before deployment

After the user selects capabilities, explain what each module demonstrates, which modules call or depend on each other, and which objects have no running Pod. Distinguish application traffic from controller, configuration, identity, and scheduling relationships in any diagram.

Describe the image and runtime actually used. For example, a version marker driven by an environment variable demonstrates a Pod template rollout. Describe that mechanism accurately. A shared image does not imply a multi-service business application.

## At handoff

The guide must let a trainer answer these questions without reading the automation source:

- What can the customer learn from this Demo, and what familiar platform operation does it demonstrate?
- What are the cluster, project, namespace, Demo ID, stable resource names, and resource types?
- Which Pods are always running, which are created by Jobs or CronJobs, and which support resources create no Pod?
- Which modules call each other? Where do ConfigMaps, Secrets, PVCs, policies, and identities fit?
- How does a customer access or observe each module? Provide the actual reachable URL, port, protocol and VPN/DNS prerequisites, or explain that observation is through Console, logs, or API checks. For internal Services, provide Service DNS and an optional local access method. Explain the lifetime of a port-forward command.
- What should the trainer do, in what order, and what exact response, state transition, log message, or permission result should appear?
- How should the trainer restore the baseline, repeat the exercise, and release resources if requested?
- What passed, what is blocked, what is still planned, and when and how was that established?

Use stable Deployment or Service names and label selectors, because generated Pod names change. Do not publish tokens, passwords, Secret values, or raw authentication data in guides. Use configuration check booleans when explaining Secret injection.

## Evidence and maintenance

Reconcile the guide against selected Demo definitions, actual configuration, deployment inventory, and behavior reports. Retest user-facing URLs when feasible. Mark standard suggested commands that were not exercised as such. Do not describe a prior report as a fresh live readback.

An Ingress object, registered metrics API, or complete Job resource list alone does not establish that a customer can use a feature. Describe the access or observation path that was verified. If a module is blocked, retain a short planned description and its missing prerequisite without presenting it as deployed.

After a Demo is added, updated, or its access method changes, update the matching module explanation and the overall dependency/access overview. Document conditional resources such as verification Pods, TTL cleanup, task histories, and transient replica increases so the trainer understands differences in Pod counts.

Provide a concise structure summary and guide link in the handoff. A Demo delivery is unfinished until its explanation matches the delivered resources and verification status.
