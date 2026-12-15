# OpenShell Helm compatibility for SAW

APPENG-7247 evaluates the upstream OpenShell gateway for new Container and Kata workspaces. The pinned chart and SAW companion pass the combined offline checks with companion-owned PKI, RBAC and bootstrap. Live qualification remains required before admitting real credentials. The existing legacy deployment remains the default.

## Run the render checks

Use Helm 3 and Python 3.11 or newer with PyYAML installed. The checker can fetch the chart from Quay and render it locally. With a verified chart archive, use `--chart` to run without registry access. Both paths run without a cluster.

```sh
rtk python3 scripts/ci/check_upstream_openshell.py --mode container
rtk helm pull oci://quay.io/ai-openshell/charts/openshell \
  --version 0.1.12 --destination /tmp
rtk python3 scripts/ci/check_upstream_openshell.py --mode kata \
  --chart /tmp/openshell-0.1.12.tgz --report /tmp/saw-openshell-kata.json
```

The artifact is `oci://quay.io/ai-openshell/charts/openshell` version `0.1.12`. The `helm pull` output should report OCI manifest digest `sha256:b54e51396fbbbb1ef00b9272590a261c62455ea880ce6f6c0f4c15dbcb3afd94`. The checker generates the `saw-users` GitOps Applications from the shipped site override and a test owner. It renders the gateway, companion, and every approved browser relay from their generated `valuesObject` fields. The default release is `saw-pilot-gateway` in `saw-pilot`. The checker verifies ownership, credential, governance, and OCSF settings. To check a custom gateway configuration, supply `--release`, `--namespace`, and a `--values` file with corresponding references and Route host. [Shipped site override](../overrides/saw-container.yaml) · [Pinned upstream chart source](https://github.com/ai-openshell/openshell/tree/2b9b535669d7348d109ca3193a8114eb30d53435/deploy/helm/openshell)

## Qualify Argo CD manifest generation

The public Quay manifest fetched by digest contains one Helm content layer whose digest matches the checked archive. Argo CD 3.1 documents native OCI with the full `oci://` artifact URL, the OCI manifest digest in `targetRevision`, and `path: .`. The repository pins the Validated Patterns clustergroup chart `0.9.*`. Confirm the installed OpenShift GitOps and repo-server versions on the approved target. The Helm-OCI source variant uses a chart name and version. If older Argo requires that variant, use a controlled mirror with an enforced immutable tag and verify the promoted artifact against both pins. [Argo CD 3.1 OCI guide](https://argo-cd.readthedocs.io/en/release-3.1/user-guide/oci/) · [OpenShift GitOps version matrix](https://docs.redhat.com/en/documentation/red_hat_openshift_gitops/1.19/html-single/release_notes/index)

```sh
rtk python3 scripts/ci/check_upstream_openshell_argo.py
SAW_UPSTREAM_OPENSHELL_CHART=/tmp/openshell-0.1.12.tgz \
  rtk python3 -m pytest -q tests/charts/test_upstream_openshell_helm.py
```

The [synthetic Application](../tests/fixtures/upstream-openshell-application.yaml) is for source validation and manifest generation. On an approved target with an existing synthetic Application and a read-only Argo CD context, run the probe below. It reads the Application and requests server-generated manifests at the pinned digest. It requires Argo to discover the destination cluster's Agent Sandbox API and applies no resources. Check the actual cert-manager, Route, admission and network-policy APIs and controller readiness separately. Live repo-server access and readiness remain unverified.

```sh
rtk python3 scripts/ci/check_upstream_openshell_argo.py \
  --argocd-context approved-pilot --argocd-app saw-pilot-gateway
```

## PKI ownership

The pinned upstream chart supports cert-manager. With `certManager.enabled: true`, Helm renders a self-signed Issuer, a CA Certificate, `<fullname>-ca-issuer` and server and peer-client Certificates. The default gateway client-trust mount projects only `ca.crt` from the server TLS Secret. A separate trust Secret is also supported. The CA template leaves its lifetime, renewal timing and key rotation to cert-manager defaults, and the chart has no SAW reconciler operator leaf. [Pinned upstream PKI template](https://github.com/ai-openshell/openshell/blob/2b9b535669d7348d109ca3193a8114eb30d53435/deploy/helm/openshell/templates/cert-manager-pki.yaml) · [Pinned upstream values](https://github.com/ai-openshell/openshell/blob/2b9b535669d7348d109ca3193a8114eb30d53435/deploy/helm/openshell/values.yaml)

That same switch renders a JWT-only `certgen` pre-install/pre-upgrade hook even when `pkiInitJob.enabled` is false. Its ServiceAccount can get and create any Secret in the workspace namespace. The same namespace holds ESO provider credentials and the reconciler's operator key. SAW Pod admission permits the companion bootstrap identity, and the companion already owns the JWT and the existing KEK that the gateway needs for GitOps rendering. Enabling the stock switch would add an unapproved Pod identity and a second JWT writer alongside SAW's bootstrap. [Pinned upstream certgen hook](https://github.com/ai-openshell/openshell/blob/2b9b535669d7348d109ca3193a8114eb30d53435/deploy/helm/openshell/templates/certgen.yaml) · [Companion admission](../charts/saw-container-workspace/templates/admission.yaml) · [Generated gateway values](../charts/saw-users/templates/_upstream.tpl)

SAW disables the upstream chart's PKI resources for the pilot and gives the companion one cert-manager issuance sequence for the root, Issuer and three leaves. It requests a five-year CA with a 90-day renewal window and `rotationPolicy: Never` for the CA key. The separate 24-hour reconciler certificate renews with an eight-hour window and rotates its key. The bootstrap reads only the public CA from the issued server Secret and publishes a public CA-only Secret for gateway client trust. Its API reads are limited to the three bootstrap Secrets, and admission restricts its creates to the exact immutable CA bundle, JWT and KEK. The per-workspace reconciler uses a mounted operator leaf and steady-state reconciliation does not publish trust material. If the issued CA certificate changes, bootstrap rejects the mismatch with the retained bundle even when the signing key is reused. Qualify a coordinated CA rollover before root renewal. [Companion PKI](../charts/saw-container-workspace/templates/pki.yaml) · [Bootstrap Job](../charts/saw-container-workspace/templates/bootstrap.yaml) · [Bootstrap RBAC](../charts/saw-container-workspace/templates/rbac.yaml) · [Bootstrap validation](../charts/saw-container-workspace/files/bootstrap.py)

Using upstream server and peer issuance could remove two companion Certificates if the JWT hook can be suppressed or brought under SAW's bootstrap permissions and the required CA policy is preserved. A separate reconciler leaf, GitOps KEK provisioning and qualification of the resulting Argo sync and renewal behavior would still be needed. [Companion PKI](../charts/saw-container-workspace/templates/pki.yaml) · [Pinned upstream certgen hook](https://github.com/ai-openshell/openshell/blob/2b9b535669d7348d109ca3193a8114eb30d53435/deploy/helm/openshell/templates/certgen.yaml)

## Runtime policy readiness

The upstream path removes the enrollment Job, operator-approved boundary snapshot and enrollment-time plan pin. The mounted reconciler still checks a fixed set of named live NetworkPolicies, AdminNetworkPolicies, admission policies and their bindings for the workspace namespace. It checks default deny, workload and supervisor selectors, the supervisor's terminal egress deny and namespace-scoped admission with `Fail` and `Deny`. This gates Running mutations while the three Applications sync independently, and catches missing or rejected protections before the reconciler creates or starts a sandbox or changes membership. Retained identity and attachment checks still cover the namespace, PVCs and approved Kata RuntimeClass. [Mounted reconciler](../kubernetes-runtime/saw_kubernetes/mounted_reconciler.py) · [Reconciler RBAC](../charts/saw-container-workspace/templates/reconciler-rbac.yaml) · [Attachment verification](../kubernetes-runtime/saw_kubernetes/adapters.py)

Unchanged read-only passes can reuse a successful policy check for up to 60 seconds. The first Running write in each pass independently checks the policies and rereads their UID and resource version. Later writes in the same pass can reuse that check for up to 10 seconds while still rechecking the observed inputs. Stop and retirement can drain the verified workspace with policy readiness degraded. The checks inspect API objects and selected fields. Live qualification must still test enforcement and the effect of overlapping cluster policies. Any simplification needs to preserve the gate before Running writes and keep the owner-bound stop path available. [Mounted reconciler](../kubernetes-runtime/saw_kubernetes/mounted_reconciler.py) · [Policy readiness regression tests](../tests/kubernetes_runtime/test_mounted_reconciler.py)

## What the fixture exercises

- The rendered Service is `saw-pilot-gateway.saw-pilot.svc.cluster.local:8080`. The passthrough Route host appears in the server Certificate SANs. The gateway, sandbox, companion bootstrap and reconciler ServiceAccounts are distinct. Shared workspace mode uses this namespace with one supervisor per sandbox. Kata mode sets both sandbox and supervisor RuntimeClasses to `saw-kata` and applies the existing 900-second startup overrides.
- The generated values use the pinned ODH gateway and supervisor images, SAW sandbox-runtime image and OpenClaw slot image. TOML carries all seven governance RPC bindings, fail-closed policy validation, Keycloak roles, operator auth, websocket support, proxy CA and OCSF export. The collector's pod selector and OTLP/gRPC port scope egress for both the gateway and supervisor. Agent trace export is optional. [SAW workspace settings](../overrides/saw-container.yaml) · [Site-to-runtime test](../tests/charts/test_upstream_mounted_contract.py)
- The 1 GiB RWO gateway claim and 10 GiB workspace default use the cluster's default StorageClass. Check the retained workspace and gate PVCs declared by the companion, including shared storage on gated slots. The fixture leaves the gateway UID and fsGroup to restricted SCC admission. JWT keys are mounted read-only with mode `0440`. The chart uses mode `0400` for the projected peer token. Check that the assigned UID can read it. [SAW companion storage](../charts/saw-container-workspace/templates/workspace.yaml)
- The companion renders cert-manager issuers and the server, peer and reconciler Certificates. The gateway verifies client TLS with the companion's public CA-only Secret. The Kubernetes driver projects the `ca.crt` item from the peer Secret into its supervisor. The companion bootstrap creates immutable CA, JWT and KEK Secrets at runtime with named reads and admission-constrained creates. The fixture renders no Secret data. [Companion PKI](../charts/saw-container-workspace/templates/pki.yaml) · [Companion bootstrap](../charts/saw-container-workspace/templates/bootstrap.yaml)

## Qualify the ODH gateway binary

The pinned image index `sha256:e4b89770ef55238cc45d9880614eda64b8ab9a76be5e6c81c63a350889eb0717` contains `linux/amd64` and `linux/arm64`. The verified AMD64 image manifest `sha256:d679f9256cb20dad3a16cd579cc8b1d2ec12fe9e74da509cc08d673297799e78` declares `/usr/local/bin/openshell-gateway` as its entrypoint. That executable reported `0.1.10-rhaiv.0` and SHA-256 `8b6173de69a3da63054f23f7c213214c37eeb91b3c09cc78a0f8beeb81cc59ec`. Its build revision is `c2775b8df05619cdd57cb354ea8cd829ec79ee40`. ARM64 execution remains a separate check. [Pinned image index](https://quay.io/v2/opendatahub/odh-openshell-gateway/manifests/sha256:e4b89770ef55238cc45d9880614eda64b8ab9a76be5e6c81c63a350889eb0717) · [ODH source](https://github.com/opendatahub-io/openshell/tree/c2775b8df05619cdd57cb354ea8cd829ec79ee40)

Both effective fixture configurations passed `openshell-gateway config preflight -- --config /etc/openshell/gateway.toml --db-url sqlite:/var/openshell/openshell.db` and returned HTTP 200 from `/readyz` in isolated loopback tests. The test used scratch SQLite, a synthetic Kubernetes API, HTTPS OIDC discovery and JWKS, and a gRPC governance service that negotiated the fixture's bindings. Both modes consumed the real companion bootstrap helper's Ed25519 signing and public PEMs, `kid` and encoded KEK. A separate run of the stock `generate-certs --jwt-only` hook against the stub API created one signing Secret and reused it on the second call. [Companion bootstrap](../charts/saw-container-workspace/files/bootstrap.py)

The generated SDK from the hash-locked `305c8b3d7bbdb97a6f2f7264c3ad43b0087c307f` sources completed `Health`, `GetGatewayInfo`, `GetCurrentUser` and workspace-scoped `ListSandboxes` over operator mTLS. A second `GetCurrentUser` validated the synthetic OIDC subject and `openshell-user` role. This exercise covered startup and representative RPCs. Workload Pod admission, lifecycle reconciliation, live policy, telemetry delivery and concurrent recovery still require cluster qualification. [SDK generation](../kubernetes-runtime/build-sdk.py)

In shared workspace mode, the pinned driver projects only `ca.crt` from its configured trust source into the supervisor. Its code reads the complete source Secret through the Kubernetes API only for non-shared bootstrap mode. Verify the actual admitted supervisor and workload volume projections on the pilot. [Mode selection](https://github.com/opendatahub-io/openshell/blob/c2775b8df05619cdd57cb354ea8cd829ec79ee40/crates/openshell-driver-kubernetes/src/config.rs#L917-L927) · [Supervisor projection](https://github.com/opendatahub-io/openshell/blob/c2775b8df05619cdd57cb354ea8cd829ec79ee40/crates/openshell-driver-kubernetes/src/sandbox_runtime.rs#L446-L468) · [Secret read](https://github.com/opendatahub-io/openshell/blob/c2775b8df05619cdd57cb354ea8cd829ec79ee40/crates/openshell-driver-kubernetes/src/driver.rs#L1822-L1844)

## Local lifecycle checks

- The ordinary Container and Kata site override renders the gateway, companion, BOM, and browser relay with explicit storage classes and private CA wiring. Both modes compile the shipped data-science harness and approved slots from the rendered configuration with PVCs still Pending. The same Argo wave contains the gated workloads' first consumers and their PVCs. [Site-to-runtime test](../tests/charts/test_upstream_mounted_contract.py)
- A local mock exercised the shared portal plan and retirement worker in both runtime modes. The portal reserves an immutable claim before publishing credentials. Retirement checks the namespace UID, verified owner, and exact desired ConfigMap UID and resource version acknowledged by the mounted controller before draining. It then removes the exact Applications and the namespace before the portal removes its marker. Restart tests exercise stop/start on the existing sandbox ID. [Mounted runtime tests](../tests/kubernetes_runtime/test_mounted_reconciler.py) · [Retirement tests](../tests/scripts/test_upstream_retirement.py)

### Developer Hub lifecycle

Approve the workspace name, deployment mode and profile in `upstreamWorkspaces.owners` with `intake: portal`. Developer Hub resolves the current subject in the configured Keycloak realm. A for-user request also requires the administrator's subject pin in `portal.adminSubjects`. Set `upstreamWorkspaces.portalAcceptNew: false` on the Developer Hub chart to pause new claims while current workspaces can still update, stop, start and retire.

The portal's Application writer can use only the three complete specs generated by the platform's `saw-users` contract. Admission checks the destination, project, pinned gateway artifact, site revisions, Helm settings, and sync policy. A request generated before a change to the workspace's registry version fails so the owner can submit a fresh request. The retirement record also blocks portal writes to the namespace and three Applications from the start of retirement, even after the owner leaves the intake inventory. Readiness requires healthy, synced Applications and a runtime acknowledgement of the exact desired ConfigMap version before the portal shows verified relay links. [Portal lifecycle tests](../tests/charts/test_named_portal_lifecycle.py)

Reopen the create or update form to publish credential or approved model changes for the workspace's original profile. The runtime applies mutable model fields through the trusted tool gate on the retained sandbox. A different profile, runtime or fixed model setting requires a separately qualified migration for existing workspace attachments. The portal rejects those requests before changing Vault or the current desired state.

## Cutover and rollback

Inventory the existing Applications, portal registry entries, owner pins and
retirement records before changing defaults. Keep each existing user on its
original intake and revision. A new user can exercise the upstream path without
migrating a running workspace. Keep the projector and its ApplicationSet while
any existing workspace still depends on them.

To pause rollout, stop adding Git users and set
`upstreamWorkspaces.portalAcceptNew: false` in Developer Hub. Keep owner
reservations, the retirement worker and its permissions in place. To undo a
site configuration change, restore the last working site values and revision
for that backend. Check the namespace UID, PVCs, workspace identity and
runtime status before resuming. Retire disposable users through their original
intake. Removing a Git user with pruning enabled requests deletion and cannot
serve as a rollback.

Before deleting the legacy charts, check these consumers together.

- `saw-users` and Developer Hub still route existing registrations to the
  projector and enrollment charts. The standalone installer and portal
  catalog generator share `saw-portal-container/files/preflight.py`.
- Check the receipt and confidential Kata paths for active owners and retained
  audits. Preserve the VM installer’s admin session code.
- Remove obsolete chart cases from `Makefile-quickstart`, deployment validation
  and their fixtures in the same change as the retired charts. Re-run the
  profile catalog check and both workspace suites after the change.

## Live promotion gates

- **Verify the mounted-certificate runtime image.** The `saw-users` chart pins a published runtime image that includes `saw_kubernetes.mounted_reconciler`. Sites can set `upstreamWorkspaces.site.reconcilerImage` to a qualified digest for a mirror or candidate build. Run `make saw-init` with the target site values after enabling platform prerequisites. [Pilot setup](container-installation.md#opt-in-to-the-upstream-gateway-pilot)
- **Prove isolation before admitting real credentials.** Confirm restricted SCC admission and policy coverage for actual gateway, relay, reconciler, controller-created workload and supervisor Pods, including ephemeral containers. Check denied indirect Secret mounts, cross-owner access, exact CA-only driver projection and token visibility with synthetic sentinels. Verify the intended issuer, API, proxy, telemetry and governance paths and a fail-closed governance outage. [SAW runtime admission policy](../charts/saw-runtime-policies/templates/runtime-validation.yaml)
- **Qualify PKI and recovery.** Record the gateway client CA fingerprint before and after repeated reconciles, Argo syncs and leaf renewal under traffic. Verify stable CA, KEK and JWT identity, zero reconciler-originated `UnknownIssuer` events under sustained load, and steady-state passes without a trust propagation wait. Exercise workload restart, retained data and Kata guest placement. Where supported, verify a runtime image upgrade keeps the existing workspace and sandbox attachments without enrollment. Use the single-replica SQLite StatefulSet to qualify restart recovery.
- **Exercise both intake paths.** Git and Developer Hub must converge on exactly the same three Applications for each new owner. Reserve the `-gateway` suffix against collisions and record the verified issuer, subject and workspace UID. Guard against competing Git and portal claims, re-created Keycloak usernames and accidental prune of existing projector-owned workspaces. Verify create, update, stop and delete under retry, the retained audit boundary, and ownership before cleaning up external credentials or relay clients.
- **Record end-to-end evidence.** Run `make e2e-workspace SAW_WORKSPACE_BACKEND=upstream` for disposable Container and ordinary Kata users from the standard installation with committed configuration and published image digests. The command checks the three exact Applications, a real model turn, a nonce-correlated denial in the sandbox's local audit log and a fresh OCSF event for the sandbox. Legacy receipt audit is outside the stock command. Receipt verification and confidential Kata remain separate live qualifications. [Workspace E2E entry point](../scripts/e2e-workspace.sh)
