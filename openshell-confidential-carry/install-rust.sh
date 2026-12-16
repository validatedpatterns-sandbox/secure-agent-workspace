#!/bin/sh
# Archived official rustup release; verify against reviewed hashes before execution.
# https://rust-lang.github.io/rustup/installation/other.html
set -eu
[ "$#" -eq 1 ] || { echo "usage: install-rust.sh RUST_VERSION" >&2; exit 2; }
rustup_version=1.29.3
case "$(uname -m)" in
    x86_64)
        rust_target=x86_64-unknown-linux-gnu
        rustup_sha256=b1c8cb14e30889e7e2999e6b69e62d9e9b9ffc0f4df8180564d306d9680e6c55
        ;;
    aarch64)
        rust_target=aarch64-unknown-linux-gnu
        rustup_sha256=9f608c142e0e38a78957d0661ba1dfaf0b6fb37184cfaa4b9a0aa57af6184282
        ;;
    *) echo "unsupported Rust builder architecture" >&2; exit 1 ;;
esac
bootstrap_dir=$(mktemp -d)
trap 'rm -rf "$bootstrap_dir"' 0
trap 'exit 1' 1 2 15
curl --proto '=https' --tlsv1.2 --fail --silent --show-error --location \
    --output "$bootstrap_dir/rustup-init" \
    "https://static.rust-lang.org/rustup/archive/${rustup_version}/${rust_target}/rustup-init"
printf '%s  %s\n' "$rustup_sha256" "$bootstrap_dir/rustup-init" | sha256sum --check --status
chmod 0700 "$bootstrap_dir/rustup-init"
"$bootstrap_dir/rustup-init" -y --no-modify-path --profile minimal \
    --default-toolchain "$1" --default-host "$rust_target"
"${CARGO_HOME:-$HOME/.cargo}/bin/rustup" set auto-self-update disable
