# Installing container workspaces

Container mode adds a backend to the existing SAW installation and profile
model. VM remains the default. The [architecture](container-workspaces.md)
describes components, trust boundaries and data paths; this page describes
operator inputs and installation. There is no additional SAW workspace CRD.

## Choose the installation owner

| Entry point | Desired configuration | Component lifecycle |
| --- | --- | --- |
| Validated Pattern | An entry in `overrides/saw-users.yaml` | Argo owns the workspace and component Applications. |
| Developer Hub | An authenticated workspace create request | Developer Hub owns the registry entry and Argo owns the component resources. |

Use one entry point for each workspace name. VM, Container and Kata users can
coexist in the same installation. Treat a change of deployment mode as a
workspace migration.

## Install Container or Kata workspaces

Container and ordinary Kata use the pinned OpenShell chart. Each workspace
uses namespace `saw-<name>` and three Applications named `saw-<name>`,
`saw-<name>-gateway` and `saw-<name>-bom`.

1. Check Agent Sandbox, Argo OCI manifest generation, OVN-Kubernetes policies
   and the governance interceptor before creating workspaces.
2. Configure the shared `openshellWorkspace` settings in
   `overrides/saw-container.yaml`. Supply site networking, issuer trust and
   the slot images needed by each workspace profile. Keep the published
   runtime pin or set `openshellWorkspace.reconcilerImage` to an immutable
   digest your cluster can pull. For Kata, prepare the worker pool and confirm
   its RuntimeClass placement. [Kata setup](kata-workspaces.md)
3. [Add a Git user or create a workspace in Developer Hub](#pattern-and-rhdh-enablement).
4. Check the three Applications and `saw-runtime-status` in `saw-<name>`.
   Use the workspace's browser link or run the live E2E check for the selected
   mode in an approved test workspace.

The workspace chart accepts ordinary Container and Kata with local audit.
Azure Peer Pod supervisors additionally require a site-owned approval. See the
[ARO runbook](aro-confidential-supervisor.md) for reservation and the outstanding
qualification gates. Signed audit receipts are not supported on this path.

### Workspace resource budgets

Git and Developer Hub use the same Container and Kata budgets.

| Container | CPU request | CPU limit | Memory request | Memory limit |
| --- | ---: | ---: | ---: | ---: |
| Agent in each sandbox | `500m` | `2` | `1Gi` | `4Gi` |
| OpenShell gateway | `100m` | `1` | `256Mi` | `1Gi` |
| Containers and init containers without explicit settings | `100m` | `1` | `128Mi` | `1Gi` |

To override the defaults, merge the following example into
`overrides/saw-container.yaml` before creating a workspace.

```yaml
openshellWorkspace:
  agentResources:
    requests: {cpu: 600m, memory: 1Gi}
    limits: {cpu: "2", memory: 3Gi}
  gatewayResources:
    requests: {cpu: 1500m, memory: 256Mi}
    limits: {cpu: "2", memory: 1Gi}
```

Each agent binding requires CPU and memory limits. Optional agent requests
and `ephemeral-storage` quantities pass through to the Kubernetes driver.
Quote numeric CPU quantities. Keep requests at or below limits and check
the rendered gateway StatefulSet with a server-side dry run before rollout.

The companion installs the `saw-workspace-limits` LimitRange in the owner
namespace before launching the reconciler. Kubernetes fills in missing
resource fields on newly admitted containers, including the supervisor and
bootstrap init containers. Explicit settings take precedence. Resolve any
competing Container defaults before rollout because Kubernetes can select
either LimitRange when multiple defaults exist.

### Check Argo access before creating a workspace

Verify that the `saw-upstream` AppProject permits the rendered destinations and
kinds. On the destination cluster, check the identity the Argo Application
controller actually uses to sync each Application. Use the parent Application's
destination identity for `saw-users` changes. These checks cover Kubernetes
authorization and admission.
Verify Argo repository access, manifest generation, and sync separately.

The gateway source is `oci://quay.io/ai-openshell/charts/openshell` version
`0.1.12`. Its native OCI Application uses `path: .` and the manifest digest
`sha256:b54e51396fbbbb1ef00b9272590a261c62455ea880ce6f6c0f4c15dbcb3afd94`
as `targetRevision`. The Helm content layer has a separate digest,
`sha256:fd73cb6ddf84e15ac0be05831f9f405408b0d8c92d9ce2f96cf34197b633e7fb`.
Container and Kata intentionally use chart `0.1.12`, the earliest published
chart version, with Open Data Hub gateway and supervisor binaries
`0.1.10-rhaiv.0`. Their image digests match the VM installer BOM. SAW sandbox
images have their own digest pins. Use only chart settings supported by the
`0.1.10-rhaiv.0` gateway. The chart suite verifies the content layer and the
effective gateway, companion and relay manifests for both modes. It also checks
that both Open Data Hub image digests and the compiler's `gatewayVersion` agree
with the VM BOM, whose versions the VM installer checks against the installed
binaries.
[Argo CD native OCI format](https://argo-cd.readthedocs.io/en/release-3.1/user-guide/oci/) ·
[Pinned chart checks](../tests/charts/test_openshell_helm_chart.py)

When adopting a newer Open Data Hub build, update the gateway and supervisor
image digests, compiler `gatewayVersion`, governance interceptor build, and
upstream chart pin if required in the same change. Run the VM, Container, and
Kata end-to-end suites before qualifying the new pins.

Fetch the chart with Helm 3 and compare the printed OCI manifest digest with
the pin above. Run the regular chart tests against that archive. The suite
independently verifies the downloaded chart content before rendering both
workspace modes.

```sh
helm pull oci://quay.io/ai-openshell/charts/openshell --version 0.1.12 --destination /tmp
SAW_UPSTREAM_OPENSHELL_CHART=/tmp/openshell-0.1.12.tgz uv run --locked pytest -q tests/charts/test_openshell_helm_chart.py
```

Confirm that the target Argo repo-server can render the normal gateway
Application's native OCI source and that the destination can discover the
Agent Sandbox API. Check Argo comparison and sync on the disposable workspace
before accepting real workloads.

Before admitting a disposable owner, render the Kubernetes manifests from the
pinned parent and workspace Application sources using the site's actual values.
Use the resulting namespace, kind, name, and verb for each check. Include
cluster-scoped ValidatingAdmissionPolicies and bindings, AdminNetworkPolicies,
ClusterRoles and bindings, and the resources in both shared namespaces below.

| Namespace | Rendered resources | Operations to verify |
| --- | --- | --- |
| `openshellWorkspace.governanceNamespace` | NetworkPolicy `saw-<name>-gateway-from-workspace` | Sync and Argo delete |
| `openshellWorkspace.relay.keycloakNamespace` | For each browser slot, the relay identity Job `ui-<id>-create-identity-<revision>`, ServiceAccount `ui-<id>-identity`, ConfigMap `ui-<id>-identity-<revision>`, and Role and RoleBinding `ui-<id>-registration-state` | Sync and Argo delete |
| `openshellWorkspace.relay.keycloakNamespace` | Relay receipt Secret `ui-<id>-registration-state` | Sync. The `Prune=false,Delete=false` annotation retains the receipt for verified Keycloak client cleanup. |

Check `create` for each new resource type, `patch` for server-side apply, and
`delete` by exact name for resources Argo prunes or removes. Check `update`
where the owning sync uses it. Server-side apply still requires `create` when
the object is absent. Kubernetes RBAC cannot restrict `create` with
`resourceNames`. If the check fails, have the platform operator approve a
scoped way to provision the exact manifests before proceeding.

Run the checks with the destination identity's approved credentials, or use
`--as` and `--as-group` for its actual identity and groups if the operator is
authorized to impersonate them. The example uses contexts configured with the
actual sync credentials and the default site names. Put the rendered resources
in the two dry-run files and omit the Application objects themselves. Preserve
the RBAC `rules`, `roleRef` and `subjects`. Dry-run the shared-namespace
resources before sync. Check the parent's sync mode as well if it differs
from server-side apply. A successful `oc auth can-i` for
a Role or RoleBinding alone does not exercise RBAC privilege-escalation and
binding checks on the requested rules and subjects.

```sh
oc --context "$workspace_context" auth can-i create networkpolicies.networking.k8s.io -n openshell-agents
oc --context "$workspace_context" auth can-i patch networkpolicies.networking.k8s.io/saw-alice-gateway-from-workspace -n openshell-agents
oc --context "$workspace_context" auth can-i delete jobs.batch/"$rendered_identity_job" -n saw-keycloak
oc --context "$workspace_context" apply --server-side --dry-run=server -f "$rendered_workspace_shared" -o name
oc --context "$parent_context" apply --server-side --dry-run=server -f "$rendered_parent_shared" -o name
```

A controller with only workspace access can sync the BOM while the gateway
waits for governance and the relay identity Jobs never start. Keep the
required permissions through retirement. Verify the three Applications and
namespace disappear without clearing finalizers by hand.

### Workspace TLS and operator renewal

The upstream chart's `pkiInitJob` creates the server, ordinary peer and sandbox
JWT Secrets on the first gateway sync. Its Helm hook runs before the gateway
workload. On later syncs it reuses those Secrets. The companion Application
installs the workspace admission policies before allowing API traffic. Its
operator signer waits for public projections from all three Secrets. The
gateway waits for the companion's client trust bundle and credential KEK.
Sync both Applications together. Their sync waves are independent.

Stock certgen grants its dedicated ServiceAccount namespace-wide Secret
`get` and `create`. The pinned chart has no option to narrow these reads.
Admission restricts this account to the Job controller's named certgen Pod,
pinned binary, exact arguments and API token projection. Only three Secret
names and payload shapes are allowed for creation. The stock Job deadline is
five minutes. Its Role can outlive the Job. Do not grant anyone permission
to mint tokens for this account or use it for another workload.

The peer certificate has `OU=openshell-user`. The companion issues a separate
90-day `OU=operator` client certificate for the reconciler using a dedicated
workspace signing CA. The gateway listener uses `OPENSHELL_TLS_CLIENT_CA` to
load both public client CAs. Its peer client, supervisors, relay and
reconciler verify the server against the stock CA alone. The operator signing
key stays in the signer's named Secret. No gateway, certgen or runtime Pod
mounts it. The signer receives only public stock certificates and the JWT
public key and ID. [Operator signer](../charts/saw-container-workspace/templates/pki.yaml)
and [admission policies](../charts/saw-container-workspace/templates/admission.yaml)
define these restrictions.

Keep the separate operator identity for the current reconciler. Its gRPC
client authenticates with mTLS for workspace, provider and sandbox operations.
The dedicated CA lets the companion issue the operator certificate using only
public material from stock certgen.
For APF, the Kubernetes driver rules require `saw:gateway-operator`, which APF
derives from the authenticated gateway's operator principal. A Keycloak
service account with `openshell-admin` would need bearer-token support in the
reconciler and validation of its RPC permissions and governance policies with
both the interceptor and APF before replacing the certificate.

Renew before the operator leaf's `NotAfter`. During a maintenance window,
delete only Secret `saw-<name>-gateway-reconciler-tls` in `saw-<name>` and
fully sync the `saw-<name>` Application. After recreation restart Deployment
`saw-<name>-gateway-reconciler` to remount the immutable Secret. Expect a
brief pause in reconciliation. Check the new leaf's serial, expiry and issuer,
verify that both CA fingerprints and the JWT key ID are unchanged, and check
that `saw-runtime-status` advances. No gateway restart is required. The older
leaf remains valid until expiry.

Keep a secured backup of workspace credentials. The stock hook writes the
three Secrets separately. If interrupted between the two TLS writes it fails
closed on retry. It can generate a missing JWT when both TLS Secrets exist.
Restore missing stock material from backup before retrying an established
workspace. Never delete stock Secrets to force a new CA or repair a live
workspace.

### Configure workspace networking and storage

Set `openshellWorkspace.companionNetwork.api.priority` for the API policy family and
`openshellWorkspace.network.priority` for the supervisor policy family. Each priority is
site-wide. The per-workspace policies match exact, disjoint namespace names.
Within each namespace, API access selects labelled platform Pods without a
boundary role, and the supervisor policy selects only the current gateway's
supervisors. Review the installed cluster policies for overlapping selectors
and set deliberate precedence for any policy that can affect the same traffic.
[OpenShift AdminNetworkPolicy guidance](https://docs.redhat.com/en/documentation/openshift_container_platform/4.20/pdf/network_security/OpenShift_Container_Platform-4.20-Network_security-en-US.pdf#page=37)

The chart reads `openshellWorkspace.storage` for explicit classes. Use
`gatewayClass` for the gateway's SQLite volume, `reconcilerClass` for the
controller ledger, `workspaceClass` for sandbox data and local audit, and
`sharedClass` for the read-only sandbox gate backed by a ReadWriteMany volume.
When an approved profile has a gated slot, `make saw-init` requires that exact
StorageClass. An empty `sharedClass` uses `saw-shared`. Empty
RWO class settings use the cluster default. The relay identity runs before
slot PVCs, and the PVCs and first consumers share an Argo sync wave so that
`WaitForFirstConsumer` can bind them.

Anonymous OpenShell product telemetry is disabled. The workspace configuration
exports OCSF events to the pattern collector on TCP 4317.
`openshellWorkspace.telemetry.collector` scopes gateway and supervisor egress to the collector
Pods. Set it to `null` when the site supplies its own egress rules. An empty
`openshellWorkspace.telemetry.ocsfEndpoint` disables OCSF export.

The gateway uses plaintext gRPC for the existing in-cluster governance
interceptor. NetworkPolicies limit the path to the workspace gateway and the
configured interceptor pods on TCP 18081. The gateway fails closed when the
interceptor is unavailable.

Set `openshellWorkspace.oidc.caBundle` for a private issuer CA. The gateway mounts a workspace
ConfigMap and the relay uses the same verified PEM trust unless its own
`openshellWorkspace.relay.caBundle` is set. A site can instead reference an existing workspace
`openshellWorkspace.oidc.caConfigMapName` with a `ca.crt` key. For a private upstream proxy,
set `openshellWorkspace.proxy.caBundle`, or `openshellWorkspace.proxy.caConfigMapName` for a pre-provisioned
bundle and `openshellWorkspace.proxy.caKey` if its key differs from `ca.crt`. Also configure
Keycloak trust for the platform owner resolver and Developer Hub when required.

The site approves the profile, slot images and inline harness digest. The
owner can select a model for the approved provider and stop or start the
workspace in Developer Hub. For Git, commit public `modelInputs` and increase
`restartGeneration` to apply a new selection to an existing workspace. The
reconciler publishes model changes through the trusted gate and restarts the
existing sandbox IDs. For custom inference, set the site's `customInferenceURL`
to the governance-approved endpoint and supply the model name on intake.
Changing an existing workspace's profile or slot image requires a separately
qualified sandbox replacement path.

### Qualify workspace isolation

Before admitting real credentials, use an approved disposable workspace to
confirm restricted SCC admission, workload and supervisor policy enforcement,
CA-only supervisor projection, and denial of cross-owner access and indirect
Secret mounts. Verify issuer, proxy, DNS, API, governance and telemetry
connectivity. Exercise a governance outage and check that gateway requests
fail closed.

The reconciler checks the live namespace, attachment identities, named
network policies and fail-closed admission before it starts or modifies a
workspace. These checks protect the independently synced Applications.
Verify placement for both Kata guests, workload restart and PVC retention.
Repeated syncs and operator renewal should preserve the public CA fingerprint,
JWT and KEK. [Runtime boundary checks](../kubernetes-runtime/saw_kubernetes/reconcile.py)

```sh
make e2e-workspace OPENSHELL_SAW_NAME=alice DEPLOYMENT_MODE=container
```

### Retire a workspace

For a Git-managed workspace, remove the user from
`overrides/saw-users.yaml` and sync. By default the workspace Applications
and namespace are pruned. An entry with `pruneOnRemove: false` retains the
workload resources when the user is removed. Use Developer Hub's delete action
for a self-service workspace and wait for its delete run to finish.

Keep Argo CD, Keycloak, and the portal running during retirement. Export any
required local audit evidence before deleting the workspace. Git-managed Vault
values remain under operator control. Check relay cleanup in Keycloak and the
retained receipt Secrets. A failed cleanup hook can leave those resources
after the workspace Applications disappear. Confidential deployments from an
earlier release also need their attestation approvals, credentials and Trustee
mappings revoked. [Confidential revocation](confidential-supervisor.md#qualification-and-lifecycle) · [Trustee bridge retirement](trustee-credential-bridge.md#failure-removal-and-trust-boundaries)

## Shared platform prerequisites

Use the standard [pattern installation](../README.md#installation). Prepare
Agent Sandbox, Argo CD native OCI, OVN-Kubernetes, Keycloak, Vault and External
Secrets. Check the default RWO storage class and the shared RWX class before
using a gated profile. Developer Hub also needs the portal's Vault writer
and verified Keycloak integration.
[Developer Hub setup](self-service-portal.md#setup) ·
[Networking and storage](#configure-workspace-networking-and-storage)

Some clusters resolve the Keycloak issuer Route to an ingress virtual IP
outside the ingress router Pods selected by the default egress rules. Check
issuer DNS from the cluster and verify the Route's certificate against its
hostname. If an ingress VIP is required, add only its exact network address
and TCP 443 to the existing rules under
`openshellWorkspace.companionNetwork.gateway.egress` and
`openshellWorkspace.relay.egress`. Preserve the existing gateway and relay
peers. Keep the issuer hostname for TLS verification.

## Pin the built components

The [OCI source](#check-argo-access-before-creating-a-workspace) fixes the
gateway templates. The default runtime pin is `bootstrapImage` in the
[companion chart values](../charts/saw-container-workspace/values.yaml). A site can set
`openshellWorkspace.reconcilerImage` to another immutable digest, such as a
mirror of the same artifact. The effective gateway and supervisor pins are
in `charts/saw-users/files/openshell-gateway-values.yaml`. Set site-owned
slot image references under `openshellWorkspace.profiles` in
`overrides/saw-container.yaml`. Review gateway, supervisor, reconciler and
slot compatibility together before rolling out a change.
[Runtime image builds](container-images.md)

## Pattern and RHDH enablement

### Minimal static entries

Create the owner's Keycloak account and provision the credentials for the
selected profile under `secret/data/hub/saw-<name>`. The standard Keycloak
integration verifies the owner's subject. For a Git workspace with an
externally managed issuer, set `openshellWorkspace.oidc.external: true` and
supply the platform-verified `ownerSubject` on the user entry.

Add one entry in `overrides/saw-users.yaml`. The site defines the available
profiles in `openshellWorkspace.profiles`.

```yaml
users:
  - name: alice
    profiles: [data-science]
    values:
      deployment:
        mode: container
```

Use `mode: kata` for a prepared Kata pool. Commit the entry to the branch
Argo follows and check the workspace:

```sh
oc -n vp-gitops get applications.argoproj.io saw-alice saw-alice-gateway saw-alice-bom
oc -n saw-alice get configmap saw-runtime-status
```

For a Git-managed workspace, change `desiredState` to `Stopped` or `Running`
through the same entry. Change public `modelInputs` and increase
`restartGeneration` to apply a new model selection to an existing workspace.

### Create a workspace in Developer Hub

Enable the available modes in `portal.deploymentModes`. Developer Hub uses the
shared `openshellWorkspace` profile and placement settings and the
installation's Vault writer configuration. Sign in and use the workspace
creation form to select Container or Kata and a profile. For an authorized
create-for-user request, choose the verified owner through the form. Follow
the workspace page for readiness, browser links and lifecycle actions.

The new Argo retry policy applies to Git-managed workspaces and newly created
Developer Hub workspaces. Existing Developer Hub Applications keep their
original retry settings.

## Workspace updates

Use the same Git entry or Developer Hub workspace page to stop and start a
workspace. Check the runtime status for acknowledgement and record the sandbox
and PVC identities before changing its state. Starting a stopped workspace
should keep those identities and its data. Follow the
[Kata lifecycle checks](kata-workspaces.md#verify-stop-and-start) for placement
and persistence evidence.

<a id="external-cli-access-opt-in-gateway-route"></a>

### External CLI access (optional gateway Route)

Container and Kata gateways serve browser relays within the cluster. To
enable a passthrough Route for new workspaces, set the shared value:

```yaml
# overrides/saw-container.yaml
openshellWorkspace:
  gatewayRoute: true
```

The Route host is `saw-<name>-gateway.apps.<clusterDomain>`. Certgen includes
that host when it issues the server certificate. Verify the Route against the
public CA in `saw-<name>-gateway-public-ca`. An existing workspace created
without the Route host needs a coordinated certificate change before external
clients can use that host.

## Earlier releases

Use the documentation at the Git revision that manages an existing
enrollment-based workspace. The current chart serves ordinary Container and
Kata with local audit. Earlier confidential and signed audit configurations
have separate procedures.
[Earlier installation guide](https://github.com/validatedpatterns-sandbox/secure-agent-workspace/blob/a596bb5a2f9cc161c1f9fce6b655deaa41573eb2/docs/container-installation.md) ·
[Confidential supervisor](confidential-supervisor.md)

### Re-enrollment after a compiled-plan change

Re-enrollment applies to the earlier plan-pinned workspace controller.
[Earlier re-enrollment procedure](https://github.com/validatedpatterns-sandbox/secure-agent-workspace/blob/a596bb5a2f9cc161c1f9fce6b655deaa41573eb2/docs/container-installation.md#re-enrollment-after-a-compiled-plan-change)

### Audit receipts

The current chart sends best-effort OCSF events and keeps the sandbox's
local audit log with workspace data. Signed fail-closed receipts and
retained external history require the earlier qualified chart.
[Earlier audit receipt configuration](https://github.com/validatedpatterns-sandbox/secure-agent-workspace/blob/a596bb5a2f9cc161c1f9fce6b655deaa41573eb2/docs/container-installation.md#audit-receipts)
