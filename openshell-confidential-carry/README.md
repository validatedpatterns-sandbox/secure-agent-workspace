# Confidential supervisor carries

These patches target OpenShell commit
`c2775b8df05619cdd57cb354ea8cd829ec79ee40`. They adapt the reusable supervisor
work from Hadar's `bb3ce73646d24fdc2a407ecaa349be107b897ef8` and Saurabh's
`1a81dd26bf21cc3523d6e1c14e232f9f580a1783` while preserving SAW's merged
registration-specific Trustee bridge.

`native-credentials.rs` is the single resolver implementation. The supervisor
patch imports it directly. No KBS resolver is patched into the shared gateway
client or ordinary workload. `kubernetes-driver.patch` adds administrator-owned,
dedicated supervisor approvals and rejects a missing approval or shared/plain
fallback. The gateway holds a KBS URI; only the supervisor contacts guest CDH.

Run the isolated tests with Rust 1.95:

```sh
cargo +1.95.0 test --locked --manifest-path openshell-confidential-carry/native-credentials-test/Cargo.toml
```

The source workflow also applies both patches to the pinned downstream source,
copies this exact module into the supervisor, and runs the actual driver and
supervisor tests. These tests cover endpoint/header binding, raw-key rejection,
CDH denial, bounded retries, cached failure, replacement-based refresh, and
placeholder-only delivery to the agent. They do not establish hardware
attestation.

Build from the repository root:

```sh
podman build -f openshell-supervisor-carry/Dockerfile -t saw-confidential-supervisor:dev .
podman build -f openshell-gateway-carry/Dockerfile -t saw-confidential-gateway:dev .
```

Both carries use the public digest-pinned UBI 9 builder. Rust **1.95.0** is
intentional: it matches `rust-toolchain.toml` at the pinned OpenShell commit
(the workspace minimum is 1.94). The former gateway builder happened to ship
1.99; that version was not a source requirement. Keeping 1.95 also aligns the
supervisor, gateway and source tests.

`install-rust.sh` downloads archived **rustup-init 1.29.3**, checks a reviewed
architecture-specific SHA-256 before execution, and disables self-updates.
Both amd64 and arm64 pins were checked against the official release binaries
and their published `.sha256` files. When updating rustup, review both hashes
from the [official archive](https://rust-lang.github.io/rustup/installation/other.html);
never fetch the expected hash dynamically during an image build.

Each Dockerfile has a limited build-context allowlist. Neither build changes the
installation's default images. The gateway publication no longer updates the
legacy `v0.1.10-rhaiv.0-kbs` alias. Use the source-specific `sha-<commit>` tag to
resolve an immutable digest, then qualify that digest and its generated guest
policy before enabling a site. Existing measured approvals do not authorize a
rebuilt supervisor image automatically.

The driver-input resolver and test-only blueprint emitter each record their
reviewed OpenShell commit. A regression test compares them with both carry
Dockerfiles and the source-test checkout so a source bump requires review of
the override list and constructor invocation. The emitter also checks the
actual checkout HEAD before constructing a Pod.

The executable bootstrap examples are `configuration()` and
`bridge_configuration()` in the canonical module's tests. SAW uses schema v2,
raw resource values, and `default/saw-cc-<registration-specific hash>/value`.
Approval keys at the site are `workspace/sandbox`; the composition chart
translates these into the driver's `namespace/Sandbox-CR-name` keys.

Follow [the runbook](../docs/confidential-supervisor.md) for hardware selection,
references, measured launch approvals, network cutover and qualification gates.

For native `kata-cc` supervisors, the driver pins VM RAM to 2048 MiB and sets
matching 3 GiB pod memory request/limit, plus the RuntimeClass overhead. This
prevents scheduling from ignoring SNP/TDX's committed VM memory. The cloud
peer-pod memory settings are unchanged.

The native driver places the supervisor's `run` and `logs` temporary volumes in
guest memory with `emptyDir.medium: Memory`. Kata creates guest tmpfs volumes;
their contents count against guest RAM and vanish with the VM. Substituted or
duplicate temporary volumes are rejected. Bootstrap identity mounts keep their
existing source, and Azure keeps its existing volume configuration.

Native confidential supervisors also disable service-link environment injection.
Their measured policy approves the declared environment and explicit Kubernetes
API endpoint; unrelated Services in the workspace must not add runtime variables.
