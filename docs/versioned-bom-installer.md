# Versioned BOM installer

The gateway VM installs itself from a versioned Bill of Materials. The old
setup Job, which logged in to the VM over SSH and ran scripts, is gone.
Signature checks, live input updates, and profile pruning are below.

## What runs where

```text
helm / Argo ──► openshell-saw chart
                 ├─ VirtualMachine (+ root disk, imported by CDI)
                 ├─ <vm>-installer ConfigMap     installer-bom.yaml, config.json,
                 │                               apply_bom.py, setup-dashboard.sh
                 ├─ saw-bom-profiles ConfigMap   (saw-bom chart: SAW-BOM profiles)
                 ├─ provider metadata Secrets    inference-meta, web-search-meta, ...
                 ├─ public proxy CA ConfigMap    saw-proxy-ca
                 ├─ credential proxy Deployment  full provider Secrets stay here
                 └─ <vm>-cloudinit Secret        static units and first-boot files
                            │
                            ▼
              iso9660 disks (default)  or  virtiofs (vm.liveInputs: true)
                            │
                            ▼
VM boot ─► cloud-init ─► saw-install.service ─► saw-apply.service
                          apply_bom.py install    apply_bom.py apply
                          (root)                  (root → profiles as cloud-user)
                            │
                            └─ vm.liveInputs: saw-reconcile on later changes
```

- **saw-install** pulls each BOM component image by digest with podman,
  checking each signed component against a per-pull podman policy built
  from the BOM's `signature` field, copies the binary out, checks
  `--version` against the BOM, installs it atomically into
  `/usr/local/bin`, re-syncs `gateway.env`, `gateway.toml` and the
  `saw-gateway-pki` tmpfs PKI generator, its `openshell-gateway-pki.conf` drop-in, and public credential proxy CA from the installer disk, then starts the user-level
  `openshell-gateway.service` (restarting it if a binary or the config
  changed; an owed restart survives a failed attempt). Unchanged components
  are skipped, so reboots pull nothing. `apply_bom.py` itself always runs
  from a root-owned, verified copy under `/var/lib/saw/verified`, not the
  live installer disk/mount — see [Signing](#signing).
- **saw-apply** runs only after `install` finished for the same BOM. It reads
  the profiles and mounted Secret metadata, then runs the profile step as
  `cloud-user` with the plan on stdin. Nonsecret markers are passed to the CLI
  as `--credential NAME` in the environment;
  existing providers get the marker via `provider update`. Every provider profile comes
  from the gateway's catalog, which the governance interceptor serves (the
  `governance-policy` chart); the installer ships and imports none. If the
  catalog cannot be read (the interceptor restarting), or it lacks the profile
  of a type that is not built in (github, slack, gmail, a deployment profile:
  the profile names the credential env var), the apply fails before anything
  is created and the next apply (the reconcile timer) retries. A built-in type
  (nvidia, brave, ...) whose profile is missing when its provider is created is
  skipped with a warning, and the next apply creates it. It registers a temporary admin **mTLS** gateway entry for the apply and a
  persistent `saw-relay` user entry for forwards, creates workspaces, providers and
  sandboxes, optionally starts the dashboard, and verifies the result.
  It records what it created and, in the default `report` prune mode, only
  logs what a later profile change would delete. See
  [Removing things from a profile](#removing-things-from-a-profile).
- The credential proxy Deployment and CA hook also run in the SAW's namespace. The VM's root disk is
  imported by CDI from the golden image (or cloned from a DataSource), and
  the routes' redirect URIs are registered by the redirect registrar in
  Keycloak's namespace (or, with it off, by an administrator:
  `make -f Makefile-quickstart keycloak-register`).

cloud-init runs once per VM, so it only writes static files (mount script,
units, and the reconcile units when `vm.liveInputs` is true) and first-boot
copies of the gateway config and PKI override. The BOM, gateway config, profiles,
provider metadata, and public proxy CA are mounted at `/run/saw`. With the default disks, a change is visible
on the next boot. With `vm.liveInputs: true`, virtiofs shows the change while
the VM runs and `saw-reconcile` applies it. See [Live inputs](#live-inputs).

`saw-install` and `saw-apply` also run on every boot. Status is in `/var/lib/saw/status.json`
(one section per step), and `/var/lib/saw/ready` exists only when both
steps succeeded for the same BOM. Logs go to the serial console:

```bash
oc logs -f -l vm.kubevirt.io/name=<vm> -c guest-console-log --tail=-1
# or: make saw-logs OPENSHELL_SAW_NAME=<vm>
```

## Namespaces

| Namespace | What lives there |
| --- | --- |
| `saw-<name>` (one per SAW) | the SAW's VM, installer/profile ConfigMaps, full provider Secrets (proxy only), `-meta` companions (VM only), `saw-proxy-ca`, credential proxy and CA hook. Labelled `openshell.pattern/saw=true`. |
| `openshell-agents` (shared, `NS`) | golden image (in the internal registry, and its DataSource if any), image builds, governance interceptor + policy |
| `saw-keycloak` (`KEYCLOAK_NS`, any name) | Keycloak and the RHBK operator |

- A VM can only attach ConfigMaps/Secrets from its own namespace, so each
  SAW's `inference-meta`/`web-search-meta` Secrets, public `saw-proxy-ca` and `saw-bom-profiles` ConfigMaps
  must be in its `saw-<name>` namespace.
- The governance interceptor admits gateway VMs from namespaces labelled
  `openshell.pattern/saw=true` (`make saw-create` and
  `values-prod.yaml` set it). Without the label, sandbox creation is denied
  (`fail_closed`).
- Each SAW may pull the golden image from the golden image namespace
  (`system:image-puller` for its service accounts), which its root disk is
  imported from by default. With `source.dataSource` set it clones that
  DataSource instead, and gets a Role there that lets its `default` service
  account (which KubeVirt clones the root disk as) clone it
  (`datavolumes/source`).
- Quickstart: `make saw-create OPENSHELL_SAW_NAME=alice` deploys
  into `saw-alice`; override with `SAW_NS=...`. Keycloak is looked up in
  `KEYCLOAK_NS` (default `saw-keycloak`; `KEYCLOAK_NS=keycloak` to use a Keycloak the cluster already runs there). `make saw-delete` also
  deletes the namespace if it carries the SAW label.
- Pattern: `values-prod.yaml` puts Keycloak/RHBK in `saw-keycloak` (so it never
  collides with a platform Keycloak in `keycloak`, as on many demo clusters).
  Each person is one entry in [`overrides/saw-users.yaml`](../overrides/saw-users.yaml).
  The `saw-users` chart creates namespace `saw-<name>` and the three apps
  (secrets, bill of materials, and virtual machine `<name>`).

## Authentication

| Who | How | Role |
| --- | --- | --- |
| In-VM installer (`apply_bom.py`) | per-run admin mTLS certificate and CLI entry in tmpfs | platform admin during apply only |
| Forward and keepalive units | persistent `CN=saw-relay, OU=openshell-user` certificate | workspace user |
| Users (laptop CLI, dashboard) | their own OIDC token from Keycloak | from `realm_access.roles`: `openshell-admin` / `openshell-user` |

The installer never logs in to Keycloak and never configures the CLI for
OAuth. Set `accessControl.ownerSubject` (the owner's `openshell whoami`
subject) to make the owner admin of every workspace the installer creates.

To use the gateway from a laptop, register the gateway Route with OIDC in
your local OpenShell CLI and log in with your Keycloak account. You need the
gateway CA (`scripts/extract-gateway-ca.sh`); the Route hostname is added to
the gateway certificate by `saw-gateway-pki` from cloud-init's `server-sans` file.

The gateway takes an mTLS caller's roles from the client certificate's OU.
The installer creates a separate admin CA and a one-day certificate during
each apply, trusts that CA temporarily, and removes it afterward. It never
keeps an admin key or gateway CA key on persistent VM storage. Long-running
forward and keepalive units use the `saw-relay` user certificate and workspace
membership. See [Credential isolation](credential-isolation.md).

## SSH into the VM

Provisioning never uses SSH. For debugging, the VM's `accessCredentials`
point at the `<name>-ssh-pubkey` Secret, which the chart creates empty.
KubeVirt's guest agent writes every key in it into `cloud-user`'s
`authorized_keys`, also while the VM runs
([KubeVirt docs](https://kubevirt.io/user-guide/user_workloads/accessing_virtual_machines/)).

```bash
make saw-vm-ssh OPENSHELL_SAW_NAME=alice            # interactive shell
make saw-vm-ssh OPENSHELL_SAW_NAME=alice CMD='sudo cat /var/lib/saw/status.json'
```

The target adds `$(SSH_KEY_PATH).pub` to the Secret under your login name
(`KEY_NAME=` to change), waits until the VM accepts the key, then runs
`virtctl ssh` (stdin closed for a `CMD=` command, so `openshell sandbox exec`
inside it does not wait for input). make expands `$(...)` in `CMD=`, so write
`$$(...)` or call `scripts/openshell-saw-vm-ssh.sh` directly for command
substitution. The chart never sets the Secret's `data`, so added keys
survive upgrades; remove one with
`oc patch secret alice-ssh-pubkey -n saw-alice --type json -p '[{"op":"remove","path":"/data/<name>"}]'`.
The guest needs SELinux boolean `virt_qemu_ga_manage_ssh=on`; cloud-init and
`saw-install` set it.

## Upgrading

`vm.liveInputs` defaults to `false`. The installer ConfigMap, profiles, and
provider metadata Secrets are iso9660 disks filled at boot. Provider keys stay
in projected Secrets mounted into the credential proxy.

1. Change `bom:` in the chart values (versions + digests; tags are refused
   at render time and by the installer).
2. Sync/upgrade the chart. The installer ConfigMap is part of the VM template
   checksum, so the template no longer matches the running VM. KubeVirt does
   not restart it, and may not mark it `RestartRequired`;
   `make saw-restart-pending` lists it either way.
3. `virtctl restart <vm>` (or `make saw-restart`). On boot,
   `saw-install` installs only the changed components.

A profile or metadata Secret change is not in that checksum. The guest still
does not see it until the next restart, because those disks are filled at boot.
A provider key change needs no VM action: the namespace proxy reads the updated
projected Secret on each request.

With `vm.liveInputs: true`, a BOM change runs `install` then `apply` without
a restart, and a profile or Secret change runs `apply` only. Turning the
flag on requires recreating the VM. See [Live inputs](#live-inputs).

Upgrading from a release that published deployment profiles from
`overrides/governance-profiles/`: move them into `overrides/governance-profiles.yaml`
first, and plan the container boundary re-approval
([Governance interceptor](governance-interceptor.md#upgrading-from-overridesgovernance-profiles)).

## Testing

```bash
make test
make test TEST_PATHS=tests/installer/test_tool_gate.py  # Focused checks, requires Node
make test-credential-proxy # Go vet and race tests
SAW_NS=saw-<user> VM_NAME=<user> make test-credential-isolation
```

See [Testing](testing.md) for required tools, local commands, fixture rules,
and CI selection policy.

- `tests/installer`: the real `apply_bom.py` against fake `podman`,
  `openshell`, `nemoclaw` and `sudo` executables: BOM validation, component
  install/skip/upgrade/rollback-on-failure, profile apply and idempotency,
  mTLS-only access, credential masking, status/ready handling, dry-run,
  signature `warn`/`enforce` (including a tampered installer bundle),
  reconcile (`install` then `apply` on a BOM change, `apply` only on a
  profile or Secret change), the `/run/saw/lock` overlap, and pruning
  (provider removal, hand-made objects left in place, `report` as a dry run).
- `tests/scripts`: `openshell-saw-vm-ssh.sh` against fake `oc`/`virtctl`
  (key added via patch file, other keys kept, waits for sync, timeouts).
- `tests/charts`: renders both charts, checks VM disks ↔ mount script ↔
  Secrets, systemd units, gateway TOML (parsed), render-time guards, and
  runs the shipped installer's `validate` against the rendered ConfigMaps.

## Signing

`signing.mode` is `off`, `warn`, or `enforce`. The chart default is `warn`.
On the pattern path set it in `defaults.openshellSaw` in
`charts/saw-users/values.yaml`, or in one user's `values`. `enforce` fails
at render time unless `signing.trustKeys` or both `signing.identity` and
`signing.issuer` are set.

The *effective* mode is the stricter of that chart value and a floor the
golden image can pin at `/etc/saw/signing-mode` (absent = no floor). This
matters because `config.json` — which carries `signing.mode` — ships in the
same, unsigned installer ConfigMap as `apply_bom.py`: without the floor, a
namespace editor could set `mode: off` next to a modified `apply_bom.py`
and defeat `enforce` entirely. The floor can only tighten the mode, never
loosen it, and it is checked in three places that all need to agree: the
bundle verifier, `saw-install.service`'s no-verifier fallback, and
`apply_bom.py` itself (which also enforces component signatures, so the
floor has to apply there too, not just to the bundle check).

The image-builder chart's `signing.floor` (`image-builder-charts/helm/openshell-gateway-image/values.yaml`)
writes that file: empty (the chart default) bakes nothing, so `config.json`
alone decides the mode, same as before the floor existed. **Set
`signing.floor: enforce` when building a production image** — otherwise
the floor described above is not actually in place and a namespace editor
can still set `signing.mode: off`. `make gateway-build-podman` runs
`helm upgrade --install openshell-gateway-image ...` without it, so add
`--set signing.floor=enforce` to that command (or edit the Makefile) for a
production build.

Each OpenShell component in the InstallerBOM may name its signer:

```yaml
signature:
  keyRef: openshell          # /etc/saw/trust/openshell.pub in the golden image
# or, for keyless signing:
# identity: https://github.com/org/repo/.github/workflows/release.yml@refs/tags/v1
# issuer: https://token.actions.githubusercontent.com
```

For each component with a `signature`, `apply_bom.py` builds a one-image
`containers-policy.json` from that field — `sigstoreSigned` with
`keyPath: /etc/saw/trust/<keyRef>.pub`, or `fulcio.oidcIssuer` for the
keyless form — and pulls that one image with
`podman pull --signature-policy <generated>`, default `reject` for a
component with no `signature` configured under `enforce`. The policy is
generated per pull, not looked up from a static, registry-scoped file, so
a component from any registry is checked the same way; nothing pulls "for
free" the way a system-wide permissive default would let it. `warn`
installs the component anyway and records `signature: unsigned` (or
`failed`) in `/var/lib/saw/status.json`; `enforce` stops `saw-install`
before any binary is replaced, with the message
`image <ref> is not signed by <signer>`. The result is persisted per
component in `/var/lib/saw/installed.json`: a component whose file and
digest are unchanged is only trusted as still `verified` if that is what
was actually recorded last time, so switching from `off` to `enforce` does
not retroactively call an unchecked binary "verified" — it gets
re-verified.

Keyless (`identity`/`issuer`) is accepted as a BOM shape (validated the
same as any other signature field) but **always fails verification
today**: podman's `policy.json` can only match a Fulcio identity by an
exact `fulcio.subjectEmail`, and `identity` here is required to be an
`https://` URI (a workflow ref, as in the example above), never an email —
so there is no field to check it against. Checking only `oidcIssuer` would
accept any signer from that issuer (with
`https://token.actions.githubusercontent.com`, any GitHub Actions workflow
anywhere), so `_signature_policy` rejects instead of silently enforcing
less than the BOM asked for. A component configured with `identity`/`issuer`
behaves like one with no signer at all: `warn` records it unsigned,
`enforce` fails it. Use `keyRef` until there is a way to match this
identity shape.

`saw-install.service`, `saw-apply.service`, and `saw-reconcile.service`
each run `/usr/local/sbin/saw-stage-installer` before touching
`apply_bom.py`. That script runs the golden image's
`/usr/libexec/saw/verify-bundle` when present (an image built before
signing existed has no verifier: `warn`/`off` still boot unverified,
`enforce` refuses). Either way, the installer tree (`installer-bom.yaml`,
`apply_bom.py`, `setup-dashboard.sh`, `config.json`, the gateway config, the
tool-gate and gateway PKI files) is copied into a root-owned staging area,
`/var/lib/saw/verified/installer`, and `apply_bom.py` always runs from
*that* copy — never straight off the live ConfigMap/virtiofs mount. This
matters for two reasons: with `vm.liveInputs`, `saw-reconcile` used to run
`apply_bom.py` off the live mount with no verification step at all, the
most direct way to bypass `enforce`; and even `saw-install`/`saw-apply`
verified the live mount in one step and then read that same live mount
again to run it, a window (worse over virtiofs) where the files could
change between the two. `enforce` never publishes a stage that failed
verification — the previous, already-verified revision (if any) keeps
running; `warn` publishes anyway, so a failed/unsigned bundle still takes
effect, matching "warn logs and continues."

The signed payload is a manifest of `<sha256>  <path>` lines — one per
file — not a raw concatenation: shifting bytes across a file boundary
while keeping the total concatenation unchanged used to leave the old
signature valid; each file's hash is now checked independently, so that
does not work. The manifest covers `installer-bom.yaml`, `apply_bom.py`,
`setup-dashboard.sh`, the three tool-gate files, `saw-gateway-pki`, and
`openshell-gateway-pki.conf` — the parts of the installer ConfigMap that are
identical across every SAW. (Older installers also shipped
`provider-profile-*.yaml`; verifiers still hash any that are present, and
none are now.) Helm embeds what used to be separate files into the signed
`apply_bom.py`: the shared core modules, and the ids of the profiles whose
hosts the credential proxy binds a key to. Keep the file set stable: a new
covered file would make every verifier already in a golden image reject a
genuine bundle under `enforce`.
`config.json`, `gateway.env`, and `gateway.toml` are **not** covered: they
are rendered per VM (namespace, route host, owner subject, ...), so there
is no one correct rendering for a single CI-signed blob to cover. The
`signing.mode` leak that would otherwise create is what the golden-image
floor above closes; the rest of `config.json` (the mTLS gateway name, the
governance endpoint, dashboard settings) is not signed and relies on the
namespace's own RBAC. `signing.trustKeys`, when set, also restricts which
key names `verify-bundle` accepts for the bundle, instead of trusting
every `*.pub` the image happens to carry.

Enforcing the PKI file coverage requires a rebuilt golden image with the
matching verifier. The default `warn` mode records a warning on an older image.

`scripts/build-installer-manifest.py` builds the exact same manifest for
CI to sign; it must stay in lock-step with `verify-bundle`'s
`manifest_text()` (same file set, same line format) or a genuine,
unmodified installer starts failing `enforce` for no reason.
`installer-tests.yml`'s `bundle-drift-check` job re-renders the chart on
every PR and fails if a *committed* `bundle.sigstore.json` no longer
verifies against that fresh render (skips cleanly if none is committed
yet) — without it, a PR that edits `apply_bom.py`, a shipped provider
profile, or the default BOM, without re-running "Sign installer bundle",
would silently ship a bundle that fails `enforce` for every SAW. Helm's
version is pinned in both that workflow and the signing workflow:
`installer-bom.yaml` is `toYaml .Values.bom`, and a different Helm version
can render that block scalar with different whitespace, changing the
manifest for reasons that have nothing to do with the installer changing.
A SAW whose `bom:` values are overridden per-user also renders a different
`installer-bom.yaml` than the signing workflow's default-values render
signs; give that SAW `signing.mode: warn` (or `off`), not `enforce`.
Checked live once: a manifest built from Argo CD's own `repo-server`
Helm render (not a local one) verified successfully on a real guest via
`verify-bundle`'s exact invocation, with the default (unoverridden) BOM.

The golden image installs `cosign` at `/usr/local/bin/cosign` (version and
sha256 pinned in the image chart's `values.yaml`; the download itself has
no other authentication, so an unpinned checksum would let a compromised
release URL bake a malicious verifier into every image) and ships
`/etc/saw/trust/` (the trust root) and
`/etc/containers/registries.d/saw.yaml` (`use-sigstore-attachments: true`
for `quay.io/opendatahub`, needed to fetch a sigstore signature's
detached data regardless of which policy checks it).

Spike on the `quay.io/opendatahub/odh-openshell-*` digests in
`charts/openshell-saw/values.yaml`: each digest has a cosign `.sig` tag and
an empty certificate, so the signature is key-based, not Fulcio keyless.
The public key is not in the signature and is not published next to the
image. The gateway VM's Podman is 5.8 (newer than 4.4). Rekor answers from
the VM. Key-based trust is the one that works without Fulcio, including
air-gapped, once the publisher key is placed in `/etc/saw/trust`. Until
that key is known, leave `signing.mode` at `warn`. Do not put a guessed key
in the image.

Key custody for the installer bundle: the private key is a GitHub Actions
secret named `COSIGN_PRIVATE_KEY`, never a file in git. The public key is
the matching `*.pub` added to the golden image under `/etc/saw/trust` and
listed in `signing.trustKeys`. Rotation: generate a new cosign key pair,
add the new public key beside the old one, rebuild the golden image, sign
new bundles with the new key (`.github/workflows/sign-installer-bundle.yml`, which uploads `bundle.sigstore.json` and does not commit it),
then drop the old public key on the following image build. A bundle signed
only by the retired key then fails `enforce`.

Out of scope for this story, unchanged: sandbox images
(`quay.io/aipcc/base-images/agentic/openclaw`, `nemoclaw-sandbox`) are not
signature-checked, and `nemoclaw.cliImage` is accepted with a tag (`:latest`)
rather than a digest, with a `WARN` at install time. Signing covers the
gateway components (`spec.openshell.*`) and the installer bundle only;
sandbox images can adopt the same per-pull podman policy approach later.

## Live inputs

`vm.liveInputs` defaults to `false`. The installer ConfigMap, `saw-bom-profiles`,
and provider metadata Secrets are iso9660 disks filled at boot. Set it to `true` to
serve those same objects over virtiofs. The guest mounts them at the same
`/run/saw` paths. A path unit starts `saw-reconcile` after a change, and a
60-second timer is the fallback. Reconcile waits 10 seconds so one Helm
upgrade is one run, holds `/run/saw/lock` together with the boot units, and
then:

- runs `install`, then `apply`, when there is no applied hash yet or the
  installer tree or public proxy CA changed. Unchanged binaries are skipped.
  Gateway config and PKI changes may restart the gateway process; tool-gate
  updates may reload the agent process. Neither requires a VM reboot.
  Like `saw-install`/`saw-apply`,
  `saw-reconcile.service` runs the golden image's bundle verifier first and
  `apply_bom.py` runs from the staged, verified copy, never the live
  virtiofs mount — before this, reconcile ran straight off the live mount
  with no verification at all, the most direct way to bypass
  `signing.mode: enforce` with live inputs on (see "Signing" above).
- runs `apply` when profiles, provider metadata, or the owner subject change.
  Provider key rotation happens in the proxy without a VM action. A changed
  egress wiring fingerprint migrates sandboxes through a verified archive and
  restore of `/sandbox`.
- writes the applied hashes to `inputs` in `/var/lib/saw/status.json`.
  Boot-time or manual `install` and `apply` invalidate those hashes so the
  next reconcile cannot mistake a previously applied revision for the
  current guest state. `make saw-status` reports convergence. A
  failed install or apply is recorded there too (`lastFailedHash`); the
  next reconcile does not retry the exact same failing input for 5 minutes
  (`SAW_RECONCILE_BACKOFF`), so a component that is briefly unreachable
  does not get hammered every ~60s while holding `/run/saw/lock`. A further
  input change, including a revert, is eligible on the next run. The timer
  keeps running even while a failed apply has cleared the VM readiness marker.

Spike on OpenShift 4.22 (virtiofs is part of the API; no extra feature gate):
a ConfigMap attached to a Fedora 44 VM was visible in the guest, a content
change and a new key appeared together in about 37 seconds, and writing to
the mount was denied. The kernel reports the mount `rw`, and the files are
labeled `virtiofs_t`. SELinux has no xattr handler for virtiofs and falls
back to genfs; reads still succeed. Live migration of that VM was refused
because the root disk is ReadWriteOnce. The refusal did not mention
virtiofs. Migration was not retested with a shared disk.

VM size, disks, and bootstrap-only cloud-init changes (including the guest
reconcile units) are not live updates. Turning `vm.liveInputs` on does not edit
an existing VM's cloud-init. Recreate the VM after the value is true. With live
inputs enabled, the restart checksum ignores the first-boot copies of gateway
config and PKI files that the installer synchronizes from the ConfigMap. Adding or
removing an entry in `additionalProviderSecrets` (or the `inference`
Secret's name) also needs a restart even with `vm.liveInputs: true`: it
changes the VM template's `filesystems`/`disks` list itself, which KubeVirt
always treats as a restart, independent of any checksum annotation.
`saw-reconcile` does not re-run `saw-mount-inputs`: a content-only virtiofs
change is visible under the existing mount without remounting anything, so
that is by design, not a gap.

Whether the guest's `saw-inputs.path` unit (inotify) actually fires for a
host-side virtiofs write, versus the 60-second `saw-inputs.timer` doing all
the work, was not conclusively settled by the spike above; treat the timer
as the mechanism that is guaranteed to run within about a minute, and the
path unit as a possible, unconfirmed latency improvement on top of that.

## Updating sandbox images

OpenClaw already follows digest-pinned sandbox images. Set
`values.vm.reconcileSandboxImages: true` on a VM user to also reconcile
NemoClaw and generic sandbox images. This is independent of `vm.liveInputs`:
use both on new VMs for automatic updates without a reboot. Without live
inputs the changes arrive on the next boot. Tags and short names such as
`base` are not watched. This setting does not replace the VM root disk.

Change the sandbox's `image` to a new `repository@sha256:…` in Git. The
installer creates pinned NemoClaw sandboxes itself so the requested image
is honored. On a digest change, it checks the managed sandbox identity,
pulls the image, archives the `/sandbox` volume and verifies the archive
before deleting the old sandbox. It restores the files and checks the
replacement. An interrupted restore retains its archive for the next apply.
If the existing workload cannot be identified, resolve that mismatch before
retrying; the installer will not guess which sandbox to replace.

**Open sessions end.** Stop jobs that write files before the update. Files
outside `/sandbox` are not preserved. To roll back, restore the previous
digest in Git; this replaces the sandbox again, not its data with an older
snapshot. Check the running image and `inputs.upToDate` after a live update.

## Removing things from a profile

`prune.mode` is `off`, `report`, or `on`. The default is `report`: the
installer logs `would delete ...` and deletes nothing. `on` deletes. Even
then, `prune.sandboxes` defaults to `false`, so sandboxes stay until that is
set to `true`. This is per VM. It is not `pruneOnRemove`, which only decides
whether removing a user from `overrides/saw-users.yaml` also deletes that
user's VM.

The installer records objects it creates in `/var/lib/saw/user/managed.json`
(that directory is owned by the runtime user; `/var/lib/saw` stays root-owned).
Only those objects can be removed. A workspace, provider, or sandbox created
by hand is never deleted. The first successful apply adopts whatever already
matches the current profiles and does not delete anything. Deletion order is
sandboxes, providers, provider profiles the installer imported, then
workspaces. This installer imports no profiles (the interceptor serves them
all); a profile an earlier installer imported stays in the ledger while a
provider of its type remains in that workspace, and is pruned after that. The `default` workspace is never deleted. (An inference route a
0.0.x apply recorded is dropped from the ledger when it is loaded, in every
prune mode: OpenShell 0.1.x removed routes.) A workspace is deleted only when it is
empty afterwards; otherwise it is kept and the log names what is left in it.

Workspaces and sandboxes are labeled `saw.redhat.com/managed=true` (OpenShell
accepts labels on those two kinds, and on no other kind this installer
creates). Providers and imported provider profiles are
identified by the ledger alone. A missing or empty profile ConfigMap fails
the apply and deletes nothing.

Spike on the gateway CLI: `workspace delete`, `sandbox delete`, `provider
delete`, and `provider profile delete` exist. `workspace create` and
`sandbox create` take `--label`. `provider create` does not.

## Not in Stage 1

- Reporting status to the cluster beyond the optional readiness probe
  (`vm.readinessProbe: true`, needs guest-agent exec).
- Docker as the VM container runtime.
- Moving an existing pattern install's Keycloak from `openshell-agents` to
  `saw-keycloak`: the new instance starts with a fresh database (realm, test
  users and clients come from the chart; other data is not migrated).
- Migrating VMs created by the old SSH-based chart in place: cloud-init has
  already run on them, so the installer units are never written. Recreate
  the VM (delete the VM and its `-root` DataVolume) after upgrading the chart.

## Official API providers

The `data-science` profile uses NVIDIA
`nvidia/nemotron-3.5-lightning-30b-a3b` by default. Its `default/openclaw`
sandbox can also attach the optional `openai` and `anthropic` providers;
both are disabled until enabled in the profile and listed in the sandbox's
`providers`. They read separate `inference-openai` and `inference-anthropic`
Secrets. Each Secret contains `api_key`, an optional `provider` check, and
an optional `model` override; official APIs need no `url`. Run
`uv run --locked scripts/saw-profile-catalog.py` after enabling them to
generate their proxy bindings. The VM mounts only `inference-openai-meta` /
`inference-anthropic-meta`; ESO keeps the API keys in the full Secrets
mounted into the namespace proxy.
See the [provider setup steps](../README.md#supported-inference-providers).

Providers hold credentials. The openclaw sandbox's `inference.providerRef` and
`inference.model` select the startup model (NVIDIA by default).
`inference.models` adds native OpenAI and Anthropic choices to the same
OpenClaw chat without changing that startup model:

```yaml
inference:
  providerRef: nvidia
  model: nvidia/nemotron-3.5-lightning-30b-a3b
  models:
    openai:
      secretKeyRef:
        name: inference-openai
        key: model
      default: gpt-6-luna
    anthropic:
      secretKeyRef:
        name: inference-anthropic
        key: model
      default: claude-sonnet-4-6
```

These additional model inputs use the same literal or typed Secret input
syntax as `inference.model`. They are resolved and added to OpenClaw only
when their provider is enabled and attached to this sandbox; disabled
providers require no keys or portal fields. Unrelated OpenClaw model entries
are retained; profile model IDs are tracked and removed when no longer
configured. This map supports native OpenAI and Anthropic APIs
on `openclaw` sandboxes; custom endpoints still use the primary inference
block. Changing the startup provider also requires changing its primary
`inference.model`.

For a manually managed workspace, rerunning `make saw-create` with `MODEL`,
`API_KEY`, `PROVIDER`, or `ENDPOINT_URL` updates only the supplied inference
Secret fields. Rotating a key preserves the saved model and URL; changing
only the model preserves the key. With the default disk inputs, restart
the VM to make Secret changes visible to its installer.
If External Secrets manages `inference`, update its Vault source instead:
a direct Secret change is overwritten on reconciliation, and the command
warns about this. The Secret template omits native model defaults so an
unselected override does not mask a later change to the sandbox defaults.

OpenClaw uses the built-in model catalog for these official APIs. A provider
with `baseUrl` or `baseUrlSecretKey` instead uses custom endpoint onboarding.
OpenAI API-key chats use the OpenClaw runtime. In both cases, the sandbox
receives nonsecret markers, and the namespace credential proxy injects the
real credentials only on each provider's bound HTTPS host on port 443.

## Custom inference

A self-hosted OpenAI-compatible endpoint (vLLM, Ollama, ...) is an `openai`
provider with `OPENAI_BASE_URL`, and OpenClaw calls that endpoint directly
(OpenShell 0.1.x has no inference routes). Select the `custom-inference` SAW-BOM
profile and put `provider: openai`, `model`, `url` and `api_key` in the
`inference` Secret; see [Custom inference](custom-inference.md).

## Providers, inference and sandbox environment

OpenShell splits the concerns, and the BOM follows it
([providers](https://docs.nvidia.com/openshell/v0.1.6/how-it-works/providers/overview),
 [inference](https://docs.nvidia.com/openshell/v0.1.6/how-it-works/inference),
 [sandboxes](https://docs.nvidia.com/openshell/v0.1.6/how-it-works/sandboxes/overview)):

| Concept | Where | Owns |
|---|---|---|
| provider profile | `charts/governance-policy/profiles/<type>.yaml` | the hosts a credential may reach, the credential names and the env vars they surface as |
| provider | `providers.yaml` | which profile (`type`) and which Secret keys hold its credentials |
| inference | `sandbox.yaml` `inference:` | how the agent reaches its model: provider, protocol, endpoint, model, timeout |
| sandbox | `sandbox.yaml` | image, type, harness, attached providers, ordinary environment |

*"Provider attachment does not select or rewrite a model"*: the sandbox gets
a placeholder credential, the proxy puts in the real value for the profile's
endpoints, and the agent's own configuration says which endpoint and model.

### Inputs

Wherever a value may come from a Secret, it is written the Kubernetes way:

```yaml
model:
  secretKeyRef: {name: inference, key: model}   # /run/saw/secrets/inference/model
  default: meta-llama/Llama-3.1-8B-Instruct     # used when the key is absent
  required: false                               # default: required when no default
  title: Model (openclaw)                       # the RHDH form's label
```

A literal (`model: llama-3.1-8b`) is fixed by the profile. The RHDH "create
workspace" form asks for every `secretKeyRef` input: `title` is its label,
`default` pre-fills it, and it is required exactly when the installer would
refuse an absent value, so the form and the installer never disagree (an
empty `default: ""` makes a field optional). Inference models must be
non-empty: an optional model needs a non-empty default; otherwise set
`required: true` or omit both `default` and `required`. Invalid optional
model definitions are rejected by the installer and catalog generator.
The Secret must be mounted on
the VM: `inference.secretName` or `additionalProviderSecrets` in the
openshell-saw values, which `saw-users` sets from the catalog.

### `inference:` on a sandbox

```yaml
sandboxes:
  - name: openclaw
    type: openclaw
    providers: [internal-llm, github]
    inference:
      providerRef: internal-llm       # the provider whose credential the agent uses
      protocol: openai                # optional: openai | anthropic; implied by
                                      # the provider's type when that is a known one
      baseUrl:                        # optional; the endpoint
        secretKeyRef: {name: inference, key: url}
      model:
        secretKeyRef: {name: inference, key: model}
      timeoutSeconds: "300"           # optional
```

- `providerRef` names one of the sandbox's own providers; the installer never
  guesses the inference provider from the attachment order or a
  provider-level model.
- `protocol` is how the agent speaks (OpenAI chat completions or Anthropic
  Messages). The provider's type implies it for the built-in types
  (`nvidia`, `openai`, `codex` → `openai`; `anthropic`, `claude-code` →
  `anthropic`), so it is usually left out. A governed profile of your own
  for another host (`vllm-prod`, say) has no implied protocol: set
  `protocol: openai` there. The profile decides which hosts the key may
  reach; the protocol decides how the agent talks to them.
- Without `baseUrl`, the agent uses the provider type's own API (NVIDIA's
  for `nvidia`), else the protocol's official one (`api.openai.com`,
  `api.anthropic.com`). An official API (`openai`, `anthropic` providers) is
  onboarded natively in OpenClaw; any other endpoint as a custom one. A
  `baseUrl` is validated (http(s), no localhost, no credentials, query or
  fragment) and never echoed.
- NemoClaw sandboxes get the model as `NEMOCLAW_MODEL`. The provider name
  NemoClaw expects is derived from the provider `type` (`nvidia` → `build`;
  others pass through); `nemoclawProvider` on a provider overrides it.
- Without an `inference:` block the older fields apply: the sandbox `model`,
  the provider's `model`/`modelSecretKey`/`baseUrlSecretKey`.

### `env:` on a sandbox

```yaml
    env:
      HF_HUB_OFFLINE: {value: "1"}                                 # literal
      TRANSFORMERS_CACHE: {value: /sandbox/.cache, title: HF cache}
```

The sandbox's ordinary environment, passed as `sandbox create --env` so every
process in the sandbox has it. Names follow OpenShell's rule
(`[A-Za-z_][A-Za-z0-9_]*`, `OPENSHELL_*` reserved); values are literals,
one line of at most 8 KiB.

- **Literals only, never credentials.** `--env` puts the value in the
  create call's argv and every process in the sandbox can read it, so a
  `secretKeyRef` is refused here: a value from a Secret belongs on a
  provider, whose profile the gateway injects at the proxy (the sandbox
  only ever holds a placeholder). A name that is a provider credential
  variable, or any `env_vars` name of an attached provider's profile
  (`GITHUB_TOKEN`, `GH_TOKEN`, ...), is refused too -- for an existing
  sandbox as well (the check runs before anything on the gateway changes).
  Inference settings (`*_BASE_URL`, `MODEL`) belong in `inference:`.
- **Changing the env recreates the sandbox.** OpenShell fixes a sandbox's
  environment at `sandbox create` (no update; `exec --env` is per command),
  so the installer keeps the env's digest in the sandbox's
  `saw.redhat.com/env` label and, when the profile's env differs
  (a changed, added or removed variable), recreates it, carrying `/sandbox`
  over. Open sessions end; files outside `/sandbox` are not kept. Inference
  changes need no recreation: the agent is onboarded again.
  Recreating a sandbox to correct its trusted mounts uses the same archive
  and recovery path. If the running sandbox's identity labels cannot be
  read, the apply fails before attempting recreation.

  The files are never put at risk: `/sandbox` is archived and checksummed
  in the sandbox, downloaded to `<state dir>/sandbox-archives/` and
  verified; if any of that fails the apply fails and the sandbox is left as
  it was. Only the installer's own mounts are left out of the archive, each
  by its exact path (`harness/`, `.saw/trusted/`, `.saw/audit/`), never by
  name, so a user's `project/harness/` is kept. Only then is the pending
  restore recorded (`<state dir>/sandbox-migrations.json`, with the env
  labels of the sandbox it came from and of its replacement) and the
  sandbox deleted. After the new sandbox is created the archive is
  uploaded, verified, unpacked and compared against the archive
  (`tar -df`); a failure fails the apply and the record stays, so the next
  apply finishes the restore. After restoring, the installer reapplies the
  current generic sandbox setup files and runs its `before` scripts before
  completing migration. This prevents archived setup output from replacing
  configuration for the current inference endpoint or model. These scripts
  may run again if setup fails, so they must tolerate retries. `after` scripts
  do not run again during migration. A verified restore writes an archive
  SHA-256 stamp inside the replacement before returning. If the installer stops
  before clearing its migration record, the next apply sees the stamp and
  keeps any user edits made since the restore. Every `sandbox create` stamps a random
  `saw.redhat.com/instance` label, and the record names the original's and
  the replacement's instance: the restore goes only into the sandbox with
  the replacement's instance, never by env (a desired env can be rolled
  back, which would make an empty replacement look like the original). If
  the original is still running on the next apply (the delete failed, or
  the installer stopped before it), it may hold newer work than the
  archive, so it is archived again (the old archive replaced only once the
  new one verified) and the delete retried; nothing is ever restored over
  it. Identity is decided strictly, from the two strong signals only: the
  instance label this installer stamps at create and the gateway's own id
  when the CLI prints one. Every signal known on both sides is compared
  and any that differs is a veto (matching instance labels never hide a
  conflicting gateway id); a match needs an agreeing strong signal. An env
  label never establishes identity. A running sandbox that is neither the
  original nor the replacement, or whose labels cannot be read while a
  restore is pending, fails the apply (the error names the archive and the
  record); the installer never guesses with a user's files, and never
  reports success while a restore is pending. A sandbox from before the
  instance label, on a CLI that prints no id, therefore cannot be
  recovered automatically after a failed delete: the apply says so and
  what to do. A pending recreation's replacement is created with the env
  the profile wants now and restored once; there is no intermediate
  sandbox, and a successful apply always ends with the current env. A
  sandbox that reports an error is given time to recover before any of
  this is decided, so a recovering replacement still gets its restore. The
  record and the archive are removed in exactly one place: after the
  restored files verify.
- **`inference.timeoutSeconds`** is OpenClaw's per-provider HTTP request
  timeout (`models.providers.<provider type>.timeoutSeconds`); it is unset
  again when the field is removed (OpenClaw's onboarding keeps an existing
  provider's settings). NemoClaw's own onboarding has no such setting; the
  OpenClaw gateway it runs gets it.

### Credentials by name

A provider normally has one credential (`credentialSecretKey`). A type whose
profile declares several lists them by the profile's credential name:

```yaml
- name: tk
  type: twokey
  credentialSecret: twokey
  credentials:
    api_key:    {secretKey: key}                   # the profile's credentials[].name
    app_secret: {secretKey: secret, title: App secret}
```

Each is read from the same Secret and passed as its own `--credential ENV`,
`ENV` being the env var that credential declares in the profile. Names are
checked against the profile before anything changes; reordering a profile's
credentials cannot change which Secret key is used. Values never appear in
argv or logs. Every credential is a (secret) field of the RHDH form.

### Credential environment variable

The env var the installer passes a provider's credential through is read from
the provider's **profile** (`credentials[0].env_vars[0]` of the profile the
gateway's catalog serves for the type), falling back to a built-in default for
a built-in OpenShell type the catalog does not serve. So a profile-backed type
such as `github`, `slack` or `gmail` can be used as a BOM provider without an
installer change. A profile lists `env_vars` as a list so the gateway can expose the same
credential under several names inside the sandbox (for example `GITHUB_TOKEN`
and `GH_TOKEN`); the installer passes the value through the first, and the
gateway exposes all of them.

Profiles are defined only in the `governance-policy` chart: its shipped
`profiles/*.yaml` and the deployment's own `deploymentProfiles`. Load-time
validation lets any keyed type through (it must be a DNS label, and the
provider must be named after it), and `adopt_governed_profiles` resolves every
keyed provider against the gateway's live catalog before any provider is
created: the served profile becomes the profile doc, so the credential env var
and the named credentials come from it. A type that is neither built in nor
served fails the apply, naming `deploymentProfiles`; nothing is created. A
sandbox `inference:` on a deployment profile's provider must state `protocol`.
`apply --dry-run` makes the same catalog check, so it opens the same temporary
admin session as an apply and registers the `saw-installer` gateway entry in
that session's config home (nothing else is written).

## Moving to a new OpenShell release series (0.0.x -> 0.1.x)

OpenShell 0.1.0 cannot upgrade 0.0.x state in place. When `install` replaces
the gateway with one from a different release series (compared on
major.minor), it first records the pending reset in `installed.json` (so a
run that dies half way still resets on the retry), then:

1. stops `openshell-gateway.service`;
2. removes every OpenShell sandbox container (`label=openshell.ai/sandbox-name`);
3. moves `~/.local/state/openshell/gateway` (the SQLite database) aside to
   `gateway.<old version>.<epoch>`.

The gateway then starts empty and `apply` recreates workspaces, providers and
sandboxes from the SAW-BOM. TLS material (`~/.local/state/openshell/tls`) is
kept. **Data in `/sandbox` does not carry over:** each sandbox's `/sandbox` is
the podman volume `openshell-sandbox-<sandbox id>-workspace`, and recreated
sandboxes get new ids and new, empty volumes. The old volumes are kept and the
install log lists them, so data can be copied over by hand. Everything that talks to the gateway must be the
same release: users need the 0.1.x `openshell` CLI, and the governance
interceptor image must be built from the same tag
(`image-builder-charts/helm/governance-interceptor-image`).

0.1.x also changes what the chart writes: `gateway.toml` is schema version 2
(`[openshell] version = 2`, `compute_driver`, driver settings under
`[openshell.drivers.podman]`), `OPENSHELL_DRIVERS` became
`OPENSHELL_COMPUTE_DRIVER`, the BOM gains `spec.openshell.sandbox` (the
sandbox runtime image, image only), provider profiles must list `binaries`,
and agents call their provider's own endpoint instead of
`https://inference.local`.

## Credential mode status

Both install and apply status include `credentialMode: {configured, booted,
applied}`. Applied changes only after a successful apply and all pending sandbox
restores finish. Proxy status also includes `credentialProxy: {url,
caFingerprint}`; direct status omits that field. Optional `rotationRequired`
lists exposed Secret/key names until the operator rotates keys and increases
`credentialProxy.keyGeneration`. `/var/lib/saw/credential-mode.json` is
root-owned and never stores credential values.

### VM setup migration on upgrade

The setup digest version forces one recreation of existing generic VM
sandboxes with setup on the first apply after this upgrade. The installer
preserves `/sandbox`, but open sessions end. Startup setup must finish before
restore starts. A completion marker outside `/sandbox` prevents startup and
restore from writing the same files at the same time. Startup wait and replay
each have a 900-second limit. Failure keeps the archive and migration record.

After restore, current setup files and `before` scripts run against `/sandbox`.
Thus `before` scripts run both at startup and after a successful restore, and
can run again on retry. They must tolerate repeated execution. Migration does
not rerun `after` scripts.
