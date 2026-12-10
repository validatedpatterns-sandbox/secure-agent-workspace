#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")"
revision=152c59d3178039e3fbb4a5595f9fff7216a6be92
module=github.com/validatedpatterns-sandbox/secure-agent-workspace/credential-proxy/internal/catalog/wire
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
export GOBIN="$tmp/bin"
export PATH="$GOBIN:$PATH"
go install google.golang.org/protobuf/cmd/protoc-gen-go@v1.36.10
go install google.golang.org/grpc/cmd/protoc-gen-go-grpc@v1.5.1
python3 -m venv "$tmp/venv"
"$tmp/venv/bin/python" -m pip -q install grpcio-tools==1.76.0
protos=()
go_options=()
grpc_options=()
while read -r checksum proto; do
  curl --fail --silent --show-error --location \
    "https://raw.githubusercontent.com/NVIDIA/OpenShell/$revision/proto/$proto" -o "$tmp/$proto"
  (cd "$tmp" && printf '%s  %s\n' "$checksum" "$proto" | sha256sum --check --status)
  protos+=("$proto")
  go_options+=("--go_opt=M$proto=$module")
  grpc_options+=("--go-grpc_opt=M$proto=$module")
done < openshell-protos.sha256
mkdir -p wire
grpc_include=$("$tmp/venv/bin/python" -c 'from pathlib import Path; import grpc_tools; print(Path(grpc_tools.__file__).parent / "_proto")')
"$tmp/venv/bin/python" -m grpc_tools.protoc -I "$tmp" -I "$grpc_include" \
  --go_out=wire --go_opt=paths=source_relative "${go_options[@]}" "${protos[@]}"
"$tmp/venv/bin/python" -m grpc_tools.protoc -I "$tmp" -I "$grpc_include" \
  --go-grpc_out=wire --go-grpc_opt=paths=source_relative "${grpc_options[@]}" gateway_interceptor.proto
