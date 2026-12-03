# SAW Make command inventory

November 30 sync follow-up, reviewed December 3, 2026. This inventory covers the cleanup worktree based on `8a9f9e21`. Run commands from the repository root as `make <target>`.

| Current interface | Verified count |
|---|---:|
| User-facing commands in `make help` | 109 |
| Internal prerequisites outside help | 8 |
| Distinct active project targets | **117** |
| Previously deprecated aliases already removed | **27** |

Of the 117 active targets, **110** have a Keep recommendation, **5** have a proposed Merge, **1** has a proposed Remove after notice, and **1** is already Deprecated. The deprecated target remains in help and still works. The five proposed merges cover four branded UI commands and one private preflight rule. All six proposed changes are still active in this snapshot. The earlier cleanup already removed the 27 aliases, shared OIDC claim decoding and lifecycle queries, and unified the gateway build recipe.

**External use is unknown for every entry.** The evidence is limited to this checkout. A documented command, CI invocation or shared prerequisite establishes a repository use. Absence of a checked-in caller cannot establish that downstream runbooks, shell scripts or image pullers have migrated.

## Decisions from the sync

| Candidate | Recommendation and compatibility impact |
|---|---|
| OIDC helpers | **Keep the public commands and stop at the shared decoder for this cleanup.** Make and the Python CLI already read identity claims through the same standard-library module. The shell path also supports direct `refresh` and `token` actions, Keycloak namespace/realm discovery, and state-checked browser callbacks. Make logout attempts remote revocation and local gateway credential cleanup even if one fails. Replacing it with the Python login module would require explicit parity for those behaviors, cache format, CA trust and exit codes, plus a way to run from a checkout without installing the CLI. Keep the VM issuer-CA preflight separate from workstation login. [Claim reader](../cli/src/openshell_saw/token_claims.py) · [Shell OIDC actions](../scripts/oidc-login.sh) · [Python OIDC](../cli/src/openshell_saw/oidc.py) · [Logout contract tests](../tests/scripts/test_make_interface.py) |
| SAW list and delete | **Keep both scripts and their separate CLI contracts.** Make list joins Helm releases and labelled VMs, including Pattern-only VMs. CLI list starts from Helm releases, includes legacy chart names and accepts a namespace filter. CLI delete confirms a Helm uninstall and keeps the namespace. Make VM delete schedules the named VM/disk for deletion, removes the release if present, then checks the namespace ownership label. Container/Kata delete checks the installation identity before uninstalling its release. Sharing lookup functions preserves these differences. A common destructive entry point would change the scope of deletion for existing callers. [Shared reads](../scripts/lib/saw-cluster.sh) · [Make list](../scripts/saw-list.sh) · [VM delete](../scripts/saw-delete.sh) · [Container delete](../scripts/container-workspace.py) · [CLI commands](../cli/src/openshell_saw/cli.py) · [CLI inventory](../cli/src/openshell_saw/helm.py) |
| Stale operators | **Retire the misleading Make name after a deprecation notice and keep the diagnostic script.** The script lists CRD names matching virtualization components. It neither proves they are stale nor deletes them. The deployment guide documents the name. No in-tree automation calls it. Migrate diagnostic callers to `scripts/inspect-stale-operators.sh`. Directing them to `make uninstall` would turn a read into a destructive operation. [Diagnostic](../scripts/inspect-stale-operators.sh) · [Deployment guide](deployment-guide.md#make-target-reference) |
| Docker compatibility disk | **Deprecated in this worktree.** Both Docker build spellings warn and still produce the separate amd64 `openshell-gateway-docker` disk. CI continues publishing its tags directly for existing consumers. For SAW VMs use `openshell-gateway` or build it with `make gateway-build-podman`. Both Podman architectures still publish by digest through the shared Docker Buildx action. Downstream compatibility users are unknown and no removal date has been set. [CI matrix](../.github/workflows/build-openshell-gateway.yml#L37) · [VM chart guard](../charts/openshell-saw/templates/virtualmachine.yaml#L3) · [Image guide](container-images.md) |
| Sandbox and notebook builds | **Keep both.** The sandbox build consumes a freshly built discovery digest. The notebook helper adapts a BOM-pinned image for OpenShift namespace UIDs and prints site values for container/Kata deployment. Substituting either output would break the other workflow. [Pattern E2E build list](../scripts/ci/pattern_e2e.py#L994) · [Notebook helper](../scripts/container-notebook-image.sh) · [Kata guide](kata-workspaces.md) |
| TUI and GUI spellings | **Merge the two branded TUI names into `saw-tui` and the two branded GUI names into `saw-gui`.** The scripts already select by sandbox/workspace. Both TUI modes run the same command, and both GUI recipes run the same script. First move the recipes onto the canonical names to avoid recursive forwarding. Update the examples and keep forwarders for a deprecation period with the same checks, arguments and exit status. [TUI](../scripts/saw-tui.sh) · [GUI](../scripts/saw-gui.sh) · [Current examples](bom-architecture.md#make-targets) |

## Active commands and internal rules

**Keep** retains the name and behavior. **Merge** gives the proposed destination and any compatibility step. **Remove** identifies a proposed retirement and its replacement. **Deprecated** marks a current, working compatibility command that warns on invocation. Each rule link points to its definition in this checkout. The root imports the framework and quickstart files and adds prerequisites to two framework targets. [Root Makefile](../Makefile) · [Framework targets](../Makefile-common) · [SAW targets](../Makefile-quickstart)

### Pattern framework and cluster preparation

| Make target | Decision | Rationale and migration impact | Evidence |
|---|---|---|---|
| `help` | Keep | Default goal. Prints the command index from the included Makefiles for operators and scripts. | [common](../Makefile-common#L7) · [README](../README.md) |
| `show` | Keep | Runs the framework’s preview playbook so an operator can inspect the install template before applying it. | [common](../Makefile-common#L13) |
| `install` | Keep | Framework entry point used by `./pattern.sh make install`. Already delegates to `pattern-install`, including SAW prerequisites. | [common](../Makefile-common#L24) · [runner](../scripts/test-deployment.sh#L440) |
| `pattern-install` | Keep | Owns the framework install playbook. The root adds `saw-init` and `prepare-gitops` to this rule. | [common](../Makefile-common#L27) · [root](../Makefile#L13) · [root](../Makefile#L20) |
| `operator-deploy` | Keep | Bootstraps GitOps before deploying the Pattern operator. Useful when secrets and the full pattern should be installed separately. | [common](../Makefile-common#L17) · [root](../Makefile#L20) |
| `operator-upgrade` | Keep | Uses the same framework operator playbook as `operator-deploy`, but only deploy has the root GitOps bootstrap prerequisite. Preserve the upgrade path for existing clusters. | [common](../Makefile-common#L20) |
| `load-secrets` | Keep | Runs the framework secret-loading playbook independently of a full install. | [common](../Makefile-common#L31) · [README](../README.md) |
| `validate-prereq` | Keep | Framework prerequisite playbook. SAW’s separate `prereqs-check` inspects workspace-specific tools, capacity and issuer trust. | [common](../Makefile-common#L36) |
| `validate-origin` | Keep | Checks Git origin availability through the framework. Cluster and schema checks do not cover this dependency. | [common](../Makefile-common#L40) |
| `validate-cluster` | Keep | Runs the framework’s cluster validation independently of Git origin and values checks. | [common](../Makefile-common#L44) |
| `validate-schema` | Keep | Validates pattern values against the framework schema before install. | [common](../Makefile-common#L48) |
| `argo-healthcheck` | Keep | Checks Argo application sync through the framework. Workspace status queries cover a different resource set. | [common](../Makefile-common#L52) · [runner](../scripts/test-deployment.sh#L441) |
| `prereqs-check` | Keep | Pattern preflight combines the shared prerequisite script and issuer-CA guidance. Keep this public name if its private rule is folded in. | [quickstart](../Makefile-quickstart#L134) · [guide](deployment-guide.md) |
| `quickstart-prereqs-check` | Keep | Already reuses the preflight script with `PREREQS_MODE=quickstart`. Checks CNV and RHBK for the manual path. | [quickstart](../Makefile-quickstart#L136) · [runner](../scripts/test-deployment.sh#L378) |
| `storage-class-check` | Keep | Resolves default storage for VM disks. `saw-init` depends on it and the operator can run it before install. | [quickstart](../Makefile-quickstart#L139) · [guide](storage-setup.md) |
| `saw-init` | Keep | Composes storage preparation with mode-aware cluster setup. The Pattern install uses it before GitOps applies workspace resources. | [quickstart](../Makefile-quickstart#L142) · [README](../README.md) |
| `ssh-key-generate` | Keep | Generates or recovers the public key while preserving the private key. A standalone recovery step used by the deployment runner. | [quickstart](../Makefile-quickstart#L148) · [runner](../scripts/test-deployment.sh#L380) |
| `check-oidc-ca` | Keep | Checks issuer trust from the workspace perspective and gives CA-bundle guidance before provisioning. Its exit statuses distinguish deployment paths. | [quickstart](../Makefile-quickstart#L145) · [guide](deployment-guide.md) |
| `kata-operator-check` | Keep | Checks OSC Subscription and CSV readiness before adding Kata users. Worker hardware readiness requires a separate check. | [quickstart](../Makefile-quickstart#L574) · [guide](kata-workspaces.md) |
| `kata-worker-check` | Keep | Checks firmware and KVM on selected local-Kata workers. An installed operator alone cannot establish host readiness. | [quickstart](../Makefile-quickstart#L736) · [guide](kata-workspaces.md) |

### Image builds, pins and harness artifacts

| Make target | Decision | Rationale and migration impact | Evidence |
|---|---|---|---|
| `sandbox-build` | Keep | Builds discovery first, validates its digest and uses it to build the NemoClaw sandbox for the selected architecture. Pattern E2E invokes it. | [quickstart](../Makefile-quickstart#L158) · [guide](arm64.md) |
| `container-notebook-image` | Keep | Adapts the pinned notebook image for namespace-assigned UIDs and emits digest-pinned site values. Neither the sandbox build nor the gateway disk supplies this output. | [quickstart](../Makefile-quickstart#L153) · [guide](container-images.md) |
| `cli-build` | Keep | Builds the NemoClaw CLI image in the cluster. The sandbox build produces a different image and Pattern E2E calls both. | [quickstart](../Makefile-quickstart#L192) · [guide](arm64.md) |
| `gateway-build` | Keep | Convenience selector with a validated `CONTAINER_RUNTIME` and Podman default. The Docker selector warns and builds the deprecated disk through the same recipe. | [quickstart](../Makefile-quickstart#L256) · [guide](architecture-alignment.md) |
| `gateway-build-podman` | Keep | Selects Podman regardless of the runtime default. Pattern E2E uses this spelling and `GATEWAY_GPU=true` selects a separate GPU disk. | [quickstart](../Makefile-quickstart#L229) · [quickstart](../Makefile-quickstart#L230) · [guide](arm64.md) |
| `gateway-build-docker` | Deprecated | Still builds its own amd64 disk and golden objects. Both this spelling and `make gateway-build CONTAINER_RUNTIME=docker` warn. Use `make gateway-build-podman` for SAW VMs. | [quickstart](../Makefile-quickstart#L228) · [quickstart](../Makefile-quickstart#L230) · [guide](container-images.md) |
| `governance-interceptor-build` | Keep | Builds the selected interceptor release and supports an explicit publish destination. Its recipe recreates the ImageStream. | [quickstart](../Makefile-quickstart#L204) |
| `governance-interceptor-build-local` | Keep | Forces an in-cluster tag even with publish settings in the environment and omits the ImageStream deletion. The ARM guide documents this fallback. | [quickstart](../Makefile-quickstart#L215) · [guide](arm64.md) |
| `credential-proxy-build` | Keep | Starts a binary OpenShift build from the local proxy sources and reports the ImageStream digest. | [quickstart](../Makefile-quickstart#L268) · [guide](deployment-guide.md) |
| `credential-proxy-image` | Keep | Builds the proxy with local Podman using the selected architecture, repository and tag. The cluster BuildConfig requires different access. | [quickstart](../Makefile-quickstart#L681) |
| `credential-proxy-pin` | Keep | Updates the chart pin from a published image, optionally for a specified commit. Maintainers need an explicit mutation step. | [quickstart](../Makefile-quickstart#L260) · [guide](container-images.md) |
| `credential-proxy-pin-check` | Keep | Validates the pin against the registry and sources without bumping it. Keep a check-only path for automation. | [quickstart](../Makefile-quickstart#L264) · [guide](container-images.md) |
| `images-mirror` | Keep | Copies prebuilt images to the internal registry. Consumers can deploy published images without building them locally. | [quickstart](../Makefile-quickstart#L277) · [runner](../scripts/test-deployment.sh#L381) |
| `harness-bundle-build` | Keep | Builds a selected harness bundle as a local OCI artifact. Publication remains an explicit second action. | [quickstart](../Makefile-quickstart#L452) · [guide](harness-bundles.md) |
| `harness-bundle-push` | Keep | Requires a destination repository, publishes the harness bundle and reports its reference for deployment. | [quickstart](../Makefile-quickstart#L455) · [guide](harness-bundles.md) |

### Pattern and quickstart teardown

| Make target | Decision | Rationale and migration impact | Evidence |
|---|---|---|---|
| `clean-stale-operators` | Remove | Proposed retirement of the Make spelling after notice. Use `scripts/inspect-stale-operators.sh` for the same read-only CRD list. Preserve the script. No in-tree automation invoking this target was found. | [quickstart](../Makefile-quickstart#L282) · [guide](deployment-guide.md) |
| `pre-uninstall` | Keep | Runs each operator cleanup script with `mark` to record ownership, drains GitOps writers and prepares resources before the framework uninstall. Order matters. | [quickstart](../Makefile-quickstart#L290) |
| `uninstall` | Keep | Coordinates pre-uninstall, framework removal or missing-Pattern handling, then OLM cleanup. This owns the actual pattern teardown. | [quickstart](../Makefile-quickstart#L300) · [runner](../scripts/test-deployment.sh#L178) |
| `pattern-uninstall` | Keep | Documented Pattern lifecycle spelling. Already delegates to `uninstall` and costs no separate implementation. | [quickstart](../Makefile-quickstart#L312) · [README](../README.md) |
| `sandbox-pre-delete` | Keep | Calls `saw-delete.sh pre-delete` to schedule one VM and disk for deletion. It is a prerequisite of `saw-delete` and skips VM work for container/Kata. | [quickstart](../Makefile-quickstart#L316) |
| `quickstart-delete` | Keep | Removes quickstart Keycloak and image releases. Individual SAWs are explicitly left for `make saw-delete`. | [quickstart](../Makefile-quickstart#L663) · [README](../README.md) |

### Identity and Keycloak

| Make target | Decision | Rationale and migration impact | Evidence |
|---|---|---|---|
| `keycloak-deploy` | Keep | Installs Keycloak or handles an existing instance and its realm. The deployment runner invokes it before login. | [quickstart](../Makefile-quickstart#L323) · [runner](../scripts/test-deployment.sh#L383) |
| `keycloak-delete` | Keep | Uninstalls the release and conditionally cleans the database resources based on the existing-Keycloak setting. | [quickstart](../Makefile-quickstart#L401) · [runner](../scripts/test-deployment.sh#L196) |
| `keycloak-check` | Keep | Tests realm discovery, PKCE, client and role configuration. Printing the issuer alone cannot verify login readiness. | [quickstart](../Makefile-quickstart#L379) · [runner](../scripts/test-deployment.sh#L384) |
| `keycloak-issuer` | Keep | Prints the selected realm URL via Keycloak host discovery. Scripts can consume the URL without a login. | [quickstart](../Makefile-quickstart#L382) |
| `keycloak-passwords` | Keep | Lists users with credentials stored in Keycloak Secrets through the administration script’s `show` action. | [quickstart](../Makefile-quickstart#L326) · [README](../README.md) |
| `keycloak-password` | Keep | Retrieves one user’s credential with clipboard/Secret guidance and explicit display. Preserves a narrower disclosure scope than listing users. | [quickstart](../Makefile-quickstart#L347) · [README](../README.md) |
| `keycloak-reset-password` | Keep | Rotates one user’s password and updates its Secret. Looking up the existing credential cannot recover the same outcome. | [quickstart](../Makefile-quickstart#L355) · [README](../README.md) |
| `keycloak-user-info` | Keep | Reports the account subject, enabled flag and email. The README uses it to obtain `ownerSubject`. | [quickstart](../Makefile-quickstart#L351) · [README](../README.md) |
| `keycloak-add-users` | Keep | Imports missing accounts from a users file and records passwords in a Secret. Suitable for reproducible bulk setup. | [quickstart](../Makefile-quickstart#L340) · [README](../README.md) |
| `keycloak-add-user` | Keep | Accepts one `KC_USER` and feeds the same add-users implementation via stdin. Preserves the account-only onboarding path. | [quickstart](../Makefile-quickstart#L343) · [guide](personal-assistant.md) |
| `keycloak-register` | Keep | Adds the account and registers web UI redirects for that user. Sharing the account step is reasonable if redirect waiting and failures still propagate. | [quickstart](../Makefile-quickstart#L368) |
| `keycloak-redirects` | Keep | Lists configured redirect URIs and missing routes through the redirect tool’s read-only mode. | [quickstart](../Makefile-quickstart#L373) |
| `keycloak-redirects-sync` | Keep | Reconciles redirects across workspaces, including removing obsolete entries. Used when automatic registration is disabled. | [quickstart](../Makefile-quickstart#L376) |
| `keycloak-harden` | Keep | Ensures users and applies realm security policy. Password rotation for one user is a different administrative operation. | [quickstart](../Makefile-quickstart#L329) · [README](../README.md) |
| `keycloak-session-max` | Keep | Applies the chart’s SSO session maximum to an existing realm independently of broader hardening. | [quickstart](../Makefile-quickstart#L333) · [README](../README.md) |
| `login` | Keep | Provisioning login uses browser or device flow and writes the local token cache. The deployment runner invokes it before SAW creation. | [quickstart](../Makefile-quickstart#L386) · [runner](../scripts/test-deployment.sh#L387) |
| `whoami` | Keep | Reads the provisioning token cache and reports identity and expiry. It can run without initiating another login. | [quickstart](../Makefile-quickstart#L390) · [runner](../scripts/test-deployment.sh#L388) |
| `logout` | Keep | Attempts both OIDC revocation and local gateway logout, including after first-stage failure. Preserve combined failure reporting. | [quickstart](../Makefile-quickstart#L393) · [README](../README.md) |

### Workspace lifecycle and user access

| Make target | Decision | Rationale and migration impact | Evidence |
|---|---|---|---|
| `saw-create` | Keep | Named entry point dispatches VM creation or container/Kata initialization and apply. Preserves mode-specific inputs and provisioning. | [quickstart](../Makefile-quickstart#L408) · [runner](../scripts/test-deployment.sh#L390) |
| `saw-preflight` | Keep | Runs container/Kata prerequisite checks without applying the workspace. Explicitly rejects VM mode. | [quickstart](../Makefile-quickstart#L415) |
| `saw-configure` | Keep | Registers and selects a gateway with its trust configuration. Keeps gateway credentials separate from provisioning login. | [quickstart](../Makefile-quickstart#L421) · [runner](../scripts/test-deployment.sh#L395) |
| `saw-list` | Keep | Joins Helm SAW releases and labelled gateway VMs across namespaces. Pattern-managed VMs appear even without a corresponding Helm release. | [quickstart](../Makefile-quickstart#L426) · [runner](../scripts/test-deployment.sh#L391) |
| `saw-logs` | Keep | Streams the selected VM’s installer console log and supports a one-shot read with `FOLLOW=false`. | [quickstart](../Makefile-quickstart#L429) · [runner](../scripts/test-deployment.sh#L398) |
| `saw-status` | Keep | Reads one VM’s installer status or delegates to container/Kata status. Cluster-wide `status` does not return the same view. | [quickstart](../Makefile-quickstart#L433) · [runner](../scripts/test-deployment.sh#L220) |
| `saw-vm-ssh` | Keep | Opens the named guest VM, with optional `CMD` for noninteractive use. Installer diagnostics need that host boundary. | [quickstart](../Makefile-quickstart#L441) · [runner](../scripts/test-deployment.sh#L396) |
| `saw-ssh` | Keep | Uses the configured gateway to open a shell inside the selected sandbox and workspace. | [quickstart](../Makefile-quickstart#L466) · [runner](../scripts/test-deployment.sh#L399) |
| `saw-restart` | Keep | Restarts one selected VM through guest poweroff so changed inputs apply. | [quickstart](../Makefile-quickstart#L459) · [README](../README.md) |
| `saw-restart-pending` | Keep | Lists VMs marked RestartRequired and restarts only with `CONFIRM=yes`. Preserves a read-only default for a multi-VM operation. | [quickstart](../Makefile-quickstart#L463) · [guide](apf.md) |
| `saw-delete` | Keep | Routes by deployment mode. VM teardown handles the named disk, release and ownership-labelled namespace. Container/Kata use their own deletion routine. | [quickstart](../Makefile-quickstart#L650) · [runner](../scripts/test-deployment.sh#L190) |
| `status` | Keep | Reports namespaces, releases, VMs, prepare jobs and builds across the cluster. Broader diagnostic than the workspace list. | [quickstart](../Makefile-quickstart#L670) · [guide](deployment-guide.md) |
| `saw-tui` | Keep | Use as the canonical TUI command. Today it delegates to `nemoclaw-tui`. Make it own the shared recipe before reversing any aliases. | [quickstart](../Makefile-quickstart#L479) · [runner](../scripts/test-deployment.sh#L400) |
| `nemoclaw-tui` | Merge | Use `make saw-tui` with the same name, sandbox and workspace. Both accepted modes execute OpenClaw TUI. Retain a forwarding name during migration. | [quickstart](../Makefile-quickstart#L473) · [README](../README.md) |
| `openclaw-tui` | Merge | Use `make saw-tui` with the same `SANDBOX_NAME` and `WORKSPACE`. The script uses the same case arm. Migrate notebook examples and keep a forwarding name. | [quickstart](../Makefile-quickstart#L476) · [README](../README.md) |
| `saw-gui` | Keep | Use as the canonical GUI command. Today it delegates to `nemoclaw-gui`. Move the shared recipe here before forwarding the branded names. | [quickstart](../Makefile-quickstart#L494) · [runner](../scripts/test-deployment.sh#L401) |
| `nemoclaw-gui` | Merge | Use `make saw-gui`. The current command already runs the same GUI script. Preserve gateway checks, workspace selection and port forwarding. | [quickstart](../Makefile-quickstart#L482) · [guide](bom-architecture.md) |
| `openclaw-gui` | Merge | Use `make saw-gui` with the existing sandbox, workspace and `GUI_PORT`. Both branded recipes call the same script. Migrate documented calls before retirement. | [quickstart](../Makefile-quickstart#L485) · [README](../README.md) |
| `sandbox-ui` | Keep | Lists advertised sandbox web UI routes without credentials. GUI commands instead open a selected user session. | [quickstart](../Makefile-quickstart#L488) · [README](../README.md) |
| `portal-vault-setup` | Keep | Manual way to apply the portal’s Vault policy and role. The imperative install job covers automated setup. | [quickstart](../Makefile-quickstart#L491) · [guide](rhdh-user-guide.md) |

### Governance

| Make target | Decision | Rationale and migration impact | Evidence |
|---|---|---|---|
| `governance-deploy` | Keep | Deploys the quickstart policy and interceptor into the shared namespace. Image compilation alone does not deploy them. | [quickstart](../Makefile-quickstart#L504) · [runner](../scripts/test-deployment.sh#L386) |
| `governance-delete` | Keep | Removes quickstart governance Helm releases without tearing down the rest of the installation. | [quickstart](../Makefile-quickstart#L507) · [runner](../scripts/test-deployment.sh#L193) |
| `governance-profile-list` | Keep | Reads local profiles or those of a named gateway. The same script serves both views. | [quickstart](../Makefile-quickstart#L510) · [guide](deployment-guide.md) |
| `governance-profile-add` | Keep | Restores a removed profile from Git history, pushes it and waits for the selected gateway to sync. The profile script also serves remove and create. | [quickstart](../Makefile-quickstart#L513) · [guide](deployment-guide.md) |
| `governance-profile-remove` | Keep | Removes the tracked profile YAML, commits and pushes the revocation, then waits for the named gateway to sync. Git history permits restoration. | [quickstart](../Makefile-quickstart#L516) · [guide](deployment-guide.md) |
| `governance-profile-create` | Keep | Commits and pushes a new profile definition from a supplied YAML file, then checks the named gateway. Restoring a previously tracked profile uses different inputs. | [quickstart](../Makefile-quickstart#L519) · [guide](deployment-guide.md) |
| `governance-demo` | Keep | Runs the interceptor demonstration for a named workspace. A separate entry lets users demonstrate policy after deployment. | [quickstart](../Makefile-quickstart#L522) · [guide](deployment-guide.md) |
| `apf-keys` | Keep | Creates signing material. Keep key generation separate from routine bundle rebuilds. | [quickstart](../Makefile-quickstart#L530) · [README](../README.md) |
| `apf-bundle` | Keep | Builds and signs the governance policy bundle using the selected seed. | [quickstart](../Makefile-quickstart#L533) · [README](../README.md) |
| `apf-bundle-check` | Keep | Checks freshness, hashes and signature on the committed bundle. Verification should run without regenerating it. | [quickstart](../Makefile-quickstart#L536) · [guide](apf.md) |
| `governance-apf` | Keep | Configures APF as the quickstart governance engine with its registry credentials. Bundle signing alone does not deploy it. | [quickstart](../Makefile-quickstart#L539) · [guide](apf.md) |

### Catalogs, tests and CI

| Make target | Decision | Rationale and migration impact | Evidence |
|---|---|---|---|
| `catalog` | Keep | Regenerates the portal form and profile catalogs from the BOM profiles. Maintainers need the write path. | [quickstart](../Makefile-quickstart#L554) · [CI](../.github/workflows/profile-catalog.yml#L119) |
| `catalog-check` | Keep | Runs the same generator in check mode to detect stale outputs without rewriting them. | [quickstart](../Makefile-quickstart#L557) · [guide](self-service-portal.md) |
| `git-hooks` | Keep | Opts the local clone into the repository’s catalog-generation hooks. CI validation does not configure a developer’s clone. | [quickstart](../Makefile-quickstart#L560) · [CI](../.github/workflows/profile-catalog.yml#L13) |
| `test` | Keep | Short public entry point for the local suite. Already delegates to `test-installer`. | [quickstart](../Makefile-quickstart#L546) · [README](../README.md) |
| `test-installer` | Keep | Runs the Python suites with selectable interpreter, paths and pytest arguments. The installer CI matrix calls it with different selections. | [quickstart](../Makefile-quickstart#L687) · [CI](../.github/workflows/installer-tests.yml#L87) |
| `test-tool-gate` | Keep | Checks Node and Python dependencies and runs the focused tool-action gate tests. Useful for this cross-runtime component. | [quickstart](../Makefile-quickstart#L697) · [guide](governance-interceptor.md) |
| `test-credential-proxy` | Keep | Runs Go vet and race-enabled tests for the proxy. Python tests do not run these checks. | [quickstart](../Makefile-quickstart#L678) · [guide](credential-isolation.md) |
| `test-credential-isolation` | Keep | Runs credential-isolation checks for a selected SAW with live or script-supported offline checks. Exercises the deployed boundary. | [quickstart](../Makefile-quickstart#L684) · [guide](credential-isolation.md) |
| `test-dependencies` | Keep | Produces the deployment validation report. The deployment-validation workflow calls this target. | [quickstart](../Makefile-quickstart#L570) · [CI](../.github/workflows/deployment-validation.yml#L37) |
| `test-deployment` | Keep | Drives the live quickstart and Pattern deployment runbook, including operator confirmations and access probes. | [quickstart](../Makefile-quickstart#L564) · [guide](deployment-guide.md) |
| `e2e-workspace` | Keep | Validates one named VM, container or Kata workspace end to end, including inference and audit. Does not require a fresh pattern install. | [quickstart](../Makefile-quickstart#L567) · [README](../README.md) |
| `test-harness-e2e` | Keep | Checks the harness bundle on a selected live SAW. Supports harness-specific arguments independently of full deployment validation. | [quickstart](../Makefile-quickstart#L643) |
| `test-pattern-e2e` | Keep | Orchestrates fresh-cluster E2E in one invocation with cleanup separate. Useful outside the split CI jobs. | [quickstart](../Makefile-quickstart#L577) |
| `test-pattern-e2e-install` | Keep | Runs the install phase of the shared E2E runner. CI preserves the deployment for its later live phase. | [quickstart](../Makefile-quickstart#L580) · [CI](../.github/workflows/pattern-e2e.yml#L129) |
| `test-pattern-e2e-live` | Keep | Runs live checks against the installed E2E environment without starting a fresh installation. Called by Pattern E2E CI. | [quickstart](../Makefile-quickstart#L583) · [CI](../.github/workflows/pattern-e2e.yml#L140) |
| `test-pattern-e2e-cleanup` | Keep | Runs `pattern_e2e.py cleanup` to reclaim a selected E2E run by recovery ID. Both the Pattern E2E and cleanup workflows invoke it. | [quickstart](../Makefile-quickstart#L586) · [CI](../.github/workflows/pattern-e2e-cleanup.yml#L76) |
| `lint` | Keep | Public aggregate runs static and command-interface checks. Both stages remain directly callable. | [quickstart](../Makefile-quickstart#L590) · [README](../README.md) |
| `lint-static` | Keep | Lints charts, checks rendered and source shell, and covers different credential modes. Installer CI invokes it independently. | [quickstart](../Makefile-quickstart#L595) · [CI](../.github/workflows/installer-tests.yml#L61) |
| `lint-interface` | Keep | Runs Make interface contract tests through the selectable installer test runner. Catches recipe and help regressions. | [quickstart](../Makefile-quickstart#L636) · [guide](testing.md) |

### Internal rules outside make help

| Make target | Decision | Rationale and migration impact | Evidence |
|---|---|---|---|
| `prepare-gitops` | Keep | Root prerequisite for `pattern-install` and `operator-deploy`. Runs the bootstrap playbook before the framework chooses its Argo namespace. | [root](../Makefile#L17) |
| `.check-saw-name` | Keep | Shared validation of the workspace name before named operations, including creation and deletion. | [quickstart](../Makefile-quickstart#L708) |
| `.check-deployment-mode` | Keep | Validates the VM/container/Kata selection before lifecycle dispatch. | [quickstart](../Makefile-quickstart#L656) |
| `.check-vm-deployment` | Keep | Depends on mode validation and stops VM-only operations in other modes. Used by logs, VM SSH and restarts. | [quickstart](../Makefile-quickstart#L660) |
| `.check-ssh-key` | Keep | Checks for the SSH public key before operations that need VM access and reports the recovery command. | [quickstart](../Makefile-quickstart#L711) |
| `.check-gateway-ca` | Keep | Checks the named gateway’s mTLS CA before sandbox SSH or interactive access. Directs callers to gateway configuration. | [quickstart](../Makefile-quickstart#L719) |
| `.check-image-repo` | Keep | Validates the publish destination before build recipes can mutate cluster resources or push images. | [quickstart](../Makefile-quickstart#L732) |
| `.check-prereqs` | Merge | Only `prereqs-check` depends on it. Move its two checks to that public recipe, preserving the issuer-warning exit behavior. A direct private-rule caller should use `make prereqs-check`. | [quickstart](../Makefile-quickstart#L726) |

## Retired aliases

These removals are already implemented. Replace the target token in existing `make` invocations with the name in the right column. The former aliases forwarded their Make variables to that target. The individual SAW and whole-quickstart teardown commands have different scopes. [Deployment migration table](deployment-guide.md#make-target-reference)

| Removed target | Run instead |
|---|---|
| `check-prereqs` | `make prereqs-check` |
| `generate-keys` | `make ssh-key-generate` |
| `build-nemoclaw` | `make sandbox-build` |
| `build-nemoclaw-cli` | `make cli-build` |
| `build-gateway-docker` | `make gateway-build-podman` for SAW VMs. Historical replacement `make gateway-build-docker` still builds the deprecated amd64 disk. |
| `build-gateway-podman` | `make gateway-build-podman` |
| `build-governance-interceptor` | `make governance-interceptor-build` |
| `build-governance-interceptor-local` | `make governance-interceptor-build-local` |
| `copy-images` | `make images-mirror` |
| `keycloak` | `make keycloak-deploy` |
| `delete-keycloak` | `make keycloak-delete` |
| `delete-all` | `make quickstart-delete` |
| `openshell-saw-create` | `make saw-create` |
| `openshell-saw-configure-gateway` | `make saw-configure` |
| `openshell-saw-list` | `make saw-list` |
| `openshell-saw-logs` | `make saw-logs` |
| `openshell-saw-status` | `make saw-status` |
| `openshell-saw-vm-ssh` | `make saw-vm-ssh` |
| `openshell-saw-restart` | `make saw-restart` |
| `openshell-saw-ssh` | `make saw-ssh` |
| `openshell-saw-tui` | `make saw-tui` |
| `openshell-saw-gui` | `make saw-gui` |
| `openshell-saw-delete` | `make saw-delete` |
| `governance-list-profiles` | `make governance-profile-list` |
| `governance-add-profile` | `make governance-profile-add` |
| `governance-remove-profile` | `make governance-profile-remove` |
| `governance-create-profile` | `make governance-profile-create` |

## Coverage check

Checked the working tree against `make -s help` and `make -rRnp help`. The latter prints GNU Make’s resolved database without running deployment recipes. Counted distinct explicit names in `Makefile`, `Makefile-common` and `Makefile-quickstart`, splitting the multi-target gateway rule and combining prerequisites from repeated definitions. The database also lists the three Makefile names and the special entries `.DEFAULT`, `.SUFFIXES` and `.PHONY`. These six entries are excluded.

- **109 public (including 1 deprecated) + 8 internal = 117 active.** The public set exactly matches the coloured target rows from help. Seven unlisted rules start with `.check-`. The eighth is `prepare-gitops`.
- **12 framework targets** come from `Makefile-common`. The root extends `pattern-install` and `operator-deploy` and defines `prepare-gitops`. Each logical target appears once above.
- **114 phony + 3 ordinary explicit targets = 117.** The ordinary targets are `catalog`, `catalog-check` and `git-hooks`. Counting only `.PHONY` would miss all three.
- **27 historical forwarding definitions** were read from `git show 8a9f9e21:Makefile-quickstart`. Every old name is absent from the current project rules and every replacement appears in help. The Make interface tests also check that invoking each removed name fails. [Contract test](../tests/scripts/test_make_interface.py#L162)
