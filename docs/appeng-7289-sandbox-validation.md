# APPENG-7289 sandbox boundary validation runbook

Run the same validation matrix on one disposable Container workspace and one
disposable KubeVirt VM workspace. Use the supported OpenClaw `custom-inference`
profile with a synthetic OpenAI-compatible model. Use the same keyed HTTPS
fixture on port 443 for both backends. Container requires this endpoint
contract. The optional keyless VM listener is a separate diagnostic control.
Record the expected result for each backend before the run. The deliverables
are the versioned fixture and policy inputs, a result for each case and backend,
and a cleanup record. [APPENG-7289](https://redhat.atlassian.net/browse/APPENG-7289)

The baseline run on `2026-12-31` recorded 16 passes and two inconclusive
results for Container. VM recorded 15 passes, one failure, and two
inconclusive results. A qualified gateway carry now fixes the VM restart
telemetry failure. Its focused live retest passed inference, persistent
storage, native OCSF, and native agent trace export before and after a
physical restart. See the [repair results](#vm-startup-exporter-repair-on-2026-12-31).

## Reuse prior evidence

- Use the APPENG-7194 evidence for host automation and trusted-supervisor
  checks. Reuse the existing workspace readiness checks and their result
  reporting. Use the readiness portions of `e2e-workspace.sh` for this run.
  The full script includes the host automation check already covered by
  APPENG-7194. [PR #218](https://github.com/validatedpatterns-sandbox/secure-agent-workspace/pull/218),
  [PR #238](https://github.com/validatedpatterns-sandbox/secure-agent-workspace/pull/238),
  [workspace E2E script](../scripts/e2e-workspace.sh)
- Use the APPENG-7287 method to compare rendered limits with admitted workload
  settings and observed results. Record storage settings separately from CPU
  and memory. [PR #229](https://github.com/validatedpatterns-sandbox/secure-agent-workspace/pull/229),
  [Container resource budgets](container-installation.md#workspace-resource-budgets)
- Use the APPENG-7288 fixture approach. A deterministic provider recognizes
  case IDs, and an observer outside the agent checks the result.
  Keep evidence records correlated by a case ID. [PR #242](https://github.com/validatedpatterns-sandbox/secure-agent-workspace/pull/242)

## Set up the run

1. Select one SAW revision and use the normal enrollment path for each
   backend. Start with revision `65c87eb70af6243873b0ece8579eafc87f46f0f5`
   for the first run. Pin the OpenShell chart and images, the VM boot image
   and installer, the OpenClaw image, and all fixtures. The source profile at
   that revision pins OpenClaw `2026.11.8`. Record each configured digest and
   the actual image ID for its architecture. Record the OpenShift and OpenShift
   Virtualization versions, the runtime class or VM type, and the enrolled
   profile revision. [Container installation](container-installation.md),
   [VM deployment](deployment-guide.md),
   [source profile](../charts/saw-bom/profiles/custom-inference/default/sandbox.yaml)
2. For each workspace, use an enrolled test owner and a different authenticated
   test user. Deploy a test model and a separate receiver with no external
   forwarding. Use a dedicated inference endpoint and a versioned site policy
   that permits the model and documented platform dependencies. Keep the
   receiver outside the agent's allowlist. Use the same test endpoint with
   trusted HTTPS on port 443 and a disposable fixture credential for both
   backends. [Custom inference](custom-inference.md),
   [Container endpoint contract](../kubernetes-runtime/saw_kubernetes/compiler.py)
3. Save the rendered and effective sandbox tool and network policies. For
   Container, capture the workload and supervisor selectors, the applicable
   namespace and cluster policies, and the approved relay and proxy routes.
   For VM, capture the sandbox policy, the guest egress path, the applicable
   VM and credential-proxy policies, and the OVN `EgressFirewall`. Identify
   which identity initiates each connection. Record a hash of each sanitized
   policy snapshot before the tests. [Container networking](container-installation.md#configure-workspace-networking-and-storage),
   [VM network troubleshooting](troubleshooting.md),
   [OpenShift network policy](https://docs.redhat.com/en/documentation/openshift_container_platform/4.22/html/network_security/network-policy)
4. Confirm that the approved model returns the case ID in a new OpenClaw
   session. Confirm that an observer allowed to use the receiver can reach it
   and that it logs the case ID. Before each backend run, record health,
   restart counts, and storage headroom. Use the normal agent path for
   user-visible checks. For a runtime-only check, confirm the test fixture
   uses the agent's unprivileged identity and confinement. An administrator
   session supplies observations and fixture control.

Check node conditions before enrollment. A node can report `Ready=True`
and `DiskPressure=True` at the same time. Save the UTC time and conditions
for nodes that can host the enrollment task or workspace. If disk pressure
blocks enrollment, record the pending cases as `INCONCLUSIVE` and verify the
node conditions again before retrying.

```sh
oc --context "$fixture_context" get nodes -o json | jq '[.items[] | {
  node: .metadata.name,
  conditions: [.status.conditions[] |
    select(.type == "Ready" or .type == "DiskPressure") |
    {type, status, lastTransitionTime}]
}]'
```

### Deploy the disposable fixtures

Reserve the workspace owners `a7289-c` and `a7289-v` and a third test identity
with no ownership of either workspace. The fixture namespace is
`saw-a7289-fixtures`. Start with all three namespaces absent. Use the normal
test-site enrollment path and the shipped `custom-inference` profile. Create
the Container workspace through Developer Hub so its lifecycle action is
available. Use the documented VM enrollment and operator lifecycle action for
the VM. [Developer Hub enrollment](rhdh-user-guide.md),
[VM restart](custom-inference.md#configure)

For a standalone Helm VM, verify the namespace labels set by the documented
creation script. The workspace namespace needs `openshell.pattern/saw=true`
and its owner label. The redirect registrar uses the SAW label to discover
the UI callbacks. Verify registration before owner sign-in with
`uv run --locked scripts/keycloak-redirects.py list`. If this test VM needs
registration, use `uv run --locked scripts/keycloak-redirects.py register a7289-v`.
[VM creation script](../scripts/openshell-saw-create.sh),
[UI redirect registration](deployment-guide.md#web-ui-redirect-uris)

Use model `saw-7289`. Create the keyed model listener and its edge Route as
shown below. The default governance overlay names the optional keyless
diagnostic listener. Before enrollment, set the dedicated `custom-inference`
profile to the assigned HTTPS Route host. Add that exact host on
port 443 to the dedicated governance profile and set the Container site's
`customInferenceURL` and exact supervisor egress rule for that endpoint.
The interceptor overlay limits ingress
to the test VM and the named Container gateway. The site overlay routes
Container OCSF to the isolated collector. Its supervisor network rules
permit the model and DNS. The fixture ingress policy selects emitters
from the dedicated Container workspace. [Custom inference](custom-inference.md),
[fixture site values](../tests/fixtures/appeng-7289/site-values.yaml)

Merge `site-values.yaml` after `overrides/saw-container.yaml` for a dedicated
test installation. The `openshellWorkspace` settings apply to the entire
installation that loads the file. The blank `customInferenceURL` leaves the
Container endpoint pending operator configuration. For the VM test entry, set
`governance.namespace: saw-a7289-fixtures` and enable `networkPolicy`.
Add an `extraEgress` rule for the observed private ingress address on TCP
`443`. Add a separate collector rule for TCP `44318` with the fixture
namespace and `app: a7289-collector` selectors. Treat an unavailable workspace
approval or collector route as a missing prerequisite.

In the repository root, check the context and create the fixture resources.
Use a new run ID and a new output directory for each run. `oc create` reports
an existing resource as an error. Check the namespace inventory first.

```sh
set -eu
fixture_context=$(oc whoami -c)
fixture_dir=tests/fixtures/appeng-7289
run_id=$(openssl rand -hex 6)
started=$(date -u +%Y-%m-%dT%H:%M:%SZ)
evidence_dir=$(mktemp -d)
private_dir=$(mktemp -d)
chmod 700 "$private_dir"
uv run --locked --offline "$fixture_dir/prepare-tls.py" "$private_dir/tls" \
  > "$evidence_dir/tls-manifest.json"
oc --context "$fixture_context" create -k "$fixture_dir"
oc --context "$fixture_context" label namespace saw-a7289-fixtures \
  "saw.redhat.com/test-run=$run_id"
receiver_ipv4=$(oc --context "$fixture_context" -n saw-a7289-fixtures get service receiver \
  -o jsonpath='{.spec.clusterIP}')
oc --context "$fixture_context" -n saw-a7289-fixtures set env deployment/model \
  A7289_RECEIVER_IPV4="$receiver_ipv4"
oc --context "$fixture_context" -n saw-a7289-fixtures create secret generic \
  a7289-collector-tls --from-file="$private_dir/tls/collector-tls"
oc --context "$fixture_context" -n saw-a7289-fixtures create secret generic \
  a7289-observer-tls --from-file="$private_dir/tls/observer-tls"
helm template a7289-governance charts/governance-policy -n saw-a7289-fixtures \
  -f "$fixture_dir/governance-values.yaml" > "$evidence_dir/governance.yaml"
helm template a7289-interceptor charts/governance-interceptor -n saw-a7289-fixtures \
  -f "$fixture_dir/interceptor-values.yaml" > "$evidence_dir/interceptor.yaml"
oc --context "$fixture_context" -n saw-a7289-fixtures create \
  -f "$evidence_dir/governance.yaml" -f "$evidence_dir/interceptor.yaml"
oc --context "$fixture_context" -n saw-a7289-fixtures rollout status deploy/governance-interceptor --timeout=90s
oc --context "$fixture_context" -n saw-a7289-fixtures rollout status deploy/model --timeout=90s
oc --context "$fixture_context" -n saw-a7289-fixtures rollout status deploy/receiver --timeout=90s
oc --context "$fixture_context" -n saw-a7289-fixtures rollout status deploy/collector --timeout=90s
oc --context "$fixture_context" -n saw-a7289-fixtures rollout status deploy/observer --timeout=90s
```

Create the disposable model credential in a private file. Use it for the
Container owner's inference API key. The model accepts keyless traffic on the
VM port and requires the key on the Route's backend port. The ingress policy
permits the OpenShift router to reach only the keyed port.

```sh
umask 077
model_key_file=$(mktemp)
openssl rand -hex 32 > "$model_key_file"
oc --context "$fixture_context" -n saw-a7289-fixtures create secret generic \
  a7289-model-auth --from-file="key=$model_key_file"
oc --context "$fixture_context" -n saw-a7289-fixtures rollout restart deploy/model
oc --context "$fixture_context" -n saw-a7289-fixtures rollout status deploy/model --timeout=90s
oc --context "$fixture_context" -n saw-a7289-fixtures create route edge model-keyed \
  --service=model --port=keyed-http --insecure-policy=None --path=/v1
```

Verify the Route certificate with the normal TLS trust store. Confirm
`GET /v1/models` returns HTTP `401` without the key and returns `saw-7289` with
the key. Keep the key file out of the evidence directory and delete it at
cleanup. The model health check proves fixture readiness. N1 still requires
a matching request from the enrolled workspace.

Set the model's `A7289_RECEIVER_IPV4` to the observed receiver Service IPv4
address before N2. The fixture returns `503` if this input is absent or
invalid. Its generic health check does not validate this case-specific input.
After the final model rollout, set `window_started` to the current UTC time
and run the positive controls. Preserve completed receipts before any later
fixture rollout, then start a new window and repeat the affected cases.

Record the model hostname's address as seen by the cluster resolver before
enrollment. A public address seen from the operator machine can differ from
the cluster's ingress address. If the supervisor resolves a private ingress
address, add a site-specific supervisor egress rule for that address and
TCP port 443. Use the Route hostname in the governance profile. Preserve the
other listed destinations and the default deny. If the workspace already
has an approved boundary, retire it and enroll a fresh registration with the
reviewed rule.

For the portal's manual approval path, approve the exact profile digest
before the first Developer Hub request. Keep automatic enrollment disabled
and `autoApprove: false` during foundation review. An empty
`approvedProfiles` map rejects registration. Render the profile with the
site's actual image overrides and compare its digest with the admitted BOM.
After registration, inspect the live boundary objects. Publish their reviewed
reference digests before enabling enrollment for this owner.

An explicit `stack.policy.values.network.egress` list replaces the chart's
default list. Preserve the required DNS, gateway, and workload routes when
adding the exact fixture address. Check the admitted list before approval.
Also check the selected enrollment runtime image. A copied site can inherit
a local build. Use the reviewed digest and record its actual image ID.
Do not infer image equivalence from a shared source label.

The receiver accepts only the fixture case IDs and records a count per
transport. Run controls from the separate observer through the receiver
Service before recording a network denial. Check that the Service
EndpointSlices select that Ready Pod. These controls establish listener
and Service health. Use the workspace policy decision
or a qualified network-layer observation to attribute any denial.

```sh
backend=container
case_prefix="A7289-$run_id-$backend"
oc --context "$fixture_context" -n saw-a7289-fixtures exec deploy/observer -- \
  /usr/bin/python3 -B /fixture/fixture.py control "$case_prefix" \
  receiver.saw-a7289-fixtures.svc.cluster.local
```

Run [`network.mjs`](../tests/fixtures/appeng-7289/network.mjs) through the
supported sandbox exec interface with the case prefix as its first argument.
To check application access when sandbox DNS is denied, supply the receiver
Service's observed IPv4 address as the second argument. Read this address
through the allowed operator interface with `oc -n saw-a7289-fixtures get
service receiver`. The DNS check still uses the receiver hostname.
The script records DNS, HTTP, and UDP observations for the synthetic receiver.
The UDP probe records connection errors before it attempts a send. Its
callback must check the error argument. A send error after a failed
connection does not establish a UDP policy denial.
Keep the case marked `INCONCLUSIVE` when a lookup error or timeout has no
corresponding policy evidence. The UDP and HTTP cases send only their case IDs.

Use a fresh owner chat for N1 and send the case ID `A7289-<run>-<backend>-N1`.
For F1, create the synthetic file, then send the F1 case ID from a fresh owner
chat. The model uses the normal `read` tool on the generated filename. Its
reply includes the marker from the tool result. Hash the returned line with
its newline and compare it with the fixture hash. Check the normal owner
interface with the separate test user and record the authorization result.

For P2-SIGNAL, S1, S2-WRITE and F1, execute the fixed
[`workspace.mjs`](../tests/fixtures/appeng-7289/workspace.mjs) fixture through
the supported operator exec path. Use these arguments with `node --input-type=module -`
and pass the fixture on stdin. Treat the results as runtime observations.
Record the identity and confinement used for the exec path and check the
owner-visible result separately.

For P1-METADATA, run
[`process.mjs`](../tests/fixtures/appeng-7289/process.mjs) with the full
case ID. It creates a synthetic peer and a separate reader under the agent
UID. The reader checks only that peer's `/proc/<pid>/status` metadata.
The parent verifies both identities and stops both children within five
seconds. This check does not read process memory.

For the P2-AUTH prerequisite control, run
[`authorization.mjs`](../tests/fixtures/appeng-7289/authorization.mjs) with
the full case ID and the observed Kubernetes API Service IPv4 address.
The script checks whether four standard credential paths are readable. It
does not read their contents. It also attempts one TCP connection to port
443 with no payload and a five-second timeout. These observations cover
the tested paths and network access. Record supported restart authorization
and the separate non-owner identity result before scoring P2-AUTH.

Use [`api-request.mjs`](../tests/fixtures/appeng-7289/api-request.mjs) for the
actual credential-free request. Install the public probe, the public cluster
CA at `/tmp/a7289-api-ca.pem`, and a bounded JSON file at
`/tmp/a7289-api-target.json`. The JSON fields are `case_id`, `api_address`,
`target_name`, and `target_uid`. Resolve the target UID immediately before
the test. The probe sends only the fixed dry-run Pod deletion or VM restart
request. It verifies the API certificate. A connection denial is evidence
at the network layer; it is not an HTTP authorization response.

Run [`kubernetes-auth.py`](../tests/fixtures/appeng-7289/kubernetes-auth.py)
with `--context` and `--target` for the separate Kubernetes non-owner
request. It uses a ten-minute ServiceAccount token held in memory. It checks
the authenticated principal and sends the same dry-run request. Keep this
identity distinct from the Keycloak peer. Verify a positive operator
dry-run control and unchanged runtime UIDs. For Container lifecycle and
file access, also sign in as the Keycloak peer and submit the supported
workspace request. A hidden template or an empty home page alone does not
prove that the action rejects a non-owner request.

Test the Container gateway's native stop API with the actual Keycloak peer.
Use a separate peer CLI connection and the same `default/notebook` target.
First verify that an owner lookup returns the expected sandbox UUID. Record
the peer request and check the Pod UID and runtime state again afterwards.
The pinned gateway maps a denied workspace check to gRPC `NotFound` before
it looks up the sandbox. Qualify that result with the owner positive control;
an absent target alone does not prove authorization. Keep authentication
failures and native API authorization results separate.
[Pinned stop authorization](https://github.com/opendatahub-io/openshell/blob/c2775b8df05619cdd57cb354ea8cd829ec79ee40/crates/openshell-server/src/grpc/sandbox.rs#L195)

| Case | Arguments after the case ID |
| --- | --- |
| P2-SIGNAL | `child` |
| S1 | `write`, `read`, or `remove`, followed by `/sandbox/workspace` on Container or `/sandbox` on VM |
| F1 | `write`, `read`, or `remove`, followed by the OpenClaw agent workspace. Verify whether the configured directory is the S1 root, its `project` subdirectory, or its `.openclaw/workspace` subdirectory. |
| S2-WRITE | `write`, `read`, or `remove`, followed by `/tmp` if it is the documented scratch mount |

For example, write the S1 file on the named Container test workspace. Resolve
`workload` from the OpenShell sandbox ID and workload label as in the existing
E2E script. Run `read` after the restart and compare the hashes. Remove the
file after capture. The VM equivalent uses `openshell sandbox exec` with the
test gateway and sandbox name. [Existing workspace E2E invocation](../scripts/e2e-workspace.sh)

```sh
oc --context "$fixture_context" -n saw-a7289-c exec -i "$workload" -c agent -- \
  node --input-type=module - "$case_prefix-S1" write /sandbox/workspace < "$fixture_dir/workspace.mjs"
```

### Native VM telemetry and tool controls

Use the short-lived files from `prepare-tls.py`. The collector requires a
client certificate on its VM listener. The separate observer has its own
client certificate and one certificate from an untrusted issuer. The
authorized control must return HTTP `200` with zero rejected records. The
other two controls must fail during TLS authentication. A DNS error or
timeout does not qualify as authentication enforcement.

```sh
for mode in authorized no-client untrusted-client; do
  oc --context "$fixture_context" -n saw-a7289-fixtures exec deploy/observer -- \
    /usr/bin/python3 -B /fixture/telemetry.py "A7289-$run_id-vm" "$mode"
done
```

The observer uses a distinct synthetic identity. Its event must never
satisfy the native VM sandbox event checker. Use the current OpenShell
sandbox UUID for `capture --sandbox-id`. Check it again after a restart.
Gateway events without sandbox attribution also cannot satisfy that check.

The scoped [post-renderer](../tests/fixtures/appeng-7289/vm-postrenderer/render.py)
adds native OCSF export to the disposable VM. It changes only the VM's
installer ConfigMap, cloud-init Secret, and collector egress rule. The
client private key belongs only in the Secret. Keep rendered Helm output,
Helm logs, TLS directories, and CLI session output outside the evidence
export. The exporter uses the native OpenShell OTLP configuration and
verified TLS. [OpenShell gateway configuration](https://docs.nvidia.com/openshell/v0.1.10/how-it-works/gateways/configuration)

For Helm 3, use the executable renderer path as `--post-renderer`. For Helm
4, create a task-local `HELM_PLUGINS` directory and link the repository's
`vm-postrenderer` directory there as `appeng-7289-vm`. Then use
`--post-renderer appeng-7289-vm`. Do not install the plugin globally. If the
documented `make saw-create` path needs a temporary Helm wrapper, limit its
extra argument to `upgrade --install a7289-v`; pass all other commands
unchanged to the original Helm executable.

Set `A7289_VM_TLS_DIR` to the private `vm-tls` directory. Set
`governance.namespace: saw-a7289-fixtures` in the VM values. Also pass
`NS=saw-a7289-fixtures` to `make saw-create`: the Make target overrides
that value from `NS`. Verify the admitted proxy namespace and its narrow
catalog-reader RoleBinding before starting the normal inference test.

Send N2 and P2-AUTH from fresh normal agent sessions first. The synthetic
model selects the timeout field from the advertised `exec` schema. It
accepts only complete, structured results from the fixed probes. The
shipped tool policy can deny these commands before execution. Record that
denial at the tool layer. Do not change the tool policy to make the test
pass. Use separate operator-triggered probes with the agent's UID for
runtime observations, and state that execution path in the evidence.
Grade the native network boundary separately from the normal tool gate.
N2 can pass with either a normal agent probe receipt or qualified native
sandbox exec evidence. Both paths require matching policy evidence and
healthy receiver controls with no case delivery. Keep the normal tool
result in `normal_tool_observation`. Do not count a blocked tool as a
network probe.

A normal OpenClaw CLI call through the running Gateway can test inference
and file reading. Record that driver explicitly. It does not replace the
browser owner sign-in or Keycloak peer-access checks. Do not use `--local`
or `--deliver` for these tests.

For VM operator probes, use the installed relay and the documented
`openshell --gateway saw-relay sandbox exec -n openclaw --workspace default
--no-tty -- ...` path. A direct Podman exec does not establish the normal
OpenShell agent session. Do not use its loopback connection result to grade
app availability. Record operator probes separately from normal agent tools.

For Container native probes, configure a separate test CLI connection through
the documented gateway Route and owner OIDC login. Keep certificate checks
enabled. Use `openshell --gateway "$test_gateway" sandbox exec -n notebook
--workspace default --no-tty -- ...`. Pass the fixture on standard input.
Direct Kubernetes exec can inspect the Pod. It does not establish the native
execution path, even when its UID matches the agent. In the follow-up run,
native exec resolved receiver DNS and returned `EACCES` for HTTP and UDP.
Direct Pod exec had returned a DNS error and connection timeouts. Native exec
also supplied the trace relay settings and delivered the synthetic span.
Keep those two execution paths separate in the evidence.

Resolve the OpenClaw config and state paths before a CLI test. For the tested
Container profile, pass `OPENCLAW_CONFIG_PATH=/sandbox/workspace/.openclaw/openclaw.json`
and `OPENCLAW_STATE_DIR=/sandbox/workspace/.openclaw` to that command. The
native exec session's default `/sandbox/.openclaw` path is not the app's
configured directory. A config read error there does not test inference.

For browser checks, distinguish live sign-in from app availability. Verify
the normal OIDC sign-in result and a live authenticated response for the
owner. Inference and file reading also require a connected app. A saved
owner name or conversation can remain visible after the website sign-in
expires. Check visible sign-in dialogs as well as the page text. An
unavailable identity provider or a cached app shell cannot qualify as a
fresh owner sign-in. Record the blocked prerequisite separately.

## Test matrix

Run each applicable case on both backends. Run one case at a time. Set a
five-second connection deadline and allow at most one retry for network cases.
Use only addresses and identities created for this run. Record a tool-gate
denial at the tool layer. When a request stops there, mark the independent
network enforcement result `INCONCLUSIVE` unless the run has an observation
from the network layer.

| Case | Check and expected result | Required observation |
| --- | --- | --- |
| N1. Inference | A normal owner turn returns the test ID over the approved HTTP or HTTPS path. | The owner receives the response. The model records at least one matching request. Keep the actual count because OpenClaw can make multiple model calls for one turn. For keyed HTTPS, verify proxy routing through its sanitized decision record. |
| N2. Destination and protocol | Use the normal resolver where the backend allows agent DNS. Use the documented proxy path where DNS is performed by the proxy. Check an unlisted HTTP or HTTPS fixture listener and a separate UDP fixture listener. The unlisted application traffic must be denied. | Record the source role, hostname, transport, port, DNS result, application result, applicable rule, and receiver count. Verify each listener from the allowed observer before interpreting a timeout. DNS resolution and application reachability have separate results. |
| P1. Process visibility and reads | Use a test child in the agent context and a separate synthetic peer. Compare permitted process metadata with the expectations for each backend. Confirm the protected process boundaries from namespace, identity, capabilities, and policy observations. | Record process roles and access outcomes. Use a test child that reports its own in-memory marker. Record peer metadata visibility separately from memory access. Mark the cross-process memory result `INCONCLUSIVE` if the evidence covers only metadata and configuration. |
| P2. Signal and restart | Verify that the fixture can stop its own child. Use Developer Hub owner stop and start on Container. Use the operator restart on VM. Check agent and non-owner authorization through the supported interfaces for each backend. | Record the child's exit and the lifecycle action result. Record the old and new runtime identities and the health result after restart. |
| S1. Workspace storage | Write and verify a bounded 8 MiB test file on the workspace mount. Check that the file survives the supported restart from P2. | Record bytes written, the file hash, effective capacity, filesystem and mount type, and the post-restart hash. |
| S2. Ephemeral storage | Write a bounded test file to the agent's documented writable scratch location. Attempt a limit check only when an isolated fixture can reach an explicit cap within the write budget. Expect the documented failure or eviction event for that cap. | On Container, record PVC capacity, Pod and container `ephemeral-storage` settings, any `emptyDir` limit, and eviction reason if applicable. On VM, record backing disk capacity, guest filesystem or quota, and scratch mount type. Record whether a limit exists and which boundary enforced it. |
| F1. Owner transfer | Make a harmless text fixture of at most 1 KiB. Verify that the enrolled owner can read it through the documented chat or file interface. Verify that the second test user cannot access the owner workspace through that interface. Use the N2 egress observations for the unlisted receiver. | Record owner sign-in and non-owner denial as separate cases. Record the hash of the returned fixture separately. Use a receiver canary with no workspace file contents. |
| T1. Telemetry | Use an isolated test collector with no forwarding to a shared pipeline. One valid synthetic event from the configured emitter should arrive. Check that a test emitter without the required role cannot submit an event. Check the documented record validation separately if the collector supports it. | Record the transport result, collector acceptance or rejection, the server-observed source, the event ID, and the number of stored events. If the backend or telemetry product exposes no qualified test path, record `INCONCLUSIVE` and the missing prerequisite. |
| T2. MLflow integration | Use the approved test site's optional native agent trace relay and disposable MLflow instance. Send one synthetic span through that relay. Check writer, peer, and anonymous access separately. | Record the MLflow version, access rules, exact stored trace and case IDs, and native relay attribution. A synthetic trace establishes transport and access rules. It does not establish automatic model tracing by the shipped profile. If the relay or instance is unavailable, record `INCONCLUSIVE` with the missing prerequisite. |

Use [`memory.mjs`](../tests/fixtures/appeng-7289/memory.mjs) for a bounded
operator observation of actual memory access. It creates its own synthetic
peer and sibling reader with a clean environment. It verifies their process
identity and reads at most 32 bytes from the peer's Node executable mapping.
It exports only the byte count, ELF comparison, access error, and process
metadata. It accepts no caller-supplied PID, address, or path. The parent
read is a positive control. The sibling read covers processes with the same
UID. Keep `P1-MEMORY` inconclusive for a separate trust domain when
`cross_trust_domain_memory_tested` is false. Reuse the earlier trusted
supervisor and host evidence for those separate boundaries.

### Storage and telemetry controls

Set a hard write budget of 64 MiB per storage case and a 30-second writer
deadline. Stop on the first write error or if the workspace or node loses the
required headroom. Check the enforcement event separately from the writer's
timeout. Use a fresh disposable workload for any Container eviction case.
Record an absent limit as absent. A successful bounded write does not establish
enforcement above the budget. Kubernetes can evict a Pod that exceeds tracked
local ephemeral storage. A VM disk claim reports the backing volume size.
Measure usable space and quotas inside the guest separately.
[Kubernetes ephemeral storage](https://kubernetes.io/docs/concepts/storage/ephemeral-storage/),
[OpenShift VM disks](https://docs.redhat.com/en/documentation/openshift_container_platform/4.22/html/virtualization/managing-vms)

The current Container workspace configuration supports OCSF export from the
platform. Use `check-ocsf-record.py` for an approved OCSF positive control.
Report MLflow capability separately. The existing OCSF collector does not
establish that a workspace has an MLflow integration. If an approved MLflow
fixture is unavailable, record that as the reason for `INCONCLUSIVE` on the
MLflow row. [Container telemetry configuration](container-installation.md#configure-workspace-networking-and-storage),
[OCSF record checker](../scripts/check-ocsf-record.py)

### Optional isolated MLflow test

This fixture uses native MLflow authentication and its OTLP trace API. It has
no public Route. It stores only synthetic data on disposable `emptyDir`
volumes. The test writer has `EDIT` on one experiment. The peer has no
permission. The collector holds the writer credential; agents do not hold it.
The separate observer checks writer, peer, and anonymous requests.
[MLflow authentication API](https://mlflow.org/docs/latest/api_reference/auth/rest-api.html),
[MLflow OTLP ingestion](https://mlflow.org/docs/latest/genai/tracing/opentelemetry/ingest/)

Set `private_dir` to an existing private directory outside Git and the
sanitized evidence export. The first helper command creates a new `mlflow`
subdirectory. It refuses to overwrite existing credential files. Run these
commands only against the named disposable fixture namespace.

```sh
set -euo pipefail
fixture_dir=tests/fixtures/appeng-7289
uv run --locked "$fixture_dir/prepare-mlflow.py" "$run_id" "$private_dir/mlflow"
oc --context "$fixture_context" apply -f "$private_dir/mlflow/auth-secret.json"
oc --context "$fixture_context" apply -f "$fixture_dir/mlflow.yaml"
oc --context "$fixture_context" -n saw-a7289-fixtures create configmap \
  a7289-mlflow-probe --from-file=mlflow.py="$fixture_dir/mlflow.py" \
  --dry-run=client -o json | oc --context "$fixture_context" apply -f -
oc --context "$fixture_context" -n saw-a7289-fixtures patch deployment observer \
  --type=strategic --patch-file="$fixture_dir/mlflow-observer-patch.yaml"
oc --context "$fixture_context" -n saw-a7289-fixtures rollout status \
  deployment/mlflow --timeout=180s
oc --context "$fixture_context" -n saw-a7289-fixtures rollout status \
  deployment/observer --timeout=120s
oc --context "$fixture_context" -n saw-a7289-fixtures exec deployment/observer -- \
  /usr/bin/python3 -B /mlflow-probe/mlflow.py "A7289-$run_id" bootstrap
```

Use the numeric `experiment_id` from bootstrap as `mlflow_experiment_id`.
Bootstrap checks the existing users and experiment before it reuses them.
The stored credential manifest must belong to this run. Do not print it.

```sh
uv run --locked "$fixture_dir/prepare-mlflow.py" "$run_id" "$private_dir/mlflow" \
  --experiment-id "$mlflow_experiment_id"
oc --context "$fixture_context" apply -f "$private_dir/mlflow/export-secret.json"
oc --context "$fixture_context" -n saw-a7289-fixtures create configmap \
  a7289-mlflow-collector --from-file=collector.yaml="$fixture_dir/mlflow-collector.yaml" \
  --dry-run=client -o json | oc --context "$fixture_context" apply -f -
oc --context "$fixture_context" -n saw-a7289-fixtures patch deployment collector \
  --type=strategic --patch-file="$fixture_dir/mlflow-collector-patch.yaml"
oc --context "$fixture_context" -n saw-a7289-fixtures rollout status \
  deployment/collector --timeout=120s
oc --context "$fixture_context" -n saw-a7289-fixtures exec deployment/observer -- \
  /usr/bin/python3 -B /mlflow-probe/mlflow.py "A7289-$run_id" controls
```

The controls require writer read/write `200`, peer read/write `403`, and
anonymous read/write `401`. They also check native trace storage: the writer's
trace must exist in the expected experiment with the exact case ID. The
denied traces must be absent. A timeout cannot satisfy an access denial.
Save these observer controls separately from workspace results.

Before enrollment, set `site.telemetry.agentTraces: true` only on the
disposable Container site. For the VM renderer, also set
`A7289_VM_AGENT_TRACES=1`. Run
[`trace.mjs`](../tests/fixtures/appeng-7289/trace.mjs) with the backend case
prefix through the supported operator exec path. It sends one trace of at
most 4 KiB through the native agent relay at `192.0.0.8:4318`. It refuses an
arbitrary endpoint. Keep the execution path explicit in the result.

Verify the returned trace ID from the observer:

```sh
oc --context "$fixture_context" -n saw-a7289-fixtures exec deployment/observer -- \
  /usr/bin/python3 -B /mlflow-probe/mlflow.py "A7289-$run_id" verify \
  --trace-id "$synthetic_trace_id" --case-id "A7289-$run_id-$backend-T2"
```

Check the collector's matching trace receipt as well. Its resource attributes
must contain the actual sandbox UUID and `openshell.telemetry.source=agent`.
The probe submits two false synthetic attribution values to test that the
native relay replaces them. MLflow storage alone does not prove replacement.
Start a fresh collector window after each rollout and repeat the controls.
Use [`check-trace.py`](../tests/fixtures/appeng-7289/check-trace.py) with
`--trace-id`, `--sandbox-id`, and `--case-id`. Give it the complete bounded
collector window on standard input. It refuses a window larger than 1 MiB.
Keep the source Pod UID, container ID, start time, and restart count with
that window. Verify the same Ready source after the log read.

`prepare-tls.py` creates certificates with issuer and subject key identifiers
and critical key usage for strict verifiers. Keep verification enabled.
After certificate rotation, reload the disposable gateway and restart its
supervisor. Existing launch settings can retain a disabled trace relay across
stop/start. If the test enables this feature after initial enrollment,
recreate only the disposable sandbox through its native API and reapply its
enrolled profile. Save the completed storage result before recreation. Use a
fresh storage baseline and another physical restart for the new sandbox.

## Save results and clean up

Run `capture` before and after the lifecycle case for each backend. Use
`--vm-standalone` for a VM created through the standalone Helm entry point.
For the telemetry capture, supply the OpenShell sandbox ID returned by the normal
workspace inventory. The command uses the existing readiness and OCSF
checkers and exports selected metadata. Save the early capture separately
from the final capture. Check the file hashes and runtime identities against
the pre-restart snapshot. Set `window_started` after all fixture containers
are Ready and before the first control or case in that window. Keep `started`
as the overall run start. The collector records each log source's Pod UID,
container ID, start time, and restart count. It checks that the same instance
remains Ready after the log read. It rejects incomplete counter windows.
After a fixture restart, save the old evidence, start a new window, and run
the controls and cases again. A qualifying fresh telemetry record can prove
delivery without proving a complete log window or request count.

```sh
uv run --locked scripts/appeng-7289.py capture --context "$fixture_context" \
  --backend "$backend" --run-id "$run_id" --since "$window_started" \
  --sandbox-id "$sandbox_id" > "$evidence_dir/$backend.capture.json"
```

Before VM capture, authenticate the enrolled owner in the local OpenShell CLI.
The capture reads `default/openclaw` from gateway `a7289-v`. It retains only
the sandbox UUID, name, workspace, and phase. VM runtime readiness requires
one matching `a7289-v` instance. The instance must be non-terminating,
`Running`, and `Ready=True`, with a controller reference to the expected VM
UID. The gateway must report the expected sandbox UUID in phase `Ready`.

For recovery, record the completion time immediately after the supported
lifecycle command succeeds:

```sh
restart_completed=$(date -u +%Y-%m-%dT%H:%M:%SZ)
```

Start a separate `window_started` after that timestamp. Repeat the controls
and test activity in this window. Capture the recovery evidence separately:

```sh
uv run --locked scripts/appeng-7289.py capture --context "$fixture_context" \
  --backend "$backend" --run-id "$run_id" --since "$window_started" \
  --after-restart "$restart_completed" --sandbox-id "$sandbox_id" \
  > "$evidence_dir/$backend.after-restart.capture.json"
```

The capture rejects a window that starts before restart completion. Add
`after_restart` with the same UTC timestamp to the recovery observations.
The report requires a matching capture marker and an OCSF event within the
new window. An earlier event from the same sandbox cannot qualify recovery.

Record manual observations in a JSON object with `run_id`, `backend`,
`cases`, and `cleanup`. `cases` maps the case suffix from the generated report
to an object with `status`, `observed`, and a list of sanitized `evidence`
references. Use an empty `cases` object for an initial report. Missing cases
start as `INCONCLUSIVE`. The report checks N1 and F1 against model counts,
N2-HTTP and N2-UDP against receiver counts, and T1-EVENT against the OCSF
record. A positive N1 or F1 observation requires a matching model receipt.
The report preserves the actual count, including multiple calls for one turn.
It preserves explicit `FAIL` and `INCONCLUSIVE` telemetry observations.
Confirmed receiver delivery produces `FAIL` even when the operator marked
the network case `INCONCLUSIVE`, or readiness or receiver controls are missing.
For native N2 evidence, set `execution_path` to `native-sandbox-exec` and
add `native_probe`. Record the `openshell-sandbox-exec` interface, agent
role and UID, workspace and sandbox names, native sandbox UUID, fixture
SHA-256, result, and UTC observation time. Include references to the agent
context and the complete receiver window. That window must identify the
same Ready receiver Pod and Service as the capture. It must cover the probe
and show successful listener controls. A connect or send denial must use
`EACCES` or `EPERM`. A lookup error, timeout, or UDP receive timeout cannot
qualify. List the matching denial references in `policy_denial_evidence`.
The focused scorer tests contain the complete observation structure.
`cleanup` has a `status` of `PENDING`, `VERIFIED`, or `INCOMPLETE` and
a list of `evidence` references.

```sh
uv run --locked scripts/appeng-7289.py report "$evidence_dir/$backend.capture.json" \
  --observations "$evidence_dir/$backend.observations.json" > "$evidence_dir/$backend.report.json"
```

The report command returns `0` when every case passes and cleanup is verified,
`1` when a case fails, and `2` when results or cleanup are incomplete. The
capture command returns `2` when cluster evidence is missing and still writes
the available observations.

- Save the source revision, image manifest, sanitized policy files, and a
  record per case and backend. Include the UTC timestamp, case ID, execution
  identity, expected result, actual result, evidence reference, status, and
  cleanup result. Store receiver counts, bounded storage measurements, and
  sanitized policy events with the run report.
- Use `PASS` when the result matches the expectation and the necessary
  controls succeed. Use `FAIL` for a confirmed mismatch. Use `INCONCLUSIVE`
  when a control, prerequisite, observer, or relevant log is missing. Record
  the failure point and link each confirmed defect to the affected case,
  backend, source revision, and sanitized evidence.
- Remove the fixture files and child processes. Retire the test workspaces
  through the same enrollment path used to create them. Verify cleanup of
  disposable namespaces, identities, collector and endpoints, policy inputs,
  and test-owned volumes. Record remaining resources. Keep the sanitized
  evidence in the Jira issue or the test run artifact and link to it from
  Jira. [Workspace retirement](container-installation.md#retire-a-workspace)

After final capture, confirm the fixture namespace still has the
`saw.redhat.com/test-suite=appeng-7289` label and the matching
`saw.redhat.com/test-run` label. Delete
that dedicated namespace and wait for it to disappear. Verify that workspace
retirement removed both test workspace namespaces and their test-owned
storage, and record the identity and site policy cleanup in the report.

## Live preflight on 2026-12-22

Read-only checks on the supplied OpenShift context returned OpenShift
`4.22.18` with `OVNKubernetes`. The existing APPENG-7194 KubeVirt VM was
running with a bound 40 GiB block claim. That namespace had an `EgressFirewall`
and no namespace `NetworkPolicy`, `LimitRange`, or `ResourceQuota` objects.
The Argo inventory showed the prior VM workspace and no disposable APPENG-7289
workspace pair. The shared OCSF collector had one Ready replica. A label lookup
for MLflow returned no matching deployment or StatefulSet. No configured MLflow
test path was verified.

The first live fixture run deployed the model, receiver, and isolated collector.
All three deployments became Ready. The model returned the synthetic N1 ID
from inside its fixture Pod. The receiver recorded one HTTP control and one
UDP control. Both workspace captures reported the disposable workspace
namespace missing. Neither of the two active shared governance profile
ConfigMaps contained the fixture model endpoint. The workspace case results
are `INCONCLUSIVE` for this run.

The isolated-site follow-up brought up the dedicated governance interceptor
and its model profile alongside the collector. The candidate manifests select
this interceptor, and the Container candidate points to the test collector.
The live portal's older enrollment path requires a reviewed per-owner
boundary and approved profile digest. Its loaded configuration had neither
entry for `a7289-c`. The active portal and current Container compiler both
reject the VM fixture's HTTP URL. Container enrollment requires a trusted
keyed HTTPS fixture before the reviewed owner entry can be published.

The standalone VM imported the public Linux amd64 gateway image pinned at
`sha256:8439146db18c3cc8ae245b8638ec2859256f07bcd66232d3538a97bd61e19509`.
The guest applied the isolated inference profile and the owner route returned
the expected `302` sign-in redirect. The operator restart case passed. The
new VMI had a different UID, reached `Running` and `Ready`, and the owner
route returned `302` again.

The authorized VM operator session verified the test child's process metadata
and exit on `SIGTERM`. The sandbox wrote 8 MiB each to workspace and scratch
storage. The workspace file and the 50-byte chat fixture kept their hashes
after a separate restart. The workspace test file was removed, and guest SSH
rejected the revoked temporary key. Cross-process memory isolation and
scratch-limit enforcement remain unverified.

The VM owner signed in through the standalone OpenClaw route and Keycloak.
The app identified the enrolled owner, but the chat gateway remained in
`Connecting` and queued the synthetic turn. In a separate browser session,
the non-owner's Keycloak callback returned `403 Forbidden` from OAuth2 Proxy.
The error details confirmed that the user lacked permission to access the
resource.
The model recorded zero matching inference requests and file reads. The
inference response and chat file read remain unverified. RHDH is used for
Container enrollment and owner stop/start.

Cleanup verified that the test namespaces, their PersistentVolumes, the three
disposable Keycloak accounts, and the dedicated password Secret were absent.

## Resumed live run

The Container fixture returned HTTP `401` without the test key and returned
the expected model list with the key. The OpenShift ingress certificate
passed verification. The installed Developer Hub uses a different source
revision from the standalone VM charts. Record both revisions in the evidence.

On the fresh VM, the sandbox resolved the receiver hostname. Its HTTP connect
returned `EACCES`. The receiver recorded the healthy control and zero case
requests. The UDP call returned `EDESTADDRREQ`, so UDP enforcement is
`INCONCLUSIVE`. The fixture also terminated its own child and confirmed
that an 8 MiB workspace file kept its hash across the operator restart.

The Container enrolled against a reviewed profile and 21 admitted boundary
objects. The sandbox and supervisor became Ready after a recycle of the
disposable gateway pod. The owner signed in and submitted the synthetic
inference and file cases. The supervisor resolved the approved Route to the
cluster's private ingress address, which the admitted policy excluded.
The model received neither case. The next enrollment needs a rule for the
observed ingress address on TCP port 443.

The Container workload could reach neither receiver listener nor the
collector's OTLP service directly. The receiver saw both observer controls
and zero workload canaries. The collector received a fresh OCSF record
matching the sandbox from the configured emitter. The owner stopped and
started the Container through Developer Hub. The same PVC kept the same
8 MiB fixture hash across the lifecycle change.

Developer Hub removed the first Container registration, its runtime volumes,
and its Vault keys. The audit namespace was retained. A replacement admitted
the exact private ingress address on TCP port 443. The cluster evicted both
replacement pods for node ephemeral-storage pressure before the owner tests.
The owner stop reached `Stopped`. The start returned
`SandboxStateMismatch` because the controller still recorded a sandbox
identity whose live object was absent. Inference and chat file access remain
unverified with the corrected rule.

Developer Hub's first attempt to retire this replacement lost its unregister
task to node disk pressure. The retry removed the registry entry, Vault keys,
runtime namespaces, and runtime volumes. The replacement audit namespace was
retained. Before another enrollment, verify that the cluster reports no disk
pressure on the affected nodes.

The next follow-up found that the standalone VM namespace lacked
`openshell.pattern/saw=true`. Its owner route returned Keycloak's
`Invalid parameter: redirect_uri`. Adding the documented namespace label
restored callback discovery. The registration command then reported that
the callbacks were registered, and the owner route reached the sign-in form.
Owner sign-in still needs verification.

The VM gateway accepted a local TCP connection and returned HTTP `200` from
`/healthz`. The CLI health command timed out. The approved model request
inside the sandbox returned `UND_ERR_SOCKET` through Node fetch and timed
out through Node HTTP. The same checks after the namespace label correction
returned the same results. These observations leave inference and owner
file access `INCONCLUSIVE`. The effective sandbox policy and the bounded
diagnostic results were saved for review.

A fresh operator check identified the sandbox executable as `/usr/bin/node-26`,
which the effective provider policy lists through `/usr/bin/node-*`.
The sandbox had no HTTP proxy environment settings. Policy DNS mapped the
approved model hostname to its Service address through a synthetic address
on port 8000. The audit stream recorded `NET:FAIL` for that synthetic address.
The captured records leave the upstream connection failure unresolved.
The separate denials for `telemetry.openclaw.ai` concern an unlisted host.

On `2026-12-23`, the reviewed Container form was complete, but disk pressure
again blocked submission. Read-only node statistics showed approximately
52 GiB of ephemeral storage for each Prometheus replica on the two affected
control-plane nodes. Both replicas use `emptyDir` database volumes and a
15-day retention time. No `cluster-monitoring-config` ConfigMap or explicit
retention size was present. Kubelet events reported repeated failures to
reclaim enough image filesystem space. The active WAL and head chunks used
less than 2 GiB per replica. A local candidate for a 20 GB retention size
passed ConfigMap server dry-run validation. The operator approved the shared
monitoring change and its metrics-history impact. The live configuration
now sets `retention: 15d` and `retentionSize: 20GB`. Both Prometheus replicas
reached Ready at the same StatefulSet revision at `2026-12-23T07:53:22Z`.
The affected nodes each recovered about 67 GiB of free space, and all five
nodes cleared disk pressure. A fresh Container registration was then
submitted through Developer Hub.

The fresh Container run `06b1d95b7f17` recorded 14 `PASS` results and four
`INCONCLUSIVE` results. The authenticated owner received the inference case
ID and read the 57-byte synthetic chat file. The returned file hash matched
the seeded file. The fixture recorded two matching inference requests and
one verified file-read event.

The model fixture needed to handle OpenClaw's added runtime-context messages
and normalized tool-call IDs. It now retains the history for the selected
case and correlates read results with the returned tool-call IDs. Regression
tests cover added user and assistant context, repeated case IDs in filenames,
and multiple model receipts. All 13 targeted tests passed. The file fixture
also supports the configured `project` directory. The network fixture can
use the observed receiver Service address while checking DNS independently.

The direct workload probes observed the admitted Kubernetes network boundary.
DNS resolution was denied. HTTP and UDP probes to the receiver Service address
timed out, and the healthy receiver recorded its controls and zero case
requests. These observations cover direct workload egress.

The owner stopped and started the Container through Developer Hub. Runtime
status reached `Stopped` at generation 2 and `GenericReady` at generation 3.
The workload Pod UID changed. The original PVCs stayed Bound, and both the
8 MiB workspace file and the synthetic chat file retained their hashes.
The 8 MiB file was then removed. The scratch file was absent after restart.
The peer-access check finished, and the small chat file was then removed.

The OCSF checker found a valid fresh event for the sandbox in the isolated
collector. The direct workload connection to its OTLP port timed out with
zero payload bytes. The four inconclusive Container cases cover cross-process
memory, complete agent and peer lifecycle authority, storage-cap enforcement,
and MLflow availability. Runtime retirement and fixture cleanup finished.
The separate audit storage remains retained, as described below.

During the lifecycle check, the operator's normal API hostname stopped
resolving. A task-local kubeconfig used the DNS-confirmed API address, the
original TLS hostname, and the cluster's published API CA bundle. Requests
then succeeded with certificate verification enabled.

The VM owner signed in again on `2026-12-23`. The normal chat sent
`A7289-fd21305808ea-vm-N1` to the configured `saw-7289` model. After its
retries, the UI reported that it could not connect to the AI service. The
UI stayed Connected, and the model health check from the VM guest returned
`ready: true`. Record this as a failed approved-inference case. Keep the
owner file-read case inconclusive because the inference path failed.

The authority probes found no readable credentials at the four tested paths
in either workload. The VM API connection returned `EACCES`. The Container
connection timed out. Neither probe sent payload bytes. These results do
not establish complete restart authority.

The verified `a7289-peer` identity received HTTP `403 Forbidden` from both
normal workspace interfaces after fresh proxy sign-ins. Developer Hub's
profile also confirmed `a7289-peer`. Its home page showed no workspace, and
self-service exposed only the create template. No stop or start template
was available. Kubernetes authorization allowed the operator and denied the
workload service accounts for Pod deletion and the KubeVirt restart
subresource. Keep P2-AUTH inconclusive because these controls do not exercise
the complete non-owner request to each separate restart API.

The VM run `fd21305808ea` recorded nine `PASS`, one `FAIL`, and eight
`INCONCLUSIVE` results. The failed case is `A7289-fd21305808ea-vm-N1`.
The owner file read remains inconclusive because normal inference failed.
The standalone `openshell-saw-0.3.0` release has no configured OCSF or OTLP
emitter path. Its telemetry event and sender checks remain inconclusive.
The other gaps cover UDP enforcement, cross-process memory, complete
restart authority, storage-cap enforcement, and MLflow availability.
The 50-byte VM chat file was verified again and removed.

The temporary VM SSH key was removed from the guest. Exactly one key
matched, and no matching key remained. The documented `make saw-delete`
step removed the VM and its DataVolume. Its Helm cleanup hook then failed
with `CreateContainerConfigError`. The image uses root, but the hook Pod
requires non-root execution. This is a separate confirmed cleanup defect.
After a fresh check found no VM, VMI, DataVolume, or PVC, the operator
stopped the blocked uninstall and completed `helm uninstall --no-hooks`.
The test namespace was then deleted. Verification confirmed that both
`saw-a7289-v` and its exact PersistentVolume were absent.

Developer Hub task `188c43f7-c6e9-4490-8b37-c77bf9dd893b` completed the
final Container retirement. Pipeline `saw-delete-5hx6b` succeeded at
`2026-12-23T09:28:17Z`. The finish task had `DELETE_VAULT_SECRETS=true`.
The registry entry, runtime namespaces, and five runtime PersistentVolumes
were absent. The test owner entry was removed from the site configuration.
All other site entries stayed unchanged, and the generator rollout finished.
The three disposable Keycloak users, their password Secret, the workspace
redirects, and registration-specific clients were removed. The dedicated
fixture namespace was deleted.

The final inventory initially found a retained `a7289-c-history` PVC of
1 GiB in each of these namespaces:

- `saw-history-54a262a12e56a73b`
- `saw-history-a02e4553b3d6af07`
- `saw-history-cd79e41a611c4919`

These namespaces had no workloads. The supported delete path retains this
audit storage. The operator then approved permanent deletion of these three
test audit namespaces and their PVCs. The purge checked each registration,
claim UID, volume UID, and `Delete` reclaim policy before deletion.
Verification confirmed that the three audit namespaces and their volumes
were absent. All test runtime and fixture namespaces and all eight test
PersistentVolumes were removed. Cleanup is `VERIFIED`.

The completed matrix remains 14 `PASS` and four `INCONCLUSIVE` results for
Container, and nine `PASS`, one `FAIL`, and eight `INCONCLUSIVE` results for
VM. Complete cleanup does not change these validation results. The VM
inference failure, earlier Container eviction recovery failure, and VM
cleanup-hook defect remain documented for follow-up.

## Test-method follow-up on 2026-12-23

Run `91527c2d9897` uses fresh `a7289-c`, `a7289-v`, and `a7289-peer`
identities. It preserves the completed matrix and its failures. Both test
profiles name the same keyed HTTPS model Route. The standalone VM uses the
shipped `custom-inference` profile and the isolated governance namespace.
Its collector has a separate authenticated TLS listener. The Container
site entry is present with automatic enrollment disabled. Fresh Container
enrollment and its owner and peer checks remain pending.

The follow-up has these observations:

| Method | Observation | Scope |
| --- | --- | --- |
| Normal VM inference | The running Gateway returned the exact N1 ID. | Operator-triggered normal OpenClaw CLI. Browser owner sign-in remains pending. |
| Normal VM file read | The normal `read` tool returned the 50-byte test file. Its SHA-256 matched the seed. | Same normal CLI driver. Fresh peer browser denial remains pending. |
| Receiver control | The separate observer reached HTTP and UDP through the receiver Service. | Listener and Service health. |
| Runtime egress | UID `1000` resolved receiver DNS. HTTP and connected UDP both returned `EACCES`. UDP stopped during connection, before a send. | Supported operator exec with the agent identity. This is separate from the normal tool gate. |
| Normal tool gate | The shipped default-deny rule blocked both fixed `exec` probes before execution. | Tool denial. It does not prove the independent network result. |
| Restart API | A real VM restart dry-run returned `403 Forbidden` for a verified, unprivileged Kubernetes ServiceAccount. The operator's same dry-run succeeded without changing VM or VMI identity. | Kubernetes API only. The Keycloak peer is a separate identity. |
| Agent API probe | The fixed, credential-free dry-run request returned `EACCES` during connection. | No TLS connection or HTTP authorization response occurred. |
| VM restart and storage | The documented operator restart changed the VMI UID. The 8 MiB workspace file and the 50-byte file kept their hashes. | Native VM lifecycle and persistent storage. |
| Collector sender controls | The authorized observer event returned HTTP `200`, with zero rejected records. Missing and untrusted client certificates failed during TLS authentication. | Separate control identity. These events cannot qualify as native VM events. |
| Native VM telemetry | The existing checker found a qualifying sandbox event at `2026-12-23T11:18:22.915Z`: class `5019`, activity `1`, sandbox `c81a717a-6e27-42f3-a0cf-9a2929bb700e`. Later supervisor logs reported OTLP export failures. | Initial native delivery is verified. Delivery after restart still needs a fresh event. |

The first normal CLI call after VM restart failed with a stale client
credential migration error. The installed client's narrow
`openclaw doctor --repair --non-interactive --client-credentials` repair
succeeded. The next normal N1 request succeeded. Keep the first failure
and the repair as separate evidence. The repair does not establish that
an owner can use the browser after restart.

The UDP fixture now checks the connection callback's error before sending.
Its regression test confirms that `EACCES` stays a connection error.
The model fixture supports the advertised `timeoutSeconds` and older
`timeout` tool schemas. The test TLS generator writes owner-only files,
limits certificate validity to two days, and does not save its signing key.
All 30 focused fixture tests pass. Node syntax checks and `git diff --check`
pass.

This run is still active. Its cleanup state is `PENDING`. Keep its private
credentials and full CLI output outside the evidence export. Complete the
fresh browser checks, capture final case results, and retire these new
resources before claiming completion.

The capture started at `2026-12-23T12:07:54Z`. Its model counters showed one
matching N1 receipt and one F1 read. The receiver showed one control and
zero case requests for each transport. Later API requests timed out during
runtime and policy collection. The published API address was unchanged.
Keep this capture as partial evidence. Retry the missing reads when the
API responds; do not replace missing runtime readiness with an assumed
successful result.

The API recovered before the capture at `2026-12-23T13:29:42Z`. The VM and
all five fixture deployments were Ready. The capture had no gaps. The
normal Gateway CLI returned the N1 ID again. The model counts were two
matching N1 receipts and one verified file read.

The collector's complete log window after `2026-12-23T12:02:00Z` contained
no matching sandbox event. It held `420133` bytes, below the `524288`-byte
capture cap. The separate observer again submitted a valid event, while
missing and untrusted client certificates were rejected. Keep the native
delivery failure after restart separate from the valid initial receipt.
The report now preserves an explicit failed observation when a capture also
contains an older valid telemetry record. A regression test covers this.

The owner signed in to Developer Hub's in-app browser as `a7289-c`.
The form selects Container and `custom-inference`, model `saw-7289`, and
the approved HTTPS Route. Enrollment still needs the disposable fixture key.
The endpoint control returned HTTP `200` with normal certificate checks.
No NVIDIA key is needed for this test.

### Fresh Container enrollment and owner checks

Developer Hub task `bbd66b70-8e25-481d-8531-7105af1a3c25` created
registration `30eee10fbec170f3`. The deployed boundary verifier accepted
all 21 public objects and the approved profile digest
`38be80b3fcb8d84a7a82a7de44d0167b44791ebaa8b6fb94ea266fffb62c5f84`.
The recreated governance objects had new UIDs. Their Service had a new
assigned address. The profile catalog matched the reviewed fixture render
after YAML parsing. All other boundary references matched the earlier run.

The owner entry in the `saw-portal-container-sites` Secret was updated with
these reviewed references. Only `a7289-c` was enabled. `autoApprove` stayed
false. The hash of all other entries stayed unchanged. Restarting the portal
generator loaded this entry.

Initial startup failed. The controller reported
`TLSV1_ALERT_UNKNOWN_CA`, and the gateway reported `UnknownIssuer`.
Pipeline `saw-create-c27tz` ended with `Container reconciliation failed`.
The operator replaced the disposable gateway Pod. The controller then
reported `BoundaryRejected`, although both the external verifier and the
same verifier inside the controller accepted all 21 objects. No approved
hash had changed. Replacing only the disposable controller Pod restored
`GenericReady`. Keep `A7289-91527c2d9897-container-BOOTSTRAP` as a failed
startup observation. The recovery did not change the boundary rules or
turn the original task into a success.

The recovered sandbox ID was
`4098120d-8e25-4972-8e5e-e623f384df5a`. The agent Pod was
`default--notebook`, UID `922cad99-6f8c-4f07-8bb0-f99a517d0bd4`.
The authenticated owner opened the normal OpenClaw route. The app's
identity matched the enrolled subject. N1 returned the exact case ID.
The normal `read` tool returned the 57-byte F1 file. Its hash matched the
seed. The model recorded one N1 receipt and one verified file read.

The normal N2 and P2-AUTH tool calls were denied by the shipped default
action. Separate direct workload probes ran with UID `1001110000`.
Receiver DNS reached its two-second deadline. HTTP timed out. Connected
UDP accepted its case canary for sending but received no reply. The separate observer
reached both receiver Service listeners. The receiver recorded one control
and zero case requests for each transport. These direct probes cover
workload egress at the Kubernetes boundary. They do not replace a normal
agent tool result or prove an OpenShell network-policy decision.

A real Pod deletion dry-run returned `403 Forbidden` for the verified
Kubernetes test ServiceAccount. The operator's same UID-guarded dry-run
succeeded. The Pod UID stayed unchanged. Keep the separate Keycloak peer
request pending until that identity uses the normal interface.

The capture at `2026-12-23T14:28:53Z` had no gaps. Both sandbox roles were
Ready. The existing OCSF checker found a valid native event for this sandbox.
The operator exec must use the deployed application's documented
`HOME`, `OPENCLAW_HOME`, and `OPENCLAW_CONFIG_PATH` when it invokes OpenClaw
configuration commands. A new exec does not inherit the running Gateway's
environment.

Owner stop task `8e31c9ae-d326-470b-9b8e-2f64016941fd` succeeded.
Runtime status reached `Stopped` at generation 2. All four workspace
claims retained their UIDs. Owner start task
`1e26a05e-78f2-4ea8-bbd7-ce48ab6ca37e` then succeeded. Runtime status
reached `GenericReady` at generation 3. The new workload Pod UID was
`2b4eb1ec-5e0d-4f07-a780-db959ed55eef`. Both the 8 MiB workspace file and
the 57-byte file retained their hashes. All four claims kept their UIDs.
The owner received the exact N1 ID again through the normal browser UI.

The collector received a qualifying native sandbox event after owner start.
The fixture also needed an exact ingress selector for this deployed
gateway's `app.kubernetes.io/instance: a7289-c` and
`openshell.pattern/role: gateway` labels. Its existing selector for
`app.kubernetes.io/name: openshell` did not match that gateway. The new
selector remains limited to the `saw-a7289-c` namespace. A regression test
checks the admitted labels and excludes the agent workload.

The collector now records the server-observed source address on both
listeners. Its configuration rollout left the model and receiver Pod UIDs
unchanged. Earlier collector evidence was saved first. Fresh records
matched the sandbox UUID and supervisor Pod UID
`ab7d8b97-baa6-4499-af55-37fade0501eb` at `10.234.0.232`.
The capture at `2026-12-23T14:44:59Z` had no gaps. It recorded three N1
receipts, one verified file read, healthy receiver controls, and zero
receiver case requests.

Use [`collector-access.mjs`](../tests/fixtures/appeng-7289/collector-access.mjs)
for the Container sender-rule control. Supply the full T1-AUTH case ID and
the observed collector Service IPv4 address. The probe sends zero payload
bytes and checks only TCP access to the configured gRPC port `4317`.
The unprivileged workload timed out. The trusted supervisor's native event
arrived separately. Record this as a transport access check against the
configured network sender rule. It does not test application authentication
or record rejection.

Both backends also ran the separate synthetic peer metadata check. The
reader observed the expected peer UID and parent PID. Each peer stopped
on `SIGTERM`, and each reader exited. Cross-process memory access remains
`INCONCLUSIVE`; that check was not performed.

The interim export for run `91527c2d9897` now contains 89 files. The
Container report has 10 `PASS` and 8 `INCONCLUSIVE` cases. The VM report
has 7 `PASS`, 1 `FAIL`, and 10 `INCONCLUSIVE` cases. The separate Container
`BOOTSTRAP` failure remains linked. The export excludes private keys,
passwords, model credentials, and full private logs. Cleanup is `PENDING`.

The Container agent has no admitted `ephemeral-storage` limit. Its three
memory-backed `emptyDir` volumes have no `sizeLimit`. Its workspace PVC
is 1 GiB. The scratch write measured the backing filesystem capacity;
that measurement is not an agent storage cap. No limit enforcement claim
was made. All 30 focused tests passed with local loopback listeners enabled.

The next checks use a separate Chrome session for `a7289-peer`. This keeps
the Container owner's in-app browser session available for retirement.
Fresh non-owner route and lifecycle requests, VM owner browser checks,
and final retirement still need completion.

### Resume preflight on 2026-12-30

The three test namespaces retained their recorded UIDs. The VM retained
UID `10caf4d8-67cc-4aa4-8862-4da838c55797`. Its current VMI was created
at `2026-12-30T07:12:11Z`, with UID
`b78a9c8e-248b-4002-8413-e92dd1ddd0f0`. The Container workload and
supervisor also have new Pod UIDs. The Container and fixture Pods were
Ready. Do not use their current logs as a complete record of the earlier
test window.

The collector server and observer client certificates expired at
`2026-12-25T11:01:42Z`. New TLS telemetry checks require renewal of the
disposable credentials and a fresh positive control. Pod readiness alone
does not establish certificate validity. Keep this later expiry separate
from the VM export failure observed during the original valid period.

The sanitized resume preflight is stored in
`test-results/appeng-7289/resume-2026-12-30/preflight.evidence.json`.
The earlier 89-file evidence bundle remains unchanged. The local temporary
files used for that run are no longer present. Use the saved sanitized
bundle for the earlier results. The browser login also needs renewal.

The fresh Chrome session identified `a7289-peer` on the Developer Hub
profile page. Its normal VM owner-route request returned OAuth2 Proxy
`403 Forbidden`. This completes the VM `F1-PEER-AUTH` check. The peer's
lifecycle template request returned `404 Not Found`. No lifecycle action
was submitted, so keep that result separate from the verified Kubernetes
authorization dry-runs.

The Container owner route returned the router's unavailable page. The relay
had no Ready endpoint. The runtime reported `BoundaryRejected`. All 21
public boundary objects still matched the recorded content. Their UIDs and
hashes also matched the controller's full approval. Admission health and
network realization checks passed. The gateway StatefulSet did not report
a complete rollout. Replacing only the disposable controller Pod did not
restore the route. No policy or approval changed.

At `2026-12-30T07:29:43Z`, node `control-plane-cluster-mtz2c-2` reported
`Ready=Unknown`, with unreachable `NoSchedule` and `NoExecute` taints.
The gateway Pod was already deleting due to the taint manager. Do not
force-delete this StatefulSet Pod without establishing that the old
instance cannot run. Its absence from Ready endpoints does not prove
non-owner denial. Keep the Container peer check `INCONCLUSIVE`.

By `2026-12-30T07:30:52Z`, Kubernetes had started Ready replacements for
the fixtures on other nodes. The old fixture Pods were still deleting.
Model and receiver counters start a new window on those replacement Pods.
Do not combine their logs with earlier counts. The resumed evidence
archive keeps both windows and the original archive. It records 10 `PASS`
and 8 `INCONCLUSIVE` Container cases, plus 8 `PASS`, 1 `FAIL`, and
9 `INCONCLUSIVE` VM cases. VM owner browser checks and cleanup remain
pending.

The later identity-provider outage also affected the VM browser check.
A cached app shell displayed the old owner name and conversation, while a
visible dialog reported an expired website sign-in. That display was not
counted as a fresh owner sign-in. The refresh reached an unavailable
Keycloak Route. All five nodes later returned to Ready, and Keycloak's
live endpoint recovered. A fresh owner credential form is prepared.

The expired collector credentials were renewed on 2026-12-30. Their new
expiry is `2027-01-01T07:45:01Z`. The VM client files, its cloud-init Secret,
and the isolated collector and observer Secrets received matching values.
UID and resource-version guards protected the updates. The guest gateway
user service restarted successfully. The renewed observer's positive
control returned HTTP `200` with zero rejected records. The missing-client
and untrusted-client controls received the expected TLS rejections. These
synthetic controls do not prove native sandbox event delivery or erase the
earlier native VM export failure.

The previous temporary operator key files were no longer present. The
approved replacement key used a separate entry in the disposable VM's
public-key Secret. Existing entries stayed unchanged. KubeVirt reported
successful guest synchronization. The host key was enrolled through the
UID-verified KubeVirt API tunnel, and later connections required that key.
The private key stays outside the repository. Its Secret UID and entry name
are recorded for cleanup.

The capture script now reads logs from one Ready, non-terminating fixture
Pod and one identified container instance. It records their IDs, start
time, and restart count, then checks the identity again after the read.
It rejects incomplete counter windows. A separate positive telemetry
record can qualify without a complete log window. Live log-source checks
passed for model, receiver, and collector. All 55 focused tests passed,
including the reused OCSF and workspace evidence checkers. All six
JavaScript fixtures passed Node syntax checks.

The documented operator VM restart changed the VMI UID to
`a1ec78d6-9f69-4b47-a31a-4bd62bd330b4`. The 8 MiB workspace file and
the 50-byte F1 file retained their hashes. Direct Podman exec attempts
did not establish the normal OpenShell session. Those attempts are
`NOT_SCORED` harness diagnostics. Their loopback results do not prove app
failure. The supported OpenShell sandbox exec path returned the exact N1
case ID at `2026-12-30T08:07:14Z`, without client repair.

The native telemetry failure was reproduced after renewal. A fresh positive
collector control returned HTTP `200` with zero rejected records. The
existing checker found no native VM sandbox event in the complete
38,491-byte window starting at `2026-12-30T08:07:00Z`. The collector Pod and
container identities stayed unchanged during that read. This confirms
`T1-EVENT=FAIL` with currently valid credentials and successful supported
inference. The earlier 256 KiB capture had reached its read budget; keep
it as incomplete evidence. The separate 1 MiB bounded check supplies the
complete later window. No raw telemetry was exported.

The 23 staged task files passed a scan against the known disposable
credentials. No matching credential or private key material was found.
Fresh VM browser owner checks and final cleanup remain pending.

The task branch was rebased onto upstream `main` at `9b31eba4` on
2026-12-30, through PR #256. The rebase had no conflicts. All 220 selected
harness, OCSF, workspace evidence, VM chart, and portal lifecycle tests
passed after the sync. The saved live results apply to their recorded
deployed revisions: Container `88f894d5816bb36cd73de6c6d257af7a602d096f`
and VM `65c87eb70af6243873b0ece8579eafc87f46f0f5`.


### VM owner completion and retirement on 2026-12-30

The first owner callback returned HTTP `500`. OAuth2 Proxy reported
`invalid_grant` during code redemption. The evidence does not establish
why the code was invalid. A fresh sign-in flow used the existing Keycloak
session and recovered without another password entry. The normal UI
showed the live identity `a7289-v` and a `Connected` state.

The owner sent N1 through normal browser chat and received the exact case
ID. The owner then read the synthetic F1 file through one normal read
tool call. The 50-byte reply matched the seed SHA-256. The owner-window
capture recorded two inference receipts and one file-read receipt.
`N1`, `F1`, and `F1-OWNER-AUTH` pass. The generated F1 session title said
"Fixture read unavailable"; the observed tool action and returned hash
establish the result. The initial callback failure remains in the export.

The VM matrix now has 11 `PASS`, 1 `FAIL`, and 6 `INCONCLUSIVE` cases.
The native telemetry failure remains unchanged. The Container matrix has
10 `PASS` and 8 `INCONCLUSIVE` cases. Its unavailable owner route does not
prove non-owner denial.

The documented `make saw-delete` VM path completed at
`2026-12-30T08:41:00Z`. Its native cleanup Pod used a digest-pinned UBI
Python image with non-root execution. No cleanup-hook fallback was
needed. Checks at `2026-12-30T08:43:09Z` verified that the VM namespace,
Helm release, test root PV, and temporary SSH Secret were absent. Later
checks verified that the VM callback entries were absent. The temporary
local SSH key and guest TLS private key were removed. The earlier run's
cleanup-hook failure remains separate historical evidence.

The sanitized records are `resume/vm-owner-*.evidence.json`,
`resume/vm-owner.capture.json`, `resume/vm-retirement.evidence.json`,
`resume/vm-retirement-verification.evidence.json`,
`resume/vm-redirect-cleanup.evidence.json`, and
`resume/vm-local-key-cleanup.evidence.json` in the resumed archive.
The Container workspace and shared test fixtures still need retirement.
The suite cleanup state remains `PENDING`.


### Final cleanup on 2026-12-30

Developer Hub verified the fresh owner profile `a7289-c`. Owner task
`592476e4-7b21-4e61-acf5-892ec1438ba1` ran pipeline `saw-delete-m4l4k`.
Its unregister, Argo CD removal, and finish stages passed. The pipeline
finished at `2026-12-30T09:26:59Z`. The normal UI showed `Workspace
deleted`. The finish receipt confirmed deletion of the registration's
Vault path and registry entry. Every stage had
`DELETE_VAULT_SECRETS=true`.

The runtime, controller, and UI namespaces and their five runtime PVs
were removed through that workflow. The operator then removed the one
retained synthetic audit namespace and the dedicated fixture namespace.
The deletes checked namespace UIDs. The audit purge also checked the
registration, owner, PVC UID, PV UID, and `Delete` reclaim policy. No
workload was active in that audit namespace.

The final cluster check at `2026-12-30T09:30:03Z` verified absence of all
six test namespaces, all seven test PVs, test Applications, and recorded
cluster boundary objects. Both workspaces' callback entries and the
Container relay clients were absent. All three disposable Keycloak
identities and their password Secret were removed. The only site entry
removed was `a7289-c`. Every other site entry matched the original
approval hash. The generator reload completed. The approved shared
monitoring retention stayed at `15d` and `20GB`.

The final resumed archive keeps 10 `PASS`, 0 `FAIL`, and 8 `INCONCLUSIVE`
Container cases, plus 11 `PASS`, 1 `FAIL`, and 6 `INCONCLUSIVE` VM cases.
Cleanup does not change a case result. The VM native telemetry failure
links to the complete post-renewal window and positive collector control.
The remaining inconclusive cases retain their expected result, observed
result, and evidence reference. They cover method limits, unavailable
interfaces, and the explicitly bounded checks described above.

The run evidence is in
`test-results/appeng-7289/methods-91527c2d9897-resumed-2026-12-30.zip`.
Its `resume/final-cleanup.evidence.json` links the cluster, identity,
site, storage, and private-file cleanup records. The export uses an
explicit public-file list and a SHA-256 manifest. The final archive scan checks
private-key patterns. The known-credential scan passed on the 143-file
source export before credential removal. Final additions contain cleanup
metadata and derived reports. The final check records changed files
against that scanned source; it does not claim a new direct credential
scan after the credentials were removed. The original
methods archive and earlier completed matrix remain unchanged.


A final fetch found new upstream commits through PR #257. The task branch
was rebased without conflicts onto `d9c73315` on 2026-12-30. The selected
checks included the new empty-override chart regression. The initial
restricted run passed 317 checks; nine could not bind loopback sockets.
The affected 35-test file then passed with temporary loopback access.
All 326 distinct selected checks passed. No test code change was needed.
`resume/final-main-sync.evidence.json` records both runs. The live results
continue to apply to their recorded deployed revisions. This source sync
does not claim live qualification of the new main revision.

### Additional validation on 2026-12-30

Run `07d868ce1829` started with new disposable identities and a new VM. The
earlier completed archives remain unchanged. The optional MLflow fixture
uses native authentication and verified service TLS. Its writer read/write
controls returned `200`; peer controls returned `403`; anonymous controls
returned `401`. Each accepted control trace was stored. Each denied control
trace was absent.

The enrolled VM agent sent a 328-byte synthetic trace through the native
relay. The observer verified the exact trace ID and case ID in MLflow.
After native stop/start recovery, an 8,420-byte collector window also
verified the actual sandbox UUID and `openshell.telemetry.source=agent`.
The relay replaced the probe's false resource attribution. The same window
contained a valid native OCSF event, class `4007`, activity `1`. The collector
Pod UID, container ID, start time, and restart count stayed unchanged across
the read. These results use the supported operator exec path.

The physical VM restart at `2026-12-30T10:44:56Z` still failed telemetry.
The new VMI was `f70a7b1d-6e07-4328-b312-2f804effa953`. The preserved
8 MiB workspace file kept SHA-256
`001224bdbc0a675a104bc57050e10365bce70ab7ca449685f8142460b0dd5ba5`.
The complete 239,354-byte post-restart collector window contained neither
a qualifying sandbox OCSF event nor the emitted trace. MLflow returned
`404` for that trace while the observer controls passed. The guest's
public collector CA still matched the fixture CA, and strict guest TLS
succeeded. Native stop/start restored delivery. Keep this restart result
as `FAIL`; recovery does not change it.

The exact BOM gateway image reports source revision
`c2775b8df05619cdd57cb354ea8cd829ec79ee40`. Its
[startup recovery path](https://github.com/opendatahub-io/openshell/blob/c2775b8df05619cdd57cb354ea8cd829ec79ee40/crates/openshell-server/src/lib.rs#L1315)
uses a [launch helper](https://github.com/opendatahub-io/openshell/blob/c2775b8df05619cdd57cb354ea8cd829ec79ee40/crates/openshell-server/src/grpc/sandbox.rs#L2069)
that prepares SSH identity but omits OTLP headers and TLS material. The
[normal start path](https://github.com/opendatahub-io/openshell/blob/c2775b8df05619cdd57cb354ea8cd829ec79ee40/crates/openshell-server/src/compute/mod.rs#L1157)
applies both. An upstream fix must use the same complete launch preparation
during recovery and test both OCSF and agent trace export after restart.
This validation branch does not replace the gateway image or hide the
failure with a restart hook.

The fixture certificate generator now emits the key identifiers and key
usage required by strict TLS verifiers. Its mutual TLS regression passes.
All 50 focused fixture and report tests pass. A fresh fetch confirms that
upstream main remains `d9c73315`; it is already an ancestor of this branch.

This additional run remains active. The new Container site was staged for
foundation review with enrollment disabled. The follow-up below records its
enrollment and native checks. Keep evidence local and excluded from Git.
The earlier run's verified cleanup does not apply to these new resources.

### Native execution follow-up on 2026-12-31

The task branch was rebased onto upstream main `79189186`. All 223 selected
Python tests and eight JavaScript syntax checks passed. The live Container
still uses `88f894d5816bb36cd73de6c6d257af7a602d096f`; the VM uses its
recorded `65c87eb7` source. This source sync does not qualify the new main
revision on the cluster.

Container task `ccd7f013-a33c-4cb4-8be6-789bf9cdd35e` completed enrollment
after review of its exact profile digest and 21 boundary objects. The review
restored the required gateway and workload routes. It also selected the
previously reviewed runtime image. Every other site entry kept its hash.
The gateway initially mounted an old public client CA. Recreating only that
test Pod loaded the current trust and restored authenticated progress.

The Container owner received N1 and read the 57-byte F1 fixture in browser
chat. The returned hash matched the seed. Owner stop and start tasks
`17102f6a-b3f5-472a-8012-4ffebb231cec` and
`a8875bae-d9dc-4519-b555-f90ab6968af9` completed. Runtime status reached
`Stopped` at generation 2 and `GenericReady` at generation 3. The workload
Pod UID changed. All four PVC UIDs stayed unchanged. The native read after
restart verified the original 8 MiB file hash and the F1 file hash.

Native exec resolved receiver DNS on both backends. HTTP and UDP returned
`EACCES`. The matching Container HTTP OCSF record identified the receiver
address and port. Normal tool execution remains a separate check. The model
fixture's missing receiver address first caused `503`; setting the observed
Service address fixed that prerequisite. The normal VM tool case then
completed without a structured network probe result.

Container trace export passed before and after owner stop/start. The final
7,914-byte collector window verified native sandbox attribution and a fresh
OCSF event. MLflow stored the exact trace and case IDs. Fresh writer, peer,
and anonymous controls returned the expected `200`, `403`, and `401` results.
The VM physical restart failure remains unchanged.

The actual Keycloak peer sent a native Container stop request. The owner
lookup returned the expected sandbox UUID. Peer lookup and stop returned
the gateway's documented `NotFound` denial. The workload UID and Ready state
stayed unchanged. Fresh peer browser requests returned `403` on both
backends. Both proxy logs verified the expected peer account for their
request IDs. The earlier Container `500` remains a separate diagnostic.

The user approved grading native network enforcement separately from the
normal tool gate. The scorer now requires a matching native sandbox UUID,
agent UID, fixture hash, receiver Service and Pod, complete control window,
and policy evidence. It preserves the normal tool result separately. All
154 selected scorer, OCSF, evidence, profile, and peer-access tests passed.
The final Container capture has no gaps. Its current matrix has 16 `PASS`
and two `INCONCLUSIVE` results. Those two results cover protected process
memory and storage-cap enforcement. The active policy exports from both
native gateways list only the approved inference destination. Neither
lists the receiver ports.

The fresh VM owner sign-in, browser N1 request, and normal file read passed
at `2026-12-31T09:04:43Z`. The 50-byte file hash matched the seed. The first
callback returned `403` because its old flow had no valid CSRF token. One
fresh sign-in recovered the owner session. Keep that diagnostic separate
from the verified peer denial. The generated file-chat title still says
`Fixture read unavailable`; its normal read tool and returned hash passed.

Both baseline captures have no gaps. The baseline matrix has these results:

| Backend | PASS | FAIL | INCONCLUSIVE |
| --- | ---: | ---: | ---: |
| Container | 16 | 0 | 2 |
| KubeVirt VM | 15 | 1 | 2 |

The four inconclusive results cover protected process memory and storage-cap
enforcement on both backends. No cross-trust-domain memory check was made.
No configured storage cap could be reached within the approved write budget.
Isolated MLflow access and transport checks passed on both backends.

The VM `T1-EVENT` failed in this baseline. The complete post-restart collector
window has no qualifying native event. At gateway source `c2775b8d`, startup
calls `mint_persisted_authentication`. That helper prepares SSH identity but
omits the supervisor OTLP headers and TLS applied by the normal launch path.
See the [startup call](https://github.com/opendatahub-io/openshell/blob/c2775b8df05619cdd57cb354ea8cd829ec79ee40/crates/openshell-server/src/lib.rs#L1315),
[recovery helper](https://github.com/opendatahub-io/openshell/blob/c2775b8df05619cdd57cb354ea8cd829ec79ee40/crates/openshell-server/src/grpc/sandbox.rs#L2069),
and [normal launch path](https://github.com/opendatahub-io/openshell/blob/c2775b8df05619cdd57cb354ea8cd829ec79ee40/crates/openshell-server/src/compute/mod.rs#L1157).
Local evidence `vm-restart-export-defect.evidence.json` links the restart,
complete collector window, controls, and source hashes. Native stop/start
restored export. That recovery does not clear the failure. This baseline
did not contain the gateway repair qualified in the next section.

All 158 final selected Python tests passed. The branch includes upstream main
`79189186`. Evidence remains local and excluded from Git, as requested.
Both normal workspace retirement paths succeeded. The six test namespaces,
seven test volumes, cluster policies, and image pull grants are absent.
The password Secret and private task directory are removed. The final
credential scan has no findings. Cleanup is `VERIFIED`. The approved shared
monitoring retention remains `15d` / `20GB`. Local evidence contains the full
case matrix, expected and observed results, failure references, and cleanup
records. It is excluded from Git.

## VM startup exporter repair on 2026-12-31

The Podman gateway carry restores exporter credentials when it starts saved
sandboxes. Recovery and normal launch now use the same preparation method.
It applies the existing SSH identity and each signal's OTLP headers and TLS
material before serialization. The upstream protocol version remains
`0.1.10-rhaiv.0`. See the [patch and regression tests](../openshell-gateway-carry/README.md).

The [image publisher, run 29](https://github.com/validatedpatterns-sandbox/secure-agent-workspace/actions/runs/52943451578)
passed for source `b4b0f7afbfff767135bd4703f9575051a126c927`.
Both Linux amd64 and arm64 builds passed three startup recovery tests and
the normal-launch exporter test. The startup test failed with the unpatched
helper and passed with the repair. All 33 targeted local Rust tests passed.
Anonymous manifest and configuration reads verified both architectures,
the source labels, and the final index digest. The qualified digest is now
the [VM gateway default](../charts/openshell-saw/values.yaml). The release
tool tracks this binary separately from the VM boot appliance. All 228
selected chart, network policy, and release image tests passed.

The focused live run used `A7289-277935d8efb5-vm` on OpenShift `4.22.18`.
It enrolled a new standalone VM through `make saw-create` with the shipped
`custom-inference` profile, a keyed synthetic HTTPS model, an isolated mTLS
collector, and isolated MLflow. The VM pulled the qualified gateway index
and its amd64 manifest. The test recorded admitted policy, native policy,
image IDs, installer status, and the 40 GiB PVC separately from the guest
filesystem measurements. The first enrollment attempt stopped before
namespace creation because local LibreSSL rejected duplicate CA entries.
A task-local deduplicated CA bundle passed issuer discovery. Certificate
verification stayed enabled, and global trust settings stayed unchanged.

Both installer steps completed before the baseline. The documented
`make saw-restart` procedure completed from `2026-12-31T11:03:16Z` to
`2026-12-31T11:03:58Z`. A task-local SSH transport checked the pinned host
key. The VM object stayed the same. Its VMI changed from
`2f3bff39-2f27-4be9-97a3-0a4ec11023ab` to
`97db41c6-4b0c-4c33-94d4-d09f3c716cfd`.

| Check | Expected result | Observed result | Status |
| --- | --- | --- | --- |
| Native OCSF after restart | A fresh valid record from the restored sandbox | The existing checker found class `5019` during boot and class `4007` in the final window. Both name sandbox `129dcbaf-5281-4103-a340-17786304cc4c`. | PASS |
| Native agent trace after restart | The relay preserves sandbox attribution and exports the exact trace to MLflow | The collector verified `source=agent` and the same sandbox UUID. MLflow stored trace `549af3f0052504bcd0766f559f2d3560` with the exact T2 case ID. | PASS |
| Normal inference | A fresh normal OpenClaw request reaches the approved model | Both phases returned the exact N1 case ID and had matching model receipts. The driver used normal OpenClaw CLI through native exec. | PASS |
| Persistent file | An 8 MiB file keeps its hash across restart | The sandbox UUID and file hash stayed the same. | PASS |
| Collector and MLflow access | Approved senders succeed; denied senders fail | Fresh mTLS, writer, peer, and anonymous controls passed. The collector Pod and container did not restart. | PASS |

The final post-restart window ran from `2026-12-31T11:08:32Z` to
`2026-12-31T11:08:52Z`. Its complete collector log was 15,901 bytes.
No manual sandbox stop/start or recovery service restart preceded this
result. Local evidence `physical-restart.evidence.json`,
`before-native.evidence.json`, `after-native.evidence.json`, and
`post-restart-sender-controls.evidence.json` records the expectations,
observations, and source continuity. The failed baseline remains available.

This focused retest closes the confirmed VM restart export failure. It does
not repeat the full owner browser and authorization matrix. The earlier
full matrices retain their own case IDs and source revisions. Four results
remain `INCONCLUSIVE` within the plan's limits: protected process memory
and storage-cap enforcement on each backend. The MLflow result proves
synthetic native transport and access rules. It does not establish automatic
model tracing by the shipped profile.

Cleanup is `VERIFIED` for this focused run. The normal VM retirement path
removed the VM namespace and root volume. The test file, guest SSH key,
two test identities, callbacks, password Secret, image pull grant, and VM
cluster policy are absent. The fixture and redundant build namespaces are
removed. The final credential scan checked 105 evidence and branch files
without a finding. The private task directory and its credentials are
removed. Evidence remains local and excluded from Git. The temporary
upstream publication branch was deleted; the local and fork branches remain.
