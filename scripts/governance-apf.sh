#!/usr/bin/env bash
# Stage APF beside a running quickstart workspace. Enable it on the VM only
# after this command succeeds.
set -euo pipefail

workspace="${OPENSHELL_SAW_NAME:?OPENSHELL_SAW_NAME is required}"
ns="saw-${workspace}"
inputs="${APF_INPUT_DIR:-$HOME/.apf-keys/${workspace}}"
revision="${APF_RUNTIME_REVISION:-1}"
repo_dir="$(cd "$(dirname "$0")/.." && pwd)"
chart="${repo_dir}/charts/governance-interceptor"
cd "$repo_dir"

uv run --locked python scripts/apf-bundle.py verify
uv run --locked python scripts/apf-workspace-inputs.py "$workspace" "$inputs"
dir="$(mktemp -d)"
trap 'rm -rf -- "$dir"' EXIT

render_args=(--namespace "$ns" --set engine=apf --set-string "apf.workspace=$workspace"
  --set-string "apf.runtimeRevision=$revision" --set apf.externalSecrets.enabled=false)
helm template saw-apf-inputs "$chart" "${render_args[@]}" \
  --show-only templates/apf-application.yaml > "$dir/application.yaml"
ref="$(uv run --locked python - "$dir/application.yaml" "$dir/values.yaml" <<'PYTHON'
from pathlib import Path
import sys
import yaml

source = yaml.safe_load(Path(sys.argv[1]).read_text())["spec"]["source"]
Path(sys.argv[2]).write_text(yaml.safe_dump(source["helm"]["valuesObject"]))
print(f'{source["repoURL"]}@{source["targetRevision"]}')
PYTHON
)"
helm pull "$ref" --destination "$dir"

apply_input() {
  local name="$1"
  shift
  oc -n "$ns" create secret generic "$name" "$@" --dry-run=client -o json |
    oc -n "$ns" apply --server-side --field-manager=saw-apf-quickstart -f - -o name
}
apply_input saw-apf-runtime --from-file="document-signing.seed=$inputs/document_signing_seed" \
  --from-file="token=$inputs/token"
for listener in admission egress; do
  apply_input "saw-apf-$listener" --from-file="tls.crt=$inputs/${listener}_cert" \
    --from-file="tls.key=$inputs/${listener}_key" --from-file="trust.toml=$inputs/${listener}_trust"
done

helm upgrade --install saw-apf-inputs "$chart" "${render_args[@]}" \
  --set apf.application.enabled=false
packages=("$dir"/*.tgz)
if [[ ${#packages[@]} != 1 || ! -f "${packages[0]}" ]]; then
  printf '%s\n' 'Expected one APF chart from the pinned OCI manifest.' >&2
  exit 1
fi
helm upgrade --install saw-apf "${packages[0]}" --namespace "$ns" -f "$dir/values.yaml"
oc -n "$ns" rollout status deployment/saw-apf --timeout=300s
printf 'APF is ready for %s. Enable GOVERNANCE_ENGINE=apf for this VM and restart it.\n' "$workspace"
