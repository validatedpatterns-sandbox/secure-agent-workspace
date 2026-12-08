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

The gateway uses the downstream Red Hat builder and needs its normal registry
authentication. Each Dockerfile has a limited build-context allowlist. Neither
build changes the installation's default images. Qualify and select immutable
digests together with their generated guest policy before enabling a site.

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
