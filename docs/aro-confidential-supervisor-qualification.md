# ARO confidential supervisor qualification record

**Not ARO qualified.** Keep the Jira open. The current branch supports
site-owned approval checks, not automatic activation. No owner is approved
on the lab. The measured supervisor has not booted or obtained a credential.

## Existing lab — December 30, 2026

Code revision `af42551724fe606c8eab65e41e0817e61c0bd53c` on
`codex/aro-trustee-supervisor-qualification`, from `main` at
`d9c73315e2e8a9d1a57b686888f8595da8492418` including foundation PR #252.
The guest diagnostic used the launch code at `59bd578f`; subsequent enrollment
and Trustee changes did not change those predicates. Eight existing GitOps
Applications synced to the code revision and became Healthy. OSC and Trustee
remained separately managed. The canary-only admission guard stayed in force.

### Inputs and measurements

- ARO `4.22.25`, OSC `1.14.1`, Trustee `1.3.0`, ESO `1.3.1`, Developer Hub
  `1.10.10`. One Kata worker, one Peer Pod at a time. CRI-O
  `1.35.12-1.rhaos4.22.gitbc34968.el9`, RHCOS `9.8.20261123-0`, kernel
  `5.14.0-687.69.1.el9_8.x86_64`. Azure confidential guest image version
  `593228621.0.1`, `Standard_DC2as_v5`, no public IP.
- Live CAA `sha256:02021d723a71640c22eb36541e91f6523cb5d7dd66d6b751e40020b6604ab32a`;
  KBS `sha256:0476a82b958b03ed2a67ec95dcd15b3f833fc3f8f6f9d6688d3faa040ec7f533`.
  Default-deny resource policy SHA-256
  `e9161b0e6fa9e27b2aeb7472a1ca4a48892fe06a63ec4d012a6c787f2dda926f`.
- Placement SHA-256: `kata-remote`
  `8e9def2db3b24635eca0de86999883a955f84585ee32bccde8a775e03e7aa1db`;
  `saw-kata` `695f657317103090431790bff2399cbc9d07298cf136a8de36e68163bd4f96d5`.
- Diagnostic Pod image pin `sha256:22a783173bfcfa630bcf3a02fd3a7433db0199873e732f50a7f0ea2c959f5f6d`.
  Deny-only diagnostic policy SHA-256
  `4b61cb238520b320212671867d32cfa71b6baba303b7199932ba3776f5b95c41`;
  uncompressed diagnostic initdata SHA-256
  `34a53064c6f38a696859cdaf9c34497b67b1c5681b15dcaeb936cf31449494a3`.
  **Not reference inputs.** No qualified supervisor image, final initdata,
  independently approved firmware references or appraised PCR03/08/09/11/12
  values are available for this revision. Earlier image builds are not substitutes.

### Results and retry conditions

1. **Transport confirmed; measured launch blocked.** With no global `INITDATA`,
   the signed guest enforced a per-Pod policy under `restricted-v2`. The
   diagnostic denied every `CreateContainerRequest` and reported two booleans:
   the generated pause identity matched, and a second initdata string was present
   in `io.kubernetes.cri-o.Annotations`. This proves neither the entire OCI
   envelope nor supervisor startup. The nested field cannot be pinned literally
   in the policy it contains. No supported trusted comparison was identified in
   the installed guest. The earlier global-only control removed the duplicate but
   cannot separate owners. No unsigned shim, wildcard, global approval or relaxed
   guest policy was used. Retry after a supported transport or trusted binding
   change, then verify remaining CNI, storage and supervisor requests across
   replacement. Support for the exact combined runtime placement remains unverified.
2. **Boundaries.** The ordinary `saw-kata` diagnostic could not establish a
   connection to either the private frontend or ClusterIP under canary isolation.
   This is not a KBS denial or the final workspace-agent check. KBS remained
   private, without a Route. Both candidate admission policies passed strict
   server dry runs; neither grants a qualification exception. The owned Pod,
   account and empty pull configuration were removed. CAA reported deletion,
   with no PeerPods remaining. An independent cloud inventory was not verified.
3. **Fixture only.** A deny-all namespace hosted the disposable HTTPS fixture
   at image pin `sha256:a0bdb55576fc5b8d6704279307817828ef027e1065533ceba133fe9516003a6c`.
   A loopback client verified the service CA and hostname. The current and
   alternate synthetic bearers returned 200/401, then 401/200 after changing
   the expected digest. No bearer was echoed or logged. The namespace was
   removed. This did not exercise the workspace, Vault, ESO or Trustee.
4. **Not run, dependent on step 1.** Final gateway TLS, private guest KBS
   access, SEV-SNP/vTPM appraisal, owner registrations and authorized releases,
   both cross-owner denials, separate wrong-reference and wrong-initdata KBS
   decisions, workspace inference, bridge rotation, stop/start with PVC and data
   continuity, revocation and end-to-end credential containment. No provider
   value was staged. Reuse the two registrations once created; repeat only
   checks affected by changes to identities, runtime, images, policy or approvals.
5. **Local checks.** 300 chart and Portal tests passed. 711 runtime, Trustee,
   admission and confidential tests passed; the separately gated pinned SDK
   suite passed all 357 tests including runtime coverage. These counts overlap.
   OPA `1.4.2` and guest-matched Regorus `898643129e3652efd43e596f978d99f85e770235`
   each passed 30 ARO cases. OPA passed Azure 38, SNP 42, TDX 31 and native
   guest 60 cases. Pinned downstream Rust tests passed (resolver 14, Kubernetes
   driver 347, supervisor confidential subset 15). Static lint, deployment
   validation and both clustergroup source modes passed. These are not live
   release decisions. See the draft PR for final CI status.

**Qualification limitation:** All feasible live validation was performed on the existing ARO lab. A freshly provisioned supported ARO cluster was unavailable. Application-level isolation and redeployment do not substitute for fresh-cluster qualification. The Jira remains open pending that requirement.

## Historical foundation evidence (PR #252)

Ordinary Kata and an Azure confidential Peer Pod ran
concurrently in the lab. The Azure guest NIC cannot route to the KBS ClusterIP,
but the approved subnet-restricted internal frontend carried guest attestation
and an observed KBS policy denial. This was a credential-free canary, not the
measured supervisor or an authorized release. ARO workspace enrollment is
disabled in the foundation release. Keep the Jira ticket open until the
supported measured launch and Trustee credential lifecycle pass qualification.

### Tested inputs

- Branch: `codex/aro-confidential-supervisor`, started from refreshed fork
  `main` at `65c87eb70af6243873b0ece8579eafc87f46f0f5` and rebased onto
  upstream `main` at `f08a22c9dddc9b57f3e54137d1b93d75920be3e5` for review.
- OpenShell chart: `0.1.12`, OCI manifest
  `sha256:b54e51396fbbbb1ef00b9272590a261c62455ea880ce6f6c0f4c15dbcb3afd94`
  and Helm layer `sha256:fd73cb6ddf84e15ac0be05831f9f405408b0d8c92d9ce2f96cf34197b633e7fb`.
- Carry baseline: downstream OpenShell `0.1.10-rhaiv.0` at
  `c2775b8df05619cdd57cb354ea8cd829ec79ee40`. Both existing patches pass
  `git apply --check`; neither patch changed. After fetching the locked
  dependencies, all **14** native credential resolver tests passed.
- Both pinned `linux/amd64` release image builds completed locally with a
  longer limit after the first eight-minute attempts timed out. The CDH
  supervisor compiled in 14m49s and the Kubernetes gateway in 24m37s. Both
  passed a non-root, network-disabled `--version` smoke test for
  `0.1.10-rhaiv.0`. Local image manifest digests:
  - Supervisor: `sha256:9eda618de478c8237914569ae08c72c1723af5275a39e68db3665949161b1eeb`.
  - Gateway: `sha256:f3162e9b8c6fcec961ee9cba4bc964b89e0df546f6c7ad6785c51f5af5da664e`.
  Both were later staged with the same manifest digests; neither was deployed.
- The branch reconciler image built locally for `linux/amd64` with manifest
  digest `sha256:e415f58c9dd58e6578d5fa2131e43b6863f0b5d77aada3fe8ff8fd6a2ef6106b`.
  The non-root import smoke test passed without network access. The image was
  staged with the same manifest digest but not deployed. No staging digest is
  approved for a measured launch. The digests, bootstrap and initdata in the
  chart tests are synthetic.

## Local evidence

- Focused chart, compiler, mounted reconciler, Portal publisher, admission,
  hardware profile render and initdata checks: **227 passed**.
- Portal and Trustee bridge/configuration suites: **338 passed** using local
  mock services. This is not a KBS release observation.
- Full chart suite and selected installer regressions (BOM, shared profiles,
  fixtures, provider selection and custom endpoint): **974 passed, 3 skipped**.
  The longer full installer run was stopped after 32 passes and one skip; it
  is not a completed result. The suite counts overlap.
- `make lint-static` and `git diff --check`: passed.

## ARO preflight — December 22, 2026

- Confirmed the authenticated API matched the supplied cluster endpoint and
  OpenShift reported Azure infrastructure. ClusterVersion was `4.21.22`,
  available and not progressing. The RuntimeClass list was empty.
- **No-go:** `4.21.22` is below the plan's `4.22+` floor. Stopped before any
  cluster changes, operator installs, canary workloads or credential staging.
  The empty RuntimeClass list does not establish whether both placements are
  supported. Regional install availability and Azure capacity were not verified.
- Resume with a fresh, supported ARO `4.22+` cluster whose worker profile and
  OSC, Trustee, CAA and guest image combination support both required runtime
  placements. Final published artifacts and site-approved references are still
  needed for full qualification.

### Post-upgrade placement gate

- The approved in-place update completed at `4.22.25`. Both machine-config
  pools reported 3/3 updated and ready with zero degraded. The three workers
  are x86-64 RHCOS on Azure `Standard_D4s_v5` VMs. No RuntimeClasses or OSC or
  Trustee subscriptions were present.
- The Red Hat catalog offered stable OSC `1.14.1` and Trustee `1.3.0`; neither
  was installed. The published [OSC placement matrix](https://docs.redhat.com/en/documentation/openshift_sandboxed_containers/1.13/html/deploying_openshift_sandboxed_containers_on_microsoft_azure/osc-discover_azure-osc)
  lists ARO Peer Pods as GA and Azure nested virtualization as Technology
  Preview, with no supported ARO-local Kata placement listed. The `1.14.0`
  and `1.14.1` OSC release notes did not establish that the newer catalog
  release changes this. The [ARO standard-architecture support policy](https://learn.microsoft.com/en-us/azure/openshift/support-policies-v4)
  excludes OpenShift Technology Preview features.
- **No-go: same-cluster runtime support not established.** The version floor
  is no longer the blocker. The agent needs the local `kata` handler behind
  `saw-kata`; documented support for `kata-remote` does not establish support
  for that local handler on these workers. No canary, operator install, cloud
  resource changes, approval, or credential staging followed the recheck.

### Lab feasibility evidence

- **Host KVM prerequisite passed:** the repo's `kata-worker-check` against the
  verified lab API reported `UEFI KVM` on all three workers. No Pod was
  created and no worker configuration changed. This tests the host device,
  not whether CRI-O can boot a Kata VM or whether Red Hat supports it on ARO.
- No explicit OpenShift cloud-credential mode or service account issuer was
  configured in the inspected resources. Workload identity, CAA permissions,
  confidential SKU quota and the private network route remain unverified.

### Local placement canary — December 22, 2026

- **Pass: local `saw-kata` booted a VM on lab ARO `4.22.25`.** Installed OSC
  `1.14.1` using the Red Hat catalog and reviewed the manual install plan.
  Operator image ID: `sha256:038020367df456b8f0c213f1b61ec12202f60a2793819d29f01f06dc99df48de`.
- The [approved canary](aro-confidential-supervisor.md#lab-only-placement-canary)
  selected one `Standard_D4s_v5` worker. Its boot ID changed, and the Kata
  pool returned 1/1 ready with zero degraded. The other pools were healthy
  after rollout and Showroom remained available.
- The unprivileged canary used UBI 9 Minimal
  `sha256:22a783173bfcfa630bcf3a02fd3a7433db0199873e732f50a7f0ea2c959f5f6d`.
  The admitted Pod was Ready on the selected worker with `saw-kata`, no
  volumes, and service account token mounting off. Its guest boot ID differed
  from the worker's; the local `qemu-kvm` process matched the Pod's CRI sandbox.
- Peer Pods stayed disabled. No Azure changes, Trustee release, or provider
  credential staging were part of this test. Next lab gate: verify the Azure
  prerequisites and prove a genuine confidential `kata-remote` guest and the
  local agent concurrently. Same-cluster managed support remains unconfirmed;
  the successful local VM boot does not close the Jira ticket.

### Azure Peer Pod preflight — December 22, 2026

- After Microsoft sign-in, Azure Resource Manager independently matched the
  OpenShift API to the expected subscription and a `Succeeded` West US ARO
  `4.22.25` cluster. The three worker ProviderIDs matched that subscription.
- `Standard_DC2as_v5`, `Standard_DC4as_v5` and `Standard_DC8as_v5` advertised
  SEV-SNP and had no subscription restrictions in West US. Azure reported
  10 free confidential-family vCPUs, 10 free builder-family vCPUs and 2,180
  free regional vCPUs; `Standard_D2as_v5` was also unrestricted. The required
  resource providers were registered. This does not establish live capacity.
- The worker VNet belongs to the lab resource group, not the ARO-managed
  group. The worker subnet has an NSG but no NAT gateway or custom route
  table. There was no VNet peering. Azure listed the caller's lab network and
  role-assignment actions, including peering on the ARO VNet. Effective guest
  routes and rules are unproven. Prefer a separate, peered Peer Pod VNet, with
  NAT for registry egress and neither public guest ingress nor public KBS.
- ARM confirmed ARO uses a service principal, not managed identity. CCO was
  healthy, but its mode and external service account issuer were unset. An
  ARM comparison confirmed that the workshop-provisioned application is the
  ARO cluster's own service principal, not a separate CAA identity. Entra
  disables default app registration, and the signed-in member had no active
  directory roles reported. Azure resource-group rights do not establish Entra
  app-registration rights. **Next lab gate:** have the lab tenant administrator
  provision a separate, scoped CAA service principal. Do not reuse the cluster
  or workshop-wide credential, or change the tenant's app-registration policy.
- A fresh interactive login reached the verified lab tenant but still had no
  active directory roles. Entra denied creation of the proposed single-tenant
  CAA app for insufficient directory privileges. This attempt created no
  app, service principal, secret, role assignment or cluster change.
- No Azure or OpenShift resources changed in this preflight. Peer Pods remain
  disabled. No Trustee release, approved guest image or confidential placement
  has been verified. The managed support gate remains open.

### Workload federation gate — December 22, 2026

- A read-only recheck matched ARM to the live API. The cluster remained
  available on `4.22.25`, backed by its existing service principal. The
  OpenShift service account issuer field was unset and discovery returned
  `https://kubernetes.default.svc`. No ARO `pod-identity-webhook` deployment
  was found in the CCO namespace.
- **No-go on the current cluster for the documented OSC federation path.**
  Red Hat requires a managed-identity ARO cluster. In the pinned OSC `1.14.1`
  source, the credential controller checks for token-based cluster mode before
  configuring federation from the operator's environment. Resource-group rights
  to create a managed identity and trust binding do not supply an external
  issuer. No role was available to create the separate Entra app; no additional
  login or registration attempt was made.
- For this lab, the remaining same-cluster option is a lab-scoped CAA service
  principal provisioned by the tenant owner, without granting the operator a
  tenant-wide role. For federation, use an ARO cluster created with managed
  identities. The lab subscription's West US fresh-install list stopped at
  `4.21.45`; a new lab needs a verified path to `4.22+` and still has to pass
  the same-cluster runtime support gate.
- The recheck created no identity, changed no cluster authentication and left
  Peer Pods disabled. The proven `saw-kata` runtime remains in place.

### OSC Azure CCO passthrough gate — December 22, 2026

- **Kubernetes API: allowed.** With Peer Pods still disabled on ARO `4.22.25`,
  the installed OSC `1.14.1` controller's `default` service account was
  authorized to create `CredentialsRequest` objects. A strict server dry run
  as that service account accepted the
  [unmodified OSC Azure request](https://github.com/openshift/sandboxed-containers-operator/blob/1927c839eae89e309e47d2494b1d7876bc5df1dd/config/peerpods/credentials-requests/credentials_request_azure.yaml).
  The request and its target `cco-secret` were absent before and after the
  check. Dry run does not execute CCO reconciliation or Azure API operations.
- **Credential scope: no-go.** The Azure root Secret's mode annotation is
  `passthrough`; core Azure requests are provisioned. The
  [OpenShift 4.22 Azure actuator](https://github.com/openshift/cloud-credential-operator/blob/7e29af7019f60ce7846471b7a21b2e98570d26f5/pkg/azure/actuator.go)
  copies the root credential in this mode rather than minting one with the
  roles in the request. The [ARO service-principal path](https://github.com/Azure/ARO-RP/blob/319d8aa6a474837161f03a9498d6c402dceab580/pkg/cluster/clusterserviceprincipal.go)
  populates that root Secret from the platform principal. ARM confirmed the
  workshop app is that principal and has a subscription-scoped custom Owner
  role with wildcard actions, plus Contributor on the ARO-managed resource
  group. OSC would map the copied credential from `cco-secret` into
  `peer-pods-secret` for CAA. This was a no-go under the original scope
  requirement, before the exception below. It was not a Kubernetes or Azure
  denial of Peer Pods or proof that every OSC deployment needs a new identity.
- **Scoped identity handoff (without the lab exception):** an authorized Entra
  operator provisions one dedicated single-tenant CAA app and service principal.
  App registration was denied for the caller and the requested app is absent.
  Do not request a directory role, wider ARM permissions, or use the platform
  credential. No live request, cloud credential or canary was created; Peer
  Pods remain disabled and no inference credential was staged.

#### Owner-approved lab exception

The lab owner explicitly accepted the existing platform principal's
subscription-wide permissions for the test-only OSC CCO passthrough flow.
This supersedes the no-go decision for this disposable lab only; it does not
change production guidance or narrow the Azure role. Keep all created Azure
resources in the owned canary scope and leave the platform identity and its
credential untouched. Do not stage an inference credential until the first
remote placement and private Trustee connectivity are proven.

#### Live CCO and confidential placement

- On ARO `4.22.25` with OSC `1.14.1`, enabling Peer Pods caused OSC's Azure
  `CredentialsRequest` to report `provisioned=true`. The generated
  `peer-pods-secret` referenced CCO's target Secret as its owner. Only
  metadata was inspected. The platform principal and its role assignments did
  not change, and no platform credential was read or exported. The canary's
  resource-group settings did not narrow the principal's Azure permissions.
- The OSC dm-verity VM image
  `sha256:7a6d9a24923bb2e90410a4cefac74802821d645635b2964385905fc013cdb9d5`
  was imported to a West US Azure Compute Gallery version. A
  single admitted, credential-free `kata-remote` Pod from the pinned UBI 9
  Minimal image became Ready. ARO reported its injected Peer Pod VM request,
  and Azure reported a matching `Standard_DC2as_v5` **ConfidentialVM** on
  the exact imported image, with vTPM enabled and no public guest IP. Azure
  reported guest-state-only disk protection and Secure Boot off. This is
  evidence of placement, not a SEV-SNP/vTPM attestation verdict.
- Both `kata-remote` and the previously proven `saw-kata` RuntimeClass
  existed with healthy machine pools; no local Kata, PVC, or workspace
  admission checks were repeated. No provider value or measured workspace
  bootstrap was used. Removing the placement Pod removed its Azure VM,
  NIC, and disk. The canary does not establish managed support for the full
  same-cluster profile.

#### Checks before Trustee install approval

- The lab catalog resolved Red Hat build of Trustee `1.3.0`. The exact
  install plan grants its service account cluster-wide Secret read and
  write permissions, even with an own-namespace OperatorGroup. That would
  allow access to the platform credential, so the plan was initially held.
  Use a supported scoped installation or a separate trusted Trustee
  environment with no access to the lab's platform credential.
- A transport-only KBS used the pinned Red Hat image
  `sha256:745dc92c4ce42546a20bce640aa962cbc1da1512b9f89236809bc5e36b316777`,
  no Kubernetes API permissions or service account token, and no public
  Route. Its ClusterIP Service maps HTTPS `443` to `8080`, trusts a separate
  signer anchor, and denies both administrative requests and resource release
  by default. The probe staged no resource and did not configure a measured
  attestation policy.
- A fresh `kata-remote` network probe verified DNS and the OpenShift serving
  CA without disabling certificate validation. KBS logged HTTPS `200` on
  `/healthz` and `401` on the empty, unauthenticated resource request. KBS
  saw the OVN Pod IP as the source, not the Azure VM's private NIC address.
  The `401` is a transport result, not an attestation or release-policy decision.
- The ordinary `saw-kata` isolation control did not run its network test
  with Peer Pods enabled. The first sandbox launch reported a vCPU hot-add
  failure; a single retry without the probe's CPU limit still hit sandbox
  creation timeouts. CRI-O logged both error classes. No runtime or node
  settings were changed for the retry. This is neither an observed network
  denial nor proof that the two placements can run together.
- A separate replacement Peer Pod supplied only the KBS URL and public CA in
  per-Pod initdata, without overriding the guest policy. Its in-guest request
  to CDH's loopback resource endpoint returned an HTTP error. KBS logged no
  corresponding request, so this did not establish the guest-to-KBS route,
  initdata precedence, PCR08 semantics, or a release denial. Keep all
  registrations and inference credential staging off.
- Removed the diagnostic Pods, temporary KBS, and its probe network allowance.
  The canary namespace retained its default deny and placement guard. Azure
  confirmed no diagnostic VM, disk, NIC, or private endpoint remained. The
  lab network, image gallery and approved CAA CCO configuration were retained
  for follow-up.

#### Owner-approved Trustee install and private KBS

- After the lab owner explicitly approved those permissions as a test-only
  exception, the exact pending OLM plan completed and `trustee-operator.v1.3.0`
  succeeded. The controller pin was
  `sha256:82265caf45b3d617b62985878a6f8c35cd9404b8911adab700a04807d7ba4686`;
  the operand used the Red Hat KBS pin from the transport-only test. This is
  separate from the CAA CCO exception. No platform credential was manually
  inspected, exposed, changed, or rotated.
- The operator created an allow policy for cluster Pods and an admitted
  passthrough Route even with `kbsServiceType: ClusterIP`. The KBS operand
  had no Ready endpoint. An administrative default-deny Pod ingress policy
  was already in force; a narrowly scoped admission rule now denies Routes
  to the lab KBS Services. A dry-run Route was denied, the generated Route was
  removed, and the Route list was empty before the operand became Ready.
  The chart's namespaced bootstrap deny policy by itself does not override
  the vendor allow. Do not start a production operand without an enforced
  private ingress boundary and a supported configuration that does not
  publish the Route.
- The operand initially could not start its attestation service with the
  lab RSA token signer. The operator preserved the generated copies when
  the source reference changed. Regeneration from the distinct P-256 signer,
  verification of the matching public key, and replacement of the stale Pod
  brought up the private HTTPS listener on `8080`. KBS used `DenyAll` admin
  mode and an explicit default-deny resource policy. The separate OpenShift
  serving CA remained unchanged. No inference value was staged.

#### Credential-free retry against installed Trustee

- The `saw-kata` control launched without CPU or memory sizing requests;
  this was the only sizing change from the prior failed control. It resolved
  the correct private KBS Service, then timed out connecting to `443` while
  the administrative policy passed only the `kata-remote` probe's Pod label
  in its dedicated namespace. The ordinary control ran concurrently with the
  remote probe on the same worker. This verifies lab coexistence for these
  canaries, not vendor support or placement of the real agent and supervisor.
- Azure reported a `Standard_DC2as_v5` ConfidentialVM with vTPM for the new
  `kata-remote` probe. The container validated the serving CA and received
  HTTPS `200`; KBS correlated that request to the replacement OVN Pod IP.
  No global initdata or guest policy was changed. The probe's completion code
  indicates a local CDH HTTP error; the guest's exact status and error text
  did not survive in the container logs. KBS logged neither `/auth` nor
  `/attest` nor the corresponding resource request. This is **not** a KBS
  denial and does not prove whether guest DNS, routing, TLS, or initdata
  caused the failure.
- No references, workspace registrations, Vault/ESO staging, or provider
  values were published. The ownership, rotation and revocation tests did
  not run.
- Restored administrative deny-all ingress and removed the temporary
  network allowance and both test Pods. Azure confirmed zero canary VMs,
  disks, NICs or private endpoints in the lab scope. The approved operator
  and ready KBS operand remain installed, with no Route and only the stock
  `attestation-status` example resource. The lab token signer is short-lived;
  verify expiry before another retry.

#### Guest RPC and Azure route diagnostic

- A single new `kata-remote` Pod used the same per-Pod initdata and unchanged
  guest image and policy. It reported only HTTP status and fixed categories
  through the existing private KBS health endpoint, independent of the guest
  container logs. Guest `/info` returned `200`. The built-in sample CDH
  request and a separate guest attestation agent token request both returned
  `500` with an RPC error category. That category does not establish that a
  local socket failed; the RPC layer may wrap a downstream error. KBS logged
  neither `/auth` nor `/attest` nor the sample resource request. No token,
  evidence body, or value was written to logs or operator evidence.
- The VM's effective Azure NIC routes showed that the most specific match for
  the KBS ClusterIP has next hop `None`. The replacement guest still had no
  public IP. This establishes that the ClusterIP is unroutable **through the
  Azure NIC** even though it works through the Pod overlay. It does not prove
  which error the guest RPC wrapped or that fixing the route alone is enough.
- A spec for an ARO internal load-balancer Service with `443` and only the
  lab Peer Pod subnet as its source passed strict server dry run. Its selector
  was deliberately unbound. No endpoint, DNS record, or network rule was
  created. After separate lab approval, verify the private frontend, exact
  TLS SAN, effective source restrictions, and observed guest source before
  binding a backend. Rerun only the credential-free guest probe and require
  a corresponding KBS request before proceeding to measured approvals.
- The probe and temporary policy were removed, administrative deny-all and
  the resource deny policy were re-verified, and Azure reported no remaining
  canary VM, disk, NIC or private endpoint. Ready KBS has no Route and no
  provider value. No completed Kata, PVC, or workspace admission test was rerun.

#### Private ARO frontend canary

- Created the owner-approved internal `LoadBalancer` Service with no selected
  Pods. Verified one private VIP, `Local` traffic policy, `443` to KBS `8080`,
  and a separate health probe, with no data NodePort. The subnet allow alone
  was insufficient: Azure also had its default intra-VNet allow. Verified the
  controller installed an exact frontend deny after the dedicated subnet
  allow and before that default. No manual change to the ARO-managed NSG was
  required. Tested that Route admission denied this frontend before attaching
  it to the one Ready KBS Pod.
- Linked the existing TLS hostname to the VIP only in the dedicated Peer Pod
  VNet; cluster DNS was unchanged. Verified the certificate hostname and CA,
  and allowed only the VIP on TCP `443` through the lab guest egress guard.
  The one new guest was an Azure `Standard_DC2as_v5` confidential VM with vTPM
  and no public IP. Its NIC's effective route to the VIP was `VNetPeering`.
- The unchanged guest probe reported `/info` `200` and the guest AA token
  call returned `200`. KBS saw five `POST /kbs/v0/auth` and five
  `POST /kbs/v0/attest` responses at `200`; all sources matched the actual
  guest NIC. The sample CDH call reported a bounded RPC error. The corresponding
  three sample resource requests came from the same NIC and returned `401`
  with `PolicyDeny` in the pinned server's logs. This is a KBS resource-policy
  denial, not a network timeout or an attestation rejection. No value was
  released and no token or evidence body was saved to operator evidence.
- Trustee logged missing reference values during this credential-free run.
  An attestation token here does not establish reference enforcement, per-Pod
  initdata precedence, or `PCR08` claim matching. The next gate is the final
  admitted guest and supervisor artifacts with reviewed references, then
  explicit KBS decisions for wrong-reference and wrong-initdata probes. No
  workspace approvals, provider values, or Vault/ESO staging were created.
  No ordinary Kata, PVC, or workspace admission qualification was rerun.
- Unbound and removed the temporary Service and verified Azure removed its
  VIP and frontend NSG rules. Removed only the canary DNS zone and link and
  the exact lab egress rule. No diagnostic VM, disk, NIC, or private endpoint
  remained. Trustee stayed Ready on its original ClusterIP with no Route;
  the administrative Pod ingress deny and KBS resource deny remained intact.

### Existing-cluster admission and storage checks — December 22, 2026

- The installed OSC `1.14.1` CSV identified CAA at
  `sha256:334a65f72c37f7c4c71c779f1e0114661cace1d1f543241edaed6fbc0bce1f43`,
  Peer Pod webhook at
  `sha256:6d842bbb95b6deca72077d40952de3edf2abd6ee8bb1133c92ae4b782484ff20`,
  and the dm-verity VM OCI image at
  `sha256:7a6d9a24923bb2e90410a4cefac74802821d645635b2964385905fc013cdb9d5`.
  These are operator-advertised pins, not observed remote runtime images, an
  approved Azure gallery version, or attestation measurements.
- The initial strict server dry run rejected `namespaceObject.metadata.uid`:
  the CEL namespace type does not declare the lowercase JSON field. With the
  dynamic metadata lookup, the actual rendered admission policy, binding and
  supervisor AdminNetworkPolicy all passed strict server dry run. The
  rendered companion and Developer Hub cluster policies also passed strict
  server dry run; this does not prove Tekton or GitOps reconciliation.
- In one disposable namespace, a test policy evaluated the same UID rule on
  dry-run ConfigMap requests. It allowed the original UID and denied a request
  after the namespace was recreated with the same name. The namespace and
  policy objects were removed and checked absent. No workspace Pods, credentials
  or live network policies were created. This does not qualify runtime Pod
  admission, KBS reachability or attestation.
- A separate ordinary storage canary wrote a public marker to a disposable
  Azure Disk CSI PVC from a `saw-kata` Pod. A distinct `saw-kata` Pod on the same
  worker read the marker with the same PVC UID and PV. Both Pods and the PVC
  were removed with their namespace; the delete-reclaim PV was checked absent.
  This is not an OpenShell stop/start or confidential supervisor replacement.
- The focused chart and mounted reconciler suites passed **53** tests against
  the pinned Helm archive. Another **153** runtime policy, Trustee chart and
  bridge tests passed locally; `make lint-static` also passed. The existing lab
  `KataConfig` accepted a server dry-run change of only `enablePeerPods`;
  its live copy stayed disabled and all machine-config pools remained ready.
  At the time, Entra had no match for the requested dedicated principal. The
  subsequent lab-only CCO exception and results are recorded above.

### Trustee candidate preflight — December 22, 2026

- The lab catalog advertised Trustee `1.3.0` and the Trustee runtime image
  `sha256:745dc92c4ce42546a20bce640aa962cbc1da1512b9f89236809bc5e36b316777`.
  Anonymous source metadata was unavailable; no registry credentials were
  extracted and Trustee was not yet installed at this preflight.
- Synthetic initdata matched the [OSC on ARO documented PCR08 calculation](https://docs.redhat.com/en/documentation/openshift_sandboxed_containers/1.13/html/deploying_confidential_containers_on_microsoft_azure_red_hat_openshift/configure-cc-overview_aro-cc).
  This checks the output format, not the final guest's initial PCR, per-Pod
  initdata selection, or the selected Trustee binary's emitted claim. Keep
  release approvals off until those are observed for the exact artifacts.

### Final-artifact staging and reference preflight — December 22, 2026

- The ARO-managed Azure-backed image registry had a Ready ClusterIP, no
  Route, and rejected an unauthenticated request after TLS validation. The
  three candidate manifests above were copied to a dedicated private staging
  project and checked by digest. The reconciler copy completed from a
  non-root, temporary in-cluster uploader scoped to its single ImageStream
  after the workstation could not reuse blobs via the managed-storage redirect.
  Verified removal of the upload Pod, temporary publisher identities and
  bindings, and the local auth file. Registry management, TLS and storage
  access did not change. Trustee remained Ready, private and deny-by-default.
- Staging in the cluster registry is not proof that the Azure guest can pull
  the supervisor. No private ACR was found in the two lab resource groups;
  `Microsoft.ContainerRegistry` was unregistered. No provider was registered
  and no registry, private endpoint or public Route was provisioned. Select
  an approved registry reachable by the guest before pinning the launch.
- Red Hat Veritas ran from `coco-tools:0.5.1`, pinned to its `linux/amd64`
  manifest `sha256:ad6e652427ca263faf7e1ab089871c35bf62f8822b817db6ffc5a19d2acfbefb`.
  The public-only Azure SNP preflight for OCP `4.22.25` and OSC `1.14.1`
  stopped when `registry.redhat.io` refused anonymous access to the
  dm-verity guest image. Red Hat's public registry reported that this
  repository requires terms acceptance and is only on `registry.redhat.io`.
  An entitled local login subsequently retrieved the guest manifest, and
  the `1.14.1` tag matched the installed digest
  `sha256:7a6d9a24923bb2e90410a4cefac74802821d645635b2964385905fc013cdb9d5`.
  The cluster-wide pull secret was not read. The temporary registry-only
  credential copy was removed after the local run.
- The pinned tool's default Rekor hostname returned NXDOMAIN. The Red Hat
  Rekor endpoint published in [Veritas maintainer commit `2f1fbb8`](https://github.com/confidential-devhub/veritas/commit/2f1fbb8d43cefd07623ea8c7effbaa2eee80b1d1)
  served its key over verified HTTPS. The bundled Cosign `3.0.6` expected a
  new-format trust root, while the exact guest digest publishes a legacy
  signature. The local retry used a signature-verified Cosign `3.1.3`
  binary (`sha256:4629c757b7618056f8ddd7e2625ae9fdd94c0372a65049520bc7d9df9efc7f71`)
  and explicitly selected that legacy format with Red Hat signature,
  image digest claim, and Rekor verification enabled.
- Veritas produced a local ConfigMap with unexpired `snp_pcr03`, `snp_pcr08`,
  `snp_pcr09`, `snp_pcr11`, and `snp_pcr12` values. Its `snp_pcr08` matched
  the independently calculated value for the exact synthetic initdata.
  The output does not include a distinct SEV-SNP launch-measurement reference
  and does not prove per-Pod initdata precedence or Trustee `1.3.0`
  enforcement. Nothing was applied to ARO; retain these as local preflight
  evidence, not final supervisor release references.
- No workspace approval, provider value, Vault/ESO staging, or verified
  `PCR08`/initdata policy decision was created in this phase. No completed
  runtime, PVC, admission or transport test was repeated.

### Private supervisor registry — December 22, 2026

- The built-in registry was ready on its original ClusterIP, with no Route
  and its managed Azure storage redirects unchanged. Comparing its service IP
  against the previously captured Peer Pod NIC routes yielded `None` as the
  longest-prefix next hop. Did not change the built-in registry or retry the
  completed KBS network canary.
- Registered `Microsoft.ContainerRegistry` in the verified workshop
  subscription. Azure validated a private-only deployment and What-If showed
  eight creates in the dedicated lab group, with no updates or deletions.
  Provisioned a temporary Premium ACR, a Private Link endpoint, a separate
  NSG-protected endpoint subnet, and private DNS links to the lab and ARO
  networks. Verified endpoint approval and that public access, admin access,
  anonymous pulls, and trusted-service network bypass are disabled.
- A restricted credential-free ARO Pod observed verified TLS with both exact
  private IPs: login `/v2/` returned `401`, and the regional data endpoint
  returned `403` without credentials. Removed the probe. Mirrored only the
  supervisor to ACR, preserving and reading back manifest digest
  `sha256:9eda618de478c8237914569ae08c72c1723af5275a39e68db3665949161b1eeb`.
  Removed the repository-scoped writer, its Kubernetes credentials and
  uploader resources. No platform or personal registry credential was used.
- The original lab guard refused the new Pod name on server dry run; no VM was
  launched on that attempt. Temporarily added an operator- and exact-image-
  bound canary approval without weakening the original rule. Server dry run
  admitted the pinned canary and refused a substituted image.
- One new `kata-remote` Pod was `Running` with the exact private ACR digest
  as its image ID. Kubernetes recorded `Pulling`, `Pulled` and `Started`;
  the selected worker's CAA correlated VM creation and deletion to that
  canary, and Azure recorded the matching VM creation request. The test used
  one expiring, repository-scoped pull credential and TCP `443` egress only
  to the two private ACR IPs. The Pod log was empty and an independent live
  VM security-profile snapshot was not captured on this run. This validates
  private image pull and container start, not final measured launch.
- Restored the original placement policy; removed the Pod, pull Secret,
  temporary egress rule, and both ACR canary tokens. No owned canary VM,
  disk or NIC remains. The private, billable test registry and its endpoint
  and DNS configuration remain for the measured-launch phase. No provider
  value, workspace approval, or Trustee release was staged or tested.

### Per-Pod guest policy probe — December 22, 2026

- Reused the previous pull canary's CAA logs, not another registry launch.
  On CRI-O `1.35.12-1.rhaos4.22.gitbc34968.el9`, CAA recorded an ephemeral
  `tmpfs` sandbox storage and `image_guest_pull` for both the pause and
  supervisor container requests. The supervisor had CRI-O-injected bind
  mounts even with no declared volumes, including `/etc/resolv.conf`,
  `/etc/passwd`, `/dev/termination-log`, and `/run/secrets`. These are
  structural observations, not approval of the mount sources or options,
  or a capture of the final OpenShell TLS and temporary volumes.
- `peer-pods-cm` had no global `INITDATA`. One bounded Pod passed strict
  admission with exact policy-only initdata that denied `CreateSandboxRequest`
  and `CreateContainerRequest`. The same Pod without the annotation was denied
  in server dry run. The first dry run had revealed OpenShift's automatic
  registry pull reference; the submitted Pod instead referenced a temporary
  immutable Docker config with empty `auths`, and mounted no service-account
  token. No global setting, registry egress rule, or Trustee policy changed.
- Azure provisioned a confidential VM with vTPM. CAA repeatedly received
  connection refused from the guest agent forwarder. The sandbox RPC reached
  its deadline without a correlated `CreateSandbox` dispatch or a Kata
  policy decision. Kubelet started a second sandbox attempt for the same Pod
  before the probe ended. No application container or provider credential
  was involved. This is a guest startup failure, **not** a policy denial,
  PCR08 observation, or Trustee decision.
- Restored and verified the original placement guard. After the runtime's
  retry drained, verified that no owned Pod, PeerPod, empty auth
  Secret, Azure VM, disk, or NIC remained. Trustee still had no Route and
  retained its deny-by-default resource policy.
### Per-Pod guest policy enforcement — December 23, 2026

- Reconstructed the exact policy-only input (SHA-256
  `29326c0d96a561037eb29a577533c670f7a0b3848043bcfaf6816e1117a99cde`)
  and preserved its `policy.rego` bytes. Added only public `aa.toml` and
  `cdh.toml` for the private KBS HTTPS origin and CA, with no inline CDH
  credentials. The combined initdata SHA-256 was
  `fd0fea712ba3987aae1af37fb22db3277aadbdf036ac31e1670d77b5ac41f7d2`.
  Global initdata remained unset. The Pod supplied only an empty registry
  auth reference; that evidence did not enumerate CAA's ServiceAccount
  pull references. No provider credential was staged and no network or
  Trustee policy changed.
- The selected worker's CAA logged a ready guest agent and correlated
  `CreateSandbox` with `PermissionDenied` from Kata:
  `CreateSandboxRequest is blocked by policy`. Kubelet surfaced only a
  generic timeout and automatically retried; CAA logged the same explicit
  Kata denial for the retry. Neither attempt started the workload.
- Restored the placement guard. No canary Pod, PeerPod or empty auth Secret
  remained, and CAA logged deletion of both exact VMs. Trustee had no Route
  and retained its default-deny resource policy. The December 22 failure
  remains a startup failure; this comparison does not by itself establish
  its root cause.
- This proves enforcement of the per-Pod guest policy with no global
  initdata, not precedence over a configured global value, positive
  supervisor startup, PCR08/initdata appraisal, or KBS release. The ARO
  reconciler now rejects incomplete AA/CDH inputs even when their hash is
  otherwise approved. The cached Red Hat CoCo tools `0.5.1` generator
  rejected the repo's native policy settings (`pause_container_id_policy`
  missing); it did not generate a policy. Match the generator, rules and
  settings to the installed ARO guest and the final admitted supervisor
  before the next launch. Do not substitute the native `kata-cc` policy.
- The vendor-published provenance names the exact guest build revision
  `548d0728bcd10bc1ae96ac3fecff1070cc6bd6ef`. Its Dockerfile pins payload
  `sha256:6f768d1824bd9b0800ae3583a3ab980ef3fc6ddc1c9144183c75be04826ff0f1`.
  The payload labels and provenance identify OpenShift Cloud API Adaptor
  `4f061eead3b6560da6a062bbc49adc13d647421b`, whose guest build uses Kata
  `12f68759a57aaa3af60dd598c242bbdc3ec6cfe9` with `agent-policy init-data`.
  The amd64 payload's embedded `kata-vcs-ref` confirms that Kata revision.
  The pinned Kata source reports `4.2.0` and supplies both generator inputs.
  Built `genpolicy` locally from that exact source with Rust `1.96.0` and
  the checked-in dependency lockfile. It reported the pinned revision and
  generated a policy from a minimal synthetic Pod and public AA/CDH inputs.
  The strict parser rejected `spec.automountServiceAccountToken` in the first
  input. The second input was a minimal local fixture, never submitted to
  ARO; the real Pod must still disable token mounting. No unsupported-field
  bypass was used and no generated policy from this smoke test is approved
  for the real supervisor.
  This is a build-input trace, not independent verification of the
  provenance signatures or of the final Azure guest measurement.
- The running KBS `linux/amd64` digest was
  `sha256:0476a82b958b03ed2a67ec95dcd15b3f833fc3f8f6f9d6688d3faa040ec7f533`,
  a member of the Trustee `1.3.0` catalog index recorded above. Its published
  source revision `c59d99f20ce39f43c3e2d708d8b49778bd24eab0` maps the quoted
  Azure SHA-256 PCR08 to both `tpm.pcr08` and `init_data`; the EAR broker
  preserves `init_data` in annotated evidence. When an expected initdata
  hash is supplied to that verifier, it compares PCR08 to its SHA-256 extend
  from zero, matching the local candidate calculation. This is code review
  of the selected release, not a live observation of the final guest claims.
- At handoff the lab had no installed OpenShell gateway StatefulSet, Sandbox,
  Argo Application, or ExternalSecret CRD. KBS exposed only ClusterIP
  `443` to backend `8080`. The successful guest-only private frontend from
  the earlier canary had been removed. The next end-to-end phase needs the
  scoped application foundation and the reviewed private guest KBS path.
- Runtime unit and focused ARO chart regression suite: **338 passed, 2
  skipped**. Reran the initially skipped compiler-to-Rust governance test
  with the installed Rust toolchain; it passed. The existing placement,
  storage and image pull canaries were not rerun.

### Stock supervisor constructor and admission — December 23, 2026

- Verified both OpenShell `0.1.12` OCI chart hashes and rendered the shared
  `custom-inference` workspace. Resolved the `openshell-gateway` container's
  two `900`-second timeout overrides and passed the real compiled agent command
  to the supervisor Pod constructor at `c2775b8d` plus the canonical carry.
  The bootstrap, registration IDs, endpoint and registry host in this render
  are synthetic. They are not an enrollment or deployable artifact.
- The first constructor output left service links unset for `kata-remote`.
  The ARO carry now disables them so workspace Services cannot add
  unpredictable names and values to the measured guest environment. ARO
  admission enforces the setting. The ordinary and native placement paths
  and Azure VM sizing are unchanged. The previously staged gateway digest
  predates this change; neither it nor the previously staged reconciler
  digest (which predates the AA/CDH input checks) is the final candidate.
- The updated supervisor passed one server-side Pod dry-run as the canary
  gateway ServiceAccount under `restricted-v2`. The webhook requested
  `kata.peerpods.io/vm: 1`, with `250m` CPU / `120Mi` RuntimeClass
  overhead. There was no PVC or provider Secret. The exact five volumes were
  `bootstrap`, `sa-token`, `run`, `logs` and `client-tls`. Token automount
  was off; the one explicit token projection had audience `openshell-gateway`.
  Both TLS-related Secret mounts were read-only; `client-tls` projected only
  `ca.crt`. This observed admitted references, not successful guest mounts.
- The temporary admission exception matched only the exact Pod, runtime
  and actor with `request.dryRun == true`. Restored the original guard and
  cleaned up its temporary accounts and RBAC by UID. No Pod, Azure VM,
  credential or workspace approval was created, and Trustee access and policy
  did not change. This did not exercise a deployed workspace or gateway.
  The changed workspace admission policy also passed strict API server dry-run
  without being installed or bound.
- The exact guest `genpolicy` rejected the admitted Pod at
  `metadata.creationTimestamp`. An API/scheduling-field diagnostic copy
  then reported unsupported `runAsNonRoot`. Do not treat either as a guest
  failure or strip security fields from a launch manifest to satisfy the
  tool. Review how the exact CRI-O/Kata path represents the admitted
  non-root, SELinux/seccomp and mount constraints before allowing the final
  OCI request. No guest policy or measured release was approved here.
- The selected worker's rendered CRI-O config specifies `/usr/bin/pod`
  and the OpenShift pause manifest
  `sha256:f74e945b6b49e42b07a9305993a9f0cc5a8d7e4f3fc1f2204a48eb8c174affc1`,
  not the matching generator's public default. The configured ARO release
  mirror requires authentication, and the existing local Quay login does
  not have access to the source repository. On the designated worker,
  read-only CRI-O image inspection confirmed that digest and executable. The
  cached four-layer manifest matched the configured digest byte-for-byte. No
  platform or cluster pull credential was read. The pinned agent source uses
  its embedded pause bundle for sandbox `image_guest_pull` requests and CDH
  for application images. Confirm the actual embedded bundle and request
  before using this distinction in policy. The cached manifest alone is not
  a complete layer or embedded-bundle verification.
- Updated local `linux/amd64` build digests:
  - Gateway: `sha256:ab209ddbf84f3e9c03f5e297f3c54b66b0eab902084d09eb26f7d88f0fd5826e`.
    It passed a network-disabled version check for `0.1.10-rhaiv.0`.
  - Reconciler: `sha256:ad0a45f927bdb27abe07c4b1704c9ad001513f02343d49c692e52a5bf67dac49`.
    It passed a non-root, network-disabled import check.
  Neither rebuild was published or deployed.
- The pinned driver passed **347** tests (one manual emitter test excluded
  from the suite and run separately). The resolver, ARO and companion
  security chart suites passed **36** tests against the pinned package.
  Another **19** hardware-profile chart checks passed.

### Exact host/guest policy inputs — December 23, 2026

- The entitled `registry.redhat.io/openshift4/ose-pod-rhel9` repository serves
  the exact worker pause manifest recorded above. The manifest matched the
  worker cache byte-for-byte, and each of its four layers and image config
  verified against its descriptor. No cluster pull Secret was read or
  changed. The verified guest build separately embeds `pause-bundle.tar.gz`
  (`sha256:305da594f5c6e96e0f61975641bb5094ceee922a892cb849c0ff320c555802ce`)
  from its pinned amd64 payload. Its OCI process is `/pause` with UID/GID 0,
  not the host `/usr/bin/pod`. The guest checks the host `CreateContainer`
  request before substituting that embedded process. This is a verified
  build input, not a new measurement of the live guest disk.
- The worker has Kata shim `3.31.0-6.rhaos4.22.el9`, revision
  `9c292b77ce41d13b9153267bd68f84e149e23a83`, distinct from the `4.2.0`
  guest. The matching Red Hat source RPM passed signature and payload checks.
  The worker's remote configuration has `disable_guest_empty_dir = false`,
  `emptydir_mode = "shared-fs"` and `disable_guest_seccomp = true`. Its remote
  shim rewrites ordinary `emptyDir` to guest-local storage; for the TLS and
  token mounts it calls `CopyFile` instead of filesystem sharing. Thus neither
  the guest generator's encrypted-block default nor the host's seccomp
  admission is evidence of the guest enforcement. Verify actual RPCs, mount
  contents and copy boundaries before final approval. No storage helper was
  installed.
- The stock matching generator processed an offline-only projection of the
  admitted Pod using verified pause and supervisor manifests, then refused to
  emit policy because its containerd-based identity model expected a
  supplemental GID 0. It also skips uncompressed OCI image layers during
  user and group discovery. Neither result justifies adding GID 0 or omitting
  any security setting on the launch Pod. The selected worker advertises
  strict supplemental groups, and its CRI-O source confirms strict mode
  omits image-derived additional groups. The ARO-only driver and admission
  rule now require `Strict` without explicit supplemental groups. The real
  constructor and updated policy passed server-side dry-run under
  `restricted-v2`; no policy or Pod was created and the temporary guard
  exception and RBAC were cleaned up. Driver tests: **347** passed, **one**
  manual emitter passed separately, and **20** pinned chart tests passed.
  The earlier gateway image predates this carry change; do not deploy it.
- Tightened ARO Pod admission to the observed mount layout: three read-only
  infrastructure projections, a one-hour gateway-audience token, and exactly
  two default scratch volumes. The full rendered policy passed strict API
  validation. A temporary binding scoped to one dry-run name admitted the
  expected layout and denied a writable token mount, memory-backed scratch,
  and a changed token lifetime. Neither test object nor any Pod was left.
  This tests the Kubernetes boundary, not the Kata `CopyFile` or mount RPCs.
- Rebuilt and inspected the local `linux/amd64` gateway with the Strict driver
  carry: `sha256:57b920a10bd5d09842a73104d639e759f8de9854700c9098796ceab72ccdd2b0`.
  The build's version check reported `0.1.10-rhaiv.0`. This image was not
  published or deployed. An offline diagnostic build of the guest-matched
  generator passed six tests for supplemental-group selection. Running it
  against the diagnostic projection and the exact cached image manifests
  emitted the admitted supervisor UID, primary GID and only that GID in the
  OCI supplementary group list. Its generated mounts and storages are still
  vendor defaults, not a validated ARO launch policy.
- The installed CAA image config reports revision
  `238b4c0fdd4901d3060f496c1ee31edc7f240754`. Source at that revision confirms
  CAA uses global `INITDATA` only when the per-Pod annotation is empty.
  The signed worker shim decodes the Pod annotation and sends its raw TOML
  to CAA, which re-encodes it for the guest. This is source confirmation,
  not a live two-value precedence test; global initdata was left unset.
  The same source reads pull Secrets from both the Pod and its
  ServiceAccount. Verify both sets of references before the canary.
- Keep testing the stock gateway Service over the application overlay first.
  The earlier KBS probe showed that a Peer Pod container could use a
  ClusterIP even though the guest-host attestation agent could not. The
  latter needs the reviewed private frontend for KBS; that result alone
  does not justify changing the supervisor's gateway endpoint.
- The signed shim sends `image_guest_pull` in the pause and supervisor
  `CreateContainerRequest` storage lists, not in `CreateSandboxRequest`.
  The guest chooses its embedded pause bundle from the image storage role
  metadata, and independently chooses whether to substitute the pause
  process from the OCI role annotations. For applications it passes the
  storage source to CDH as the image reference. The final policy must require
  consistent roles across both inputs and the exact pinned application
  storage source, not only an image annotation. The measured public
  bootstrap is an exact OCI environment value; `CopyFile` path checks do
  not establish the contents of infrastructure files.
- Remaining gate: produce a restrictive CRI-O-aware policy for sandbox setup
  and both container creations, and verify the mounted inputs. The final
  guest must also reach the gateway's verified private TLS endpoint
  independently of KBS. No live supervisor, attestation, approval publication
  or provider staging was attempted here.

### Offline ARO guest storage checks — December 23, 2026

- The ARO storage predicates separately check sandbox shared memory, the
  embedded pause pull, the pinned application pull, and guest-local scratch.
  Scratch must use the exact, distinct `run` and `logs` locations and the
  matching writable OCI destinations. The locked profile values must be
  verified; the synthetic requests do not establish the worker's actual
  filesystem GID or mount options.
- Seven tests passed with OPA `1.4.2` and with the guest-pinned Regorus revision
  `898643129e3652efd43e596f978d99f85e770235` built with the guest's feature
  selection. The latter caught two compatibility differences during
  development. These predicates publish no RPC decisions; the complete
  process, infrastructure mount and `CopyFile` rules are still needed.
- Independently checked the expected lab API: OpenShift `4.22.25` remained
  available and was not progressing. No cluster or Azure settings changed.

### Offline ARO infrastructure projection checks — December 23, 2026

- Added separate predicates for the three read-only OpenShell infrastructure
  mounts. They constrain the shim's generated guest paths and the approved
  file names and metadata for Kubernetes AtomicWriter copies. They reject a
  second alias of the same projection and allow a new generation for projected
  token renewal. This is not verification of file contents or release policy.
- Four new synthetic tests passed in the guest-pinned evaluator and in OPA.
  The combined OPA suite passed all eleven cases. The policy still needs to
  link copies sent before `CreateContainerRequest` to the same approved
  supervisor launch and check the complete process and OCI request. No tests
  changed a live guest or approved a launch.
- Rechecked the expected ARO API. The cluster remains available at `4.22.25`;
  both the Trustee and SAW KBS Services are still `ClusterIP`. This does not
  show guest-host access to KBS over the private Azure path.

### Offline ARO copy-to-launch binding — December 23, 2026

- The pinned worker copies each projection before it sends the supervisor
  `CreateContainerRequest`. The matching guest evaluator applies policy
  state patches after an allow decision, before the RPC operation completes.
  The new predicates reserve only one provisional container ID and one root
  per projection. The supervisor request must agree with the saved sandbox
  ID, container ID and exact read-only OCI sources. Rotation cannot switch
  to a different root after binding. State records policy decisions, not
  successful writes or container startup.
- The composition also requires the pinned image and scratch storage, a
  matching execution ID, no shared PID namespace, the approved OCI process,
  and the exact public bootstrap environment entry. An explicit UUID mode
  accommodates the driver's generated ID without varying other process
  fields. The UUID is linked to the supervisor Pod name and sandbox
  annotation, not to the owner's identity.
- All 17 synthetic cases passed with OPA `1.4.2` and guest-pinned Regorus
  `898643129e3652efd43e596f978d99f85e770235`. The state fixtures check the
  expected single `add` operations and simulate their application. These
  helpers are not installed RPC rules. Actual CRI-O-generated mounts,
  reviewed projection metadata, and the remaining sandbox, pause and
  lifecycle requests still need to be covered. No live canary or Trustee
  release test ran in this phase.

### ARO RPC candidate and private frontend — December 23, 2026

- Wired the guest helpers to fail-closed sandbox, pause, copy, supervisor
  and lifecycle RPC entry points. The assembler emits one reviewed public
  profile with the rules; normalized request fields are still checked by
  the role, storage, process or projection predicates. The untouched
  remainder and the order of OCI mounts must match the profile exactly.
  Unreviewed network payloads, `CopyFile` sources, exec, streams and policy
  replacement remain denied.
- All 21 synthetic RPC/predicate tests passed with OPA `1.4.2` and the
  guest-pinned Regorus revision above. All 19 assembler tests passed. OPA
  accepted the standalone assembled policy, allowed the fixture sandbox and
  denied exec; the initdata CLI generated a synthetic ARO bundle offline.
  No bundle was installed or approved. Review actual CRI-O-injected mounts,
  pause setup and the full shim request sequence before deploying a policy.
- The previous registry was found in the dedicated Peer Pod lab group, not
  either group checked by the earlier inventory. Its private endpoint was
  approved; public access, admin access, anonymous pulls and trusted-service
  bypass are disabled. No replacement registry, new identity or pull
  credential was created.
- Created a new unbound internal KBS frontend. Azure assigned a private
  address, no public frontend and TCP `443` with a separate health probe.
  Verified the exact Peer Pod subnet allow and the later deny for other
  sources in the managed NSG. The Service targets `8080`, has no data
  NodePort and has zero selected endpoints. The existing Trustee Services
  remain ClusterIP. The Route guard now denies the new frontend as well;
  verified by API server dry-run with no Route created.
- Verified the existing KBS backend's TLS CA and hostname over a temporary
  loopback port-forward. This does not prove private guest path, DNS or
  ordinary-agent denial. No private backend binding or credential staged;
  final supervisor canary, Trustee appraisal and release tests remain open.

### Private frontend and restrictive sandbox gate — December 23, 2026

- Completed the split DNS link only in the dedicated Peer Pod VNet and
  permitted that subnet to reach the private frontend IP on TCP `443` only.
  Bound one ready Trustee Pod and confirmed the exact frontend allow before
  the deny for other sources. The original ClusterIP Services, administrative
  Pod ingress deny, Route guard and default-deny release policy stayed in
  force. No platform identity or unrelated network resource changed.
- One ordinary Kata Pod on the canary worker resolved the original KBS name
  to its expected ClusterIP. Both the ClusterIP and the private frontend
  timed out at TCP connect (`curl` exit 28, HTTP `000`). The probe did not
  mount a token or provider Secret. This checks the new network boundary,
  not runtime coexistence or PVC behavior again.
- A preflight rejected an automatically generated internal registry pull
  reference on the disposable remote test account. CAA merges both the
  ServiceAccount and Pod pull references. No Pod or VM was launched on that
  attempt. For the test only, the isolated account and Pod referenced the
  same owned, immutable empty registry configuration; no shared account or
  registry setting changed.
- The exact-shape canary provisioned a `Standard_DC2as_v5` confidential VM
  with vTPM and a NIC in the dedicated subnet, with no public IP. Kata
  explicitly denied `CreateSandboxRequest` before the pause process or
  workload started. The worker recorded the expected `67108864`-byte shared
  memory size and CAA the expected sandbox hostname and `tmpfs` storage
  envelope. These checks do not establish equality of the rest of the RPC.
  The candidate was never approved for Trustee release.
- A separate deny-only diagnostic reported field names, not request values.
  Only `dns` differed; the remote request supplied an empty list, with no
  mismatch in the storage shape and no unexpected fields. The assembler now
  rejects missing, malformed and unknown sandbox fields. It does not default
  or rewrite DNS. The RPC compares the approved explicit list exactly, and
  focused tests deny a changed or omitted list.
- The corrected credential-free probe pinned `dns: []` and kept all copy
  and container requests disabled. The worker reported `Agent started in
  the sandbox`, which the pinned shim emits after successful sandbox
  creation. The next phase ended with a `CreateContainer` timeout from the
  shim; there was no correlated `CopyFileRequest` or `CreateContainerRequest`
  policy decision and no pause or supervisor start. Stopped the diagnostic
  by Pod UID rather than letting kubelet continue automatic retries. Verified
  the diagnostic Pods, PeerPods, test accounts and empty registry configs
  were removed and that Azure had no owned canary VMs, disks or NICs left.
- The selected shim asks for both guest memory flags after sandbox creation
  and before creating the pause container. The next restrictive profile
  must allow that exact `GuestDetailsRequest`; the assembler now requires
  both flags and the RPC rule binds it to that lifecycle stage. This is
  verified from source, not an observed denial or proof of the timeout's
  cause. All 24 assembler tests passed, and all 23 RPC/predicate cases
  passed in both OPA and guest-pinned Regorus after the profile changes.
  No final supervisor reached the new KBS frontend and no resource was
  staged. Trustee remains Ready, private and deny-by-default.
- The installer/chart recheck ran only the 59 unsuccessful cases from the
  earlier sandboxed run. With local loopback and the repository CLI import
  path available, 57 passed. The two embedded Rust cases then passed with
  the installed toolchain and an isolated dependency cache. All 59 passed
  across these focused rechecks; this does not replace normal CI.

### First pause file copy — December 23, 2026

- One new credential-free probe added the exact `GuestDetailsRequest` and
  kept every file copy and container request denied. OPA and the guest-pinned
  Regorus each passed all six probe policy tests. Policy SHA-256:
  `d25f365f24310a8c4c23ca45c93d7bb0d873137ea047874e2423beab70a21d9d`;
  initdata SHA-256:
  `616b5656e49e578abe6deb76274202731fe04c0d27c0b0874d64164fe12d12d3`.
  This diagnostic initdata is not an approved reference.
- Worker logs for the same sandbox ID show successful sandbox creation,
  followed by a CRI-O-generated `resolv.conf` copy into the guest share for
  the pause container. Kata returned `PermissionDenied` for `CopyFileRequest`.
  Kubelet reported only the generic container timeout. This trace puts the
  live failure after the guest-details call and before pause creation. It is
  not a KBS decision. No workload or provider credential was involved.
- The installed agent's `PolicyCopyFileRequest` exposes file metadata and
  symlink targets, but omits regular-file bytes and hashes. A path, owner,
  mode and size check can constrain a copy; it does not authenticate the
  content. Do not treat approval of any pause-only copy as approval of a
  supervisor mount or as verification of a TLS or bootstrap projection.
- Removed the diagnostic Pod by UID on first failure. Verified the original
  admission guard, no remaining diagnostic resources in Kubernetes or Azure,
  and private KBS readiness with release still denied by default.
- A second credential-free diagnostic allowed exactly one sandbox-bound,
  root-owned, regular `resolv.conf` copy with the reviewed size and mode.
  It still denied every container request. All eight diagnostic policy
  cases passed under both evaluators. Live worker logs show that the resolver
  copy passed and the next generated file, `hostname`, was denied by Kata.
  The second denial confirms the resolver's copy binding was recorded. No
  pause, supervisor or KBS request was approved. Policy SHA-256:
  `e2f4c921a22b631b041d46f6b7a2fbdb4cb6ecec31546c258ee5a2c2d3a1bb59`;
  initdata SHA-256:
  `9daf5ee828ce588845b42f2c401960c6594dc75d4bbd811f650c354c27db66f6`.
  The Pod was drained by UID. The original guard, private KBS readiness,
  no Route, and default-deny release were rechecked. No diagnostic Pod,
  PeerPod, account, pull configuration, VM, disk, or NIC remained.
- The candidate assembler now requires an explicit `pause_files` map. The
  only supported entries are `resolv.conf` and `hostname`, each with a
  reviewed exact size. Kata must bind each copy to the active sandbox before
  the pause request may use that exact guest path at its corresponding OCI
  destination. The ordered mount list and options still match the profile;
  no other pre-pause copy, rewrite, or later replay is admitted. The 31
  assembler and 25 OPA/Regorus regression cases passed. The complete live
  pause request, final supervisor and appraisal are not yet qualified.

### Pause container request reached — December 23, 2026

- A credential-free probe with both exact pause-file limits passed ten policy
  cases in each evaluator. Live guest policy confirmed both copies and an
  ensuing `CreateContainerRequest` with the same sandbox identity, sandbox
  role, and no shared PID namespace. It deliberately denied the request;
  no container started, and this was not a Trustee decision.
- The observed ordered destinations were `/proc`, `/dev`, `/dev/pts`,
  `/dev/mqueue`, `/sys`, `/etc/resolv.conf`, `/dev/shm`, and `/etc/hostname`.
  Both generated-file mounts referenced their recorded copy paths. The pinned
  Kata protocol derives the mount field as `type_`, not the host OCI `type`.
  The final assembler and predicates use the guest field; the full pause
  process, storage and mount envelope still needs live validation.
- Probe policy SHA-256:
  `9c374cbb0bfaaed7d23e8a53daafbe3b6b85fc002301e5002f3270ac17abc3f4`;
  initdata SHA-256:
  `f5201c76b1898114dd09e9aeb0065b28023a11d5bf9623dbf0042977a6bae275`.
  These are diagnostic artifacts, not approved reference values. The initial
  admission guard was restored, and cleanup was verified in Kubernetes and
  Azure. The private KBS remained Route-free, Ready, and default-deny. No
  provider credential was staged or released.

### Remaining pause envelope — December 23, 2026

- One follow-up credential-free probe compared the full ordered mount objects
  (including `type_`, sources and options), the branch storage predicate and
  the exact core RPC envelope. All three matched on the signed guest. The
  request used the read-only pause root and pre-policy `/usr/bin/pod` process,
  with no OCI hooks. The diagnostic still denied creation. It did not qualify
  the remaining OCI fields, start a container or request a KBS resource.
- The CRI-O pause request includes runtime-generated annotations such as the
  pod UID and container creation time. The policy now binds the generated
  OpenShell UUID in `CreateSandboxRequest` to the later supervisor identity;
  this removes a fixed hostname dependency without allowing other sandbox
  or process fields to drift. Full OCI handling across replacement and the
  measured supervisor launch still require live validation.
- The probe passed ten cases in both local evaluators. Policy SHA-256:
  `31a38d0fe20f96db6d9f464337b87a97fdc117a75986a09ef463f994c59e951c`;
  initdata SHA-256:
  `5bf245066452d8448c35dfe03333a8f0d980f5e6e0dd7da8f9edba14783c67ce`.
  Do not publish these as references. The guard and deny-by-default private
  KBS were restored or verified, and no owned Kubernetes or Azure resources
  from the probe remained.

## Fresh-cluster evidence required

- Exact ARO/OpenShift, OSC, Trustee, CAA and guest versions; actual placement,
  policy and network evidence for both `saw-kata` and `kata-remote`.
- Exact final image and initdata digests, SEV-SNP/vTPM measurements and
  independent confirmation of the selected release's PCR08/initdata semantics.
- Two independent KBS releases; cross-owner, wrong-reference and wrong-initdata
  denials; authorized inference; natural Vault rotation, replacement without
  PVC or data changes, and fresh denial after revocation. None attempted here.

Use the [fresh-cluster runbook](aro-confidential-supervisor.md) to capture those
results. Keep raw output and site identifiers in the site's evidence directory.
