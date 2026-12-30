# ARO confidential supervisor: install, qualify, and recover

**Approval only; not ARO qualified.** Installing OSC, ordinary Kata and
Trustee does not enroll any owner. A site registration without approval reserves
only a namespace and deny policy; Developer Hub also records the owner request.
The current signed runtime still duplicates the boot envelope in the pause
request. Keep release default-deny and do not stage provider values until the
credential-free measured supervisor boots and appraises. See the
[current evidence and retry gate](aro-confidential-supervisor-qualification.md#existing-lab--december-30-2026).

Before adopting this foundation from an experimental deployment, revoke and
drain any confidential workspaces using the deployed release, then remove their
active registrations from GitOps values. Preserve retained data and approval
history. Do not adopt unsealed plans or reuse earlier registry identities.

## 1. Confirm the cluster and supported placements

Use two disposable, verified owners (one Git, one Developer Hub). Develop on
the existing cluster; run final qualification on a freshly provisioned supported
cluster. New namespaces or reinstalled applications are not a substitute.
Confirm the API URL, API trust and cluster ID independently
against the supplied Azure resource and owner-approved inventory. For read-only
checks, use `oc whoami --show-server`, `oc get clusterversion version`, and
`oc get runtimeclass saw-kata kata-remote -o yaml` in the explicit context.
Keep names, IDs and raw output in the site's evidence directory.

Check the [ARO support lifecycle](https://learn.microsoft.com/en-us/azure/openshift/support-lifecycle)
and [OSC on ARO documentation](https://docs.redhat.com/en/documentation/openshift_sandboxed_containers/1.13/html/deploying_confidential_containers_on_microsoft_azure_red_hat_openshift/configure-cc-overview_aro-cc)
for the actual region and subscription. Require a supported OpenShift **4.22+**,
OSC, Trustee, CAA and confidential guest image combination. Validate managed
identity, SKU/quota and availability, network/VNet/private connectivity, and
storage. Establish support for **both runtimes on this cluster**: the ordinary
OSC `kata` handler with the `saw-kata` scheduling/overhead pin, and the actual
CAA-backed `kata-remote` handler with Azure SEV-SNP/vTPM guest provisioning.
Seeing a `kata-remote` RuntimeClass alone is not evidence. If either placement
is unsupported, stop qualification. Do not lower the version floor, replace the
agent runtime, or deploy an experimental CSI stack. A separately approved
cluster update can address the version floor, not the runtime support gate.

Check the support matrix for the selected OSC release and worker SKU, not just
the operator catalog or the list of RuntimeClasses: a `kata` object does not
prove that local virtualization is supported on those workers. The
[ARO standard-architecture support policy](https://learn.microsoft.com/en-us/azure/openshift/support-policies-v4)
excludes OpenShift Technology Preview features. If the published matrix does
not cover both placements together, obtain confirmation for the exact managed
configuration from Microsoft or Red Hat before installing the operators.

Prepare the normal [Container/Kata installation inputs](container-installation.md)
and [Restricted Trustee foundation](trustee.md). Use
`INSTALL_WITH_TRUSTEE=true CONFIDENTIAL_HARDWARE=azure-peerpods` as foundation
switches with the approved OSC settings. Leave site enrollment and bridge
credential mappings empty until there is an approved registration. An ordinary
Container or Kata workspace still uses its ordinary credential and runtime path.

### Lab-only placement canary

On a disposable ARO cluster, the owner may separately approve a one-worker
experiment, including the worker drain and reboot. This tests feasibility,
not vendor support or Jira acceptance. Do not deploy the full pattern, enroll
workspaces, or stage a provider credential during this experiment.

1. Choose one Ready plain worker with enough capacity elsewhere for evicted
   pods. Confirm healthy machine-config pools and no competing `KataConfig`.
   Use the [read-only KVM probe](kata-workspaces.md#check-worker-kvm-access-before-installing-osc)
   with the independently verified API and a selector for the chosen worker.
   Stop if it does not expose `/dev/kvm`.
2. Install only the reviewed OSC CSV from the Red Hat catalog. Confirm it is
   `Succeeded`. Label only the chosen worker `saw.example.com/aro-kata-canary=true`
   and confirm that label matches exactly one worker. Render the `saw-kata`
   chart with the following lab-only values. Review and server-dry-run the
   output before applying it. Do not run `make kata-enable`, whose default
   worker pool is broader.

   ```yaml
   enabled: true
   name: saw-kata-lab
   poolSelector:
     matchExpressions:
       - {key: node-role.kubernetes.io/worker, operator: Exists}
       - {key: node-role.kubernetes.io/control-plane, operator: DoesNotExist}
       - {key: node-role.kubernetes.io/master, operator: DoesNotExist}
       - {key: saw.example.com/aro-kata-canary, operator: In, values: ["true"]}
   runtimeClass:
     nodeSelector:
       node-role.kubernetes.io/kata-oc: ""
       saw.example.com/aro-kata-canary: "true"
   ```

3. Confirm the render leaves `enablePeerPods: false` and maps `saw-kata` to
   `handler: kata`. Wait for OSC and the selected pool to finish. Run one
   short-lived, unprivileged, digest-pinned Pod with `runtimeClassName: saw-kata`
   and service account token mounting disabled. Verify its assigned worker and
   correlate its sandbox with local Kata/QEMU evidence on that worker. Compare
   the guest and host kernel boot IDs. A RuntimeClass object or a Ready Pod
   alone does not prove the VM booted. If local Kata fails, collect the first
   failure before changing anything else.
4. After the local pass, verify the [Azure prerequisites](#verify-azure-access-and-capacity-before-enabling-peer-pods)
   and approved confidential VM image.
   `make peerpods-azure-network` is inventory only; it does not create any
   network resources. Use the [ARO identity and network procedure](https://docs.redhat.com/en/documentation/openshift_sandboxed_containers/1.13/html/deploying_confidential_containers_on_microsoft_azure_red_hat_openshift/install-cc-overview_aro-cc)
   appropriate to the actual cloud setup. On a service-principal cluster
   without a federated issuer, use a scoped identity unless the lab owner has
   approved the specific OSC-managed CCO passthrough exception below. Never
   manually copy the cluster's Azure credential. Enable Peer Pods with the same
   single-worker scope and one `KataConfig`. Do not use mixed bare-metal/VM mode
   or edit host CRI-O config by hand. Reboot
   only if approved. Run the local Pod and a `kata-remote` canary concurrently.
   Repeat the local proof and verify actual Azure confidential VM creation and
   SEV-SNP/vTPM attestation with no provider value and default-deny release.
5. A pass informs the support decision; it does not waive it. To remove the
   canary, remove its Pods first, then remove the lab-owned `KataConfig` while
   OSC can reconcile it. Wait for the worker and pools to settle before
   removing the alias and lab label. Uninstall only operators and cloud
   resources owned by this lab run. Runtime removal can reboot the worker again.

#### Verify Azure access and capacity before enabling Peer Pods

Sign in to Azure separately from `oc`. Set these variables from the site-owned
inventory, not from guessed names. Keep the raw CLI output local.

```sh
az aro show --subscription "$AZURE_SUBSCRIPTION_ID" --resource-group "$ARO_RESOURCE_GROUP" \
  --name "$ARO_CLUSTER_NAME" --query '{api:apiserverProfile.url,identity:identity.type}'
az vm list-skus --subscription "$AZURE_SUBSCRIPTION_ID" --location "$AZURE_REGION" \
  --resource-type virtualMachines --size "$PEER_POD_VM_SIZE" --all \
  --query '[].{name:name,family:family,locations:locationInfo,restrictions:restrictions}'
az vm list-usage --subscription "$AZURE_SUBSCRIPTION_ID" --location "$AZURE_REGION"
az network vnet subnet show --ids "$PEER_POD_SUBNET_ID" \
  --query '{nsg:networkSecurityGroup.id,nat:natGateway.id,routes:routeTable.id}'
```

Match the ARM API URL to the independently verified OpenShift API. Check the
exact confidential SKU without subscription restrictions, headroom in both the
regional and SKU-family vCPU quotas, and the effective NSG and routes (not just
that an NSG exists). If OSC will build the guest image, check the builder SKU,
quota and scoped gallery permissions too. Public pricing is not evidence of
subscription eligibility, quota or live capacity.

##### Choose the CAA identity path

Use section 3.3.1 of the [OSC installation guide for ARO](https://docs.redhat.com/en/documentation/openshift_sandboxed_containers/1.13/html/deploying_confidential_containers_on_microsoft_azure_red_hat_openshift/install-cc-overview_aro-cc)
only on a cluster created with managed identities. Verify the configured issuer
against both the ARM `clusterProfile.oidcIssuer` and OpenShift discovery:

```sh
oc get authentication.config.openshift.io cluster -o jsonpath='{.spec.serviceAccountIssuer}{"\n"}'
oc get --raw '/.well-known/openid-configuration' | jq -r '.issuer'
```

The federated credential must match the actual token issuer, service account
subject and audience. The documented OSC path uses
`system:serviceaccount:openshift-sandboxed-containers-operator:default` and
`openshift`; recheck both against the selected release. A user-assigned managed
identity alone does not provide a trusted workload issuer. With only the
internal `https://kubernetes.default.svc` issuer, stop: a public alias does not
change the token's issuer. Do not replace the cluster-wide issuer, attach
identities to ARO-managed workers, or change CCO mode to work around this.
[Microsoft does not support converting service-principal ARO to managed identity in place](https://learn.microsoft.com/en-us/azure/openshift/openshift-faq#can-i-migrate-an-existing-cluster-that-uses-a-service-principal-to-use-a-managed-identity).
If federation is required, qualify a separate managed-identity ARO cluster.
Check regional install or supported upgrade availability for 4.22+ and the
same-cluster runtime support gate before provisioning.

On a service-principal ARO cluster without a federated issuer, verify the CCO
root Secret's mode annotation without displaying any credential values. A
server dry run of the pinned OSC Azure request as the OSC service account
can distinguish RBAC and admission from actual reconciliation. Do not submit
a live passthrough request in production: the requested Azure roles do not
restrict the copied platform credential. In this lab the request passed
admission, but passthrough gives CAA the ARO platform principal with Azure
permissions outside the Peer Pod resources. See the
[verified lab scope decision](aro-confidential-supervisor-qualification.md#osc-azure-cco-passthrough-gate--december-22-2026).

The [pinned OSC manual credential path](https://github.com/openshift/sandboxed-containers-operator/blob/v1.14.1/docs/credentials-handling.md#azure-credentials)
accepts a dedicated Azure identity in `peer-pods-secret`. Have the Azure owner
grant only what the pinned CAA and image path need, scoped to lab-owned
resources. If default app registration is disabled and the caller is not
authorized, have the tenant administrator create the dedicated app and service
principal. The tenant administrator can delegate ownership of that app alone
if the lab operator needs to rotate its credential. Do not change tenant policy
or reuse the workshop's provisioning identity. Keep the cloud credential in the
operator's namespace, out of Git, shell arguments and logs. This is separate
from the Trustee-only inference credential. Revoke the lab identity and remove
its Secret and owned role assignments at teardown.

For the lab handoff, request one single-tenant app and its service principal
in the ARO subscription's tenant. The tenant owner can return the tenant ID,
client ID and service principal object ID separately from a short-lived client
credential delivered through a site-approved secret channel. Do not request a
directory role or subscription-wide Azure rights. The lab resource owner scopes
Azure permissions to the dedicated Peer Pod compute resources, subnet and NSG,
and approved image or gallery workflow. Verify the dedicated identity's ARM
access before creating `peer-pods-secret`; verify that OSC uses the manually
managed Secret before launching a credential-free guest. Until then, leave
`enablePeerPods: false` so the controller doesn't fall back to CCO credentials.
Here, credential-free means no inference credential in Vault staging, KBS,
or the canary. CAA still needs Azure authorization to provision the VM.

**Test-only CCO exception (December 22, 2026).** The owner of this disposable
lab approved OSC's existing Azure CCO passthrough flow for a bounded canary
and follow-on Trustee tests. It gives CAA the platform principal's existing
subscription-wide permissions; the configured resource group limits where
the tested workflow operates, not what the principal can do. Do not reuse
this exception in production or make it an installer default. Use only the
operator-managed CCO request and generated Secrets; do not read or copy
their values, change the identity, or rotate its secret. Restrict the remote
runtime to owned test namespaces and target isolated lab compute and network
resources. Stop the canary and drain test guests before disabling Peer Pods.
Verify that OSC removed its CCO request and that CCO's target Secret and
derived `peer-pods-secret` are gone, without reading their contents. Remove
only test-owned resources. Do not alter the platform credential or managed
resource group during cleanup.

If registry egress is missing, prefer the [documented dedicated Peer Pod VNet](https://docs.redhat.com/en/documentation/openshift_sandboxed_containers/1.13/html/deploying_confidential_containers_on_microsoft_azure_red_hat_openshift/install-cc-overview_aro-cc)
with non-overlapping address space and peering to the cluster VNet. Leave the
worker subnet and ARO-managed resource group unchanged. Review outbound registry
access separately from private Kata transport and KBS access. Verify actual
effective rules for Kata shim TCP `15150` and tunnel UDP `9000` between the
canary worker and Peer Pod network, rather than granting blanket VNet access.
Do not give a guest a public IP or expose KBS through public ingress.

## 2. Prove placement, policy and networking without a provider credential

Use the pinned OpenShell chart `0.1.12` (OCI manifest `sha256:b54e51396fbbbb1ef00b9272590a261c62455ea880ce6f6c0f4c15dbcb3afd94`)
and downstream `0.1.10-rhaiv.0` source at
`c2775b8df05619cdd57cb354ea8cd829ec79ee40`. Check both existing carries against
that source. The [carry build workflow](../.github/workflows/build-openshell-supervisor-carry.yml)
defines the gateway and supervisor builds; also build the
[workspace reconciler](../.github/workflows/build-kubernetes-runtime.yml) from
the candidate branch. Use the resulting candidate digests for the canary; do
not change ordinary workspace image defaults or promote untested digests.

Keep the staging and launch registry checks separate. The built-in OpenShift
registry can store the exact candidate digests without a public Route. That
does not make its ClusterIP usable from the Azure guest: the Peer Pod VM
pulls the supervisor image itself. Use an approved private registry reachable
from both the cluster and the guest, and verify the TLS chain and the exact
manifest digest from each path. Use a pull-only credential scoped to the
candidate repositories, not a platform or provider credential. Do not weaken
guest trust policy to accept a staging endpoint.

For Azure Container Registry (ACR), use a dedicated Premium registry with
[Private Link](https://learn.microsoft.com/en-us/azure/container-registry/container-registry-private-link).
Disable public access, anonymous pulls, the admin account, and trusted-service
network bypass. Verify policy and a create-only deployment preview in the
owned lab group before provisioning. Use a separate private endpoint subnet
with NSG policies enabled and allow HTTPS only from the required workload and
publisher networks. Verify the login endpoint and the regional data endpoint
both resolve to their exact private IPs with valid TLS. Permit only those
destination IPs from the Peer Pod network. Keep the cluster registry private;
it can still host images pulled by ARO workers.

Mirror the supervisor with a temporary repository-scoped writer, preserving
the manifest digest, then remove the writer. Follow the
[ARO private workload image pull flow](https://docs.redhat.com/en/documentation/openshift_sandboxed_containers/1.13/html/deploying_confidential_containers_on_microsoft_azure_red_hat_openshift/install-cc-overview_aro-cc)
with a separate, expiring pull-only credential for that one repository, not a
copy of the cluster-wide pull secret. Use it only as an image pull secret; it
must not be a workload mount, an environment variable, or a provider
credential. The pinned CAA reads pull references from both the Pod and its
ServiceAccount. Verify both sets with the site operator before launch;
specifying a Pod reference does not prevent CAA from reading ServiceAccount
references. Do not export their contents during diagnosis. Verify one fresh
`kata-remote` pull at the exact digest and record
the actual confidential VM placement. Worker-side TLS and a successful mirror
are prerequisites, not evidence of a guest pull. A pull canary is also not
evidence of final guest policy, measured bootstrap, or Trustee release.

On the target API, use `oc create --dry-run=server --validate=strict -f` against
rendered policy objects with unique test names before syncing a live
registration. This validates API schema and CEL compilation without installing
the policies. It does not prove a Pod denial, packet filtering, or attestation.
Verify the namespace-incarnation denial separately: a recreated namespace
with the same name must not inherit the old UID's approval.

1. With no provider value staged, prove an ordinary `saw-kata` agent and a
   genuine `kata-remote` supervisor can be admitted on the same cluster. Verify
   the actual Pod specs, runtime handlers, placement and guest attestation
   evidence; the gateway must remain outside the guest. Inspect the stock
   command, TLS files, environment, bootstrap, and admitted volumes for each
   role. Only the ordinary agent mounts workspace PVCs. No additional helper
   or relaxed guest policy is assumed. Diagnose and stop if a required mount is
   missing or unsupported; document the managed route before adding anything.
   Resolve the actual `openshell-gateway` container's public overrides with
   `tools/confidential/gateway-driver-input.py`, then emit the supervisor using
   the pinned [Pod constructor recipe](confidential-amd-qualification.md#reproduce-one-fresh-saw-installation).
   Use server-side dry-run as the gateway ServiceAccount. Inspect the admitted
   Pod before building policy: token automount and service links must be off;
   the only token projection is the explicit `openshell-gateway` audience for
   control-plane authentication. Require `supplementalGroupsPolicy: Strict`
   without explicit supplemental groups, and verify that the selected node
   advertises support. Do not add GID 0 to satisfy a containerd-based
   generator prediction. `bootstrap` and `client-tls` are read-only
   infrastructure mounts, not an inference Secret. Keep the Azure VM sizing
   in the Peer Pod configuration; do not apply native VM memory annotations.
2. First prove the private KBS Service path: DNS, certificate SAN and trust,
   Service `443` to backend `8080`, and the actual source that effective Azure
   and OVN policy sees before and after replacing the Peer Pod. Verify the
   ordinary agent cannot reach KBS. Keep an administrative default-deny
   ingress boundary in place before bringing up the operand. The stock
   Trustee `1.3.0` operator adds an ingress allow policy; Kubernetes
   NetworkPolicy allows are additive, so the chart's bootstrap NetworkPolicy
   alone is not a boundary. `TrusteeConfig` with `ClusterIP` also creates an
   OpenShift Route. Before starting KBS, use a reviewed private configuration
   that does not create a Route, or deny KBS Route admission in that namespace.
   Verify the absence of a Route and expect `TrusteeConfig` reconciliation to
   report an error if the operator attempts creation and admission denies it.
   A container's HTTPS success does not prove the guest CDH path or attestation.
   If a canary reachability allowance is needed, have the site review the exact
   source and destination, keep attested release default-deny, and remove the
   allowance afterwards. If the Service is not routable, stop before staging
   a value. A separately approved private endpoint must provide equivalent TLS,
   source and destination restrictions; this chart does not configure one.
   Independently verify the remote supervisor's HTTPS connection to the
   OpenShell gateway. The stock constructor injects the chart's Service DNS
   name and the supervisor uses it for control RPCs. Test this path inside
   the container on the Pod overlay, not from the guest-host network used
   by AA/CDH. A working KBS frontend does not make the gateway address
   reachable. If the default address
   fails, pin a separate private TLS endpoint for the supervisor without
   changing ordinary workspace addressing or disabling verification.
   Check the guest VM NIC's effective route to the Service IP independently
   of the Pod overlay. A next hop of `None` means that the NIC cannot route
   to it. On ARO, a candidate is an internal `LoadBalancer` Service limited
   to the dedicated Peer Pod subnet, initially with no backend. Before making
   it live, verify effective source filtering and a certificate valid for the
   private endpoint. `loadBalancerSourceRanges` alone does not override the
   Azure NSG's default intra-VNet allow. Use the Service annotation
   `service.beta.kubernetes.io/azure-deny-all-except-load-balancer-source-ranges: "true"`
   and verify that the resulting frontend-specific deny follows the exact
   subnet allow and precedes the VNet default. With floating IP and `Local`
   traffic policy, leave the data NodePort unallocated and check that the
   separate health probe remains. Keep the ordinary Pod deny and Route
   admission guard in force. If split DNS is needed, link it only to the Peer
   Pod VNet and retain hostname verification. Allow guest egress only to the
   private frontend IP on `443`; do not change platform identity or unrelated
   rules.
   Recheck the observed source after replacement and require KBS to log the
   guest auth/attestation request. A guest RPC error with no matching request
   is not a KBS denial.
3. Capture fresh SEV-SNP/vTPM reference evidence for the **final admitted**
   image, guest, and policy inputs. Pin the Red Hat Veritas tool and confirm
   that the guest tag it processes resolves to the installed dm-verity image
   digest before using its signed reference output. The source uses
   `registry.redhat.io`; use an entitled local login in a separate registry
   auth file and mount it read-only. Do not put the credential in Git, a
   command argument, or the cluster. Do not copy the cluster-wide pull secret
   for this preflight. If the pinned Veritas defaults are stale, use the
   maintainer-published Red Hat Rekor endpoint and a verified Cosign release
   that supports the published signature format. Keep vendor signature,
   digest claim, and transparency checks enabled. The reference output
   format does not show whether the installed Trustee release consumes or
   enforces it. Verify that the Pod
   annotation `io.katacontainers.config.hypervisor.cc_init_data` wins over any
   global setting. Compare the selected Trustee release's actual `PCR08`/`initData`
   claims to the candidate calculation from `scripts/confidential-initdata.py`
   with `--hardware azure-peerpods`; do not assume claim equality or substitute
   bare-metal references. The existing `tools/confidential/native-policy.py`
   targets bare-metal `kata-cc`, not ARO `kata-remote`. Review the actual ARO
   launch and its restrictive guest policy; do not repurpose the bare-metal
   policy by changing only the RuntimeClass. Measure the approved bootstrap
   bytes and guest policy together. Stop if either enforcement or reference
   interpretation is unproven. A bounded, credential-free probe with an
   explicit `CreateSandboxRequest` denial can prove that the guest read and
   enforced the Pod's `policy.rego`. Include public `aa.toml` and `cdh.toml`
   in ARO initdata: both must use the same private KBS HTTPS origin and CA,
   and CDH must have no inline credentials. The reconciler checks this
   structure as well as the approved hash. Correlate the Pod name and
   sandbox ID in the selected worker's CAA logs and require an explicit Kata
   denial. Pod admission rejection, scheduling failure, and a timeout do
   not count; kubelet can report a generic timeout even if Kata explicitly
   denied the request. Allow time for any automatic sandbox retry to drain.
   This probe does not prove precedence over configured global initdata,
   positive supervisor startup, or Trustee appraisal. Keep the global
   setting unchanged on the shared lab. When managing `peer-pods-cm` with
   `saw-kata`, set `peerPods.perPodInitdata: true` and leave `peerPods.initdata`
   empty to omit `INITDATA`. Explicit legacy global configuration still works
   with `perPodInitdata: false`. Setting both or neither fails the Azure render.
   Never use a shared measured policy as an owner-specific approval. Verify
   the CAA rollout and actual Pod annotation, not just the rendered ConfigMap.

   If the first exact sandbox request is denied, compare the live worker's
   sandbox hostname and shared-memory size to the candidate. Do not infer
   the remote RPC's DNS payload from `/etc/resolv.conf` in an ordinary Kata
   container. The tested ARO combination supplied an empty `dns` array in
   `CreateSandboxRequest`; pin an explicit `[]` only after observing it.
   This field does not describe the guest host's separate Azure DNS path
   to KBS. If the existing evidence cannot locate the mismatch, run one
   credential-free deny-only diagnostic against the signed guest. Report
   only mismatched field names and counts through the Kata denial, not full
   request bodies, file bytes or environment values. Do not loosen the
   policy or treat a diagnostic denial as a successful launch or KBS result.

   Check image pull references on both the Pod and its ServiceAccount before
   launching. The lab CAA combines both lists, and OpenShift can add an
   internal registry pull reference even with token automount disabled.
   Prove the credential-free diagnostic uses only its own empty pull
   configuration, or stop before launch. Do not copy the cluster pull secret
   or modify the registry operator or a shared ServiceAccount to run a probe.

   Verify both the sandbox and application requests against the production
   supervisor design. The lab CAA observed `image_guest_pull` for both, and
   CRI-O supplied bind mounts even to a Pod with no declared volumes. Match
   each required mount's approved source, destination and options; never
   allow mounts just because their destinations appeared in a probe. Use the
   actual admitted OpenShell Pod to validate additional TLS, run and log
   mounts. ARO admission pins the three read-only infrastructure mounts, the
   two default `emptyDir` mounts and the token projection lifetime; the
   guest policy must independently enforce its OCI mount contract. Trace the
   installed guest image to the Kata source revision and
   use the corresponding `genpolicy`, rules and settings. Treat its output
   as a candidate: verify the actual pause image from the selected worker's
   effective CRI-O settings and reconcile it with the guest request. Check
   whether the agent uses an embedded pause bundle for that request; verify it
   against the pinned guest artifact rather than assuming a registry pull.
   Use authorized local access to any required image bytes. Do not extract
   the cluster pull secret or substitute an accessible pause image. Verify
   the CRI-O environment and storage defaults, and enforce the approved
   image, arguments, bootstrap and mount sources. A successful generator run
   is not a policy decision.
   If the generator does not understand an API-only field, review any
   change to the generation copy explicitly. Verify the admitted UID/GID,
   Restricted SCC, TLS mounts and the one intentional token projection; do
   not remove security-relevant inputs without verifying their actual OCI
   equivalent and enforcing it in guest policy. Do not globally suppress
   unsupported fields or treat a successful dry-run as proof of volume mounts.
   Compare the guest generator defaults to the installed worker shim's
   source and effective configuration. The tested lab has guest-local
   `emptyDir` despite the `shared-fs` setting, and does not provide the guest
   with the host `RuntimeDefault` seccomp filter. Do not claim seccomp or
   encrypted block storage from Kubernetes admission alone. Model the exact
   guest RPCs and keep a default-deny policy; avoid widening `CopyFile` for
   startup. For non-filesystem-sharing mounts, verify mount paths and the
   separate copy operations; the guest cannot verify a host path it never
   receives. On the tested guest `CopyFileRequest` policy sees regular-file
   metadata, not bytes or a digest. Do not count a metadata match as content
   verification. Keep public runtime-generated files separate from
   integrity-sensitive supervisor configuration; verify the latter through
   its measured or authenticated source before authorizing credential release.
   Pin the app image and storage metadata independently of the embedded
   sandbox pause process.
   The [ARO storage predicates](../tools/confidential/policy-assets/aro-storage.rego)
   cover the sandbox shared-memory storage, the separate pause and supervisor
   image requests, and the two writable scratch mounts. The
   [infrastructure predicates](../tools/confidential/policy-assets/aro-infrastructure.rego)
   constrain the three read-only projections and require their copied roots
   to agree with the supervisor's OCI mounts. The
   [launch predicates](../tools/confidential/policy-assets/aro-launch.rego)
   compose those checks with the pinned process and measured bootstrap. For
   the explicitly selected gateway UUID profile, the profile's sample UUID
   must agree in the sandbox hostname and `OPENSHELL_SANDBOX_ID`. Kata binds
   the actual UUID from the new sandbox hostname; the later supervisor Pod
   name, sandbox annotation and `OPENSHELL_SANDBOX_ID` must all agree with that
   binding. No other process field varies. The
   [RPC layer](../tools/confidential/policy-assets/aro-rpc.rego)
   keeps those verified inputs separate from the exact remaining sandbox,
   pause, OCI and network request fields. Use only reviewed values from the
   selected environment. The selected worker calls `GetGuestDetails` after
   successful `CreateSandboxRequest` and before pause creation. Pin both
   reviewed Boolean flags in `GuestDetailsRequest`; the worker source sets
   both to `true`. For a subsequent generic container timeout, correlate the
   sandbox ID with the selected worker's CRI-O logs. In the lab that exposed
   an explicit Kata denial of the pause `resolv.conf` copy, not a guest
   network failure or a KBS decision. A resolver-only diagnostic passed that
   copy and failed closed at the next `hostname` copy. The profile's required
   `pause_files` map pins the reviewed exact size for those files; it is
   empty only when neither copy is required. Use `aro:pause:resolv.conf` and
   `aro:pause:hostname` only as source placeholders in the matching pause
   binds, with exact mount options and ordering. At runtime the guest policy
   requires the actual path recorded for that sandbox. Do not infer the
   `hostname` size or the complete pause mount list from the resolver probe.

   Select `pause_crio` only for a reviewed CRI-O layout. Set its `cgroup_prefix`
   to the selected QoS prefix, omit only the generator's derived fields, and
   retain the exact namespace, image, mount and other request fields. The
   policy derives sandbox paths and names from the bound sandbox ID, hostname
   and Pod UID. It carries the UID into the supervisor check, not into another
   guest. Require and verify `restricted-v2` on the actual supervisor. If
   `io.kubernetes.cri-o.Annotations` contains the initdata itself, stop. A
   literal copy cannot be pinned inside its own policy. Do not strip it from
   comparison, install an unsigned shim, or authorize a merely well-formed
   value. Resume with a supported transport that omits the redundant copy or
   binds it to trusted boot input; then verify the remaining network and
   storage fields on the final image and again on replacement.
   Assemble the policy with:

   ```bash
   python3 tools/confidential/aro-policy.py --profile /path/to/reviewed-public-profile.json --output /path/to/new-policy.rego
   ```

   Check the output with the guest-matched Regorus evaluator before passing
   its exact SHA-256 to `scripts/confidential-initdata.py` with
   `--hardware azure-peerpods`. The profile and output must contain only
   reviewed public inputs. Do not use fixture values as ARO defaults, infer
   file contents from `CopyFile`, or publish an approval from an offline
   test. Unknown CRI-O file copies and unreviewed network requests remain
   denied. Verify exact fields again on replacement, not just the gateway
   UUID and release reference.
   Keep the separate KBS signer and Restricted
   HTTPS settings. For
   the tested Trustee `1.3.0` operand, use a signer certificate and matching
   P-256 EC key, distinct from the HTTPS certificate and key. Changing the
   input Secret reference does not replace existing operator-derived copies;
   verify the actual mounted signer after a controlled replacement. Do not
   treat signer replacement as rotation of any Azure platform credential.
4. Read the effective signed `custom-inference` provider profile through
   `GetProviderProfile`. Verify one static credential in the Authorization
   bearer placement and copy its host, port and path selectors into the v2
   measured bootstrap. Use the operator-approved HTTPS endpoint with port
   `443`. The provider's API base path is not necessarily the credential
   endpoint path; an absent profile path is represented by `""` in the
   bootstrap. Confirm the agent sees a placeholder, not the KBS value or URI.

## 3. Reserve, bind, and stage

Reservation does not grant release. Exercise approval and staging only after
the credential-free launch gate above. Keep site inputs private; the examples
are a schema, not measurements or approvals to deploy.

Use `overrides/saw-container.yaml` (loaded by both intake charts) to set the
site endpoint in `openshellWorkspace.profiles.custom-inference.customInferenceURL`
and pin ordinary Kata placement with `openshellWorkspace.kataRuntimeClassDigest`
according to the normal Kata docs. Keep the default
governance interceptor, local audit, and a single `custom-inference` slot.
Use different registration IDs and distinct measured initdata for the two
owners. Do not pass a provider key in either intake.

Declare a pending registration per owner with **no `approval` key**:

```yaml
openshellWorkspace:
  confidential:
    registrations:
      alice: {intake: git}
      carol: {intake: portal}
```

For Git, add the existing named workspace entry with `profiles:
[custom-inference]`, `values.deployment.mode: kata`, and a public
`modelInputs.inference.model` in `overrides/saw-users.yaml`. Sync and observe
the reserved namespace. For Developer Hub, enable the direct Kata path and
have the invited owner submit **Reserve my approved confidential workspace**
with a public model. Verify the authenticated entry `saw-ws-<name>` in
`saw-portal`, then wait for the writer to reserve `saw-<name>`. It must not create
child Applications, start a sandbox or write a Vault credential while pending.
The Dev Hub reservation pipeline ends after registering the request, not at
workspace readiness.

Independently record the namespace UID, verified issuer and subject, and (for
Developer Hub) registry ConfigMap UID. Based on the namespace's intake label,
the mounted reconciler requires a registry binding for Developer Hub and
rejects it for Git. Use an installation UUID that is **not** the namespace UID.
Mint a fresh lowercase 16-hex registration ID.
Only the site operator edits this approval in Git; a workspace desired-state
edit or Portal request cannot add or replace it. Use these keys inside the
specific owner's registration; the bracketed values are placeholders:

```yaml
approval:
  installationID: <installation-uuid>
  namespaceUID: <reserved-namespace-uid>
  registryUID: <reserved-portal-configmap-uid>  # Omit for Git
  ownerIssuer: https://identity.example.test/realms/openshell
  ownerSubject: <verified-subject>
  registrationID: <fresh-16-lowercase-hex>
  endpoint: https://models.example.test/v1
  gatewayImage: <registry/repository@sha256:digest>
  reconcilerImage: <registry/repository@sha256:digest>
  runtimeClass:
    name: kata-remote
    uid: <live-runtime-class-uid>
    sha256: <handler-overhead-scheduling-digest>
  initdataSHA256: <uncompressed-initdata-sha256>
  launch:
    image: <registry/supervisor@sha256:digest>
    init_data: <exact-base64-gzip-annotation>
    bootstrap_json: <exact-public-v2-json-string>
```

`saw_kubernetes.confidential.placement_digest` calculates the RuntimeClass pin
from the live handler, overhead and scheduling. `trusteeNamespace` defaults to
`trustee-operator-system`; use the actual approved namespace. A recreated
namespace or Portal registry entry requires a new registration and measured
approval. Do not recycle the old binding, edit receipts, or drop the namespace
confidential marker to force a launch. The mounted controller checks the live
namespace, registry (Portal only), runtime and launch before opening the gateway
for a Running request. It records a digest of the compiler, approved images
and enrollment alongside the plan. An unsealed or mismatched retained plan
cannot start. For a changed registration, revoke and drain the old one before
performing a fresh enrollment. Do not edit retained state to bypass this check.

After the site has approved the registration and measured launch, hold
workspace rollout while completing Trustee configuration. Using the same
installation/registration/issuer/subject, configure
`overrides/trustee-registrations.yaml` per the
[credential bridge runbook](trustee-credential-bridge.md). The only purpose is
`inference`, `guestRole: supervisor`, property `api_key`. Use the exact exported
Vault path and the existing restricted Kubernetes auth/ACLs. Write synthetic
values with the approved Vault writer, never in Git, a CLI argument, a Portal
request, or a workspace Secret. Publish a reviewed
[reference bundle](confidential-supervisor.md#generate-initdata-and-approve-a-registration)
with both registrations, the attestation policy digest, expiry and final guest
references. Keep release closed for everything else. Use the reviewed public
configuration and `scripts/trustee-workload-access.py --config ... --cidr ...
--output ...` for an exact guest source on the ClusterIP path, after Trustee
has converged. For the private Azure frontend, keep the ordinary Pod deny in
place and verify the dedicated subnet rule and the replacement guest's NIC
source instead. A changed source must be re-verified, not allowed by
broadening the CIDR. Release the workspace rollout only after Trustee's
reviewed configuration and the measured launch match.

Verify that the reconciler has **no** provider Secret reads; the workspace has
no provider ExternalSecret, while infrastructure TLS remains. The only provider
flow is Vault → ESO → scoped Trustee staging → KBS → guest CDH → supervisor
memory. The gateway receives the registration-specific `kbs:///` reference, and
the agent receives only a placeholder. A failure must not trigger Secret,
plaintext or OAuth fallback.

Review the exact Trustee OLM bundle and resolved install plan before approving
installation on a cluster that holds the ARO platform credential. An
own-namespace OperatorGroup does not reduce the CSV's `clusterPermissions`.
For production, do not approve a bundle that would give Trustee's controller
access to the platform credential. Use a supported scoped deployment or a
separate trusted Trustee environment with no access to it. If the owner
explicitly approves that exact stock plan on a disposable lab, record the
actual permissions as a separate test-only exception from OSC CCO passthrough.
Do not read, export or change the platform credential. The exception does not
qualify the production trust boundary.

## 4. Evidence required to close the Jira ticket

Run the installer/chart CI and focused compiler, mounted reconciler, Developer
Hub, admission/network and Trustee policy tests. Verify the shared native
profile **renders**, not a new Launchpad, bare-metal or GPU deployment.
If a carry changes, rerun the pinned downstream and resolver source checks.

- Become Ready as both owners and show actual KBS allow decisions for each
  owner's synthetic resource. Show Git → Portal and Portal → Git refusal.
- Prove independent wrong-reference and wrong-initdata denials, with actual
  KBS decisions and bounded supervisor startup failure. A failed admission,
  timeout or broken network does not count as an attestation denial.
- After those checks pass, issue one authorized inference request to the
  site-owned static-bearer fixture. Record only the outcome, never the header.
  For an isolated test endpoint, run `tests/fixtures/aro-inference.py` with
  a site-trusted certificate and private key at `/tls/tls.crt` and `/tls/tls.key`.
  Serve port 8443 behind private HTTPS port 443. Mount only the SHA-256 hex
  digest of a high-entropy synthetic bearer at `/fixture/bearer.sha256` and
  update it for rotation. The fixture checks `POST /v1/chat/completions` and
  logs only `accepted` or `denied`. Restrict ingress to the qualified client;
  its loopback self-test is not a workspace inference result.
- Rotate naturally in Vault. Observe ESO, the bridge checkpoint and the
  serving KBS rollout. Stop and start the existing workspaces through Git
  `desiredState` or Developer Hub's state action; confirm stop status first.
  Prove a new supervisor UID, fresh release of the new value and successful
  inference without changes to PVC UIDs or a harmless retained data digest.
- Revoke approval and show that a fresh guest gets a KBS denial. Revocation
  does not erase a value already in a running supervisor; stop old guests
  and revoke the downstream provider credential if it must become unusable.

Record the branch revision, platform/operator and chart versions, artifact
digests, attestation measurements and pass/fail per check in the sanitized
summary. Keep raw logs, identities, cloud inventory and site-specific evidence
local. Diagnose the first failed launch before retrying. Reuse the two approved
registrations when the approved measurements and live identities have not
changed; rerun only affected checks. A change to measured inputs requires new
approval, not reuse of an old measured binding.

## 5. Recover or roll back

1. Revoke Trustee release first: retire the authorization binding and verify
   the configuration and KBS rollout. Follow the bridge retirement procedure
   when removing the final resource. Preserve policy history.
2. Stop and drain the confidential workspaces using the named-workspace
   lifecycle. Use `desiredState: Stopped` for Git or the owner's stop action
   for Developer Hub. Stop does not require a valid launch approval; the
   Portal writer only updates the existing owned desired ConfigMap, never a
   replacement registry's resources. Confirm absence of old supervisor Pods and verify refusal from
   a fresh guest with narrowly scoped test access, then close that access.
3. Revert the scoped GitOps enrollments and network changes. Keep namespace
   and registry incarnation checks in place until removal is complete. Preserve
   retained PVCs, receipts, Vault data and approval history. If keeping data
   from a disposable Developer Hub workspace, do not use its prune-on-remove
   delete workflow; stop it and use site-owned retention procedures.
4. Remove only owned test objects and Azure VMs/disks/NICs after matching their
   identities to the run inventory. Do not delete a shared signer, broaden
   ingress, or reset approval history as part of recovery.
5. If an owned qualification ACR is no longer needed, revoke its repository
   tokens and remove its workload pull secrets. After the last guest has
   stopped, remove only the recorded private endpoint, DNS links and zone,
   endpoint subnet and NSG, and registry. Verify that no other workloads or
   records use them first. Leave existing cluster registry settings, shared
   DNS, and subscription provider registration alone.
