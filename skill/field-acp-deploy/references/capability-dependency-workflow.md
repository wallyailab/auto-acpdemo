# Capability-driven extension workflow

ACP base deployment installs the Global Core, its 8 documented Required Aligned Extensions before setup (see `acp-4.4-installation.md`), and the requested Workload cluster.
Version profiles describe compatible packages; they do not imply installing
every package listed there.

When a user requests an optional capability, read the validated local runbook
from the selected ACP series contract. Consult matching online documentation
only when the contract is missing/stale or the capability is not covered; after
that, update the local contract before execution. Build its dependency graph,
then choose exact package names and architecture.
Check the target Core product catalog first. Core plugins and operators use the platform catalog without a separate download or upload. Select the unique archive for each external extension that is Absent and architecture from the exact ACP patch download list. Use the internal browser only to locate that filename. Stop on missing or ambiguous entries before provisioning. Never infer a release from the latest object or a successful upload.

For Envoy Gateway with `Service type=LoadBalancer`, resolve the documented
minimal chain: Gateway API support, Envoy Gateway, MetalLB, an address pool,
GatewayClass, Gateway, HTTPRoute, backend Service/Deployment, and an external
reachability check. A CTYUN IP reservation is only an address allocation; also
verify pool announcement, Service external address, Gateway/HTTPRoute
conditions, and an HTTP request. The selected Demo must run the bundled
`demo-deploy.py` orchestration; a plan entry or package upload alone is not
completion.

`quick-create-acp` leaves `globalExtensions.enabled=false` unless the request
explicitly includes an extension capability. If extension credentials are
missing, continue the base ACP and Workload deployment; later capability
requests install exact packages by path.

For a CTYUN VPC, IP allocation is a separate phase. Use the existing
`instance-manager` relay client (`POST /relay/v1/ip/reserve`) with the current
region/VPC/subnet, record the returned reservation, lease expiry and subnet,
then configure the documented MetalLB pool on the target cluster. Do not put a
guessed or ordinary node IP into an address pool. Install the MetalLB cluster plugin and verify its managed MetalLB resource. Configure placement on that resource only when needed. Persist only redacted reservation metadata. If the reserved address is
not routable from the client network, report the pool as allocated but
exposure as blocked and continue non-network-dependent installation.

The repository includes a deterministic exposure planner at
`tools/acp-deploy-cli/service-exposure/service_exposure.py`:

```bash
python3 tools/acp-deploy-cli/service-exposure/service_exposure.py reserve \
  --region-id <regionID> --vpc-id <vpcID> --subnet-id <subnetID> \
  > service-exposure/output/<runId>-reservation.json
python3 tools/acp-deploy-cli/service-exposure/service_exposure.py render \
  --reservation service-exposure/output/<runId>-reservation.json \
  --subnet-id <subnetID> --pool-cidr <reserved-address-or-cidr> \
  --output service-exposure/output/<runId>-manifest.yaml
python3 tools/acp-deploy-cli/service-exposure/service_exposure.py apply \
  --manifest service-exposure/output/<runId>-manifest.yaml
python3 tools/acp-deploy-cli/service-exposure/service_exposure.py verify \
  --namespace <demo-namespace> --external-url http://<reserved-ip>/
```

`render` refuses a reservation from another subnet or an IP outside the
requested pool. The generated manifest is an input to the normal target-cluster
apply path; `verify` is required to confirm the pool, Gateway, HTTPRoute and
backend API objects before an external HTTP check is counted as successful.

For 4.4.2 use [the default preflight](quick-start.md) before staging any package. The selected manifest must cover separate packages needed for upload. Never use signed download URLs as package names.
