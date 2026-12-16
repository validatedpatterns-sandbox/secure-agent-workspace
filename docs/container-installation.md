# Installing container workspaces

Container mode adds a backend to the existing SAW installation and profile
model. VM remains the default. The [architecture](container-workspaces.md)
describes components, trust boundaries and data paths; this page describes
operator inputs and installation. There is no additional SAW workspace CRD.

## Choose the installation owner

| Entry point | Desired configuration | Component lifecycle |
| --- | --- | --- |
| Validated Pattern | An entry in `overrides/saw-users.yaml` | Argo owns the workspace and component Applications. |
| Developer Hub | An authenticated workspace create request | Developer Hub owns the registration and Argo owns the component resources. |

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

The current workspace chart accepts ordinary Container and Kata with local
audit. Confidential Kata and signed audit receipts require the earlier
qualified release. The current chart rejects those settings at render time.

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
The OCI pin fixes the upstream templates. The Open Data Hub gateway and
supervisor images and the SAW sandbox images each have their own digest pin.
The chart suite verifies the content layer and the effective gateway, companion
and relay manifests for both modes.
[Argo CD native OCI format](https://argo-cd.readthedocs.io/en/release-3.1/user-guide/oci/) ·
[Pinned chart checks](../tests/charts/test_upstream_openshell_helm.py)

Use Helm 3 and an installed project Python environment. The following commands
use an already verified OpenShell archive and require no cluster access:

```sh
uv run --locked python scripts/ci/check_upstream_openshell.py --chart /tmp/openshell-0.1.12.tgz --mode container
uv run --locked python scripts/ci/check_upstream_openshell.py --chart /tmp/openshell-0.1.12.tgz --mode kata
uv run --locked python scripts/ci/check_upstream_openshell_argo.py
```

Confirm that the target repo-server can render the native OCI source and
discover the destination's Agent Sandbox API. The optional read-only server
probe accepts an existing synthetic Application and an approved Argo CD
context through `--argocd-app` and `--argocd-context`.
[Synthetic Application](../tests/fixtures/upstream-openshell-application.yaml)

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

The workspace sync runs the pinned OpenShell gateway's certgen command to
generate the workspace CA, gateway certificates and sandbox JWT signing keys.
Certgen runs in memory without a Kubernetes token. The workspace signer saves
the same stock credentials across interrupted syncs and deletes its temporary
seed after issuance. It signs a separate 90-day mTLS client certificate with
`OU=operator` for the reconciler. The signature uses the workspace CA. The
gateway mounts its own server and peer credentials. The supervisor projects
only `ca.crt` from the peer Secret. The signer can read only the exact
workspace issuance Secrets, and admission restricts its writes. The next
sync wave publishes the CA-only trust bundle used by the gateway and relay
and initializes the workspace KEK.
[PKI Job](../charts/saw-container-workspace/templates/pki.yaml) ·
[Admission policies](../charts/saw-container-workspace/templates/admission.yaml)

Renew the operator certificate before its `NotAfter` date. During a workspace
maintenance window, delete only Secret `saw-<name>-gateway-reconciler-tls` in
`saw-<name>`, then run a full sync of the `saw-<name>` Application to execute
the PKI hook. After the Secret is recreated, restart Deployment
`saw-<name>-gateway-reconciler` in that namespace and verify that the
workspace status advances after the restart. The renewed leaf has a new key
and the original workspace CA. Existing gateway, peer and JWT credentials
are retained. The earlier operator leaf remains valid until its own expiry.

Keep a secured backup of the retained workspace credentials. The gateway
server and peer certificates use the stock certgen validity. Recover any
missing stock certgen credentials from backup, or provision a replacement
workspace with a new CA and migrate its consumers together. A workspace
previously provisioned with a different issuer requires a coordinated
replacement of its PKI.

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
JWT and KEK. [Runtime boundary checks](../kubernetes-runtime/saw_kubernetes/mounted_reconciler.py)

```sh
make e2e-workspace OPENSHELL_SAW_NAME=alice DEPLOYMENT_MODE=container
```

### Retire a workspace

For a Git-managed workspace, remove the user from
`overrides/saw-users.yaml` and sync. By default the workspace Applications
and namespace are pruned. An entry with `pruneOnRemove: false` retains the
workload resources when the user is removed. Use Developer Hub's delete action
for a self-service workspace and wait for it to finish before reusing the
workspace name.

Keep Argo CD, Keycloak, and the portal running during retirement. Export any
required local audit evidence before deleting the workspace. Git-managed Vault
values remain under operator control. Check relay cleanup in Keycloak and the
retained receipt Secrets. A failed cleanup hook can leave those resources
after the workspace Applications disappear. Confidential deployments from an
earlier release also need their attestation approvals, credentials and Trustee
mappings revoked. [Confidential revocation](confidential-supervisor.md#qualification-and-lifecycle) · [Trustee bridge retirement](trustee-credential-bridge.md#failure-removal-and-trust-boundaries)

## Shared platform prerequisites

The detailed enrollment, projector and receipt-audit settings in the sections
below describe deployments pinned to the earlier workspace charts. Use the
[current installation steps](#install-container-or-kata-workspaces) for a new
Container or Kata workspace.

Start with the SAW platform services: Keycloak/owner accounts, governance,
Vault and External Secrets, image availability and OpenShift GitOps. The
container Make path uses GitOps even when the root chart is installed manually.
It does not require KubeVirt for its workload. Keep KubeVirt installed when also
hosting VM workspaces.

Additional requirements:

- OpenShift with enforced `AdminNetworkPolicy` and native
  `ValidatingAdmissionPolicy`; the baseline is OpenShift 4.22+ with OVN-Kubernetes.
- The pinned stock Agent Sandbox controller and `agents.x-k8s.io/v1beta1` API.
  Install [charts/agent-sandbox](../charts/agent-sandbox) once per cluster, or
  reuse a compatible platform-owned installation. Do not adopt an existing
  release or replace its CRDs from a per-workspace install.
- Argo CD ApplicationSet plugin generators, a project permitting the configured
  destinations/resource kinds, and permission for Argo to manage the runtime,
  shared control, and retained history namespaces. The earlier projector's
  namespace is separate from Argo CD and labelled `argocd.argoproj.io/managed-by`.
- RWO storage for gateway state, workspace data, the controller ledger and the
  tool gate's audit log. With [audit receipts](#audit-receipts), also a shared
  filesystem class for the audit exchange.
- Reachable DNS, Kubernetes API, trusted OIDC issuer, governance, registry and
  approved provider endpoints. No cluster addresses are configured: see
  [Network access and storage](#network-access-and-storage).
  Workspaces share one AdminNetworkPolicy priority (each policy selects only
  its own namespace); enrollment refuses a workspace if any other policy
  covering its namespace comes at or before it.
- `oc`, Helm 3 and `uv` on the installation machine. Provider credentials stay
  in Vault; local files and Git contain references and public configuration.

Argo CD can retain an older list of API versions after the stock Agent Sandbox
CRD is installed. For a generated gateway Application, the parent supplies the
two API versions used by its Helm chart when the parent, gateway and identity
charts share one immutable revision. Mixed revisions retain normal Helm
discovery. The identity Job reads the live API
server over verified TLS and checks the group, version, resource, kind and scope
of both Sandbox and AdminNetworkPolicy before creating or projecting any keys.
Missing discovery stops identity bootstrap. The policy chart also applies the
actual AdminNetworkPolicy objects. Direct gateway Helm installs keep their
existing capability checks.

If the cluster uses a private CA, configure client trust with a combined bundle
containing the normal system roots **and** the independently verified cluster CA.
For example, set `SSL_CERT_FILE` to that combined file for Python/`uv` commands.
A cluster-only bundle removes public trust and can break dependency downloads;
do not disable certificate verification to work around this.

For a platform that does not already own Agent Sandbox, its manual installation
is:

```sh
helm upgrade --install agent-sandbox charts/agent-sandbox \
  --namespace agent-sandbox-system --create-namespace \
  --set enabled=true --wait
```

For a GitOps platform, declare the same chart as a platform Application.
Provision its destination namespace `agent-sandbox-system` in the cluster group
or enable `CreateNamespace=true` on that Application. The Helm command above
creates the namespace with `--create-namespace`. The chart
source lock pins the upstream manifest and controller digest. Removing an
individual workspace must not uninstall this cluster-wide dependency.

## Public inputs and credential references

The same site object is used as `containerSites.<owner>` for static installs or
`portal.containerSites.<owner>` for RHDH. It is administrator-owned, not a form
field. The component wiring (namespaces, service accounts, SANs, the
workspace egress policy, governance endpoint, enrollment build namespace,
resources and relay Keycloak settings) defaults in
[`siteDefaults`](../charts/saw-portal-container/values.yaml); a site sets only
what differs, and its values win (maps merge, lists replace). Start from the
component charts' values and schemas:

| Site input | Contents / source |
|---|---|
| `subject` | Resolved Keycloak subject UUID matching the owner. Static inputs supply it explicitly; RHDH resolves the authenticated owner and requires a matching site. |
| `stack.identity` | Pinned revision and [identity chart values](../charts/saw-kubernetes-identity/values.yaml): installation identity, gateway SANs, stock generator/helper images and the bootstrap's egress (`network.bootstrapEgress`, DNS by default). Administrator sessions use the VM's shared temporary-identity mechanism; no administrator certificate or renewal input is supplied. |
| `stack.policy` | Pinned revision and [admission/network values](../charts/saw-runtime-policies/values.yaml): runtime namespace, service accounts, explicit egress and priority. |
| `stack.gateway` | Pinned revision and [gateway values](../charts/openshell-saw-kubernetes/values.yaml): stock gateway/driver images, storage, OIDC and network configuration. |
| `stack.audit` | Pinned revision and [audit values](../charts/saw-audit-writer/values.yaml): history/exchange storage classes, image and owner identity. Targets derive from the BOM. |
| `governanceNamespace` | Shared governance location (default `openshell-agents`); the gateway's interceptor endpoint and egress follow it. |
| `automaticEnrollment` | `enabled` (enrollment runs only when `true`), pinned helper image/revision, build namespace, resource limits, approved profile digests and reviewed boundary reference. |
| `automaticEnrollment.relay` | Pinned relay chart revision, issuer (defaults to the cluster's Keycloak route), Keycloak namespace and realm registrar Secret **name**, and egress (DNS and HTTPS by default). See [relay values](../charts/saw-workspace-relay/values.yaml). |
| `profileImageOverrides`, `profileBoundaries` | Optional per-profile pinned image overrides and reviewed boundary `reference`. Changing the profile requires its own approval. |
| `imagePull` | Optional namespace and ImageStream names for access to an OpenShift internal registry. |
| `customInferenceURL` (per user) | `custom-inference` only: the owner's OpenAI-compatible base URL (HTTPS, port 443, ending `/v1`), from the portal form or the user's entry in `overrides/saw-users.yaml`. Its host must be the only endpoint of `deploymentProfiles.custom-inference` (`overrides/governance-profiles.yaml`, values of the `governance-policy` chart), where OpenShell sends the API key; the runtime controller otherwise refuses the provider (`ProviderProfileMismatch`). |

RHDH offers **Container** on the create form when `portal.deploymentModes`
includes `container` and at least one configured owner site has a catalog profile
in `automaticEnrollment.approvedProfiles`. The form lists the union of those
profiles. The registration pipeline checks the signed-in owner's own site and
approved profile. For a first registration, pin the reviewed profile digest
and keep `automaticEnrollment.enabled: false` until the operator reviews
the live foundation. Static GitOps and Make can start that review without an
approved profile digest.

The portal checks the current Keycloak subject before changing a container's
registration or Vault credentials. Configure `portal.adminSubjects` with the
immutable Keycloak subject for each portal administrator who may act for another
owner. The portal Task needs the existing read-only directory client projection
`saw-generator-keycloak` when container sites are enabled.

### Prepare large images on cold nodes

The stock OpenShell driver rolls back a sandbox whose runtime bootstrap is
still unfinished after `runtime_bootstrap_grace_seconds`, 300 seconds by
default (the SAW gateway chart keeps the default). A slow first image pull can
consume that entire window. Check cold nodes when qualifying a profile. For large images, install
the optional `charts/saw-image-cache` chart through the clustergroup before
creating workspaces. Give it the same immutable digests selected by the BOM
and site overrides. [Driver configuration](https://github.com/opendatahub-io/openshell/blob/c2775b8df05619cdd57cb354ea8cd829ec79ee40/crates/openshell-driver-kubernetes/src/config.rs)

```yaml
# Site values
clusterGroup:
  namespaces:
    saw-image-cache:
      operatorGroup: false
  applications:
    saw-image-cache:
      name: saw-image-cache
      namespace: saw-image-cache
      path: charts/saw-image-cache
      extraValueFiles:
        - /overrides/workspace-image-cache.yaml
```

```yaml
# overrides/workspace-image-cache.yaml
enabled: true
images:
  - <approved-registry>/<workspace-image>@sha256:<64-hex-digest>
nodeSelector:
  kubernetes.io/os: linux
```

Kubelet pulls the images as read-only OCI image volumes. The DaemonSet runs a
separate nonroot holder with an immutable image, no service-account token,
dropped capabilities, a read-only root filesystem and no pod network access.
The workload images are never executed by the holder. Set `imagePullSecrets`
to authorized namespaced references for a private registry. For OpenShift
internal images in another namespace, grant the holder service account only
`get` on the required `imagestreams/layers` resource names.
[Image volume behavior](https://v1-35.docs.kubernetes.io/docs/concepts/storage/volumes/#image)

```sh
oc -n saw-image-cache rollout status daemonset/saw-image-cache --timeout=30m
oc -n saw-image-cache get daemonset/saw-image-cache -o json |
  jq -e '.status.desiredNumberScheduled > 0 and
         .status.numberReady == .status.desiredNumberScheduled and
         .status.updatedNumberScheduled == .status.desiredNumberScheduled'
```

Confirm that the ready holders cover every node eligible for the workload.
Match workload selectors and tolerations, and recheck after adding nodes or
changing digests. Each node needs space for the selected images. Keep the
holder running while the profile is in use.

### Keycloak registration setup

No manual step. With `relayProvisioner.enabled` (on in `values-prod.yaml`),
the `openshell-keycloak` chart runs a `saw-relay-provisioner` Deployment in the
Keycloak namespace. It uses the operator's `<keycloak>-initial-admin` Secret to
create a confidential service account with only the realm-management
`create-client` permission, registers an administrator-defined client scope
`saw-workspace-relay` for the OpenShell audience and user role, and allows that
scope for authenticated dynamic registration. It keeps the credential in the
`saw-relay-provisioner` Secret, which it creates itself so a GitOps self-heal
cannot clear it, and re-verifies every five minutes. Set
`automaticEnrollment.relay.keycloakProvisionerSecret: saw-relay-provisioner`
and use a full Git commit for `automaticEnrollment.relay.revision`. For an
issuer with a private CA, set `relayProvisioner.caBundle`.

The registrar can create clients in the workspace realm. The Job enforces the
registration-specific client name. Protect the registrar Secret and restrict who
can schedule Jobs in its namespace. The cleanup Job mounts only its script and
uses its service account to read the individual registration receipt.

Relay Jobs use the registration API to create one client and retain its
per-client registration access token in the Keycloak namespace for deletion.
An ambiguous creation without a registration receipt requires administrator
recovery of that exact client. A client ID collision fails closed. The browser
Pods receive only their own login/forwarding material.

The Kubernetes runtime and governance image workflows run pull-request builds
with read-only repository access. Only main-branch publication and manifest
merge jobs receive package-write permission.

### Admission and upgrade

Supply digest-pinned images for enabled sandbox slots through the shared BOM
or its site image overrides. The composition derives the allowed slot image,
runtime bootstrap, supervisor command and per-slot claims from those inputs.
The five admitted Pod classes are the gateway StatefulSet, Sandbox workload,
supervisor, gate-preparation Job and audit-forwarder ReplicaSet. Unknown Pods,
foreign Secret projections and in-place executable changes are denied.
The gateway can remove scheduling gates. It can create internal boundary
Services and immutable Pod-owned bootstrap Secrets. Argo installs the stock
network fences and the gateway can only read them. The static projector may
create only its named Opaque plugin credential in the two designated namespaces.

Re-review and capture the revised admission policies, bindings, gateway Role
and network fences during foundation installation. Existing published
boundaries and compiled plans reference the old specifications. Qualify a new
registration before migrating an existing installation. For registrations made
with the old relay scheme, retire the old client with the old installation's
cleanup procedure before replacing its credentials.

Component `values` accept the composition placeholders `@OWNER@`, `@SUBJECT@`,
`@INSTALLATION@`, `@RUNTIME@`, `@TRUSTED@`, `@ARCHIVE@`, `@UI@` and `@DOMAIN@`.
Both `@UI@` and `@TRUSTED@` resolve to the workspace control namespace. Pair a network
rule's UI namespace selector with a relay pod selector such as
`role: relay` to keep the grant scoped to browser relays. The composition
substitutes placeholders as data. The common projector and trusted bootstrap
derive `targets`, `enrollment`, `providerPolicy` and relay subjects.

The relay membership Job reads Pod identities and updates the named public
client-trust Secret before connecting to OpenShell, so it reaches the
Kubernetes API like the other platform pods
([Network access and storage](#network-access-and-storage)). The gateway can
create the workspace before the reconciler grants the owner its administrator
role. The binding Job waits up to 210 seconds after authentication for both
observations, pins the workspace UUID once observed, and rejects a changed UUID
or unexpected owner role. The browser relay has no Kubernetes token or
trust-write RBAC. Changing the relay inputs creates a new input-hashed binding
Job through GitOps.

Public trust publication is asynchronous: the Kubernetes Secret volume must
refresh, then the stock gateway must reload it. Initial TLS failures, including
`BadSignature` while an older temporary CA is still mounted, can occur during
this interval, which can take a couple of minutes on a busy node. The controller
waits up to 10 minutes for its session CA to be trusted; do not shorten that
wait or disable certificate verification. Confirm a subsequent successful operation and
fresh controller progress. Persistent errors or an exhausted wait are failures,
not evidence of a harmless delay.

Static registration shape, to merge with the complete operator site values:

```yaml
global:
  repoURL: https://github.com/your-org/secure-agent-workspace.git
  targetRevision: <reviewed-commit>
  vpArgoNamespace: vp-gitops
  clusterDomain: cluster.example.com # ingress is apps.cluster.example.com
projection:
  enabled: true
  # Defaults to <Argo namespace>-applicationset-controller; set it only for
  # an instance named differently.
  # applicationSetControllerLabels:
  #   app.kubernetes.io/name: <applicationset-controller-pod-label>
users:
  - name: alice
    ownerSubject: <keycloak-subject-uuid>
    registration: <16-lowercase-hex-characters>
    # installationID: optional; defaults to the portal's
    #   uuid5(NAMESPACE_URL, "urn:saw:portal:<name>:<registration>")
    vaultPrefix: secret/data/hub/saw-alice
    profiles: [data-science]
    pruneOnRemove: true
    intentGeneration: 1
    lifecycleVersion: 1
    desiredState: Running
    restartGeneration: 1
    initialModelInputs: # public selectors from the selected BOM's catalog
      inference.model: <approved-model>
      inference.cuda_model: <approved-model>
    modelInputs: # initially equal to initialModelInputs
      inference.model: <approved-model>
      inference.cuda_model: <approved-model>
    values:
      deployment: {mode: container}
containerSites:
  alice:
    subject: <same-keycloak-subject-uuid>
    # Complete stack, network, storage, provider and relay inputs from the table.
    automaticEnrollment:
      enabled: false # foundation review; enable after approval
      # Complete pinned helper, resources and relay inputs from the table.
```

This shows the input contract, not a runnable site with omitted fields. Generate
a unique registration and keep it stable for the installation. Omit
`installationID` to use the derived value; set it only to keep an existing one.
Never reuse an old registration to adopt retained storage or credentials.

### Re-enrollment after a compiled-plan change

An enrollment pins the initial compiled plan. A runtime/compiler change that
changes the plan—including a runtime image upgrade or a change to
`allowHostExecutedAutomations`—cannot be authorized merely by changing an image
digest, source revision or intent generation. For plan-pinned enrollments, the
controller reports `CompiledPlanMismatch` before boundary verification or
reconciliation; it does not update the existing workspace. An in-place
operator reapproval/migration workflow is not implemented. Re-enroll with a new
generation and registration through the [static or portal enrollment
flow](#pattern-and-rhdh-enablement), and copy credentials to the new
registration's Vault path first. With
`pruneOnRemove` (the default), removing the old registration deletes its
namespaces and runtime/workspace storage; the separate audit history remains
retained. Do not reuse the old registration to adopt retained storage or
credentials, remove the plan check, or edit the immutable enrollment
publication. Ordinary supported public-model updates use the existing
model-input lifecycle and do not require a new registration.

For an internal-registry runtime image, `automaticEnrollment.buildNamespace`
identifies its build namespace. The enrollment and preparation pull grants are
restricted to the image stream named by the configured digest-pinned image.

The selected BOM determines provider Secret names and fields. For example, with
the default NVIDIA-backed `data-science` profile, store its key in
`secret/data/hub/saw-alice/inference` as `api_key`. Configure any
additional enabled provider inputs under the same per-user prefix. RHDH uses
the existing request-to-Vault pipeline. Git operators provision credentials
through Vault.

Native OpenAI, Anthropic and NVIDIA inference use the same provider profiles as
VMs. Anthropic uses its Messages protocol; NVIDIA model selectors preserve the
vendor/model slash. Select the provider in the approved BOM, then reapprove its
destination and profile inputs through the normal enrollment path. See
[provider qualification](provider-driver-qualification.md) for the BOM shape,
probe commands and current live-test limits.

## Pin the built components

Use published release digests or follow the
[candidate build commands](container-images.md#building-a-container-backend-candidate)
to build and publish the runtime and governance images into the internal
registry. A green PR image build does not publish an image or deploy it.
Record the source SHA and both output digests before configuring the site.
For the shipped data-science notebook, also run the
[notebook image preparation target](container-images.md#prepare-the-data-science-notebook-for-container-workspaces)
before any of the three container registration paths. Its output supplies the
notebook image and scoped pull values used in the profile approval below.

| Input | Value / consumer |
|---|---|
| `global.targetRevision` | Reviewed site/chart Git commit. The Make checkout must contain the same chart and shared projector code. |
| `containerSites.<owner>.automaticEnrollment.revision` | Full reviewed Git SHA for controller and composition charts. Use the same field under `portal.containerSites` for RHDH. |
| `automaticEnrollment.image` | Runtime image digest. The projector passes it to enrollment, gate/harness/model preparation, the reconciler and relay membership binding. Do not hand-edit their generated images. |
| `automaticEnrollment.buildNamespace` | Namespace containing the runtime ImageStream; charts grant only the named image's pull access to their service accounts. |
| `stack.<component>.revision`, `automaticEnrollment.relay.revision` | Reviewed chart revisions for each component and the browser relay. |
| Governance Application `source.targetRevision` and Helm `image` | Reviewed governance chart revision and governance image digest. Governance is a shared platform dependency, not a per-workspace image override. |

For an internal governance image, include its pull grant in the platform GitOps
configuration. The current governance Deployment uses the `default` service
account. Replace both namespace placeholders; the grant permits only this
ImageStream. Runtime pull grants are generated by the workspace charts.

```yaml
apiVersion: rbac.authorization.k8s.io/v1
kind: Role
metadata: {name: governance-image-pull, namespace: <build-namespace>}
rules:
  - apiGroups: [image.openshift.io]
    resources: [imagestreams/layers]
    resourceNames: [governance-interceptor]
    verbs: [get]
---
apiVersion: rbac.authorization.k8s.io/v1
kind: RoleBinding
metadata: {name: governance-image-pull, namespace: <build-namespace>}
roleRef: {apiGroup: rbac.authorization.k8s.io, kind: Role, name: governance-image-pull}
subjects: [{kind: ServiceAccount, name: default, namespace: <governance-namespace>}]
```

Keep stock gateway, supervisor, OpenClaw, proxy and audit images at their approved
pins unless those components are deliberately being changed. The legacy
`projection.image` is a separate Python helper; its shipped pin does not need to
change merely because the runtime image changed.

Commit these public pins to the operator's configuration repository, then use
its normal Argo sync. Wait for component
rollouts before capturing the boundary below. Changed helper inputs produce
new immutable Job names. A changed enrolled boundary still fails closed;
replacing its approved hash does not replace the immutable enrollment or
authorize adopting different resource identities.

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

## Updates and current limitations

The enrollment and registration examples below apply to workspaces pinned
to the earlier charts. Use the Git entry or Developer Hub workspace page for
updates to the current OpenShell workspaces.

Code rollout can be pinned per owner without changing their registration. The
operator sets `workspaceRevisions` in `saw-users` values (Git), or the same
map under `sawUsers.workspaceRevisions` in the RHDH chart:

```yaml
sawUsers: # RHDH values; omit this outer key for Git values
  workspaceRevisions:
    existing-owner: <full-existing-commit-sha>
    candidate-owner: <full-reviewed-candidate-sha>
```

Each pin must be a full lowercase Git commit SHA in the configured
`global.repoURL`. Unlisted owners continue using `global.targetRevision`. The
shared projector selects the revision for both the owner Application and its
children, for VM and container registrations. Direct static VM Applications
honor the same map. Forms and registration records cannot set these pins or
select a different repository. A recreated registration uses the operator's
current pin for that owner.

When chart and values live in the same Git repository, keep them on one Argo
source revision. Argo rejects different revisions of that repository for the
chart and a `$values` reference. Integrate the reviewed portal chart into the site
revision, or publish it as a separately versioned Helm artifact. Owner pins still
control the generated workload revisions.

Both RHDH and static projector parent Applications preserve Argo's two
controller-owned `pre-delete-finalizer.argocd.argoproj.io` finalizers (plain and
`/cleanup`) during comparison and sync. The exact-value JQ rule plus
`RespectIgnoreDifferences=true` prevents repeated parent self-heal from removing
hook state. Resource-deletion finalizers, source revisions and workload specs
remain managed and checked; this does not disable deletion hooks or pruning.

Pin existing owners before upgrading shared portal code when their child charts
must stay unchanged. The portal's chart revision and its generated workload
revisions are separate: retain the site's `global.targetRevision` fallback and
use the map to move only reviewed owners. A source pin does not approve a new
BOM, image, boundary or storage identity; those retain their normal checks.

### Re-register a workspace with separate UI namespaces

Container and Kata registrations created with the split layout can move to
the shared layout through re-registration. Plan for downtime and new workspace
PVCs.

New registrations use `saw-ctl-` followed by the first 20 hex characters of
the SHA-256 digest of the owner name. The runtime Namespace label
`saw.redhat.com/control-namespace` records the selected name. Existing
registrations keep their current namespace through upgrades and routine edits.
Use the same re-registration procedure for an existing shared-layout workspace
when it is time to move it to the owner-based name. The old control namespace
must finish deletion before a replacement can reuse that name. Audit receipts
remain in their separate registration-scoped history namespace.

1. Before advancing shared charts, pin existing owners to their deployed
   workspace revision with `workspaceRevisions` or
   `sawUsers.workspaceRevisions`. Keep their site relay revisions on the
   compatible split-layout chart until deletion is complete. Check the actual
   revisions of the workspace and relay Applications in Argo CD.
2. Export workspace data that must survive. Record the profile, owner site,
   and storage inputs. Delete from the RHDH workspace form, via
   the retirement procedure for the workspace's installed revision
   for the Make entry point, or by removing the owner from the static Git
   configuration with foreground cleanup enabled. Wait for Argo to remove
   the old workspace and relay Applications, UI Routes, `saw-ui-*` namespaces
   for the old registration, and its runtime and control namespaces. Confirm
   that the separate audit history namespace still exists if receipts were enabled.
3. Select the current workspace and relay revisions. Remove any workspace
   revision override that pins the owner to the legacy layout. Ensure the Argo
   project permits relay resources in the owner’s control namespace and review any
   site network peer that used the old UI namespace. Create a fresh registration
   through the same entry point. For static Git or Make, increment `generation`
   or supply a new registration ID if one is set explicitly. Re-submit
   credentials as required and follow the site's normal boundary review and
   enrollment procedure.
4. Restore the exported data. Check that all relay Applications target the new
   control namespace and the expected UI Routes accept owner login. Run
   the readiness and end-to-end checks from the workspace's installed chart
   revision.

### Workspace updates

Update public `modelInputs`, increment `intentGeneration` and
`restartGeneration`, then reapply through the same entry point. Keep
`initialModelInputs` and registration identity fixed. For stop/start, change
`desiredState` and increment `intentGeneration`; storage remains attached to the
registration. Do not switch an enrolled workspace back to foundation mode.

There is no additional upgrade controller. Argo reconciles pinned chart/image
changes; immutable preparation Jobs get input-derived revision names. An
enrolled boundary change requires deliberate approval, not automatic trust in
a newly observed hash. VM installation keeps its current signed installer,
live-input reconciliation and reboot path.

Administrator sessions are created per operation using the shared VM mechanism.
Their private material stays in memory-backed volumes; the charts grant the
controller and membership Job access only to their named public client-trust
Secret. No retained admin key, `adminDays` setting, renewal controller or operator
credential injection is needed. Server TLS and retained gateway identity remain
separate from this mechanism; a normal resync never rotates that identity.

VM guest commands
(`saw-vm-ssh`, installer logs and VM restart) remain VM-only. Container logs come
from the reconciler in the control namespace and the application Pods. Lifecycle
changes use public intent or RHDH. See the architecture page's
[current boundaries](container-workspaces.md#current-boundaries) for the remaining
security and access limitations.

To reproduce the Pod admission regression on an enrolled container workspace,
use a kubeconfig authorized to impersonate its gateway and Agent Sandbox
controller. This requires running workload and supervisor Pods. The probes use
API-server dry-run, including a malicious template submitted as the legitimate
controller and an attempt to remove the workload’s role during an update.

```sh
python3 scripts/portal-container/check-pod-admission.py \
  --kubeconfig "$KUBECONFIG" --namespace "$RUNTIME_NAMESPACE" --gateway "$GATEWAY"
```

Each probe must report denial by the workspace Pod policy. An RBAC error,
missing API, or collision with an existing Pod fails the check.

### Interrupted creates and updates

RHDH reserves the registration before writing credentials. The catalog keeps
the owner component visible during publication. A terminal writer with an
incomplete reservation displays retry/delete instructions. A missing writer
requires operator diagnosis. On an interrupted update, GitOps continues to
project the last committed public configuration. Retry the create form with
all required inputs to finish the same registration. Vault writes to multiple
secrets are independent; an earlier write may already be visible to ESO.

The portal's registration Task reads the Tekton-owned `tekton.dev/pipelineRun`
Pod label through the downward API to identify its credential reservation. If a
pending writer disappears, inspect its PipelineRun and the owned Vault
generation before clearing the writer annotation. A missing holder fails
closed. A terminated failed run can be retried for the same registration.

The reconciler records the ID from a successful sandbox create before waiting
for readiness. It replays an interrupted create with the original request ID
on a Running pass. If shutdown encounters an outstanding create with no proven
receipt, its reason is `StartToRecoverSandboxReceipt`. Request start to recover
the receipt, then stop. Shutdown will never create a missing sandbox.

The intent CLI accepts `--restart-generation`. When updating with
`--previous-intent`, omitting the option preserves the previous value,
including absence on legacy intents. The value ranges from zero through the
intent generation and cannot decrease.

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

### Network access and storage

Container workspaces need no cluster addresses. Each workspace namespace
starts from default-deny, and its platform pods get only what they use:

- **Kubernetes API.** The gateway, controller, identity and enrollment Jobs,
  relay and projector carry the label `saw.redhat.com/kubernetes-api: allow`.
  An AdminNetworkPolicy (`saw-<registration>-kubernetes-api`, and one for the
  projector) lets those pods, and no sandbox pod, reach the control-plane
  nodes on port 6443. Its priority (70) comes after the runtime's own
  supervisor policy (51). On a hosted control plane, set
  `kubernetesApi.to` to the API addresses: `[{networks: ["<ip>/32"]}]`.
- **DNS.** The cluster DNS pods, selected by label.
- **OIDC issuer.** The gateway and relay may use HTTPS (TCP 443) to any
  address, because the issuer can sit behind a load balancer or an ingress
  virtual IP. The issuer URL defaults to the cluster's Keycloak route
  (`https://openshell-keycloak-ingress-saw-keycloak.apps.<clusterDomain>/realms/openshell`);
  set `stack.gateway.values.oidc.issuerUrl` and `automaticEnrollment.relay.issuer`
  together for another issuer.
- **Sandboxes** keep their own fences: OpenShell's workload policy and the
  runtime's supervisor AdminNetworkPolicy, which allows only the hosts the
  profile approves.

Rules you add to the egress lists (governance, a proxy) still apply; the lists
replace the defaults, so keep the DNS and HTTPS rules when you set one.

Storage needs no configuration either: volumes use the cluster's default
StorageClass, as upstream OpenShell does. Set
`stack.gateway.values.kubernetes.storage.className` or
`stack.audit.values.storageClass` in `containerDefaults` to use another class.

### Audit events and receipts

By default audit is best-effort, as in upstream OpenShell. The gateway and each
sandbox's supervisor export OCSF events (authentication, refused API calls,
network and request decisions) over OTLP/gRPC to the collector in
`openshell-agents` (`charts/saw-telemetry`, Red Hat build of OpenTelemetry).
The demonstration debug exporter writes complete event bodies, sandbox IDs and
trace details to the collector's log, with detailed output and sampling disabled.
Pod logs are not durable audit storage; replace the exporter with your SIEM or
log store in `charts/saw-telemetry/values.yaml` for production. The OCSF check
in `make e2e-workspace` (W6) inspects the demo collector's detailed logs and
requires a fresh OCSF JSON body whose sandbox ID matches both the body and the log record's `openshell.sandbox.id` attribute.
When using an external exporter, verify records in that backend separately. Set
`telemetry.ocsfEndpoint: ""` in `containerDefaults` to turn export off.
OpenShell drops events it cannot export, and nothing waits for the collector.
The gateway also relays the agent's own OTLP traces (`telemetry.agentTraces`),
but OpenClaw does not send them yet, so its tool calls appear only in the tool
gate's log below.

#### Audit receipts

By default the agent's tool gate checks every tool call against its policy,
asks for approval where the policy says so, and appends each decision to a
best-effort log on the sandbox's own audit volume (`/sandbox/.saw/audit`), as
VM workspaces do. The agent can modify that log, and it is removed with the
workspace.

Set `auditReceipts: true` in `containerDefaults` (or one owner's
`containerSites` entry) for signed, fail-closed receipts instead. Each
workspace then gets an audit writer in `saw-history-<registration>`, which keeps
an append-only history outside the workload, kept after the workspace is
deleted, and signs a receipt for each record. An approved tool action does not
run until its receipt arrives. The sandbox reaches the writer through a shared
(ReadWriteMany) exchange volume, named `saw-shared`: `make saw-init` creates it
as a copy of the cluster's shared-filesystem class (an existing `saw-shared` is
kept; set `stack.audit.values.exchangeStorageClass` for another class).
Changing the model at run time (`lifecycleVersion: 1`) requires receipts, and
works only for gated (OpenClaw, NemoClaw) sandboxes: the gate publishes the new
model without changing the compiled plan. A generic sandbox that reads a model
(the `opencode` profile) takes it at registration, in its setup command; static
projection rejects `lifecycleVersion: 1` for such a profile, and the portal
registers it with a fixed model even when the site has `modelLifecycle` on. A
model change then needs a new registration.
Static projection and portal requests reject model selection without
`auditReceipts: true` before enrollment. Direct composition-chart values are
rejected at render time. Fixed-model registrations using the default local
audit log omit `lifecycleVersion: 1` and leave `modelLifecycle` disabled.
Changing `auditReceipts` changes the enrolled boundary: recreate the workspace.
