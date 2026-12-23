# saw-installer

A skeleton Helm installer for weekly SAW releases. It bundles the existing child
charts from this repository and preserves their exact top-level release names
and namespaces. The installer does **not** convert the generated per-user Argo
CD Applications to Helm; they remain Argo-owned and use the candidate Git SHA
through `global.targetRevision`.

## Package

From the repository root:

Release CI uses the packaging entry point:

```bash
python scripts/ci/package_installer.py \
  --inventory charts/saw-installer/release-inventory.json \
  --candidate-sha <exact-head-sha> \
  --workflow-run <github-run-id> \
  --workflow-attempt <github-run-attempt> \
  --artifact-id saw-installer-candidate
```

It runs the underlying Helm dependency build, lint, and package commands and writes `dist/saw-installer-candidate.json`.

For offline packaging, point Helm at an empty repository cache/config:

```bash
HELM_REPOSITORY_CONFIG=/dev/null HELM_REPOSITORY_CACHE=/tmp/helm-repo-cache \
  helm dependency build charts/saw-installer
```

`Chart.lock` is supported for these local `file://../<chart>` dependencies. The
lock pins dependency names, versions, and repository paths; it does not
cryptographically pin local chart content. Bump the child chart version when
its content changes so the release archive is reproducible.

## Install

Run `bash files/install.sh` from the extracted chart archive. Helm normalizes
packaged file modes to `0644`, so use `bash` even though the source file is
executable. The script installs the bundled child charts with their existing
release identities and namespaces; it does not install platform operators
or the generated per-user Applications.

See [`docs/saw-installer.md`](../../docs/saw-installer.md) for the complete
mode mapping, operator prerequisites, ownership table, and candidate metadata
contract.
