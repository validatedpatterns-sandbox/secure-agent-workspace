# Supervisor-only CDH resolver, adapted from Hadar's bb3ce736 branch.
# Build from the repository root; no provider resolution is added to core or
# the ordinary workload runtime. The default installation never selects it.
ARG BASE_IMAGE=quay.io/opendatahub/odh-openshell-supervisor@sha256:c2c8e9d3d19a1612074df0f637078064cff45b92d35c74b116a72fb503b3c1bc

FROM registry.access.redhat.com/ubi9/ubi:9.8@sha256:25a147defd01e19674714f55d17538c8dbe55d8c305fa157ecc3f9c8977b05b6 AS builder
ARG OPENSHELL_URI=https://github.com/opendatahub-io/openshell.git
ARG OPENSHELL_COMMIT=c2775b8df05619cdd57cb354ea8cd829ec79ee40
ARG OPENSHELL_VERSION=0.1.10-rhaiv.0
ARG RUST_VERSION=1.95.0
RUN dnf install -y --nodocs --setopt=install_weak_deps=0 \
        gcc gcc-c++ make cmake openssl-devel git-core xz binutils \
    && dnf clean all
COPY openshell-confidential-carry/install-rust.sh /tmp/install-rust.sh
RUN sh /tmp/install-rust.sh "${RUST_VERSION}" && rm /tmp/install-rust.sh
ENV PATH=/root/.cargo/bin:${PATH} CARGO_REGISTRIES_CRATES_IO_PROTOCOL=sparse
WORKDIR /build
RUN git init -q . \
    && git remote add origin "${OPENSHELL_URI}" \
    && git fetch -q --depth 1 origin "${OPENSHELL_COMMIT}" \
    && git checkout -q --detach FETCH_HEAD
COPY openshell-confidential-carry/native-supervisor.patch /tmp/native-supervisor.patch
COPY openshell-confidential-carry/native-credentials.rs /tmp/native-credentials.rs
RUN git apply --check /tmp/native-supervisor.patch \
    && git apply /tmp/native-supervisor.patch \
    && cp /tmp/native-credentials.rs crates/openshell-supervisor/src/confidential_credentials.rs \
    && rm -rf .git
RUN set -eu; \
    RUST_TARGET="$(uname -m)-unknown-linux-gnu"; \
    export OPENSHELL_GIT_VERSION="${OPENSHELL_VERSION#v}"; \
    cargo build --locked --release --target "${RUST_TARGET}" \
        --package openshell-supervisor --bin openshell-supervisor \
        --no-default-features --features defaults-without-telemetry; \
    install -D -m 0555 "target/${RUST_TARGET}/release/openshell-supervisor" /out/openshell-supervisor; \
    readelf -l /out/openshell-supervisor | grep -q 'Requesting program interpreter' \
        || { echo "openshell-supervisor must be dynamically linked against glibc" >&2; exit 1; }; \
    grep -qa 'AttestationConfigurationRejected' /out/openshell-supervisor \
        || { echo "openshell-supervisor is missing the confidential supervisor module" >&2; exit 1; }

FROM ${BASE_IMAGE}
ARG SAW_SOURCE_REVISION=unknown
COPY --from=builder --chmod=0555 /out/openshell-supervisor /openshell-supervisor
LABEL org.opencontainers.image.revision="${SAW_SOURCE_REVISION}" \
      io.openshell.saw.carry="supervisor-cdh" \
      io.openshell.saw.carry.base="odh-openshell-supervisor v0.1.10-rhaiv.0" \
      io.openshell.saw.carry.source="opendatahub-io/openshell c2775b8df05619cdd57cb354ea8cd829ec79ee40"
