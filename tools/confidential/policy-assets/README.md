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
