# BOM-Driven Agent Configuration — Architecture

This page is the visual overview of how a SAW is assembled from its versioned Bill of Materials. For the installer mechanics, signing and live-input reconcile, see [Versioned BOM installer](versioned-bom-installer.md); for the container-runtime choice (rootless **podman** by default, Docker as an optional legacy variant), see [Container runtime](container-runtime.md).

## End-to-End Flow

```
┌─────────────────────────────────────────────────────────────────────────┐
│                        GitOps (ArgoCD)                                  │
│                                                                         │
│  values-prod.yaml ──► saw-bom chart ──► ConfigMap (saw-bom-profiles)    │
│  overrides/saw-users.yaml ──► openshell-saw chart ──► VM per person     │
└─────────────────────────┬───────────────────────────────────────────────┘
                          │
                          ▼
┌─────────────────────────────────────────────────────────────────────────┐
│  Inputs on the VM: iso9660 disks, or virtiofs when vm.liveInputs is on  │
│                                                                         │
│  installer ConfigMap (BOM, apply_bom.py, gateway config)                │
│  saw-bom-profiles ConfigMap                                             │
│  provider metadata Secrets (inference-meta, web-search-meta, ...)       │
│  public credential proxy CA                                             │
└─────────────────────────┬───────────────────────────────────────────────┘
                          │
                          ▼
┌─────────────────────────────────────────────────────────────────────────┐
│              apply_bom.py (runs on the gateway VM, no SSH)              │
│                                                                         │
│  saw-install (root)                                                     │
│  ├── Check component signatures (warn by default; enforce stops first)  │
│  ├── Pull each digest, install the binary, start the gateway            │
│  └── Skip components that are already current                           │
│                                                                         │
│  saw-apply (root reads inputs, then cloud-user runs the plan)           │
│  ├── per-run admin mTLS cert and CA in tmpfs                            │
│  ├── Workspaces, providers, sandboxes (provider attached per sandbox)   │
│  ├── provider credentials are nonsecret markers                         │
│  ├── Ledger of created objects; report mode only logs deletions         │
│  └── Verify workspaces, providers, and sandboxes                        │
│                                                                         │
│  saw-reconcile, only when vm.liveInputs is true                         │
│  └── install+apply on a BOM change; apply only on profile or Secret     │
└─────────────────────────────────────────────────────────────────────────┘
```

Details, including signature custody and what still needs a VM restart, are
in [Versioned BOM installer](versioned-bom-installer.md).

## Component Architecture

```
┌──────────────────────────────────────────────────────────────────────┐
│                    OpenShift Cluster                                 │
│                                                                      │
│  ┌─────────────┐   ┌──────────────┐  ┌────────────────┐              │
│  │  Keycloak    │  │  Vault +     │  │  Governance    │              │
│  │  (OIDC/SSO)  │  │  ESO         │  │  Interceptor   │              │
│  │              │  │  (Secrets)   │  │  (Policy Sign) │              │
│  └──────┬───────┘  └──────┬───────┘  └───────┬────────┘              │
│         │                 │                  │                       │
│         ▼                 ▼                  ▼                       │
│  ┌────────────────────────────────────────────────────────────────┐  │
│  │              Gateway VM (KubeVirt / openshell-saw)             │  │
│  │                                                                │  │
│  │  ┌─────────────────────────────────────┐                       │  │
│  │  │  OpenShell Gateway (port 17670)     │                       │  │
│  │  │  ├── Provider management            │                       │  │
│  │  │  ├── Sandbox lifecycle              │                       │  │
│  │  │  ├── Inference routing              │                       │  │
│  │  │  ├── Governance policy enforcement  │                       │  │
│  │  │  └── Network proxy (per sandbox)    │                       │  │
│  │  └──────────┬──────────────────────────┘                       │  │
│  │             │                                                  │  │
│  │     ┌───────┴────────────────────────────────┐                 │  │
│  │     │           Docker Containers            │                 │  │
│  │     │                                        │                 │  │
│  │     │  ┌─────────────────────────────────┐   │                 │  │
│  │     │  │  cuda-sandbox (nemoclaw)        │   │                 │  │
│  │     │  │  Image: nemoclaw-sandbox:latest │   │                 │  │
│  │     │  │  Workspace: cuda-dev            │   │                 │  │
│  │     │  │  Provider: nvidia               │   │                 │  │
│  │     │  │  OpenClaw Gateway (:18789)      │   │                 │  │
│  │     │  │  ├── TUI: make nemoclaw-tui     │   │                 │  │
│  │     │  │  └── GUI: make nemoclaw-gui     │   │                 │  │
│  │     │  └─────────────────────────────────┘   │                 │  │
│  │     │                                        │                 │  │
│  │     │  ┌─────────────────────────────────┐   │                 │  │
│  │     │  │  notebook (openclaw)             │  │                 │  │
│  │     │  │  Image: SAW OpenClaw 2026.11.8  │  │                 │  │
│  │     │  │  Workspace: default              │  │                 │  │
│  │     │  │  Provider: nvidia                │  │                 │  │
│  │     │  │  OpenClaw Gateway (:18789)       │  │                 │  │
│  │     │  │  ├── TUI: make openclaw-tui      │  │                 │  │
│  │     │  │  └── GUI: make openclaw-gui      │  │                 │  │
│  │     │  └─────────────────────────────────┘   │                 │  │
│  │     │                                        │                 │  │
│  │     │  ┌─────────────────────────────────┐   │                 │  │
│  │     │  │  toolbox (generic)              │   │                 │  │
│  │     │  │  Image: base                    │   │                 │  │
│  │     │  │  Workspace: cuda-dev            │   │                 │  │
│  │     │  │  Provider: nvidia               │   │                 │  │
│  │     │  └─────────────────────────────────┘   │                 │  │
│  │     └────────────────────────────────────────┘                 │  │
│  └────────────────────────────────────────────────────────────────┘  │
│                                                                      │
│  ┌────────────────────────────────────────────────────────────────┐  │
│  │  Routes (OpenShift)                                            │  │
│  │  ├── openshell-saw-gateway  → VM:17670  (OpenShell API)        │  │
│  │  ├── openshell-saw-dashboard → VM:18789 (OpenClaw UI)          │  │
│  │  └── openshell-saw-webui    → VM:8080  (OAuth2 Proxy)          │  │
│  └────────────────────────────────────────────────────────────────┘  │
└──────────────────────────────────────────────────────────────────────┘
```

> **Container runtime:** the default is rootless **podman**; Docker is an optional legacy variant selected with `containerRuntime: docker`. The *Docker Containers* box above applies to either runtime — see [Container runtime](container-runtime.md).

The `openshell-saw-dashboard` Route maps to VM port 18789, the OpenClaw UI, which is not reachable on OpenShell 0.1.x (see [OpenClaw UI and the dashboard Route](deployment-guide.md#openclaw-ui-and-the-dashboard-route)). The `openshell-saw-webui` Route maps to VM port 8080, the oauth2-proxy in front of the OpenShell Dashboard.

## BOM Profile Structure

```
charts/saw-bom/profiles/
└── data-science/                    # Profile name
    ├── cuda-dev/                    # Workspace
    │   ├── workspace.yaml           # Workspace metadata + enabled flag
    │   ├── providers.yaml           # Provider definitions (nvidia)
    │   └── sandbox.yaml             # Sandbox definitions (nemoclaw, generic)
    └── default/                     # Workspace
        ├── workspace.yaml           # Uses existing 'default' workspace
        ├── providers.yaml           # Provider definitions (nvidia, brave)
        └── sandbox.yaml             # Sandbox definitions (openclaw)
```

## Sandbox Types

| Type | Image | Use Case | Gateway | Entrypoint |
|------|-------|----------|---------|------------|
| nemoclaw | nemoclaw-sandbox:latest | NemoClaw-managed agent with inference | OpenClaw via sandbox exec | NemoClaw supervisor |
| openclaw | ghcr.io/validatedpatterns-sandbox/saw-openclaw (OpenClaw 2026.11.8) | Standalone OpenClaw agent | OpenClaw via sandbox exec | CSB entrypoint (wrapped) |
| generic | base | Plain sandbox for tools/scripts; optional [setup](#setup-files-and-scripts-generic-sandboxes) | None | OpenShell supervisor |

## Setup files and scripts (generic sandboxes)

A generic sandbox can configure the tools in its image when it starts, with
files and scripts kept in its profile's workspace directory:

```yaml
# charts/saw-bom/profiles/<profile>/<workspace>/sandbox.yaml
- name: coder
  type: generic
  image: <an image with the agent installed>
  providers: [custom-inference]
  inference:                       # optional: handed to the scripts below
    providerRef: custom-inference
    protocol: openai
    baseUrl: {secretKeyRef: {name: inference, key: url}}
    model: {secretKeyRef: {name: inference, key: model}}
  setup:
    files:                         # written under $HOME before the scripts
      - {path: .config/tool/defaults.json, source: files/defaults.json, mode: "0644"}
    before:                        # each start, in order; a failure stops the sandbox
      - {source: scripts/configure.sh}
    after:                         # then in the background (log: $TMPDIR/saw-setup/after.log)
      - {name: hello.sh, run: "echo ready"}
```

- `source:` is a path inside the workspace directory (`scripts/...`,
  `files/...`). The saw-bom chart inlines it as `content` (files) or `run`
  (scripts, named after the file unless `name` is set); a missing file or a
  path outside the directory fails the render. `run:` and `content:` can also
  be written inline.
- The scripts run as the sandbox's own user, under its policy, with the
  providers' placeholder credentials only. They receive non-secret values:
  `SAW_WORKSPACE`, `SAW_SANDBOX`, and with `inference:` also
  `SAW_INFERENCE_PROTOCOL`, `SAW_INFERENCE_BASE_URL`, `SAW_INFERENCE_MODEL`
  and `SAW_INFERENCE_KEY_ENV` (the name of the variable that holds the
  credential placeholder, for example `CUSTOM_INFERENCE_API_KEY`).
- Limits: generic sandboxes only; file paths relative to `$HOME`, without
  `..` and outside `.saw/`; at most 16 entries per list and 64 KiB in total.
  Binaries belong in the image: a script reaches only the hosts the
  sandbox's providers allow.
- Both backends run the same script as the sandbox's start command
  (`setup_script` in the shared core). On a VM a change to the setup, or to the
  inference values it hands the scripts (a new model or endpoint in the
  Secret), recreates the sandbox and carries `/sandbox` over. After restore,
  the VM installer reapplies the current setup files and `before` scripts so
  archived configuration cannot replace the current endpoint or model. A
  failed replay keeps the migration pending for retry, so `before` scripts
  must tolerate another run. In a container or Kata workspace the
  script is part of the compiled plan, so a change needs a new generation
  (see [Re-enrollment](container-installation.md#re-enrollment-after-a-compiled-plan-change)).
- `$HOME` is where files go and scripts run. On a VM it is `/sandbox`. In a
  container or Kata workspace the sandbox runs as the namespace's UID, which
  cannot write the image's `/sandbox`, and OpenShell reserves `/sandbox` for
  its own workspace volume; so a generic sandbox's `HOME` there is its
  retained workspace volume, `/sandbox/workspace` (the setup script exports
  it, and `openshell sandbox exec` sessions get it from the sandbox's
  environment). Tools that follow `HOME` or the XDG directories keep their
  configuration there.

### Example: the `opencode` profile

`charts/saw-bom/profiles/opencode/default` runs opencode the way upstream
OpenShell does (`openshell sandbox create -- opencode`): a `generic` sandbox
on the OpenShell community base image
(`ghcr.io/nvidia/openshell-community/sandboxes/base`, pinned by digest),
which already has opencode, git, gh, node and uv. Nothing is built for SAW.

- Providers: `custom-inference` (the model) and `opencode`, a keyless,
  read-only shipped profile (`charts/governance-policy/profiles/opencode.yaml`)
  for the hosts opencode itself needs: `registry.npmjs.org` (its
  `@ai-sdk/openai-compatible` provider package, fetched on first use) and
  `opencode.ai`, as in the base image's own policy. The opencode binaries are
  also listed in the `custom-inference` profile, so opencode can reach the
  model.
- Setup: `scripts/configure-opencode.sh` (a `before` script) merges a `saw`
  provider for `SAW_INFERENCE_BASE_URL` and `SAW_INFERENCE_MODEL` into
  `~/.config/opencode/opencode.json`, with the key as
  `{env:CUSTOM_INFERENCE_API_KEY}`: the placeholder, never the key. Other
  settings in that file, and a default model from another provider, are kept.
- The model is fixed for the registration (no model lifecycle for a generic
  sandbox; see [container installation](container-installation.md)).
- Use: `openshell sandbox exec coder -- opencode run "..."`, or
  `openshell sandbox exec coder --tty -- bash` for a shell, then `opencode`.
  (`openshell sandbox connect coder` attaches to the sandbox's main process,
  which here is the setup script and then `sleep infinity`, so it shows the
  setup output and no shell; detach with Ctrl-P Ctrl-Q.) From outside the
  cluster, a container workspace needs the opt-in gateway route
  ([External CLI access](container-installation.md#external-cli-access-opt-in-gateway-route)).
- In a container or Kata workspace, opencode's configuration and cache live in
  the retained workspace volume (`HOME=/sandbox/workspace`). The image's own
  `/sandbox` (its `.venv`, `.uv` and dotfiles) stays readable but not
  writable: install Python packages with `uv pip install --target` or a venv
  under `$HOME`.

## Inference (OpenShell 0.1.x: no inference routes)

```
User → OpenClaw TUI/GUI
         │
         ▼
  OpenClaw Gateway (inside sandbox, port 18789)
         │
         │ model: nvidia/nemotron-3.5-lightning-30b-a3b
         │ baseUrl: https://integrate.api.nvidia.com/v1 (the provider's own endpoint)
         │ key: nonsecret marker in NVIDIA_API_KEY
         │
         ▼
  OpenShell Network Proxy (10.200.0.1:3128)
         │
         │ Enforces governance network policy; carries marker
         │ through HTTPS CONNECT
         ▼
  saw-credential-proxy (namespace pod, port 3128)
         │ Injects the real key only on a bound HTTPS host
         ▼
  integrate.api.nvidia.com:443
```

## Security Boundaries

```
┌─────────────────────────────────────────────────┐
│ Governance Layer                                │
│ ├── Signed policy per sandbox                   │
│ ├── Network policies (endpoint allowlist)       │
│ ├── Filesystem policies (read-only / read-write)│
│ ├── Process policies (run_as_user: sandbox)     │
│ └── Landlock enforcement (best_effort)          │
├─────────────────────────────────────────────────┤
│ Credential Boundary                             │
│ ├── API keys in Vault / K8s secrets             │
│ ├── VM and OpenShell store markers only         │
│ ├── Namespace proxy injects keys at bound hosts │
│ └── No provider keys inside the VM or sandboxes │
├─────────────────────────────────────────────────┤
│ Identity Boundary                               │
│ ├── OIDC via Keycloak (alice)                   │
│ ├── mTLS; platform admin CA only during apply   │
│ ├── Gateway token for OpenClaw Control UI       │
│ └── Sandbox user (UID 65532) — non-root         │
└─────────────────────────────────────────────────┘
```

## Make Targets

| Target | Description | Example |
|--------|-------------|---------|
| `nemoclaw-tui` | NemoClaw sandbox TUI | `OPENSHELL_SAW_NAME=alice SANDBOX_NAME=cuda-sandbox make nemoclaw-tui` |
| `openclaw-tui` | OpenClaw sandbox TUI | `OPENSHELL_SAW_NAME=alice SANDBOX_NAME=notebook make openclaw-tui` |
| `nemoclaw-gui` | NemoClaw sandbox GUI | `... GUI_PORT=18789 make nemoclaw-gui` |
| `openclaw-gui` | OpenClaw sandbox GUI | `... GUI_PORT=18790 make openclaw-gui` |
| `openshell-saw-tui` | Alias for nemoclaw-tui | `make saw-tui` |
| `openshell-saw-gui` | Alias for nemoclaw-gui | `make saw-gui` |

### VM setup migration on upgrade

The setup digest version forces one recreation of existing generic VM
sandboxes with setup on the first apply after this upgrade. The installer
preserves `/sandbox`, but open sessions end. Startup setup must finish before
restore starts. A completion marker outside `/sandbox` prevents startup and
restore from writing the same files at the same time. Startup wait and replay
each have a 900-second limit. Failure keeps the archive and migration record.

After restore, current setup files and `before` scripts run against `/sandbox`.
Thus `before` scripts run both at startup and after a successful restore, and
can run again on retry. They must tolerate repeated execution. Migration does
not rerun `after` scripts.
