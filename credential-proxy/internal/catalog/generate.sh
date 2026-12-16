#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")"
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
export GOBIN="$tmp/bin"
export PATH="$GOBIN:$PATH"
go install google.golang.org/protobuf/cmd/protoc-gen-go@v1.36.10
go install google.golang.org/grpc/cmd/protoc-gen-go-grpc@v1.5.1
python3 -m venv "$tmp/venv"
"$tmp/venv/bin/python" -m pip -q install grpcio-tools==1.76.0
mkdir -p wire
grpc_include=$("$tmp/venv/bin/python" -c 'from pathlib import Path; import grpc_tools; print(Path(grpc_tools.__file__).parent / "_proto")')
"$tmp/venv/bin/python" -m grpc_tools.protoc -I . -I "$grpc_include" \
  --go_out=wire --go_opt=paths=source_relative \
  --go-grpc_out=wire --go-grpc_opt=paths=source_relative gateway_interceptor.proto

if [[ ${1:-} == --upstream-fixture ]]; then
  revision=152c59d3178039e3fbb4a5595f9fff7216a6be92
  while read -r checksum proto; do
    curl --fail --silent --show-error --location \
      "https://raw.githubusercontent.com/NVIDIA/OpenShell/$revision/proto/$proto" -o "$tmp/$proto"
    (cd "$tmp" && printf '%s  %s\n' "$checksum" "$proto" | sha256sum --check --status)
  done < openshell-protos.sha256
  "$tmp/venv/bin/python" -m grpc_tools.protoc -I "$tmp" -I "$grpc_include" \
    --encode=openshell.gateway_interceptor.v1.ProviderProfileSnapshot "$tmp/gateway_interceptor.proto" \
    < testdata/upstream-snapshot.textproto | base64 -w 76 > testdata/upstream-snapshot.base64
fi
