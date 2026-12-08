#!/usr/bin/env bash
# Compatibility entry point. Explicit TLS and policy inputs are mandatory.
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)"
exec python3 "${root}/scripts/confidential-initdata.py" --hardware azure-peerpods "$@"
