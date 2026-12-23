# SAW installer

The weekly SAW installer bundles its top-level Helm charts. Generated per-user
Applications stay under Argo CD ownership and use the release revision passed
through `global.targetRevision`.

## Install

Confirm the platform prerequisites and verify the archive checksum against the
GitHub Release. From the extracted archive, set `MODE` to `vm`, `container`, or
`kata`, provide your site values, and use the exact Git SHA from the release
instructions.

```bash
MODE=vm SITE_VALUES=/path/to/site-values.yaml \
  GLOBAL_REPO_URL=https://github.com/validatedpatterns-sandbox/secure-agent-workspace.git \
  GLOBAL_TARGET_REVISION="${RELEASE_GIT_SHA:?Set the Git SHA from the release instructions}" \
  bash files/install.sh
```

The installer preserves the bundled charts' release names and namespaces. The
[installer guide](https://github.com/validatedpatterns-sandbox/secure-agent-workspace/blob/main/docs/saw-installer.md)
covers platform prerequisites, ownership, and the package contract.
