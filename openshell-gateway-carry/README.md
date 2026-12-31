# Gateway carry images

Both builds use OpenShell `0.1.10-rhaiv.0` at downstream commit
`c2775b8df05619cdd57cb354ea8cd829ec79ee40`. They replace the gateway binary
in the pinned upstream runtime image. The existing `Dockerfile` builds the
Kubernetes gateway for confidential supervisors.

`Dockerfile.podman` builds the VM gateway with `startup-otlp-recovery.patch`.
Gateway startup calls `mint_persisted_authentication` for saved sandboxes.
The upstream helper prepares SSH identity but omits the configured exporter
headers and TLS material. The patch makes recovery and normal launch use
one preparation method. That method applies the existing SSH identity,
OCSF, trace, and agent exporter settings before serialization.

`startup-otlp-regression.patch` tests that recovery retains each exporter's
own headers, CA, client certificate, and client key after serialization.
It also checks that unconfigured exporters stay empty. The builder runs
these tests and the existing normal-launch exporter test before it installs
the binary in the runtime image.

The existing `build-openshell-supervisor-carry.yml` workflow builds native
Linux amd64 and arm64 images. Its Podman output is
`ghcr.io/<project-owner>/saw-openshell-gateway:sha-<source-commit>`.
Select the successful workflow's immutable image digest and verify its
public pull and source labels before use. Set
`bom.spec.openshell.gateway.image` to that digest in the reviewed VM inputs.
Keep the failed baseline and its source revision in the test record.

The VM chart uses the qualified Podman carry by digest. The release image
tool pins this gateway binary separately from the VM boot appliance.
An existing VM installs the selected binary on its next documented restart.

The APPENG-7289 retest must capture a native sandbox OCSF event and agent
trace before and after the documented physical VM restart. Use a fresh
collector window and verify collector sender controls. Confirm the native
sandbox UUID and the persistent file hash after restart. Score restart
recovery before any manual sandbox stop/start.

Remove the Podman carry when a qualified upstream image restores the same
exporter settings during startup recovery.
