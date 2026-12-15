# Reviewed confidential-supervisor placement for the Kubernetes gateway.
# Build on UBI 9 to retain runtime glibc compatibility without a private builder.
# Build from the repository root; no registry credentials are needed for the builder.
ARG BASE_IMAGE=quay.io/opendatahub/odh-openshell-gateway@sha256:e4b89770ef55238cc45d9880614eda64b8ab9a76be5e6c81c63a350889eb0717

FROM registry.access.redhat.com/ubi9/ubi:9.8@sha256:25a147defd01e19674714f55d17538c8dbe55d8c305fa157ecc3f9c8977b05b6 AS builder
ARG OPENSHELL_URI=https://github.com/opendatahub-io/openshell.git
ARG OPENSHELL_COMMIT=c2775b8df05619cdd57cb354ea8cd829ec79ee40
ARG OPENSHELL_VERSION=0.1.10-rhaiv.0
ARG RUST_VERSION=1.95.0
RUN dnf install -y --nodocs --setopt=install_weak_deps=0 \
        gcc-toolset-15-gcc-c++ make cmake openssl-devel git-core xz binutils clang-devel \
    && dnf clean all
COPY openshell-confidential-carry/install-rust.sh /tmp/install-rust.sh
RUN sh /tmp/install-rust.sh "${RUST_VERSION}" && rm /tmp/install-rust.sh
ENV PATH=/root/.cargo/bin:/opt/rh/gcc-toolset-15/root/usr/bin:${PATH} \
    LD_LIBRARY_PATH=/opt/rh/gcc-toolset-15/root/usr/lib64:/opt/rh/gcc-toolset-15/root/usr/lib \
    CARGO_REGISTRIES_CRATES_IO_PROTOCOL=sparse
WORKDIR /build
RUN git init -q . \
    && git remote add origin "${OPENSHELL_URI}" \
    && git fetch -q --depth 1 origin "${OPENSHELL_COMMIT}" \
    && git checkout -q --detach FETCH_HEAD
COPY openshell-confidential-carry/kubernetes-driver.patch /tmp/kubernetes-driver.patch
RUN git apply --check /tmp/kubernetes-driver.patch \
    && git apply /tmp/kubernetes-driver.patch \
    && rm -rf .git
RUN set -eu; \
    export OPENSHELL_GIT_VERSION="${OPENSHELL_VERSION}"; \
    cargo build --locked --release --package openshell-gateway --bin openshell-gateway \
        --no-default-features --features compute-driver-kubernetes,vendored-z3; \
    install -D -m 0555 target/release/openshell-gateway /out/openshell-gateway; \
    grep -qa 'confidential supervisor is not approved' /out/openshell-gateway \
        || { echo "gateway is missing confidential supervisor placement" >&2; exit 1; }

FROM ${BASE_IMAGE}
ARG SAW_SOURCE_REVISION=unknown
COPY --from=builder --chmod=0555 /out/openshell-gateway /usr/local/bin/openshell-gateway
RUN /usr/local/bin/openshell-gateway --version
LABEL org.opencontainers.image.revision="${SAW_SOURCE_REVISION}" \
      io.openshell.saw.carry="confidential-driver" \
      io.openshell.saw.carry.base="odh-openshell-gateway v0.1.10-rhaiv.0" \
      io.openshell.saw.carry.source="opendatahub-io/openshell c2775b8df05619cdd57cb354ea8cd829ec79ee40"
