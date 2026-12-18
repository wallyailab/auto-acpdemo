# ACP API notes

Use the supplied ACP version and private API documentation as the source of truth before changing endpoint paths. The public ACP 4.4 documentation is at https://docs.alauda.cn/container_platform/4.4/.

The implementation expects:

- an ACP endpoint such as `https://host`
- a cluster, project, and namespace selected by the user
- a Kubernetes API proxy prefix, defaulting to `/kubernetes`
- the ACP console OIDC/Dex login paths when a short-lived bearer token is unavailable
- a bearer token in `ACP_TOKEN` whenever possible

Kubernetes resources are addressed through the configured cluster proxy. The client uses server-side apply first and falls back to update or create when the ACP proxy does not support apply patches. ACP 4.4 console authentication uses `GET /console/api/v2/token/login`, Dex authorization under `/dex/api/v1`, public-key password encryption from `/dex/pubkey`, and `GET /console/api/v2/token/callback`. Project and platform checks use the ACP API. Confirm the target installation's exact paths before a live run.

The skill performs preflight first and reports unsupported capabilities as `BLOCKED`. It does not install cluster-level add-ons, change storage backends, change network plugins, or alter unrelated project resources as part of a Demo run.

Confirmed on ACP 4.4.1 on 2026-12-01. The raw Kubernetes Project CRD is addressed by `/apis/auth.alauda.io/v1/projects/{name}`. The advanced API `/auth/v1/projects/{name}` returned HTTP 405 in this installation. Never accept an HTML page with HTTP 200 as a successful API probe.

Do not pass the platform bearer token to the Registry as though it were a Registry bearer token. Registry authentication is independent. HTTP 401 on `/v2/` establishes transport reachability only. Prefer image-specific pull credentials provisioned for the target namespace.

The installed platform ALB controller used `--watch-namespace-selector=cpaas.io/project=cpaas-system`; Demo Ingress resources in business namespaces were not reconciled. The live test used a dynamically allocated NodePort. Do not relabel business namespaces as system namespaces to make them match that selector.

## ACP 4.4.x Applications

Create each application via POST `/acp/v1/kubernetes/{cluster}/namespaces/{namespace}/applications` with an app.k8s.io/v1beta1 Application and spec.componentTemplates. Read the Application via the Kubernetes proxy and check component membership via GET on the ACP application URL plus /{name}. Use `python3 scripts/acp_demo.py verify-applications --config env.yaml --demo configured` to check membership. Never write componentTemplates directly to the Kubernetes CRD. The proxy schema rejects nested resource fields. Do not print the payload or component responses, which may contain Secrets.
