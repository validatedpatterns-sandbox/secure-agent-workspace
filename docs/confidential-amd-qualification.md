# Qualify confidential supervisor credentials on an existing AMD cluster

This procedure completes the native AMD follow-up to PR #207. The separate ARO
work and Intel TDX qualification remain independent. Scope is the supervisor's
credentials and memory; the agent keeps `saw-kata`. GPUs are unnecessary.

Use the [confidential supervisor runbook](confidential-supervisor.md) for the
installation contract, measured policy and approval formats. Keep private
cluster configuration and raw evidence outside Git. Publish sanitized results
only after the corresponding check succeeds.

## Preserve the installed baseline

Before changing anything, record the API server, OpenShift release image,
operator versions, node and RuntimeClass UIDs, runtime handlers, MachineConfig
pool health, physical CPU inventory and available memory. On Launchpad the
baseline is one node, two AMD EPYC 9124 sockets, OpenShift 4.22.24, OSC 1.13.1
and Trustee 1.2.1. Recheck these rather than treating this record as live state.

Record each retained registration's desired and observed generation, namespace
UID, immutable enrollment, image digests, PVC UIDs and approval digest. Preserve
the old Git revision while Argo still references it. An existing registration
must retain its frozen inputs; qualify changed images in a fresh registration.

Do not run a full teardown, clear uncertain lifecycle receipts, replace an
immutable enrollment, delete retained data, or remove reference history to
obtain a clean test. Remove only test resources whose ownership and lack of
remaining references have been established.

No cluster upgrade is needed for this procedure. **An NVIDIA-managed cluster
must not be upgraded or moved to another channel without NVIDIA approval.** A
new maintenance window is required for any disruptive node configuration or
reboot. An earlier maintenance approval does not cover future node changes.

## Select published project artifacts

Use `.github/workflows/build-openshell-supervisor-carry.yml`, named **Build
supervisor and gateway carry images**. It builds both architectures,
publishes only on main or explicit `publish=true`, and verifies anonymous pulls
after assembling each multi-architecture image. For confidential qualification, use:

- `ghcr.io/<project-owner>/saw-openshell-supervisor`
- `ghcr.io/<project-owner>/saw-openshell-gateway-confidential`

Select one reviewed source revision. If building a reviewed branch before
merge, push it to the publishing repository and dispatch that exact branch:

```sh
gh workflow run build-openshell-supervisor-carry.yml \
  --repo PROJECT/secure-agent-workspace --ref REVIEWED_BRANCH -f publish=true
```

Wait for every build, merge and public-pull check to succeed. A successful local
build or private package does not satisfy guest availability. Resolve each
`sha-<full-SAW-commit>` tag once, record the workflow URL and source commit, and
use only the resulting `@sha256:` reference in reviewed installation inputs.
The OCI `org.opencontainers.image.revision` label identifies the SAW commit;
`io.openshell.saw.carry.source` separately identifies the pinned downstream
OpenShell revision. Record both and the platform-specific child digest reported
by the running Pod.

Select the official `saw-kubernetes-runtime`, prepared agent and sandbox-runtime
digests the same way. Verify that their workflow source contains every relevant
merged change. Do not substitute the VM gateway appliance, a personal validation
image, a mutable tag or an unsigned image where verification is required.
Global defaults remain unchanged until the selected artifacts are qualified.

Run a credential-free `kata-cc` canary first. Verify its actual SNP handler,
public guest image pull and successful process exit. This establishes image
startup only; it does not establish attestation-gated credential delivery.

## Reproduce one fresh SAW installation

Reuse the installed compatible operators, NFD and node enablement. Follow the
documented SAW/GitOps path with `INSTALL_WITH_TRUSTEE=true` and
`CONFIDENTIAL_HARDWARE=amd-snp`. Render and review the exact merged values before
applying them, including the single-node approval when relevant.

Use a new reviewed synthetic registration. Prepare its namespace, official
image digests and public provider profile before generating the admitted
supervisor blueprint and guest policy. Measure the exact bootstrap, runtime
profile, TLS CA and KBS origin. Review the artifact-derived firmware references
and `initData`, then publish its registration-scoped approval through Vault/ESO.

Build the blueprint from the gateway's **effective** driver configuration.
The gateway chart supplies startup timeouts through environment overrides for
compatibility with older pinned builds. The TOML alone omits them. In particular,
`OPENSHELL_ATTACH_REQUEST_TIMEOUT_SECONDS=900` adds that exact environment entry
to the supervisor; omitting it from the blueprint causes guest-policy rejection
before attestation. Resolve the reviewed public inputs first:

```sh
python3 tools/confidential/gateway-driver-input.py \
  --configmap gateway-config.json --statefulset gateway-statefulset.json \
  --output effective-driver.json
```

Supply the output's `driver` object to the pinned driver's Pod constructor.
Keep the input hashes alongside the generated policy. Compare the declared
supervisor environment with the constructor output before publishing an
immutable enrollment. Never add a broad environment allowance to compensate
for an incomplete blueprint. An enrollment made with incorrect measured inputs
requires a fresh registration; preserve the failed record and its data.

For a reproducible constructor invocation, use the test-only
[`blueprint-emitter.rs`](../tools/confidential/blueprint-emitter.rs) module in a
disposable checkout of the pinned OpenShell source after applying the canonical
SAW `kubernetes-driver.patch`. Copy it beside `sandbox_runtime.rs` and append
`#[cfg(test)] #[path = "blueprint-emitter.rs"] mod saw_blueprint;` to that file.
The input JSON contains `driver` from the resolver, `namespace`, reviewed
nonroot `uid` and `gid`, `sandboxName`, `crName` (`default--notebook`), and the
approved profile's `command` array and `tty` boolean. Those commands come from
the public profile compiler, not a hand-written imitation of its launch.

```sh
SAW_BLUEPRINT_INPUT=/reviewed/blueprint-input.json \
SAW_BLUEPRINT_OUTPUT=/reviewed/new-driver-pod.json \
OPENSHELL_TELEMETRY_ENABLED=false \
cargo test --locked -p openshell-driver-kubernetes \
  sandbox_runtime::saw_blueprint::emit -- --ignored --exact
```

This executes no cluster operation. Run the resulting Pod through server-side
admission dry-run as the actual gateway ServiceAccount, then generate/review
its guest policy. The recipe covers the public-image installation; proxy and
SPIFFE constructor inputs require separate review. Build published images from
the clean canonical source, never this instrumented checkout.

Provision any explicitly configured public OIDC trust bundle first. When
`stack.gateway.values.oidc.caConfigMap` names a ConfigMap, that ConfigMap must
exist in the fresh runtime namespace with key `ca.crt`. Verify the CA fingerprint,
issuer hostname and discovery document before using it. The gateway chart
mounts this administrator-provided bundle; it does not create it. A missing
bundle leaves the gateway waiting for its volume and correctly blocks boundary
approval. The relay's separate `caBundle` setting does not create this ConfigMap.

Keep the existing bridge checks, API-only egress, Restricted TLS, resource limit
and deny-by-default policy. If the three-resource limit is already occupied,
review retirement of an obsolete test mapping; do not raise the limit or discard
someone else's approval. Keep its Vault values and measured identity history.

Add the reviewed supervisor `trustee-kbs` egress rule before enrollment. Open
only its separately reviewed KBS ingress once the declared policy, immutable
enrollment and completed Trustee rollout match. Kubernetes labels authorize
network reachability only. They cannot substitute for verified guest identity.

Record fresh supervisor and ordinary agent UIDs, native SNP evidence, verified
TLS, successful KBS release, CDH resolution, configuration activation and normal
workspace readiness. Keep synthetic values out of printed output. A real
provider request may reuse earlier authorization and existing Vault material
only through the site's reviewed registration-specific delivery path.

## Run the outstanding denial controls

Use synthetic resources, fresh guests and fresh attestation sessions. Save the
exact applied policy/reference digests, Pod UID, request source IP and bounded
time window. Match Trustee records to that source and window. Never infer
policy enforcement from a timeout, failed pull, guest-policy launch rejection
or unavailable KBS/CDH.

1. Establish a successful companion with the selected artifacts and correct
   measurements. Confirm successful evidence verification and own-resource
   release before interpreting a negative case.
2. Test an independently incorrect firmware reference while retaining the
   correct initdata approval. Require the intended attestation-policy rejection,
   zero successful releases and bounded startup failure. Restore the reviewed
   reference and establish a fresh successful companion.
3. Test changed initdata with correct firmware references. Require the verified
   CPU evidence and measured-identity/resource-policy rejection, zero release
   and bounded startup failure. Correct the initdata and repeat the positive
   companion. Do not approve the changed digest to make the negative pass.
4. From an attested diagnostic guest approved for synthetic registration A,
   request synthetic registration B's resource over the real KBS HTTP path.
   Prove A succeeds and B is refused in that same attested identity. Offline
   Rego evaluation and local URI validation are useful regressions, but neither
   proves this live cross-registration boundary. Do not use a real provider key
   as B: an unexpected success must expose only a synthetic fixture.

Document any instrumented guest policy used for the direct cross-resource
request separately from the production supervisor policy. Do not add an exec
exception or a foreign credential binding to a production enrollment. After
each controlled change, restore the original reviewed configuration through its
normal owner and wait for complete rollout. Close temporary access afterward.

Preserve the earlier rotation, revocation, data-retention and provider-request
evidence where the relevant implementation remains unchanged. Repeat only an
affected check, explicitly identifying which new result supersedes the old one.
Provider denial must never fall back to workspace Secrets or plaintext values.

## Establish complete offline SNP endorsement coverage

Run the read-only host inventory on each explicitly selected SNP host:

```sh
oc debug node/APPROVED_NODE -- chroot /host python3 -c \
  "$(cat tools/confidential/snp-host-inventory.py)" > host-inventory.json
```

The command reads public firmware inputs; no credential or token belongs on its
command line. The inventory reports physical sockets and returned endorsement
identities separately. Confirm how the platform endorses all eligible guests.
Do not assume that these two counts are equal. Conversely, one successful
guest must not be used to excuse an unexplained missing endorsement identity.

With the approved identity count, collect and verify the certificates:

```sh
python3 tools/confidential/snp-vcek.py collect --node APPROVED_NODE \
  --expected-chips APPROVED_IDENTITY_COUNT --output vcek-urls.txt
python3 tools/confidential/snp-vcek.py download --urls vcek-urls.txt \
  --expected-chips APPROVED_IDENTITY_COUNT \
  --amd-root /approved/ark.pem --amd-ask /approved/ask.pem --output new-cache
python3 tools/confidential/snp-vcek.py package --directory new-cache \
  --vault-prefix hub/saw-amd-collateral --output vcek-values.json \
  --vault-data public-certificates.json
```

Use independently verified AMD trust anchors; record their source revision and
fingerprints. Import the public certificate JSON through the authenticated
Vault writer without putting its token on argv. Apply the reviewed generated
`snpVcekSecrets` values so ESO supplies the per-identity caches. Check the
configuration SecretStore's public Vault auth role and grant it read access to
each exact public cache path. Preserve its existing reference paths, and add
no provider access or wildcard. A reference-only role otherwise returns 403
for the new collateral even when Vault contains the correct certificate.
Observe both
the Secret contents' public certificate hashes and the mounted paths in the
completed KBS rollout. Merely creating Vault data is insufficient.

Block endorsement-service egress for the KBS verifier only, preserving DNS,
Kubernetes API and required internal services. Do not change the node firewall
or block unrelated workloads. Verify the denial from the same effective
network context. Existing additive NetworkPolicies do not override another
policy's broader allowance; record every selecting policy and any proxy path.

Restart the verifier through the reviewed rollout so an old in-memory cache
cannot establish the result. Use fresh attestation sessions and guests spanning
the approved platform scope. Require successful attestation and own-resource
release while endorsement services remain blocked. A staged missing-cache
negative must fail before the matching cache is restored and a fresh session
recovers. Record actual verifier failures and successes, rather than network
failure of the guest. If coverage is unresolved, report offline acceptance as
incomplete. Restore the site's connected state and remove only test policies.

## Require offline coverage of every physical socket

A single guest and one firmware-enumerated identity do not qualify a multi-socket
host for offline use. Before enabling offline mode, run one fresh SNP guest on
each socket's NUMA node with KDS still blocked for the fresh verifier. Reuse the
same collected, verified cache; if a socket needs another endorsement identity,
collect and verify its public certificate through Vault/ESO before claiming
coverage. Preserve a failed result rather than allowing connected fallback.

Record the host's online CPU, socket and NUMA mapping (`lscpu -e=CPU,NODE,SOCKET`).
Use an administrator-reviewed, isolated Kata handler to enable NUMA mapping and
vCPU pinning for the probes, or use a temporary QEMU launcher that applies
`numactl --cpunodebind=N --membind=N` before executing the installed QEMU.
Clone the complete effective CRI-O handler, including `runtime_root` and
`runtime_pull_image`, and change only its Kata configuration path. Check the
effective configuration: generated `crio config` output can omit fields.
Keep the normal handler and node policies intact; do not restart kubelet,
change CPU Manager or reboot a managed cluster merely
for this check. Some CRI-O versions show a new handler after reload but require
a service restart before they can launch it, and another after its removal.
Arrange explicit maintenance approval before any required restart; it can
interrupt workloads on a single-node cluster. A displayed handler alone is not
proof that a probe can start.

For each socket, retain all of the following in private evidence:

- Pod UID, actual runtime handler, initdata digest, sandbox ID and QEMU PID/start
  time, tied to the selected host/socket/NUMA node.
- QEMU guest RAM bound to that host NUMA node, through explicit backend
  settings (`host-nodes=N`, `policy=bind`) or an inherited NUMA launch policy.
  Confirm the effective `bind:N` policy and resident pages in the actual guest
  RAM mappings, plus every vCPU thread's host CPU affinity restricted to CPUs
  on that socket. Check the running process;
  a requested annotation, NodeAffinity or an in-container `taskset` is not proof.
- Fresh KBS attestation and own-resource HTTP 200 responses correlated to that
  guest, with the expected synthetic-value hash. Keep values out of logs.
- A fresh verifier using OfflineStore only, the verified mounted cache hash, and
  KDS TCP denial from its effective network context while DNS still works.

If placement is not enforced or either socket fails, offline qualification stays
open. Do not infer per-socket success from socket count, GET_ID2 output, or an
unpinned guest. Remove the owned handlers, configuration fragments, probe Pods,
temporary launchers and network allowances afterward; verify the original
configuration,
normal service health, retained registrations and data are preserved. Record
any approved service restarts and confirm that the node did not reboot.

## Finish and report

Publish exact source and image digests, software/firmware versions, measurement
and collateral provenance, each positive/negative outcome and its scope. State
which lifecycle results were retained and why. Distinguish source/CI results,
credential-free canaries, instrumented security probes and final SAW operation.

Remove temporary Pods, completed build objects and test-only network allowances
using recorded ownership/UIDs. Preserve retained registrations, data, Vault
values and reference history unless their owners approve retirement. Confirm
that the intended final workspace and shared Trustee remain healthy. This AMD
result does not close the deferred ARO or Intel TDX acceptance criteria.
