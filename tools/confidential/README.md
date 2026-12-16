# Pinned CoCo collection tools

`collect_firmware_refvals.py` and `dcap-pck.py` are vendored from
[CoCo c39c7ab1](https://github.com/validatedpatterns/coco-pattern/tree/c39c7ab123eebc73d0cc6cc6998a322102228a8d),
under Apache-2.0. They collect public verification inputs, not provider keys.

Invoke firmware collection with explicit `--platform`, `--tee`, `--ocp-version`,
`--osc-version`, `--output`, and, for TDX, the hardware's `--xfam-features`.
Never accept the collector's default XFAM list without checking the actual CPU.
Use `--verify-tlog` for connected Azure collection. The pull-secret file remains
local and must not be checked in. Do not use observations from a running guest
as automatically trusted reference values.

The output is not an approval. Review its artifact provenance and complete
required fields before assembling a registration-scoped reference bundle.
The SAW configuration reconciler rejects partial or expired bundles.

`dcap-pck.py --help` documents connected export and offline import. Offline PCK
provisioning for QGS and offline collateral for Trustee verification are separate
steps. Qualify both on real TDX hardware with external services blocked.

The SNP helper's certificate extensions and KDS interface follow
[AMD specification 57230](https://docs.amd.com/v/u/en-US/57230).
Its current four-component TCB URL contract covers Milan/Genoa. Turin's newer
TCB formats require separate implementation and qualification; an unsupported
URL fails closed.

`snp-vcek.py collect` runs the sibling `snp-host-inventory.py` through an
explicit node debug session. The host needs Python 3 and `lscpu`; installing
`snphost` or writing a binary to the host is unnecessary. The inventory opens
`/dev/sev` read-only and permits only `GET_ID2` and `SNP_PLATFORM_STATUS`. It
supports the Milan/Genoa CPU models listed in the script and rejects masked
identities and unsupported CPUs. It never changes firmware or platform state.

Review the physical socket count separately from the returned endorsement
identity count. AMD describes `GET_ID` as a system identity in
[the SNP firmware ABI, section 8.4](https://docs.amd.com/v/u/en-US/56860_PUB_SEV_SNP).
Do not manufacture an identity for a socket or lower `--expected-chips` merely
to pass a failed collection. Establish which identities endorse guests on the
selected platform, then collect that approved count. Public collection output
does not establish complete coverage or successful offline attestation.

See the [AMD qualification procedure](../../docs/confidential-amd-qualification.md)
for final project images, independent denial controls and disconnected checks.
