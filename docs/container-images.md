# Container images

Project CI publishes public images to `ghcr.io/<lowercase repository owner>/`.
The shipped defaults use the upstream project's public namespace,
`ghcr.io/validatedpatterns-sandbox`. Fork CI publishes under the fork owner;
consuming a fork requires overriding the Make and Helm image references.
These upstream deployment defaults are intentional: running CI in a fork does
not change the source of shipped images. Fork CI never publishes into the
upstream namespace. To test a fork's publications, set
`IMAGE_REPO=ghcr.io/<lowercase fork owner>` for mirror and build commands, and
override the gateway disk source, installer `bom.spec.nemoclaw.cliImage`,
interceptor `image`, and SAW-BOM profile image references listed below. Keep
those deployment overrides local when preparing changes for upstream.

| Image | CI tags | Consumers |
| --- | --- | --- |
| `openshell-gateway` | `latest`, `sha-<commit>` | Podman VM disk, `make images-mirror`, golden image import |
| `nemoclaw-cli` | `latest`, `sha-<commit>` | Installer BOM `spec.nemoclaw.cliImage` |
| `nemoclaw-sandbox` | `latest`, `sha-<commit>` | Data-science default and CUDA profiles |
| `governance-interceptor` | `latest`, `sha-<commit>`, OpenShell ref (currently `v0.1.10`) | Interceptor deployment and image builder |
| `saw-credential-proxy` | `latest`, `sha-<commit>` (multi-arch) | Chart default `credentialProxy.image` (digest pinned in `charts/openshell-saw/values.yaml`) |
| `saw-kubernetes-runtime` | `latest`, `sha-<commit>` (multi-arch) | Container reconciler, preparation/enrollment helpers, standalone projector and relay membership Job; operator site values pin the manifest digest. |
| `saw-harness-<bundle>` | Bundle version, `sha-<commit>` | Optional digest-pinned `harnessRef.image` |

`openshell-gateway`, `nemoclaw-cli`, `nemoclaw-sandbox`, `saw-credential-proxy`, `saw-kubernetes-runtime` and `governance-interceptor` tags are
multi-architecture indexes (`linux/amd64`, `linux/arm64`): each architecture
builds natively and pushes by digest, and the merge job joins the digests with
`.github/actions/merge-image`. `make images-mirror` on an arm64 cluster gets
the arm64 Podman disk ([arm64 guide](arm64.md)). The Podman disk uses the
shared Docker Buildx publishing action.
SAW VMs on both architectures require Podman.

The OpenShell 0.1.10 interceptor (with the SAW extension) is published and
pinned in `charts/governance-interceptor/values.yaml`.
The credential and guest-shutdown corrections in #162/#164 are merged.
Build provenance and validation are in the [release record](openshell-016-release.md).

Workspace-preservation and startup-recovery fixes are merged in #167/#168.
SAW deployments using OpenShell older than 0.1.6 must deploy fresh; see
[Existing deployments](openshell-016-release.md#existing-deployments).
Rollout results are recorded in
[#157](https://github.com/validatedpatterns-sandbox/secure-agent-workspace/issues/157).

Pull requests build without registry credentials or pushing. Publishing normally
uses `main`; explicit OpenClaw branch publishes use only the commit tag.
Every push verifies
the published commit tag with an empty Docker auth configuration (harness builds
check their signed digest): a private package
fails CI. CI adds the repository source label to associate its packages with the
repository. GHCR can create packages as private initially: a package administrator
must set each package's visibility to **Public** in its GitHub package settings,
including newly added harness bundles. Public pulls need no registry Secret.
Publishing uses `GITHUB_TOKEN` with `packages: write`.
The Kubernetes runtime recipe is `kubernetes-runtime/Containerfile`; it packages
the canonical BOM and temporary admin-session modules, the workspace projector,
and protobuf stubs generated from the pinned OpenShell source. Its build context
allowlist excludes unrelated repository and local files. The
[operator build procedure](#building-a-container-backend-candidate) below
publishes a candidate to an OpenShift internal registry; the
[installation guide](container-installation.md#pin-the-built-components)
maps its digests into the site inputs.
The first publication of a new package can therefore fail its public-pull
check after the image is pushed. Set it to Public, then rerun the workflow.
GitHub's documented [package REST API](https://docs.github.com/en/rest/packages/packages)
does not expose a visibility-update endpoint; visibility is an administrator
setup step in [package settings](https://docs.github.com/en/packages/learn-github-packages/configuring-a-packages-access-control-and-visibility).
Harness images are signed before the public-pull check, so a visibility failure
does not skip signing an otherwise successfully published image.

NemoClaw and governance builds share recipes between GitHub Actions and
OpenShift. The canonical CLI and governance Dockerfiles live under their
image-builder chart's `files/` directory; GitHub builds these directly and
Helm embeds the same files in the BuildConfigs. Build parameters come from
each chart's `values.yaml`. Governance uses `build.runtimeImage` for OpenShift
(UBI9 Micro) and `build.ghcrRuntimeImage` for GHCR (the Debian runtime stage).

The sandbox uses the upstream Dockerfile at the chart's pinned source ref.
The discovery manifests, lockfile, Dockerfile, and audited install script live in
`nemoclaw-imagestream/files/`; generated bundles are never committed or put in a
ConfigMap. CI runs the script before building the sandbox, writing the three
artifacts directly into the directory copied by the upstream Dockerfile.

`make sandbox-build` first builds `nemoclaw-discovery-runtime`. It captures that
specific Build's name, follows its logs, tolerates log-streaming errors, and polls
until a terminal phase (with a 30-minute limit). It requires `Complete` and a valid
output digest. It then supplies the artifact image as `source.discoveryImage`
(`image-registry.../nemoclaw-discovery-runtime@sha256:...`). The sandbox BuildConfig
copies `/reviewed-runtime-bundle/mcp-tool-discovery/.` from that digest into its
Git context through `source.images`. Without a digest, the chart creates only the
discovery BuildConfig; tags, image-change triggers, and failed builds cannot
silently select artifacts from an earlier build. Every invocation builds discovery
again before building the sandbox. The first Helm upgrade clears
`source.discoveryImage`, removing any existing `nemoclaw-sandbox` BuildConfig and
its build history; the second upgrade recreates it with the new discovery digest.

CI and the cluster discovery builder use the same Node version from
`build.discoveryNodeVersion`, the same discovery lockfile, and the same install
recipe. The cluster builder uses the official Docker Hub Node image for that
version, pinned by the multi-platform digest in `build.discoveryNodeDigest`.
Update the version and digest together, including the Dockerfile defaults. The
digest prevents tag drift; Docker Hub pull rate limits still apply. This
guarantees shared inputs and checks, not byte-identical output
across platforms. Discovery runs `npm ci`, registry-signature verification,
`npm audit --audit-level=high`, tests, and typechecks. The pinned upstream sandbox
Dockerfile installs the MCPorter lockfile with `npm ci` and invokes
`verify-mcporter-audit.sh`, whose reviewed audit policy uses the high threshold
and supports verified audit receipts. That MCPorter audit is upstream-owned;
its small lockfile ConfigMap is unchanged.

Gateway GitHub CI also installs the bundle verifier, checksum-verified Cosign,
and optional signing floor already supplied by the OpenShift recipe.

```sh
# Exact selected tag; missing tags fail without falling back to latest.
make images-mirror IMAGE_TAG=sha-<commit>
# Inspect without registry credentials.
skopeo inspect --no-creds docker://ghcr.io/validatedpatterns-sandbox/nemoclaw-cli:latest
```

Registry tooling verifies TLS. Route-based mirroring and publishing discover the
ingress CA through the authenticated `oc` session. In-cluster mirror Jobs and the
golden-image import use the OpenShift service CA for the internal registry.

Local Linux mirroring uses `oc registry login`, which needs a bearer token. On a
bastion, check `oc whoami --show-token >/dev/null` first. A certificate-based
kubeconfig can access the Kubernetes API but cannot supply that token. Use the
documented `oc login` step for the target cluster before `make images-mirror`.
Local registry commands also accept `REGISTRY_CA_BUNDLE=/path/to/ca.pem` for private
registries; the bundle supplements system trust. CA lookup or certificate failures
never enable an insecure retry.

`IMAGE_REPO` replaces the former `QUAY_REPO` option; `IMAGE_TAG` replaces the
former `OPENSHELL_VERSION` mirror/build tag option. The mirror commands reject a
set `OPENSHELL_VERSION` before they contact the cluster; use `IMAGE_TAG` instead.
These image tags do not select the OpenShell release inside the VM. The installer
BOM pins that release separately. The default internal golden-image reference
remains `:latest`; mirroring stores the exact selected tag and adds this alias.
Changing the disk source only affects new VM disks. To roll back, select a
previous `sha-<commit>` tag or GHCR digest and recreate the VM disk using the
documented workspace lifecycle.

Manual cluster builds keep images in the internal registry by default. To publish,
explicitly set `IMAGE_REPO=ghcr.io/<your-owner>`; the upstream namespace
`ghcr.io/validatedpatterns-sandbox` is refused because CI owns its tags.
The mirror command still defaults to that upstream namespace. Authenticate to GHCR with a token
that can write packages using `oc registry login --registry=ghcr.io`; the push
script uses the current containers auth file. For the interceptor BuildConfig,
create a Docker registry Secret named `ghcr-push-secret` in `BUILD_NS`, or override
`output.pushSecretName`. `governance-interceptor-build-local` remains available as a local-only build
and needs no GHCR push credentials. A fork interceptor build also needs
`charts/governance-interceptor`'s `image` override.

## Migrating a Docker gateway disk source

Replace `ghcr.io/validatedpatterns-sandbox/openshell-gateway-docker` with the
Podman disk at `ghcr.io/validatedpatterns-sandbox/openshell-gateway`. To mirror
it into the OpenShift internal registry, run:

```sh
make images-mirror IMAGE_REPO=ghcr.io/validatedpatterns-sandbox MIRROR_IMAGES=openshell-gateway
```

Update the disk source in the Helm values or GitOps overrides that you deploy:

- **Registry override** — Set `source.registryURL` to
  `docker://ghcr.io/validatedpatterns-sandbox/openshell-gateway:latest` or its
  pinned digest. Remove any `source.goldenImageURL` override that points to the
  Docker disk.
- **DataSource override** — Set `source.dataSource` to `openshell-gateway` and
  `source.dataSourceNamespace` to the namespace containing its Podman-backed
  DataSource, normally `openshell-agents`. If that DataSource is unavailable,
  use the mirrored internal image as described below. Mirroring creates the
  registry image only.
- **Mirrored internal image** — Remove the explicit `source.registryURL`,
  `source.goldenImageURL`, or `source.dataSource` override for the Docker disk.
  If you mirrored into a custom `BUILD_NS`, set
  `source.dataSourceNamespace` to that namespace.

The updated source applies to new VM disks. Existing VMs keep their root
disks. See the [disk source examples](deployment-guide.md#golden-image-tag).

## Building a container backend candidate

PR CI builds images but does not publish them. For an unmerged candidate, use
the following from a clean checkout of the reviewed commit, already pushed to
`SAW_REPO`. The runtime BuildConfig fetches that exact commit; the governance
chart embeds this checkout's canonical Dockerfile and extension into its build
inputs. Its OpenShell source reference remains the one in the chart values.
No local credential files enter either build context.

Use an operator-owned build namespace and an explicitly selected cluster
context. These builds push to the internal registry with the build service
account; no external registry credential is required. Each build produces one
architecture. Use a matching cluster architecture, or constrain both BuildConfigs'
`spec.nodeSelector` to the intended `kubernetes.io/arch` before starting them.

```sh
set -eu
SAW_REPO='https://github.com/<your-org>/secure-agent-workspace.git'
SAW_REV=$(git rev-parse HEAD)
test -z "$(git status --porcelain)"
BUILD_NS=saw-component-builds
BUILD_ID=$(printf '%s' "$SAW_REV" | cut -c1-12)
oc create namespace "$BUILD_NS" --dry-run=client -o yaml | oc apply -f -

cat > runtime-build.yaml <<EOF
apiVersion: image.openshift.io/v1
kind: ImageStream
metadata:
  name: saw-kubernetes-runtime
  namespace: ${BUILD_NS}
---
apiVersion: build.openshift.io/v1
kind: BuildConfig
metadata:
  name: runtime-${BUILD_ID}
  namespace: ${BUILD_NS}
spec:
  source:
    type: Git
    git:
      uri: ${SAW_REPO}
      ref: ${SAW_REV}
  strategy:
    type: Docker
    dockerStrategy:
      dockerfilePath: kubernetes-runtime/Containerfile
  output:
    to:
      kind: ImageStreamTag
      name: saw-kubernetes-runtime:sha-${SAW_REV}
  triggers: []
  successfulBuildsHistoryLimit: 1
  failedBuildsHistoryLimit: 1
EOF
oc apply -f runtime-build.yaml

helm template governance-build \
  image-builder-charts/helm/governance-interceptor-image \
  --namespace "$BUILD_NS" \
  --set-string build.name="governance-${BUILD_ID}" \
  --set build.configChangeTrigger=false \
  --set-string output.externalImage= \
  --set-string output.imageStreamTag="governance-interceptor:sha-${SAW_REV}" \
  > governance-build.yaml
oc -n "$BUILD_NS" apply -f governance-build.yaml

RUNTIME_BUILD=$(oc -n "$BUILD_NS" start-build "runtime-${BUILD_ID}" -o name)
GOVERNANCE_BUILD=$(oc -n "$BUILD_NS" start-build "governance-${BUILD_ID}" -o name)
oc -n "$BUILD_NS" wait "$RUNTIME_BUILD" \
  --for=jsonpath='{.status.phase}'=Complete --timeout=30m
oc -n "$BUILD_NS" wait "$GOVERNANCE_BUILD" \
  --for=jsonpath='{.status.phase}'=Complete --timeout=30m

RUNTIME_DIGEST=$(oc -n "$BUILD_NS" get "$RUNTIME_BUILD" \
  -o jsonpath='{.status.output.to.imageDigest}')
GOVERNANCE_DIGEST=$(oc -n "$BUILD_NS" get "$GOVERNANCE_BUILD" \
  -o jsonpath='{.status.output.to.imageDigest}')
test "$(printf '%s\n' "$RUNTIME_DIGEST" "$GOVERNANCE_DIGEST" \
  | grep -Ec '^sha256:[a-f0-9]{64}$')" = 2
RUNTIME_IMAGE="image-registry.openshift-image-registry.svc:5000/${BUILD_NS}/saw-kubernetes-runtime@${RUNTIME_DIGEST}"
GOVERNANCE_IMAGE="image-registry.openshift-image-registry.svc:5000/${BUILD_NS}/governance-interceptor@${GOVERNANCE_DIGEST}"
printf '%s\n' "$SAW_REV" "$RUNTIME_IMAGE" "$GOVERNANCE_IMAGE"
```

Expected: both Builds are `Complete`, followed by two digest-pinned image
references. A failed build does not qualify a tag left by an earlier build.
Inspect that exact Build with `oc -n "$BUILD_NS" logs "$RUNTIME_BUILD"`
(or `"$GOVERNANCE_BUILD"`); fix its source and build the new reviewed revision.
These commands build artifacts only; they do not update running workspaces.

Keep the generated build manifests in the operator's configuration repository
when GitOps owns builds. Give each recipe revision its own BuildConfig and source
ConfigMap names, as above. Consumers use the captured digests, never a moving tag.
Record the Build names, source SHA and output digests outside the product PR.
After recording them, remove the two local generated YAML files. Retain the
published image blobs while any site references their digests.

## Prepare the data-science notebook for container workspaces

The AIPCC base image sets `WORKDIR /sandbox` with mode `0770` and
ownership `1000:0`. Container workspaces run with the OpenShift namespace UID
and group. They need search permission on this directory to start the sandbox
entrypoint.

CI publishes the prepared image: `.github/workflows/build-openclaw-image.yml`
builds `images/saw-openclaw/Containerfile` from a digest-pinned AIPCC base,
installing OpenClaw `2026.11.8` and its dependencies with `package-lock.json`
and the explicit lifecycle-script policy in `package.json`. The npm override
fixes high-severity advisories in OpenClaw's bundled tooling.
`XDG_CACHE_HOME=/tmp/.cache` keeps SQLite staging outside group-writable
workspace mounts. The AIPCC sandbox user, layout and OpenShell tools remain.

The workflow pushes `ghcr.io/<repository owner>/saw-openclaw` (linux/amd64
and linux/arm64), with `src-<first 12 hex of the AIPCC base digest>-<full commit SHA>`
tags on `main`, so recipe or dependency updates with the same base get distinct
tags. Pin the published index digest in the notebook BOM profiles and
`containerDefaults.profileImageOverrides`, then run `make catalog`.
The image must be public so no `imagePull` is needed.

Disconnected clusters can prepare the image once in the same build namespace
as the runtime instead:

```sh
make container-notebook-image BUILD_NS="$BUILD_NS" BUILD_ARCH=amd64 > notebook-site.yaml
cat notebook-site.yaml
```

Use `arm64` for ARM workers. The target reads the pinned notebook image from
the BOM, builds on the selected architecture, adds only directory traversal
(`chmod o+x /sandbox`), and restores the source image's declared non-root
`USER`. It prints the digest from the completed Build and the ImageStream
name used for scoped pull access. Each output supplies one architecture.

Merge the emitted `profileImageOverrides.data-science.notebook` and
`imagePull` fields into each container owner's site before rendering or
approving the BOM. Preserve other named sandbox overrides and ImageStream
entries. Use the same notebook digest in the image-cache values if enabled,
and grant its service account pull access to the emitted ImageStream as
described in the installation guide. A changed notebook digest requires a
new profile approval. VM installations retain their regular image selection.

## Releasing a credential proxy change

The chart default is the published multi-arch index. Its adjacent source comment
and image in `charts/openshell-saw/values.yaml` are the single source of truth.
To release a change:

1. Merge the `credential-proxy/` change.
2. Wait for the green **Credential proxy** workflow on `main`.
3. Fetch the remote tracking upstream `main`, run `make credential-proxy-pin`,
   and open a PR with the `values.yaml` change. `COMMIT=<sha>` selects a
   particular published build.

The bump command reads `origin/main` by default. If upstream uses another
remote, run `git fetch upstream main` and
`uv run --locked scripts/credential-proxy-pin.py bump --ref upstream/main`
instead. The selected commit must have a published `sha-<commit>` index with
both linux/amd64 and linux/arm64.

The **proxy-image-pin** job checks publication, both platforms, the digest,
and source freshness. After a source merge, `main` warns; once the new build
is published, later PRs that do not themselves change `credential-proxy/`
fail until the pin is updated. A PR changing proxy source warns to make the
follow-up pin PR after its main build. `make credential-proxy-pin-check`
runs the same online check locally. Static lint stays offline.

For disconnected clusters, mirror the selected source tag:

```bash
MIRROR_IMAGES=saw-credential-proxy IMAGE_TAG=sha-<commit> make images-mirror
oc get istag saw-credential-proxy:sha-<commit> -n openshell-agents \
  -o jsonpath='{.image.dockerImageReference}{"\n"}'
```

Set `defaults.openshellSaw.credentialProxy.image` (GitOps) or
`CREDENTIAL_PROXY_IMAGE` (quickstart) to the returned mirrored digest.
The chart refuses explicit empty and tag-only overrides. Quickstart omits the
image override when its environment variable is unset or empty.

## Intentionally retained Quay dependencies

These images are supplied by other projects and are not built by this project's
CI. Rewriting their registry would point at unverified or nonexistent images.

| Quay path | Reason retained |
| --- | --- |
| `quay.io/opendatahub/odh-openshell-{cli,gateway,supervisor,sandbox}` | Versioned OpenShell component images; installer BOM and gateway-image builder pins. The CI-built `openshell-gateway` is a VM disk, not a replacement for the gateway component image. |
| `quay.io/aipcc/base-images/agentic/openclaw` | Digest-pinned base for the project's OpenClaw runtime in `images/saw-openclaw/Containerfile`. |
| `quay.io/gkrumbach07/openshell-dashboard` | External dashboard running inside the VM. |
| `quay.io/oauth2-proxy/oauth2-proxy` | External dashboard and sandbox UI authentication proxy. |
| `quay.io/validatedpatterns/*` | External Validated Patterns tooling and framework images/charts, including `utility-container`, `patternizer`, `imperative-container`, `pattern-install`, and the operator UI catalog. |

The gateway builder's `registries.yaml` entry for `quay.io/opendatahub` supports
signature attachments for these retained upstream components. Historical signing
observations and registry-neutral test fixtures can also mention Quay.
Disconnected deployments must mirror both GHCR images and these dependencies.
