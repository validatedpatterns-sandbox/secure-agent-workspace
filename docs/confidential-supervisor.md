# Optional confidential supervisor credentials

For the current named-workspace architecture on ARO, see the separate
[ARO foundation and qualification runbook](aro-confidential-supervisor.md).
ARO enrollment requires a separate site approval and is not yet qualified. Do not use this document's
legacy enrollment or lifecycle commands for that path.

This path is for the OpenShell **supervisor**. Agent workloads continue using
`saw-kata`. It does not configure GPU attestation, GPU passthrough, confidential
inference, or the complete CoCo pattern.

The hardware implementation is under qualification. A running confidential
canary and passing source tests do not establish attestation-gated SAW operation.
Do not enable provider release until the positive and negative tests below pass
on the exact deployed artifacts. The default installation remains unchanged.

## Select the installation

```sh
make saw-init INSTALL_WITH_TRUSTEE=true CONFIDENTIAL_HARDWARE=amd-snp
```

Use the same parameters for `make install`. Choose `amd-snp`, `intel-tdx`, or
`azure-peerpods`; use `CONFIDENTIAL_AIRGAP=true` for disconnected verification.
The equivalent shared values are:

```yaml
global:
  confidential:
    enabled: true
    hardware: amd-snp
    airgap: false
```

An empty hardware value retains the earlier Trustee foundation-only mode for
existing installations. A new command-line opt-in requires an explicit profile.
Installing Trustee does not silently convert existing registrations.

`values-prod.yaml` selects the foundation overlay and then the hardware overlay.
Each child receives the typed global settings in both Argo source modes. Native
profiles enable NFD rules, vsock and the OSC confidential feature. TDX alone adds
the Intel operators, quote generation and TDX kernel configuration. Operator
InstallPlans remain manual. Reuse compatible installed operators and NFD
instances; a leftover CRD alone is insufficient.

Start with OpenShift 4.22+, OSC 1.13 and Trustee 1.2, and verify the vendor's
compatibility guidance for the actual patch releases. Native nodes must be
physical AMD SEV-SNP or Intel TDX systems with the required BIOS, firmware and
virtualization settings. AMD requires SEV, SEV-ES, SEV-SNP, `/dev/kvm`, `/dev/sev`
and vsock; TDX requires its firmware/module support, SGX provisioning and QGS.
Review capacity, TEE IDs, committed guest memory and RuntimeClass overhead.

Native confidential supervisors explicitly use 2048 MiB guest RAM and reserve
3 GiB of pod memory, with the same memory limit. This accounts for the pinned
RAM plus QEMU and guest overhead; RuntimeClass overhead is additional. Do not
size a TEE pod from container RSS or give a 2 GiB VM a 512 MiB pod limit: the
host cgroup can kill QEMU before the agent starts. Review the resulting total
reservation against node capacity. Peer-pod memory remains controlled by its
cloud VM configuration. See the vendor's [TEE memory sizing guidance](https://docs.redhat.com/en/documentation/openshift_sandboxed_containers/1.13/html/deploying_confidential_containers_on_bare-metal_servers/configure-cc-overview_metal-cc).

For native supervisors, the driver also sets the `run` and `logs` emptyDir
volumes to `medium: Memory`. Kata creates these as tmpfs inside the confidential
VM. Their contents consume guest RAM and disappear with that VM; they are not
shared host tmpfs directories. Review the actual guest storage requests when
qualifying an operator release. This does not change the bootstrap identity
volume or approve disk-backed volumes without working guest encryption tools.
Unexpected or substituted temporary volumes cause the driver to reject launch.

Native node configuration also sets Kata's container-creation request timeout
to 900 seconds, matching the pinned CoCo example workloads. Guest image pulls
can exceed the default 60-second limit; a timed-out creation can leave later
attempts denied by the guest's existing container state. Inspect the first
failure and recover through the normal workspace lifecycle. Extending the
bounded request window does not relax the guest policy or change attestation
references. This setting applies only to the selected `kata-snp` or `kata-tdx`
runtime, and leaves ordinary Kata and the GPU-specific runtime unchanged. The
[Kata configuration loader](https://github.com/kata-containers/kata-containers/blob/3.31.0/src/runtime/pkg/katautils/config.go)
defines this runtime setting and loads the adjacent `config.d` files.

Use `overrides/confidential-single-node.example.yaml` for a deliberately selected
single-node master pool, and set `bareMetal.nfd.createInstance=false` when
reusing NFD. Do not use a worker-only selector on such a cluster. MachineConfig
changes can reboot the node and interrupt its API and workloads. Obtain the
cluster owner's maintenance approval first. **On NVIDIA-managed clusters, any
future OpenShift upgrade or channel change requires explicit NVIDIA approval.**
Setup never performs that upgrade or approves unrelated operator updates.

For a single-node workspace installation, also set the administrator-owned
site field `singleNodeKata: {nodeName: <exact-node-name>}` under
`containerSites.<owner>` or `containerDefaults`. The preflight requires the
complete cluster inventory to contain exactly that node, checks the pinned
RuntimeClass placement and still requires a healthy installed Kata runtime and
working KVM. The standalone host probe accepts the same named approval through
`KATA_SINGLE_NODE=<exact-node-name>`. Without this explicit choice, workspace
checks continue requiring dedicated workers. This is separate from reboot
maintenance approval.

```sh
INSTALL_WITH_TRUSTEE=true CONFIDENTIAL_HARDWARE=amd-snp \
  python3 scripts/confidential-preflight.py
# After the operator has reconciled the node:
INSTALL_WITH_TRUSTEE=true CONFIDENTIAL_HARDWARE=amd-snp \
  python3 scripts/confidential-preflight.py --ready
oc get nodes,mcp
oc get kataconfig,runtimeclass
```

These checks establish prerequisites, not attestation. The operator must create
`kata-cc` with a genuine SNP/TDX handler on native hardware, or `kata-remote` on
Azure. SAW does not create an ordinary runtime with a confidential-looking name.

## Trustee, TLS and credential storage

Keep the [Restricted Trustee foundation](trustee.md) and
[registration-specific bridge](trustee-credential-bridge.md). Provider values
follow Vault → ESO → staging Secret in the trusted Trustee namespace → KBS →
attested CDH → supervisor memory. No provider value belongs in the gateway,
workspace/controller Secrets, agent environment or generated profile files.
Bootstrap mTLS certificates are separate infrastructure identities.

The hardware overlays request OpenShift service-ca TLS. The KBS origin is
`https://saw-trustee-kbs.trustee-operator-system.svc`; use the injected
`saw-trustee-service-ca` bundle in measured initdata. The token broker receives
a separate ECDSA P-256 key pair. Create it through your certificate process or
`scripts/trustee-token-key.py`; the command never writes private material to
Git or argv and never replaces an existing key. Service-ca RSA keys cannot be
used for this signer. External Trustee sites may use existing approved TLS
Secrets instead. Do not disable certificate verification or use an arbitrary
edge Route as a substitute for the measured KBS origin.

Trustee 1.2.1 preserves the contents of its generated HTTPS and signer copies.
Service-ca renewal or changing a source Secret alone is insufficient to rotate
those existing copies. Monitor both source and generated certificate expiry. Follow
the operator's rotation procedure in a maintenance window; verify both generated
copies, the KBS rollout and token verification before reopening access. Never
delete shared signer material as a routine reconciliation step.

The credential bridge keeps its existing SecretStore source checks, exact Vault
ACLs, API-only egress, three-resource limit and metadata-only Secret reads. The
separate configuration job has no permission to read provider resources. Its
only Secret read is the public reference bundle. Each job's RBAC is empty and
its schedule suspended until explicitly enabled.

## Collect reference values and collateral

Use the pinned subset in `tools/confidential`, adapted from
[CoCo c39c7ab1](https://github.com/validatedpatterns/coco-pattern/tree/c39c7ab123eebc73d0cc6cc6998a322102228a8d).
The full CoCo pattern is not a dependency. Install its hash-locked Python tool
requirements into an isolated environment, with `--require-hashes`.

Run `collect_firmware_refvals.py --help` and supply the exact platform, TEE,
OpenShift and OSC versions, output path and pull-secret file. On TDX, supply the
actual CPU's XFAM features instead of accepting a different laboratory CPU's
defaults. Record the release image digest, tool versions, firmware and image
digests. Recalculate references after artifact, firmware or runtime changes.

Native SNP uses launch measurements and reported TCB values. Native TDX uses
MRTD, RTMR1/2 and XFAM. Azure uses the selected guest's vTPM PCR03/08/09/11/12.
SNP TCB references (`snp_bootloader`, `snp_microcode`, `snp_snp_svn`,
`snp_tee_svn`) are arrays of JSON integers from 0 through 255, such as `[12]`.
Trustee emits these claims as numbers and RVPS preserves their types; `["12"]`
cannot match them. Launch measurements, PCRs and initdata remain strings.
Do not invent PCR claims for an evidence format that does not contain them, or
automatically approve values observed in an untrusted guest.

For offline SNP, `tools/confidential/snp-vcek.py` provides `collect`, `download`
and `package` commands. Select nodes explicitly and supply the approved
endorsement identity count, accounting for every eligible host and socket.
The physical socket count and firmware identity count can differ; establish
the platform's endorsement model before choosing `--expected-chips`.
Collection fails if it cannot return every required identity; there is no
all-node fallback. Download requires
independently verified AMD ARK/ASK files. Packaging checks chain signatures,
chip IDs, TCB extensions and certificate hashes. Import its public certificate
JSON into Vault. The generated `snpVcekSecrets` values use Base64 decoding in
ESO and mount a separate cache per hardware ID. Trustee independently verifies
the report, certificate chain, chip ID and TCB at release time.

The configuration SecretStore's Vault identity needs `read` on each exact
`<KV mount>/data/<snpVcekSecrets[].vaultPath>` for KV v2. An identity restricted
to the reference bundle cannot also fetch a newly added collateral path.
Review and grant only the named public-certificate paths; provider paths and
wildcard access are unnecessary. Confirm ESO is Ready and the decoded
`vcek.der` hash matches the verified package before enabling offline mode.
A Vault 403 is a missing prerequisite, not evidence of attestation denial.

Connected TDX uses Intel PCS. Offline TDX also needs the quote-generation
platform's PCK provisioning; use `tools/confidential/dcap-pck.py --help` for its
connected export and offline import workflow. Separately export the verifier's
`platform_collaterals.json`, import it into Vault and mount it into Trustee's
file backend. A successful QGS provisioning step alone does not prove offline
verification. Test expiry, tampering, wrong-platform bundles and refresh with
external services blocked.

## Generate initdata and approve a registration

Generate and review a guest policy for the actual admitted supervisor image,
command, environment, volumes and CRI-O requests. Bind the public bootstrap
configuration, owner/registration, provider endpoint and KBS URI into that
policy. Deny arbitrary exec, policy replacement and unrestricted container/file
injection. Validate against requests from the target runtime; a fixture from a
different OpenShift release is insufficient.

For a native CRI-O 1.35 / OCI 1.3.0 supervisor, the explicit compiler is
`tools/confidential/native-policy.py`. Its [pinned inputs and scope](../tools/confidential/policy-assets/README.md)
include fixed Kata 4.4.0 generator rules, the native handler, pause image digest
and API Service IP. Generate a policy for the reviewed admitted Pod, recording
any generator-only field exclusions while retaining those settings on the
actual Pod. Do not use `--silent-unsupported-fields`. Then compile it:

```sh
python3 tools/confidential/native-policy.py --pod /approved/admitted-pod.json \
  --generated-policy /approved/genpolicy.rego \
  --runtime-profile /approved/runtime-profile.json --output /new/policy.rego
```

The runtime profile has exactly `name: crio-1.35-oci-1.3.0-v1`, `handler`
(`kata-snp` or `kata-tdx`), `pauseImage` (a digest reference), and `apiServiceIP`.
This compiler pins the exact Pod name, command, image and declared environment,
including the full public bootstrap exactly once. It preserves the vendor's
storage checks and requires ephemeral encryption for encrypted emptyDir disks.
It removes request-printing diagnostics. The default `--launch-identity exact-pod`
is suitable for one known Pod. The stock gateway allocates a random sandbox UUID
after enrollment, so a registration can instead explicitly select
`--launch-identity openshell-sandbox-v4`. Supply a reviewed supervisor blueprint
with a sample UUID v4, `os-supervisor-<UUID>` name, matching
`openshell.ai/sandbox-id` annotation and `OPENSHELL_SANDBOX_ID` environment value.
The compiled policy permits that linked UUID to vary and keeps every other
declared environment value exact. The full owner/registration bootstrap,
resource, endpoint, namespace, command, image and vendor storage checks remain
bound. A UUID alone is not owner identity. Do not generalize the bootstrap or
use this mode for unrelated Pod layouts.

The compiler does not install an enrollment service or establish TDX hardware
qualification. Rebuild and review the policy when the approved launch changes.

```sh
python3 scripts/confidential-initdata.py --hardware amd-snp \
  --kbs-url https://saw-trustee-kbs.trustee-operator-system.svc \
  --ca /approved/service-ca.pem --policy /approved/policy.rego \
  --policy-sha256 APPROVED_POLICY_SHA256 --output /new/public-initdata
```

The generator emits deterministic TOML, a gzip/base64 annotation, the SHA-256
digest, the PCR08 extension and the platform-specific `initData` claim. Use
`initData` in the registration reference bundle: SNP uses its 32-byte HOST_DATA,
TDX uses the digest padded to the 48-byte MRCONFIGID, and Azure uses the PCR08
extension. It rejects the prototype's unrestricted policy
defaults. This guard does not replace review and executable guest-policy tests.
Private image pulls require separate guest registry authorization; host pull
credentials and mirror rules are not automatically inherited by a guest.

Approve each supervisor's resource using the existing PR2 identity:
`[installationID, owner.issuer, owner.subject, registrationID, supervisor, inference]`.
Its resource name is `saw-cc-<56 hex>`. The full KBS request path is
`default/saw-cc-<56 hex>/value`, used by CDH as
`kbs:///default/saw-cc-<56 hex>/value`. Do not use one shared
`default/saw/<key>` resource for different registrations.

An approved reference bundle contains `schemaVersion: 1`, `hardware`,
`releaseImage` with digest, `sourceRevision`, `expires`, `referenceValues` and
`registrations`. Set `registrations[].resource` to the short resource name
`saw-cc-<56 hex>`; the bundle validator rejects the full KBS request path in this
field. Each registration also records the exact
`registrationID`, immutable `owner`, `initdataSHA256` and platform-specific
`initData`. Use `scripts/confidential-reference-bundle.py --help` to assemble
reviewed outputs. It rejects partial, expired and mismatched approvals and
prints the independent `referenceSHA256` to put in reviewed chart values.
Store the bundle under Vault property `bundle.json`.

Set `trustee.configuration.enabled=true` only with that reviewed digest and an
enabled bridge. The configuration job validates ownership and Restricted TLS,
keeps provider membership/reload checkpoints intact, and configures CPU policy,
resource authorization and RVPS. It permits no degraded hardware or missing
claim fallback. Authorization requires affirmative CPU claims, the selected TEE,
the exact measured initdata, exact resource path and an unexpired registration.
Different registrations must have different measured initdata. The resource
policy ConfigMap retains a bounded digest history, including retired bindings,
to reject later reassignment of an old guest's measured identity. Preserve this
history during backup/restore; resetting it requires explicit retirement review.

The bootstrap NetworkPolicy stays deny-all. After configuration, use
`scripts/trustee-workload-access.py --config /approved/config.json --cidr
SOURCE_IP/32 --output /new/workload-access.json` with the reviewed public
configuration-job inputs. This read-only check requires the exact approved
policy/reference contents, operator ownership, completed Deployment rollout
and matching ConfigMap versions before producing a separate narrow allowance.
Review and apply that manifest in the target cluster. The configuration job
does not have permission to open workload ingress. Remove this allowance before
changing approvals, disabling configuration or retiring the installation.
Verify the actual OVN traffic source for native guests and peer pods; labels
are network selectors, not attested identity. Never replace or delete bootstrap
denial just to make a canary succeed.

For native SNP/TDX, an IP address assigned after Pod creation can arrive too
late for supervisor startup and changes on replacement. Once enrollment is
published, `--native-registration /approved/registration.json` can replace
`--cidr`. Supply this public, operator-reviewed object:

```json
{
  "namespace": "saw-alice",
  "namespaceUID": "<current namespace UUID>",
  "installationID": "<installation UUID>",
  "registrationID": "<16 lowercase hex characters>",
  "owner": {"issuer": "https://issuer.example/realms/openshell", "subject": "<owner subject>"},
  "gatewayID": "alice",
  "runtimeClass": {"name": "kata-cc", "uid": "<approved UID>", "sha256": "<placement digest>"},
  "initdataSHA256": "<approved measured initdata digest>"
}
```

The helper checks the canonical registration resource, measured approval,
namespace UID/ownership, RuntimeClass UID/placement, immutable enrollment and
completed KBS rollout. It renders a separate policy allowing only that
namespace's managed supervisor Pods for the selected gateway on TCP 8080.
Enrollment discovery follows the runtime namespace's
`saw.redhat.com/control-namespace` label, restricted to the gateway's owner-based
control namespace or its legacy `saw-ctl-<registrationID>` namespace. Missing
labels retain the legacy path. The helper verifies the selected control
namespace's installation/registration ownership and refuses a retiring or
unrelated namespace; it never searches other namespaces for an enrollment.
Ordinary agent Pods do not match. Verify that OVN identifies native traffic as
the originating Pod before selecting this mode. Review the result and recheck
the namespace UID immediately before applying it. Remove the policy before
namespace retirement/replacement or approval changes; Kubernetes selectors
cannot pin a namespace UID. Azure peer pods continue to use verified source
addresses. Connectivity never substitutes for successful attestation or the
registration-specific KBS resource policy.

## Runtime contract and images

Before enrolling a confidential registration, add a reviewed `trustee-kbs`
rule to its `stack.policy.values.network.egress` list (under the operator's
`containerDefaults` or `containerSites.<owner>`). Keep the existing DNS, gateway
and workload destinations: lists replace rather than merge. For the managed
in-cluster KBS, append:

```yaml
- name: trustee-kbs
  to:
    - pods:
        namespaceSelector:
          matchLabels:
            kubernetes.io/metadata.name: trustee-operator-system
        podSelector:
          matchLabels:
            app: kbs
  ports:
    - portNumber:
        protocol: TCP
        port: 8080
```

The generated AdminNetworkPolicy selects only this workspace's supervisor
Pods and passes the destination before its private-network and final denies.
The HTTPS Service accepts TCP 443 and maps to the selected KBS Pods on TCP
8080; the OVN pod peer uses that backend port. Ordinary agent egress is
unchanged. Custom KBS deployments need their own reviewed exact namespace,
nonempty pod labels and TCP port; namespace-wide or unrestricted rules do not
satisfy this enrollment requirement.

Enrollment refuses a missing or broad rule before publishing immutable inputs.
The native workload-access helper also checks the live supervisor policy for
the managed KBS destination before rendering ingress. Both sides are needed:
Trustee ingress does not override a supervisor AdminNetworkPolicy deny. The
helper verifies the declared policies and rollout, not end-to-end connectivity
or every cluster-wide policy. Verify the HTTPS path from a fresh native guest
with the standard workspace policies enabled, and confirm that an ordinary
agent still cannot reach KBS. Let policy selection reconcile before collecting
a negative-control result; initial Pod startup alone does not prove enforcement.

The confidential approval's `registrationID` must equal the actual workspace
registration. This is checked during chart rendering, publication and reuse of
an existing enrollment. A KBS URI and bootstrap that agree with each other are
insufficient if both identify another registration. Correct a rejected approval
before publishing it; preserve existing immutable enrollments and use the
documented retirement/replacement process for an incorrect publication.

A confidential site supplies a public `confidential` approval with `hardware`,
the reviewed `runtimeClass: {name, uid, sha256}`, `ownerIssuer`, `registrationID`,
`initdataSHA256`, and one static inference binding
`{secret, key, type, uri}`. The secret/key identify the BOM slot; they do not
authorize a Kubernetes Secret read. Supported native resolver profiles are
`nvidia`, `openai` and `custom-inference`, using static Authorization bearer
credentials. Refresh-token and file-based providers are rejected.

The site also supplies `confidentialSupervisors`, keyed by `workspace/sandbox`,
with each approved `image` digest, `init_data` annotation and public
`bootstrap_json`. The bootstrap follows the shared schema v2 contract in
`openshell-confidential-carry/native-credentials.rs`: registration-scoped raw
resource bindings and exact provider-profile hosts, ports and paths. It contains
no provider value. See its executable fixtures for the full format.

Before measuring the bootstrap, read the effective signed provider profile
through `GetProviderProfile` and copy its actual endpoint tuples and bearer
placement metadata. An inference API's base URL is not its credential endpoint
selector. For example, an omitted profile path becomes `""` (all paths on that
approved host); `"/v1"` selects the exact path, while `"/v1/**"` selects its
subtree. The resolver rejects a bootstrap/profile mismatch before contacting
CDH. Correct the inputs and generate a new reviewed registration when an
already published immutable enrollment would change; never relax the resolver
or overwrite the old publication to make the test pass.

The compiler checks the PR2 resource identity. The controller sends only its
`kbs:///` URI to OpenShell and has no provider-Secret permissions. Enrollment
and reconciliation pin the confidential RuntimeClass identity and placement.
Admission pins the supervisor image, command, bootstrap and initdata. The
workload keeps its ordinary class and placeholder-based configuration, including
OpenCode's retained HOME and fixed-model/no-tool-gate behavior.

Build the gateway and supervisor carries from the pinned downstream source.
Both use public UBI 9 builders; the gateway uses GCC Toolset 15 for vendored Z3.
The existing confidential image workflow builds and publishes both images from
the same SAW source revision. Its Kubernetes gateway package is
`saw-openshell-gateway-confidential`, separate from the VM gateway appliance.
`openshell-supervisor-carry/Dockerfile` consumes the same canonical resolver
tested by the isolated and full-source suites. Publish and select immutable
digests only after image and hardware qualification. The default image values
are not changed to an unqualified build.

Use the [AMD follow-up procedure](confidential-amd-qualification.md) for a
bounded final-artifact run on an already enabled SNP cluster. It distinguishes
new hardware evidence from earlier integration-image results.

The supervisor fetches only from guest-loopback CDH, disables proxies/redirects,
bounds time and response sizes, checks URI/endpoint/header placement, commits
the complete credential set together, and fails startup on denial. Errors never
include response bodies or values. No resolver is installed in the gateway's
shared client library or the ordinary agent workload.

## Qualification and lifecycle

Run default-off and all-profile chart tests, the parent/child render check in
both source modes, the full Python suites, native Rust tests and generated OPA
tests. Run `make lint-static`. The source workflow also applies both carries to
the exact downstream revision and tests the real driver/supervisor integration.

On each real hardware target:

1. Run a credential-free pinned canary. Verify the genuine runtime, node/pool
   recovery, guest pulls, vsock, TLS and forbidden operations.
2. Use two owner/registration-specific synthetic resources. Prove successful
   attested delivery through CDH without printing the value.
3. With fresh guests/sessions, test wrong measurements, initdata, registration,
   resource, role, evidence type, TLS and unavailable CDH. Identify actual policy
   denial; a network failure is not attestation-policy proof.
4. Verify raw keys, legacy Secrets and alternate refresh paths cannot rescue
   denied startup. Check gateway state, Secrets, agent config and logs for leaks.
5. Install the normal SAW/GitOps prerequisites and perform a real authorized
   provider request through the confidential supervisor. Repeat the generic
   OpenCode and ordinary VM/Container/Kata regressions.
6. Rotate in Vault, wait for natural ESO/bridge/KBS convergence, and replace the
   supervisor normally. Prove it uses the new value and preserves workspace data.
7. Revoke a mapping and prove fresh release is refused. Revoke the provider key
   and terminate old sessions when invalidating material already in memory.

Same-process key refresh is not part of this implementation: a successful
release is cached until controlled supervisor replacement. Revocation cannot
erase a key already released into a running process.

For a controlled rotation, record the registration, namespace UID, current
supervisor Pod UID, retained PVC UIDs and approved initdata digest. Create a
harmless owner file and record its digest when qualifying data retention. Change
only the registration's exact Vault value using the site's normal secret writer;
never put the value in command arguments or workspace values. Wait for natural
ESO refresh, the bridge's new verified checkpoint and a completed KBS rollout.
An ESO Ready condition alone does not prove that KBS is serving the new version.

Use the normal SAW lifecycle to stop the workspace. For static configuration,
increment the owner's `intentGeneration` and set `desiredState: Stopped`; update
the site's explicit `desiredState` too if it is set. Wait for that exact observed
generation to report Stopped and for the workload Pods to disappear. Preserve
the controller's receipts, immutable enrollment and retained PVCs. A failed
managed sandbox must not be silently adopted or recreated by editing receipts.
Start the next generation with `desiredState: Running`. A previously reviewed
native cohort allowance can remain during a value-only rotation when its
namespace identity and measurement approval are unchanged. Verify a new
supervisor Pod UID, fresh attestation and exact-resource release from its actual
source, configuration activation, the retained file digest and an authorized
provider request. A Running Pod alone is insufficient evidence.

To revoke one registration's attestation approval, first stop its supervisors
and close their workload allowances. Publish a reviewed reference bundle that
omits that registration's binding, update `configuration.referenceSHA256`, and
wait for Vault/ESO, the configuration job and KBS rollout to converge. Preserve
the independent firmware references, expiry and measured-registration history.
The bridge's staged mappings may remain during this authorization test: a
staged value must still be denied to a revoked guest. The native cohort helper
must refuse an allowance for a registration without its measured approval.
An empty reference bundle is rejected; use the
[bridge retirement procedure](trustee-credential-bridge.md#failure-removal-and-trust-boundaries)
when retiring the final mapping.

Qualify revocation with synthetic values and a fresh guest/session. A deliberate
negative test may need a separately reviewed exact-source `/32` or `/128`
allowance after checking the new Pod UID and unchanged measured launch against
the completed revoked KBS configuration. This grants connectivity for the test,
not release authorization. Record successful evidence verification followed by
the actual resource-policy denial, zero successful resource releases and bounded
supervisor startup failure. A timeout or blocked network is not policy-denial
proof. Remove the test allowance and stop the guest afterward. Restore an
approval only as an explicit rollback to the same reviewed registration and
measurements; never reassign a retired digest to another owner.

When diagnosing startup, separate credential activation from the ordinary
agent's main process. A gateway configuration-acceptance receipt and a KBS
resource response can succeed even if the agent later exits. Inspect safe
authorized gateway diagnostics and agent logs before changing attestation.
An OpenClaw temporary-directory error requires a compatible pinned agent image
and safe storage permissions; weakening guest policy, TLS or credential checks
does not repair it. Keep that application failure visible in qualification
results until overall workspace readiness and inference also pass.

Check the workspace volume root's numeric ownership and mode as seen by the
agent. LVMS/TopoLVM publishes filesystem volume roots with mode `2777`, which
is world-writable without sticky protection. A one-time `chmod` is not a durable
fix: the driver restores that mode when publishing a new mount. See the
[TopoLVM node implementation](https://github.com/openshift/topolvm-rebase/blob/main/internal/driver/node.go).
Do not repeatedly change retained volume permissions or weaken the image's
ancestor checks.

The shared OpenClaw startup creates a private directory under `/tmp` with
`mktemp -d` and sets `logging.file` to `$TMPDIR/openclaw-gateway.log`.
This avoids the default state-directory log path, whose ancestor check rejects
the volume root. The file log is ephemeral; OpenClaw console output and the
separate retained SAW audit volume remain available. Configuration and workspace
data stay on the registration's PVC. Verify application health after a normal
stopped/running cycle, separately from attestation and credential release.

An enrolled registration pins its BOM and image digests. Qualify an agent image
change in a fresh reviewed registration; do not replace the immutable enrollment
or edit its pinned profile digest to make an existing workspace accept it.

Before disabling, retire confidential registrations, close workload allowances,
detach resources and revoke permissions. Do not automatically uninstall shared
operators or delete node MachineConfigs; reversal may require maintenance and
reboots. Qualify SNP, connected TDX, offline TDX and Azure independently. An AMD
cluster cannot satisfy TDX acceptance or replace Hadar's ARO regression run.

Vendor references: [bare-metal configuration](https://docs.redhat.com/en/documentation/openshift_sandboxed_containers/1.13/html/deploying_confidential_containers_on_bare-metal_servers/configure-cc-overview_metal-cc)
and [disconnected Trustee](https://docs.redhat.com/en/documentation/openshift_sandboxed_containers/1.13/html/deploying_red_hat_build_of_trustee_for_workloads_running_on_bare-metal_servers_in_a_disconnected_environment/configure-trustee-overview_metal-trustee-disconnected).
