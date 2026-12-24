# Pinned native guest policy inputs

`rules.rego` and `vendor-settings.json` are unmodified public inputs from the
Kata Containers 4.4.0 amd64 tools release, under Apache-2.0. The archive is
[`kata-tools-static-4.4.0-amd64.tar.zst`](https://github.com/kata-containers/kata-containers/releases/download/4.4.0/kata-tools-static-4.4.0-amd64.tar.zst),
SHA-256 `bec610d4e01eb97eb41f1f00848e44fdf0d3422a881b2b751abe867a656ee40b`.
Before changing these assets, verify
both the official archive checksum and the individual file hashes. The adapter
accepts only the exact generator rules prefix, with its final newline removed:

- rules file: `0dd95a1d9d194e8e2ce71ba5befb40c813475457b100c35d9f26a1dc77894d10`
- generated rules prefix: `cd549b8981bae03eabc8bcdc77f3abae1ed2ee2a489708de3fb27ff50a30f9b3`
- vendor settings: `04bf91a0ec5154fd4aa16c20b23dc985bfeba4d90f041b01b2d70993bc4272d6`

Use fixed rules: upstream's [mount validation advisory](https://github.com/kata-containers/kata-containers/security/advisories/GHSA-fmg6-v47x-52wr)
identifies the affected older releases. Do not substitute the prototype's older
rules or remove source/mount validation to make a workload start.

`native-policy.py` adapts the public CRI-O identity/storage normalization from
[Hadar's branch at bb3ce736](https://github.com/Hadar301/secure-agent-workspace/blob/bb3ce73646d24fdc2a407ecaa349be107b897ef8/kubernetes-runtime/saw_kubernetes/crio_policy.py).
It supports a single native supervisor on CRI-O 1.35 / OCI 1.3.0, with explicit
`kata-snp` or `kata-tdx`, pause image digest and API Service IP approvals. It
retains the vendor process, Linux, device, storage and mount predicates, removes
request-printing diagnostics, and requires every declared environment entry
exactly once. That includes the complete registration-scoped public bootstrap.

The generator output, admitted Pod and runtime profile are reviewed public
inputs. This compiler is not an enrollment service or an automatic approver.
An exact Pod policy may need regeneration for a replacement Pod. Hardware
validation and Trustee allow/deny tests remain required; successful compilation
does not establish attestation or qualify another runtime release.

The explicit `openshell-sandbox-v4` launch identity mode accommodates the stock
gateway's randomly allocated sandbox ID after enrollment. It permits only a
UUID v4 linked across `os-supervisor-<UUID>`, the native sandbox annotation and
the single `OPENSHELL_SANDBOX_ID` entry. Every other declared environment value
is still required exactly once, including the complete public bootstrap.
Namespace, owner, registration, resource, endpoint, command, image and vendor
storage checks stay fixed. The default remains `exact-pod`; the UUID is runtime
bookkeeping, not attested owner identity.

### ARO guest storage and infrastructure contracts

`aro-storage.rego` contains storage predicates for the ARO `kata-remote`
shim and guest, not a complete `policy.rego`. It adds no RPC entry points
and is not installed or included in any approved initdata. Keep the native
policy separate. The future ARO policy must combine these checks with the
guest-matched process, mount, copy, and lifecycle restrictions.

- `aro_sandbox_storage_matches` requires the single guest-local `/dev/shm`
  backing storage, with the reviewed byte size and exact mount options.
- `aro_container_storage_matches` requires one `image_guest_pull` at the
  container rootfs. The pause request uses the guest's embedded `pause`;
  only the supervisor request uses the exact approved digest-qualified CDH
  source. The OCI and driver metadata must agree on which path is used.
- The supervisor requires exactly the guest-local `run` and `logs` storages
  under the sandbox directory, with the reviewed filesystem GID. It binds
  them only to `/run/openshell` and `/var/log` with their exact reviewed
  writable OCI options. The pause request may not contain either. The rules
  do not validate any other OCI mounts. The profile uses Kata's serialized
  `type_` mount field, not CRI-O's OCI `type` field.

`aro-infrastructure.rego` checks only the three named read-only infrastructure
projections. It binds their OCI mount destinations to the worker's generated
guest paths and constrains `CopyFile` to their expected files, directory
metadata, and relative AtomicWriter links. Copies may reserve one provisional
container ID and one root per volume in Kata's guest policy state. A subsequent
supervisor request must use the same sandbox, container ID and three exact
roots. After binding, a rotation can copy into the original roots but cannot
register a new root or container. Ownership, modes, size limits, and mount
options must come from a reviewed profile. The guest passes file metadata and
symlink targets, but not regular file bytes, to policy.

`aro-launch.rego` composes the supervisor storage and projection binding with
an exact OCI process and a single, exact `SAW_CONFIDENTIAL_BOOTSTRAP_JSON`
entry. An explicitly selected `openshell-sandbox-v4` launch profile permits
the gateway's runtime UUID only at `OPENSHELL_SANDBOX_ID`, linked to the
supervisor Pod name and its sandbox annotation. All other process fields stay
fixed; the UUID is not the owner or workspace identity. State operations use
the same `/pstate` JSON Patch format as the guest evaluator. The sandbox helper
validates only its identity and storage;
the launch helper does not validate the remaining OCI or lifecycle fields.
Call these helpers only as part of otherwise validated RPC rules. A reservation
does not authorize startup or credential release, and a policy decision does
not prove the corresponding operation succeeded. A failed launch must replace
the guest rather than reuse a provisional ID or loosen its profile. These
modules add no RPC entry points and are not included in approved initdata.

`aro-rpc.rego` calls these checks at the agent RPC boundary. It compares the
remaining sandbox and OCI fields to the reviewed requests, including the
order of mounts. `pause_files` explicitly lists the reviewed byte sizes of
the required, runtime-generated `resolv.conf` and `hostname` files. Only the
active sandbox ID can reserve one guest path per listed file. The pause
request must use that recorded path at the matching destination before the
source is normalized to `aro:pause:<filename>`. Exact metadata and path
checks do not authenticate the bytes of either copied file. They do not
authorize any additional copy or supervisor mount. The module removes or
normalizes only the already-checked sandbox,
container and mount identifiers and the separately pinned supervisor
process. Start, wait, signal and remove are restricted to the admitted
container IDs; exec, stream access, policy replacement and fail-open mode
remain denied. Only explicitly reviewed network request payloads are
allowed. The assembler in `tools/confidential/aro-policy.py` embeds one
public profile plus the fixed modules in a standalone Rego document.

The fixtures are synthetic. They do not establish live Kata admission,
`CopyFile` behavior, or Trustee appraisal. Verify the actual sandbox,
pause, network, lifecycle and CRI-O-injected mount inputs before measuring
a production candidate. In particular, do not add a wildcard for an
unmodeled host file while resolving a failed launch. Exact remaining
fields such as hostname and network request payloads also need review
before reusing a profile across Pod replacement.
