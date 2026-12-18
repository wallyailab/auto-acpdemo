# Live validation on 2026-12-01

Validated ACP 4.4.1 with Kubernetes v1.35.6-acp.9 using the OIDC/Dex authentication flow and `/kubernetes/{cluster}` REST API proxy.

- Seven Demo groups created 18 primary resources. Web, configuration, release/rollback, jobs, RBAC, and NetworkPolicy passed behavior checks.
- Observability passed log, event, and application metric checks. Pod CPU/memory metrics were unavailable.
- Persistence was blocked because no StorageClass existed. HPA was blocked because the `metrics.k8s.io` API was unavailable. Their full behavior validators remain pending.
- The only node carried the control-plane NoSchedule taint. Only Demo Pod specs received an explicit matching toleration.
- The platform ALB controller watched only system namespaces. A business Ingress was created but never reconciled. The test switched its Web Service to NodePort and verified actual VPN HTTP access.
- Workloads used an internal Alpine image already cached on the node with `IfNotPresent`. Fresh authenticated Registry pulls and image building were not tested.
- Repeat apply preserved primary resource UIDs and running Pod UIDs. Job run IDs were kept outside immutable templates.
- The test retained the project, business namespace, workloads, and recurring CronJob. Network probe Jobs used a 120-second TTL. The CLI's cleanup safeguards were verified locally, but a complete live teardown of the retained demos was not performed.

Use these findings as tested compatibility notes. Discover the new target's cluster names, storage, metrics, image access, ingress controller scope, and taints for every new environment.
