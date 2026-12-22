#!/usr/bin/env bash
# Ask the Kubernetes admission API to compile the rendered writer policy.
set -euo pipefail

context=${1:?Supply the Kubernetes context for the test}
cd "$(dirname "${BASH_SOURCE[0]}")/../.."

helm template saw-portal charts/openshell-rhdh \
    --show-only templates/workspace-writer.yaml \
    -f overrides/saw-container.yaml -f - <<'EOF' |
global:
  clusterDomain: example.test
  repoURL: https://example.test/secure-agent-workspace.git
  targetRevision: main
openshellWorkspace:
  apf:
    policyBundleSHA256: "2222222222222222222222222222222222222222222222222222222222222222"
portal:
  apfWorkspaces:
    alice:
      mode: kata
      profile: data-science
      caBundle: |
        -----BEGIN CERTIFICATE-----
        Y2VydA==
        -----END CERTIFICATE-----
EOF
  yq 'select(.kind == "ValidatingAdmissionPolicy" and .metadata.name == "saw-openshell-workspace-writer") |
      .metadata.name = "saw-openshell-workspace-writer-cel-check"' - |
  kubectl --context "$context" create --dry-run=server -f - -o name
