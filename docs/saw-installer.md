# Weekly SAW installer

This chart is the Helm installer used by weekly SAW releases. The weekly
workflow resolves image digests and opens the release PR; package CI builds the
archive and candidate metadata, and publication happens only after the merged
candidate passes release E2E. It is an **installer chart**, not
an Argo CD Application wrapper: it installs the top-level child charts as Helm
releases, while the generated per-user Applications remain owned by Argo CD.
The installer never changes those generated identities or their owner.

## Top-level ownership map

The installer creates one Helm release per top-level chart, using the exact
release name and namespace that already exist in `values-prod.yaml`.

| Chart | Helm release | Namespace | Notes |
| --- | --- | --- | --- |
| `openshell-keycloak` | `openshell-keycloak` | `saw-keycloak` | Keycloak, realm, OIDC clients, and registrar |
| `agent-sandbox` | `agent-sandbox` | `agent-sandbox-system` | Required for Container and Kata modes |
| `saw-users` | `saw-users` | `openshell-agents` | Generates Argo CD Applications per user |
| `openshell-rhdh` | `openshell-rhdh` | `rhdh` | Self-service portal and ApplicationSet |
| `saw-kata` | `saw-kata` | `openshift-sandboxed-containers-operator` | Kata runtime and node pool selection |
| `saw-telemetry` | `saw-telemetry` | `openshell-agents` | OCSF collector |
| `governance-policy` | `governance-policy` | `openshell-agents` | Policy and provider profiles |
| `governance-interceptor` | `governance-interceptor` | `openshell-agents` | Shared gRPC interceptor |

The installer does **not** own the generated per-user Applications. Those
continue to use their existing Argo CD identities:

- `saw-<user>-secrets`
- `saw-<user>-bom`
- `saw-<user>`
- `portal-ws-<user>`

The installer supplies the candidate Git SHA to these generated Applications
through `global.targetRevision`. It must be the exact 40-character SHA of the
candidate revision, never a floating branch or tag.

## Mode selection

The chart has three explicit mode flags:

| Mode | `modes.vm.enabled` | `modes.container.enabled` | `modes.kata.enabled` |
| --- | --- | --- | --- |
| VM | `true` | `false` | `false` |
| Container | `false` | `true` | `false` |
| Kata | `false` | `true` | `true` |

Container and Kata modes install the optional `agent-sandbox` dependency; Kata
mode also installs `saw-kata`. All modes install the common top-level charts
listed above. The mode flags are intentionally per-mode and do not add any
other feature switches. Explicit per-user modes can add the optional
infrastructure even when `MODE` itself does not select it; see the install
steps below.

## Operator-supplied prerequisites

The installer does not install, upgrade, or remove platform operators. Before
running it, the operator must supply a cluster that already has:

- OpenShift Virtualization, for VM workspaces.
- Red Hat build of Keycloak (RHBK).
- External Secrets Operator.
- Red Hat Developer Hub.
- OpenShift Pipelines.
- OpenShift sandboxed containers, for Kata workspaces.
- OpenShift Telemetry.
- Argo CD with the ApplicationSet controller.
- Any additional site-specific operators or CRDs required by your values.

The operator must also have permissions to create the namespaces and Helm
releases listed in the ownership table, plus the platform permissions required
by those charts. Create the RHDH portal namespace configured in Site Values,
which defaults to `saw-portal`. Site-specific credentials, Vault paths, DNS names, node
selectors, and user lists remain operator-supplied in `SITE_VALUES`.

## Package the installer

From the repository root, build dependencies, lint the chart, and package it:

The release packaging entry point is:

```bash
python scripts/ci/package_installer.py \
--inventory charts/saw-installer/release-inventory.json \
--candidate-sha "$(git rev-parse HEAD)" \
--workflow-run "${GITHUB_RUN_ID:?Set the package workflow run ID}" \
--workflow-attempt "${GITHUB_RUN_ATTEMPT:?Set the package workflow attempt}" \
--artifact-id "saw-installer-candidate-$GITHUB_RUN_ATTEMPT"
```

It runs `helm dependency build`, `helm lint`, and `helm package`, then sorts the tar entries and normalizes the tar and gzip timestamps. It verifies the bundled dependencies and writes the archive plus `dist/saw-installer-candidate.json`. Rebuilding the same chart inputs with the release toolchain produces the same archive bytes across workflow attempts.

`Chart.lock` works with these local `file://../<chart>` dependencies. It pins
the dependency names, versions, and repository paths, but it does not
cryptographically pin local chart content. Bump the child chart version when
the child chart changes so a release archive remains reproducible.

For an offline package, point Helm at an empty repository cache and config:

```bash
HELM_REPOSITORY_CONFIG=/dev/null HELM_REPOSITORY_CACHE=/tmp/helm-repo-cache \
helm dependency build charts/saw-installer
```

## Install from the extracted archive

After downloading and extracting a packaged release, run the installer with
`bash`; Helm normalizes packaged file modes to `0644`:

```bash
MODE=vm SITE_VALUES=/path/to/site-values.yaml \
GLOBAL_REPO_URL=https://github.com/example/secure-agent-workspace.git \
GLOBAL_TARGET_REVISION=0123456789abcdef0123456789abcdef01234567 \
bash files/install.sh
```

The script:

1. Validates that `MODE` is exactly `vm`, `container`, or `kata`.
2. Requires `SITE_VALUES` to be a readable values file.
3. Requires `GLOBAL_REPO_URL` and an exact `GLOBAL_TARGET_REVISION` Git SHA.
4. Uses only the child chart directories bundled in `charts/`.
5. Installs the selected top-level charts with the exact release names and
   namespaces from the ownership table.
6. Passes `global.repoURL` and `global.targetRevision` to every child chart.
7. Passes `MODE` as `defaults.openshellSaw.deployment.mode`. For `MODE=vm`,
   users without an explicit `values.deployment.mode` use VM. For
   `MODE=container` and `MODE=kata`, the `saw-users` chart requires every user
   to set `values.deployment.mode` explicitly; the install fails validation
   otherwise. A user's own `values.deployment.mode` wins over `MODE`.
8. Renders `saw-users` with the same values before installing anything and
   installs the infrastructure required by the union of `MODE` and every
   effective user mode. An explicit Container user therefore adds
   `agent-sandbox`, and an explicit Kata user adds `agent-sandbox` and
   `saw-kata`, even when `MODE=vm`. `MODE=kata` still installs the Kata
   infrastructure when every user explicitly selects VM.

The installer does not create generated per-user Applications; those are
created by the `saw-users` and `openshell-rhdh` charts through Argo CD.

## Weekly release automation

`weekly-release.yml` prepares the upstream-owned `release/weekly` branch and one PR into `main`. Package CI runs only for that upstream branch. The workflow runs manually while maintainers select the initial installer version and weekly UTC time. Non-dry runs require `RELEASE_PUSH_TOKEN`, a repository-scoped GitHub App or fine-grained token with permission to read publisher evidence, push the release branch, and create or update its PR. Dry runs can use the workflow's `GITHUB_TOKEN` when the bot token is unavailable.

Image resolution prefers successful push evidence from upstream `main`. If the
digest record is missing or its logs have expired, a successful manual publish
on upstream `main` at the exact required source SHA can supply it. Enable
`publish` when the image workflow offers that input. If `main` has advanced
past the required SHA, use a base with fresh publisher evidence for the
selected image inputs. The resolver checks the recorded digest in the registry.

Pattern E2E selects the successful package attempt and downloads its
attempt-qualified artifact by numeric ID. It verifies the archive checksum,
installs the archive, waits for workspace workloads, and checks the digests
used by the selected mode. CI requires the documented platform operators, an
Argo CD instance in `vp-gitops`, and a configured `vault-backend`
ClusterSecretStore with the two CI users' Keycloak and workspace credential
fixtures. Configure `CI_VERIFIED_MIRRORS` with a JSON object mapping original
image repositories to verified mirror repositories when the site rewrites
image references. The workload must use the same digest.

Qualification runs three times against the same package artifact: VM, then
Container, then Kata. Each passing run dispatches the next mode and carries
the completed modes' run, attempt, and artifact IDs. Only the Kata pass
dispatches publication, with all three result sets. The shared
`saw-pattern-e2e-cluster` concurrency group serializes the runs. A failed
execute job keeps its temporary source ref so re-running the failed jobs can
resume the chain. If the execute job passed but dispatching the next mode
failed, re-run the whole workflow: a report-only retry reuses the earlier
attempt's artifact and fails the run/attempt check. Ref deletion is
idempotent.

On merge, the `qualify` job in `SAW installer publication` starts qualification
of the PR package when its artifact is available, its tree matches the
accepted merge, and its commit remains in the accepted history. If the merge
changes the tree or drops the PR head from its history, or the package artifact
is missing or expired, `SAW installer requalification` packages the accepted
merge and starts the chain on the new archive. To retry that path, dispatch it
on the default branch with the merged weekly PR number.

To publish from retained passing results, dispatch `SAW installer publication`
with the PR number, candidate and merge SHAs, the package run, attempt, and
artifact, and an `e2e_results` JSON object with one entry per mode:

```json
{
  "vm": {"e2e_run": "123", "e2e_attempt": "1", "e2e_artifact": "pattern-e2e-results-1"},
  "container": {"e2e_run": "124", "e2e_attempt": "1", "e2e_artifact": "pattern-e2e-results-1"},
  "kata": {"e2e_run": "125", "e2e_attempt": "1", "e2e_artifact": "pattern-e2e-results-1"}
}
```

Publication checks that every mode has a successful E2E attempt for the same
candidate, package, and archive checksum before publishing the tested bytes to
`v<version>`. Repeated runs resume draft releases and check existing tags and
asset checksums.

## Candidate metadata contract

Package CI writes a sidecar JSON file next to the release archive. The schema
version is exactly `1`, and no extra fields are allowed.

The `images` array records only project-owned runtime images selected by this
release. It does not include operator-supplied credentials or site-specific
mirror choices.

See the [candidate metadata schema](../scripts/ci/schemas/saw-installer-candidate.schema.json) for field definitions and validation rules.

An example candidate document is:

```json
{
  "schemaVersion": 1,
  "installerVersion": "0.1.0",
  "baseGitSha": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
  "candidateGitSha": "0123456789abcdef0123456789abcdef01234567",
  "packageWorkflowRun": 123456,
  "packageWorkflowAttempt": 1,
  "artifactId": "saw-installer-candidate-1",
  "archiveSha256": "sha256:0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef",
  "images": [
    {
      "name": "governance-interceptor",
      "repository": "ghcr.io/validatedpatterns-sandbox/governance-interceptor",
      "digest": "sha256:0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"
    }
  ]
}
```

## Offline verification

The chart can be checked without network or cluster access. Build the local
dependencies, then lint the chart and render one fixture per mode. Because
`agent-sandbox` is cluster-wide, render Container and Kata fixtures with the
`agent-sandbox-system` namespace; this only checks dependency selection and
template syntax.

```bash
helm dependency build charts/saw-installer

helm lint charts/saw-installer --strict --namespace saw-keycloak \
--set modes.vm.enabled=true \
--set modes.container.enabled=false \
--set modes.kata.enabled=false \
--set-string global.repoURL=https://example.invalid/secure-agent-workspace.git \
--set-string global.targetRevision=0123456789abcdef0123456789abcdef01234567

helm template saw-vm charts/saw-installer --namespace saw-keycloak \
--set modes.vm.enabled=true \
--set modes.container.enabled=false \
--set modes.kata.enabled=false \
--set-string global.repoURL=https://example.invalid/secure-agent-workspace.git \
--set-string global.targetRevision=0123456789abcdef0123456789abcdef01234567

helm lint charts/saw-installer --strict --namespace agent-sandbox-system \
--set modes.vm.enabled=false \
--set modes.container.enabled=true \
--set modes.kata.enabled=false \
--set agent-sandbox.enabled=true \
--set-string global.repoURL=https://example.invalid/secure-agent-workspace.git \
--set-string global.targetRevision=0123456789abcdef0123456789abcdef01234567

helm template saw-container charts/saw-installer --namespace agent-sandbox-system \
--set modes.vm.enabled=false \
--set modes.container.enabled=true \
--set modes.kata.enabled=false \
--set agent-sandbox.enabled=true \
--set-string global.repoURL=https://example.invalid/secure-agent-workspace.git \
--set-string global.targetRevision=0123456789abcdef0123456789abcdef01234567

helm lint charts/saw-installer --strict --namespace agent-sandbox-system \
--set modes.vm.enabled=false \
--set modes.container.enabled=true \
--set modes.kata.enabled=true \
--set agent-sandbox.enabled=true \
--set saw-kata.enabled=true \
--set-string global.repoURL=https://example.invalid/secure-agent-workspace.git \
--set-string global.targetRevision=0123456789abcdef0123456789abcdef01234567

helm template saw-kata charts/saw-installer --namespace agent-sandbox-system \
--set modes.vm.enabled=false \
--set modes.container.enabled=true \
--set modes.kata.enabled=true \
--set agent-sandbox.enabled=true \
--set saw-kata.enabled=true \
--set-string global.repoURL=https://example.invalid/secure-agent-workspace.git \
--set-string global.targetRevision=0123456789abcdef0123456789abcdef01234567
```

For an exact release and namespace check, render each child chart separately
with the release name and namespace from the ownership table. That is the same
per-chart shape `files/install.sh` uses; a single umbrella render cannot
represent the installer's multiple Helm release namespaces.
