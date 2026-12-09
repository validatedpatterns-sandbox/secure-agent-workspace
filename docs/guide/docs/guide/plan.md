# Secure Agent Workspace Guide Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Write a source-verified admin and user guide for SAW (Secure Agent Workspace) on OpenShift, in Antora AsciiDoc.

**Architecture:** 5 placeholder diagrams, then 23 AsciiDoc pages across four sections (Overview, Admin guide, User guide, Reference). Each page is verified against pinned sources and reviewed before the next starts. Diagram tasks produce placeholder entries (Excalidraw MCP not available).

**Tech Stack:** Antora (AsciiDoc), cc-guide toolkit

**Spec:** `docs/guide/spec.md`

## Global Constraints

- Guide: "Secure Agent Workspace", format `antora`, rigor `standard`, cc-prose absent (follow `style-rules.md`).
- Baseline captured 2026-12-08; every statement is verified at these pinned commits, never at a branch head:
  | Source | Commit | Repository |
  |---|---|---|
  | saw | 79830e3 | https://github.com/validatedpatterns-sandbox/secure-agent-workspace |
  | openshell | c8053c7 | https://github.com/NVIDIA/OpenShell |
  | openshift-docs | f2f4c959b874ec2412d50288f6295b81e95f5530 | https://github.com/openshift/openshift-docs |
- Baseline values available to pages (never type versions or commits): saw-repo, saw-commit, saw-commit-short, saw-blob, saw-tree, openshell-repo, openshell-commit, openshell-commit-short, openshell-blob, openshell-tree, openshift-docs-repo, openshift-docs-commit, baseline-date, baseline-sources.
- Change requests documented as experimental: none.
- Personas and their entry pages: admin (Administrator, `admin/index`), user (User, `user/index`).
- Sections and voices: Overview (concepts), Admin guide (technical), User guide (technical), Reference (reference).
- Every page starts with a source block after the title; entries are `<source-id>:<path>[:<lines>]`, `url:<url>`, or (internal pages only) `input:<input-id>`. Facts without a pinned source stay out of the page.
- Inputs are hints, never proof. Registered inputs: none. Content derived from a confidential input (none) appears only on internal pages.
- Shareable pages never contain confidential terms or links into the internal part (`internal/modules/internal/pages/`).
- No em dash or en dash characters in any file.
- AsciiDoc, one sentence per line; source block as `// Sources:` lines; expectations as `// expect:`; baseline values as `{<name>}` (listings need `subs="attributes+"` and no `${VAR}`); experimental labels through `ROOT:partial$experimental-<tier>.adoc` with the anchor on the section heading; images `image::<name>.svg["<alt>",role=expand]` with quoted alt text; pages under `content/modules/ROOT/pages/`, internal pages under `internal/modules/internal/pages/`.
- Admonitions: only NOTE, TIP, IMPORTANT, WARNING, CAUTION, with their fixed meanings (see `page-procedure.md`).
- Task pages: a why-paragraph, numbered steps with copy-paste commands, `Check:` lines with expectations.
- The start page and the section overview pages follow `overview-contract.md`: why before how, the spec's `## Why` card as their content, every product defined from its own pinned source, and the cold-reader test as their review gate.
- Read every pinned source in the directory printed by `uv run tools/guide/fetch.py where <source-id>`, never in the working tree of a repository.
- Diagrams follow the diagrams skill. Every label, arrow, and frame is a claim with a source in the diagram's claims file (`diagrams/<name>.claims.yaml`); where a product runs its parts comes from its own architecture documentation at the pinned version. Palette: platform gray (`#e9ecef`/`#495057`), governance orange (`#ffe8cc`/`#e8590c`), admin red (`#ffe3e3`/`#c92a2a`), user blue (`#d0ebff`/`#1971c2`); text and legends `#495057`.
- Run every command from the guide project root with path arguments; never `cd` into `.guide/cache/`.
- Containers: `podman`, never `docker`. Python packages: `uv`, never pip.
- Commit messages end with the trailer `Assisted-By: 🤖 Claude Code`. Only the controller pushes, and only when the author opted in (local commits only).

## Review Focus

1. Every product definition on the start page and overview pages passes the four tests from `overview-contract.md` (function, no self-reference, known words only, own source).
2. Version numbers, commit SHAs, and image tags come from baseline attributes, never typed.
3. Commands use `podman` (never `docker`) and `uv` (never pip), matching the CLAUDE.md rules and the SAW source.
4. No em dash or en dash characters in any file.
5. Source blocks cite the pinned source that supports each section; facts without a source are excluded.

---

### Task 1: Diagram `saw-architecture` (placeholder)

**Diagram:** `saw-architecture`
**What it shows:** High-level SAW architecture: OpenShell gateway, supervisor, and sandbox inside an OpenShift cluster, with Keycloak, Vault/External Secrets, Argo CD, and the user's workstation. Connections show which component calls which.
**Entities and palette:**
- OpenShift cluster frame: platform gray (`#e9ecef`/`#495057`)
- Keycloak, Vault, Argo CD, External Secrets: platform gray
- OpenShell gateway: governance orange (`#ffe8cc`/`#e8590c`)
- Supervisor: governance orange
- Sandbox (with agent): user blue (`#d0ebff`/`#1971c2`)
- Admin workstation: admin red (`#ffe3e3`/`#c92a2a`)
- User workstation: user blue
**Used on:** Start page (Task 6), Architecture (Task 7)
**Source hints:** `saw:README.md:66-73`, `openshell:docs/about/architecture.mdx:18-24`
**Placeholder task:** Excalidraw MCP not available. Create a placeholder SVG and claims file entry. Steps follow the `guide:diagrams` skill placeholder path.

- [ ] Step 1: Create `diagrams/saw-architecture.claims.yaml` with every entity, arrow, and frame as a claim with its source.
- [ ] Step 2: Create a placeholder SVG at `content/modules/ROOT/images/saw-architecture.svg`.
- [ ] Step 3: Commit `docs(guide): placeholder diagram saw-architecture`.

### Task 2: Diagram `workspace-isolation` (placeholder)

**Diagram:** `workspace-isolation`
**What it shows:** The three workspace backends (VM, Container, Kata) side by side, showing the isolation boundary of each.
**Entities and palette:**
- VM workspace: admin red (`#ffe3e3`/`#c92a2a`)
- Container workspace (Pod): user blue (`#d0ebff`/`#1971c2`)
- Kata workspace: governance orange (`#ffe8cc`/`#e8590c`)
- OpenShift node frame: platform gray (`#e9ecef`/`#495057`)
**Used on:** Architecture (Task 7), Workspace backends (Task 22)
**Source hints:** `saw:README.md:9-15`, `openshell:docs/about/architecture.mdx:110-121`
**Placeholder task.** Steps follow the `guide:diagrams` skill placeholder path.

- [ ] Step 1: Create `diagrams/workspace-isolation.claims.yaml`.
- [ ] Step 2: Create placeholder SVG at `content/modules/ROOT/images/workspace-isolation.svg`.
- [ ] Step 3: Commit `docs(guide): placeholder diagram workspace-isolation`.

### Task 3: Diagram `credential-flow` (placeholder)

**Diagram:** `credential-flow`
**What it shows:** The path of a provider key from `values-secret.yaml` through Vault, External Secrets Operator, the namespace credential proxy, and into the outbound HTTPS request, with the sandbox boundary drawn to show the key never crosses it.
**Entities and palette:**
- Vault, External Secrets: platform gray (`#e9ecef`/`#495057`)
- Credential proxy: governance orange (`#ffe8cc`/`#e8590c`)
- Sandbox boundary: user blue (`#d0ebff`/`#1971c2`)
- Provider endpoint: platform gray
**Used on:** Credential management (Task 14)
**Source hints:** `saw:docs/credential-isolation.md:1-15`, `openshell:docs/about/architecture.mdx:15`
**Placeholder task.** Steps follow the `guide:diagrams` skill placeholder path.

- [ ] Step 1: Create `diagrams/credential-flow.claims.yaml`.
- [ ] Step 2: Create placeholder SVG at `content/modules/ROOT/images/credential-flow.svg`.
- [ ] Step 3: Commit `docs(guide): placeholder diagram credential-flow`.

### Task 4: Diagram `network-security` (placeholder)

**Diagram:** `network-security`
**What it shows:** A SAW namespace with default-deny NetworkPolicy and EgressFirewall, showing allowed egress targets and blocked traffic.
**Entities and palette:**
- SAW namespace frame: admin red (`#ffe3e3`/`#c92a2a`)
- Sandbox Pod: user blue (`#d0ebff`/`#1971c2`)
- Allowed targets (inference, Quay, governance): platform gray (`#e9ecef`/`#495057`)
- EgressFirewall/NetworkPolicy: governance orange (`#ffe8cc`/`#e8590c`)
**Used on:** Network security (Task 15)
**Source hints:** `saw:docs/deployment-guide.md:399-461`, `openshell:docs/security/best-practices.mdx:50-51`
**Placeholder task.** Steps follow the `guide:diagrams` skill placeholder path.

- [ ] Step 1: Create `diagrams/network-security.claims.yaml`.
- [ ] Step 2: Create placeholder SVG at `content/modules/ROOT/images/network-security.svg`.
- [ ] Step 3: Commit `docs(guide): placeholder diagram network-security`.

### Task 5: Diagram `governance-flow` (placeholder)

**Diagram:** `governance-flow`
**What it shows:** The governance interceptor between the sandbox and the gateway, checking each operation against the active profile before forwarding or blocking.
**Entities and palette:**
- Gateway: governance orange (`#ffe8cc`/`#e8590c`)
- Governance interceptor: governance orange
- Sandbox: user blue (`#d0ebff`/`#1971c2`)
- Profile ConfigMap: platform gray (`#e9ecef`/`#495057`)
**Used on:** Governance (Task 13)
**Source hints:** `saw:docs/deployment-guide.md:539-547`, `openshell:docs/how-it-works/policies/overview.mdx:14-33`
**Placeholder task.** Steps follow the `guide:diagrams` skill placeholder path.

- [ ] Step 1: Create `diagrams/governance-flow.claims.yaml`.
- [ ] Step 2: Create placeholder SVG at `content/modules/ROOT/images/governance-flow.svg`.
- [ ] Step 3: Commit `docs(guide): placeholder diagram governance-flow`.

### Task 6: Start page

**Page:** `content/modules/ROOT/pages/index.adoc`
**Section:** Overview | **Voice:** concepts | **Persona:** both | **Internal:** no
**Follows:** `overview-contract.md` (start page shape and cold-reader test)
**Outline:** The why card content: outcome first (what a running SAW gives the organization), what the parts are (SAW, OpenShell, OpenShift, OpenClaw, and NemoClaw defined from pinned sources), how they fit and why together (with `saw-architecture` diagram), ways to run it (full install vs. quickstart), status and limits, where to go next per persona, baseline note.
**Product source hints for definitions:**
- SAW: `saw:README.md:1-6`, `saw:README.md:17-19`
- OpenShell: `openshell:README.md:17`, `openshell:README.md:24`, `openshell:docs/about/architecture.mdx:18-24`
- OpenShift: `openshift-docs:welcome/ocp-overview.adoc:12-24`; SAW integration: `saw:README.md:66-73`
- OpenClaw and NemoClaw types: `saw:docs/bom-architecture.md:138-139`
**Facts to verify:**
- SAW is a Red Hat Validated Pattern: `saw:README.md:17-19`
- OpenShell is CNCF, Apache 2.0: `openshell:README.md:17`, `openshell:README.md:100`
- Three workspace backends: `saw:README.md:9-15`
- Seven security layers: `saw:README.md:548-564`
- Prerequisites (4.22+, resources): `saw:README.md:89-100`
**Content rules:** `require: [Validated Pattern, OpenShell, OpenShift]`, `forbid: []`
**Steps:** Follow `page-procedure.md`.

- [ ] Step 1: Read the pinned sources for each product definition.
- [ ] Step 2: Write the page following the start page shape from `overview-contract.md`.
- [ ] Step 3: Add `// Sources:` block after the title.
- [ ] Step 4: Add content rules to `guide-rules.yaml`.
- [ ] Step 5: Run `make check`.
- [ ] Step 6: Commit `docs(guide): start page`.

### Task 7: Architecture

**Page:** `content/modules/ROOT/pages/architecture.adoc`
**Section:** Overview | **Voice:** concepts | **Persona:** both | **Internal:** no
**Outline:** The three OpenShell components (gateway, supervisor, sandbox) and how SAW wires them into OpenShift. The three workspace backends (VM, Container, Kata) and their isolation trade-offs. Namespace layout (`saw-<name>`, `openshell-agents`, `saw-keycloak`, `vp-gitops`). Shows `saw-architecture` and `workspace-isolation` diagrams.
**Facts to verify:**
- Gateway, supervisor, sandbox roles: `openshell:docs/about/architecture.mdx:18-24`
- Sandbox Protocol (HTTP/2 over TLS): `openshell:docs/about/architecture.mdx:57-65`
- SAW uses stock OpenShell gateway: `saw:docs/container-workspaces.md:38-53`
- VM/Container/Kata backends: `saw:README.md:9-15`
- Namespace layout: `saw:README.md:76-82`
- Four enforcement layers: `openshell:docs/security/best-practices.mdx:28-35`
**Content rules:** `require: [gateway, supervisor, sandbox]`, `forbid: []`
**Steps:** Follow `page-procedure.md`.

- [ ] Step 1: Read the pinned sources for architecture details.
- [ ] Step 2: Write the page with diagrams referenced as `image::saw-architecture.svg["SAW architecture",role=expand]`.
- [ ] Step 3: Add `// Sources:` block.
- [ ] Step 4: Add content rules to `guide-rules.yaml`.
- [ ] Step 5: Run `make check`.
- [ ] Step 6: Commit `docs(guide): architecture page`.

### Task 8: Admin overview

**Page:** `content/modules/ROOT/pages/admin/index.adoc`
**Section:** Admin guide | **Voice:** technical | **Persona:** admin | **Internal:** no
**Follows:** `overview-contract.md` (section overview shape and cold-reader test)
**Outline:** What the administrator achieves in this section (a running SAW deployment with users, governance, and monitoring) and why it matters. Links to each admin page.
**Product source hints for definitions:**
- SAW: `saw:README.md:1-6`
**Facts to verify:**
- Admin workflow overview: `saw:README.md:114-164`, `saw:README.md:166-192`
**Content rules:** `require: []`, `forbid: []`
**Steps:** Follow `page-procedure.md`.

- [ ] Step 1: Read the pinned sources.
- [ ] Step 2: Write the overview page following `overview-contract.md`.
- [ ] Step 3: Add `// Sources:` block.
- [ ] Step 4: Run `make check`.
- [ ] Step 5: Commit `docs(guide): admin overview`.

### Task 9: Prerequisites

**Page:** `content/modules/ROOT/pages/admin/prerequisites.adoc`
**Section:** Admin guide | **Voice:** technical | **Persona:** admin | **Internal:** no
**Outline:** Cluster requirements (OpenShift 4.22+, OVN-Kubernetes, x86_64/arm64, cluster-admin), resource requirements (per-VM and platform), required CLI tools (`oc`, `helm`, `jq`, `curl`, `openssl`, `uv`, Podman, `openshell` CLI 0.1.x), accounts and access (cluster-admin, inference provider API keys).
**Facts to verify:**
- OpenShift 4.22+, OVN-Kubernetes: `saw:README.md:89-100`
- CPU/RAM/storage per VM and platform: `saw:README.md:89-100`
- CLI tools list: `saw:README.md:100-102`
- OpenShell requires 4.19+ for Landlock: `openshell:docs/kubernetes/openshift.mdx:24-26`
**Content rules:** `require: [4.22, OVN-Kubernetes, cluster-admin]`, `forbid: []`
**Steps:** Follow `page-procedure.md`.

- [ ] Step 1: Read the pinned sources for all requirements.
- [ ] Step 2: Write the page with version numbers from baseline attributes where available.
- [ ] Step 3: Add `// Sources:` block.
- [ ] Step 4: Add content rules to `guide-rules.yaml`.
- [ ] Step 5: Run `make check`.
- [ ] Step 6: Commit `docs(guide): prerequisites page`.

### Task 10: Installation

**Page:** `content/modules/ROOT/pages/admin/installation.adoc`
**Section:** Admin guide | **Voice:** technical | **Persona:** admin | **Internal:** no
**Outline:** The five-step install with Validated Patterns and Argo CD: fork and clone, `oc login`, `make saw-init` (creates SSH keys, ~/values-secret.yaml, mirrors VM image, checks prerequisites), add API keys to files, `./pattern.sh make install`. Each step with copy-paste commands and a Check line. The five deployment phases as context (golden VM image, Keycloak + OIDC, secrets, governance, VM boot).
**Facts to verify:**
- Five install steps: `saw:README.md:114-164`
- `make saw-init` actions: `saw:README.md:114-164`
- Five deployment phases: `saw:docs/deployment-guide.md:66-247`
- `./pattern.sh make install`: `saw:README.md:114-164`
**Content rules:** `require: [fork, make saw-init, pattern.sh]`, `forbid: [docker]`
**Steps:** Follow `page-procedure.md`.

- [ ] Step 1: Read the pinned sources for install steps.
- [ ] Step 2: Write the page with numbered steps, commands, and Check lines.
- [ ] Step 3: Add `// Sources:` block.
- [ ] Step 4: Add content rules to `guide-rules.yaml`.
- [ ] Step 5: Run `make check`.
- [ ] Step 6: Commit `docs(guide): installation page`.

### Task 11: Quickstart

**Page:** `content/modules/ROOT/pages/admin/quickstart.adoc`
**Section:** Admin guide | **Voice:** technical | **Persona:** admin | **Internal:** no
**Outline:** Single VM workspace without Argo CD using Make targets. When to use this path (evaluation, demos) versus the full install. Steps with commands and Check lines.
**Facts to verify:**
- Quickstart path and targets: `saw:README.md:456-505`
- Quickstart delete: `saw:README.md:507-524`
**Content rules:** `require: [quickstart]`, `forbid: []`
**Steps:** Follow `page-procedure.md`.

- [ ] Step 1: Read the pinned source for the quickstart path.
- [ ] Step 2: Write the page with numbered steps.
- [ ] Step 3: Add `// Sources:` block.
- [ ] Step 4: Run `make check`.
- [ ] Step 5: Commit `docs(guide): quickstart page`.

### Task 12: User management

**Page:** `content/modules/ROOT/pages/admin/user-management.adoc`
**Section:** Admin guide | **Voice:** technical | **Persona:** admin | **Internal:** no
**Outline:** Adding users to `overrides/saw-users.yaml` and creating Keycloak accounts (`make keycloak-add-users`). Setting and resetting passwords (`make keycloak-password`, `make keycloak-reset-password`). Removing users (VM entries need `pruneOnRemove: true` first; container/Kata removed with the entry). Keycloak hardening (`make keycloak-harden`).
**Facts to verify:**
- User entry format in saw-users.yaml: `saw:README.md:166-192`
- Keycloak make targets: `saw:README.md:576-601`
- User removal with pruneOnRemove: `saw:README.md:293-299`
**Content rules:** `require: [saw-users.yaml, keycloak-add-users, pruneOnRemove]`, `forbid: []`
**Steps:** Follow `page-procedure.md`.

- [ ] Step 1: Read the pinned sources for user management.
- [ ] Step 2: Write the page with commands and Check lines.
- [ ] Step 3: Add `// Sources:` block.
- [ ] Step 4: Add content rules to `guide-rules.yaml`.
- [ ] Step 5: Run `make check`.
- [ ] Step 6: Commit `docs(guide): user management page`.

### Task 13: Governance

**Page:** `content/modules/ROOT/pages/admin/governance.adoc`
**Section:** Admin guide | **Voice:** technical | **Persona:** admin | **Internal:** no
**Outline:** What the governance interceptor does (fail-closed evaluation of explicitly bound control-plane RPCs). Managing profiles with `make governance-profile-add/remove/create/list`. Profile YAML structure in `charts/governance-policy/profiles/`. Shows `governance-flow` diagram.
**Facts to verify:**
- Governance profile targets: `saw:docs/deployment-guide.md:539-547`
- Fail-closed behavior: `saw:docs/deployment-guide.md`
- OpenShell policy model: `openshell:docs/how-it-works/policies/overview.mdx:14-33`
- Policy priority order: `openshell:docs/how-it-works/policies/overview.mdx:58-63`
**Content rules:** `require: [governance, fail-closed, profile]`, `forbid: []`
**Steps:** Follow `page-procedure.md`.

- [ ] Step 1: Read the pinned sources for governance.
- [ ] Step 2: Write the page with the `governance-flow` diagram.
- [ ] Step 3: Add `// Sources:` block.
- [ ] Step 4: Add content rules to `guide-rules.yaml`.
- [ ] Step 5: Run `make check`.
- [ ] Step 6: Commit `docs(guide): governance page`.

### Task 14: Credential management

**Page:** `content/modules/ROOT/pages/admin/credentials.adoc`
**Section:** Admin guide | **Voice:** technical | **Persona:** admin | **Internal:** no
**Outline:** How provider keys flow from `values-secret.yaml` through Vault and External Secrets to the credential proxy in default proxy mode, and how direct mode mounts keys into the VM. The credential proxy's role (injects real keys into outbound HTTPS requests bound for approved endpoints). Shows `credential-flow` diagram.
**Facts to verify:**
- Credential isolation design: `saw:docs/credential-isolation.md:1-15`
- In proxy mode, agents do not receive provider keys: `saw:docs/credential-isolation.md:1-15`
- Direct mode mounts provider Secrets into the VM: `saw:docs/credential-isolation.md:1-15`
- Provider endpoint binding: `openshell:docs/security/best-practices.mdx:28-35`
- values-secret.yaml template: `saw:README.md:114-164`
**Content rules:** `require: [credential proxy, Vault, External Secrets]`, `forbid: []`
**Steps:** Follow `page-procedure.md`.

- [ ] Step 1: Read the pinned sources for credential isolation.
- [ ] Step 2: Write the page with the `credential-flow` diagram.
- [ ] Step 3: Add `// Sources:` block.
- [ ] Step 4: Add content rules to `guide-rules.yaml`.
- [ ] Step 5: Run `make check`.
- [ ] Step 6: Commit `docs(guide): credential management page`.

### Task 15: Network security

**Page:** `content/modules/ROOT/pages/admin/network-security.adoc`
**Section:** Admin guide | **Voice:** technical | **Persona:** admin | **Internal:** no
**Outline:** Default-deny NetworkPolicy per namespace. EgressFirewall with exact hostnames (no wildcards). How to add or remove allowed egress targets. Allowed hosts (Quay, GHCR, Fedora, governance endpoints, configured inference providers). Shows `network-security` diagram.
**Facts to verify:**
- Default-deny NetworkPolicy: `saw:docs/deployment-guide.md:399-461`
- EgressFirewall exact hostnames: `saw:docs/deployment-guide.md:399-461`
- All egress denied by default in OpenShell: `openshell:docs/security/best-practices.mdx:50-51`
- CNI must enforce NetworkPolicy: `openshell:docs/kubernetes/setup.mdx:12-17`
**Content rules:** `require: [NetworkPolicy, EgressFirewall, default-deny]`, `forbid: []`
**Steps:** Follow `page-procedure.md`.

- [ ] Step 1: Read the pinned sources for network security.
- [ ] Step 2: Write the page with the `network-security` diagram.
- [ ] Step 3: Add `// Sources:` block.
- [ ] Step 4: Add content rules to `guide-rules.yaml`.
- [ ] Step 5: Run `make check`.
- [ ] Step 6: Commit `docs(guide): network security page`.

### Task 16: Day-2 operations

**Page:** `content/modules/ROOT/pages/admin/day2.adoc`
**Section:** Admin guide | **Voice:** technical | **Persona:** admin | **Internal:** no
**Outline:** Monitoring (`make saw-list`, `make saw-status`, `make saw-logs`, `make status`). Upgrading (git pull and push with GitOps). Uninstalling (remove workspaces first, then `./pattern.sh make pattern-uninstall` for full install or `make quickstart-delete` for quickstart). Testing (`make lint`, `make test`, `make e2e-workspace`).
**Facts to verify:**
- Monitoring targets: `saw:README.md:526-540`
- Uninstall steps: `saw:README.md:507-524`
- Testing targets: `saw:README.md:526-540`
**Content rules:** `require: [saw-list, saw-status]`, `forbid: []`
**Steps:** Follow `page-procedure.md`.

- [ ] Step 1: Read the pinned sources for operations.
- [ ] Step 2: Write the page with commands and Check lines.
- [ ] Step 3: Add `// Sources:` block.
- [ ] Step 4: Run `make check`.
- [ ] Step 5: Commit `docs(guide): day-2 operations page`.

### Task 17: User overview

**Page:** `content/modules/ROOT/pages/user/index.adoc`
**Section:** User guide | **Voice:** technical | **Persona:** user | **Internal:** no
**Follows:** `overview-contract.md` (section overview shape and cold-reader test)
**Outline:** What the data scientist achieves in this section (sign in, configure a workspace, use an AI agent through multiple interfaces, choose an inference provider) and why it matters. Links to each user page.
**Product source hints for definitions:**
- SAW (from user perspective): `saw:README.md:306-316`
**Facts to verify:**
- User workflow overview: `saw:README.md:306-330`
**Content rules:** `require: []`, `forbid: []`
**Steps:** Follow `page-procedure.md`.

- [ ] Step 1: Read the pinned sources.
- [ ] Step 2: Write the overview page following `overview-contract.md`.
- [ ] Step 3: Add `// Sources:` block.
- [ ] Step 4: Run `make check`.
- [ ] Step 5: Commit `docs(guide): user overview`.

### Task 18: Getting started

**Page:** `content/modules/ROOT/pages/user/getting-started.adoc`
**Section:** User guide | **Voice:** technical | **Persona:** user | **Internal:** no
**Outline:** Signing in via Keycloak (`make login`). Configuring the workspace (`make saw-configure`). Verifying access to the workspace. First interaction with the agent.
**Facts to verify:**
- Login and configure: `saw:README.md:306-316`
- make login, make saw-configure: `saw:README.md:306-316`
**Content rules:** `require: [make login, make saw-configure]`, `forbid: []`
**Steps:** Follow `page-procedure.md`.

- [ ] Step 1: Read the pinned sources for user getting-started.
- [ ] Step 2: Write the page with numbered steps and Check lines.
- [ ] Step 3: Add `// Sources:` block.
- [ ] Step 4: Add content rules to `guide-rules.yaml`.
- [ ] Step 5: Run `make check`.
- [ ] Step 6: Commit `docs(guide): getting started page`.

### Task 19: Using agents

**Page:** `content/modules/ROOT/pages/user/using-agents.adoc`
**Section:** User guide | **Voice:** technical | **Persona:** user | **Internal:** no
**Outline:** The four access methods: browser UI (`make sandbox-ui`), terminal UI (`make openclaw-tui` or `make nemoclaw-tui`), GUI (`make openclaw-gui`), and shell (`openshell sandbox exec`). When to use each method. OpenClaw vs. NemoClaw.
**Facts to verify:**
- Four access methods and targets: `saw:README.md:325-330`
- openshell sandbox exec: `saw:README.md:325-330`
**Content rules:** `require: [sandbox-ui, openclaw-tui, nemoclaw-tui]`, `forbid: []`
**Steps:** Follow `page-procedure.md`.

- [ ] Step 1: Read the pinned sources for agent access methods.
- [ ] Step 2: Write the page with each method as a subsection.
- [ ] Step 3: Add `// Sources:` block.
- [ ] Step 4: Add content rules to `guide-rules.yaml`.
- [ ] Step 5: Run `make check`.
- [ ] Step 6: Commit `docs(guide): using agents page`.

### Task 20: Inference providers

**Page:** `content/modules/ROOT/pages/user/inference-providers.adoc`
**Section:** User guide | **Voice:** technical | **Persona:** user | **Internal:** no
**Outline:** Supported providers (NVIDIA Build as default, Google Gemini, Anthropic, OpenAI, OpenRouter, Ollama, custom OpenAI-compatible endpoints). How to configure a provider.
**Facts to verify:**
- Provider list: `saw:README.md:349-358`
- OpenShell provider profiles: `openshell:docs/how-it-works/providers/overview.mdx:11-18`
**Content rules:** `require: [NVIDIA Build]`, `forbid: []`
**Steps:** Follow `page-procedure.md`.

- [ ] Step 1: Read the pinned sources for providers.
- [ ] Step 2: Write the page.
- [ ] Step 3: Add `// Sources:` block.
- [ ] Step 4: Run `make check`.
- [ ] Step 5: Commit `docs(guide): inference providers page`.

### Task 21: Self-service portal

**Page:** `content/modules/ROOT/pages/user/self-service.adoc`
**Section:** User guide | **Voice:** technical | **Persona:** user | **Internal:** no
**Outline:** Creating and deleting workspaces through Red Hat Developer Hub. Choosing a deployment backend (VM, Container, Kata) and a SAW-BOM profile. Entering inference keys.
**Facts to verify:**
- Self-service flow: `saw:docs/self-service-portal.md:1-9`
- Admission policies for portal: `saw:docs/self-service-portal.md:41`
**Content rules:** `require: [Developer Hub]`, `forbid: []`
**Steps:** Follow `page-procedure.md`.

- [ ] Step 1: Read the pinned sources for self-service.
- [ ] Step 2: Write the page.
- [ ] Step 3: Add `// Sources:` block.
- [ ] Step 4: Run `make check`.
- [ ] Step 5: Commit `docs(guide): self-service portal page`.

### Task 22: Workspace backends

**Page:** `content/modules/ROOT/pages/user/workspace-backends.adoc`
**Section:** User guide | **Voice:** technical | **Persona:** user | **Internal:** no
**Outline:** VM (default, strongest isolation with a full kernel, slower start), Container (Kubernetes pods, faster starts, namespace isolation), Kata (VM-backed pod isolation, combines container speed with VM boundary). How to choose. Shows `workspace-isolation` diagram.
**Facts to verify:**
- Three backends: `saw:README.md:9-15`
- Container workspaces use OpenShell Kubernetes driver: `saw:docs/container-workspaces.md:38-53`
- Kata uses sandboxed containers operator: `saw:docs/deployment-guide.md:55-63`
**Content rules:** `require: [VM, Container, Kata]`, `forbid: []`
**Steps:** Follow `page-procedure.md`.

- [ ] Step 1: Read the pinned sources for workspace backends.
- [ ] Step 2: Write the page with the `workspace-isolation` diagram.
- [ ] Step 3: Add `// Sources:` block.
- [ ] Step 4: Add content rules to `guide-rules.yaml`.
- [ ] Step 5: Run `make check`.
- [ ] Step 6: Commit `docs(guide): workspace backends page`.

### Task 23: Reference overview

**Page:** `content/modules/ROOT/pages/reference/index.adoc`
**Section:** Reference | **Voice:** reference | **Persona:** both | **Internal:** no
**Follows:** `overview-contract.md` (section overview shape)
**Outline:** Index of reference pages with one-line descriptions.
**Content rules:** `require: []`, `forbid: []`
**Steps:** Follow `page-procedure.md`.

- [ ] Step 1: Write the overview page.
- [ ] Step 2: Add `// Sources:` block.
- [ ] Step 3: Run `make check`.
- [ ] Step 4: Commit `docs(guide): reference overview`.

### Task 24: Configuration reference

**Page:** `content/modules/ROOT/pages/reference/configuration.adoc`
**Section:** Reference | **Voice:** reference | **Persona:** admin | **Internal:** no
**Outline:** `values-global.yaml` (pattern-wide settings), `values-prod.yaml` (cluster group), `values-secret.yaml.template` (secrets template with provider keys), `overrides/saw-users.yaml` (user entries), `overrides/governance-profiles/` (custom governance profiles). Key settings and their effects.
**Facts to verify:**
- Config file purposes: `saw:README.md:627-647`
- values-secret template fields: `saw:README.md:114-164`
**Content rules:** `require: [values-global.yaml, values-secret.yaml]`, `forbid: []`
**Steps:** Follow `page-procedure.md`.

- [ ] Step 1: Read the pinned sources for configuration files.
- [ ] Step 2: Write the page as a reference with key-value descriptions.
- [ ] Step 3: Add `// Sources:` block.
- [ ] Step 4: Add content rules to `guide-rules.yaml`.
- [ ] Step 5: Run `make check`.
- [ ] Step 6: Commit `docs(guide): configuration reference page`.

### Task 25: SAW-BOM profiles

**Page:** `content/modules/ROOT/pages/reference/bom-profiles.adoc`
**Section:** Reference | **Voice:** reference | **Persona:** both | **Internal:** no
**Outline:** The four profiles (`data-science` as default with notebook + cuda-dev, `custom-inference`, `personal-assistant`, `ci-nvidia`) with their workspace, sandbox, and provider settings. How to create a custom profile.
**Facts to verify:**
- Profile names and contents: `saw:charts/saw-bom/profiles/`
- BOM profile structure: `saw:charts/saw-bom/`
**Content rules:** `require: [data-science, SAW-BOM]`, `forbid: []`
**Steps:** Follow `page-procedure.md`.

- [ ] Step 1: Read the pinned sources for BOM profiles.
- [ ] Step 2: Write the page as a reference.
- [ ] Step 3: Add `// Sources:` block.
- [ ] Step 4: Add content rules to `guide-rules.yaml`.
- [ ] Step 5: Run `make check`.
- [ ] Step 6: Commit `docs(guide): SAW-BOM profiles page`.

### Task 26: Make targets

**Page:** `content/modules/ROOT/pages/reference/make-targets.adoc`
**Section:** Reference | **Voice:** reference | **Persona:** both | **Internal:** no
**Outline:** All Make targets grouped by function: setup (`make saw-init`), user management (`make keycloak-add-users`, `make keycloak-password`, `make keycloak-reset-password`, `make keycloak-harden`), workspace operations (`make login`, `make saw-configure`, `make sandbox-ui`, `make openclaw-tui`, `make nemoclaw-tui`, `make openclaw-gui`), governance (`make governance-profile-add/remove/create/list`), monitoring (`make saw-list`, `make saw-status`, `make saw-logs`, `make status`), testing (`make lint`, `make test`, `make e2e-workspace`), cleanup (`make quickstart-delete`, `./pattern.sh make pattern-uninstall`).
**Facts to verify:**
- Make targets: `saw:README.md` (scattered sections), `saw:Makefile`
**Content rules:** `require: []`, `forbid: []`
**Steps:** Follow `page-procedure.md`.

- [ ] Step 1: Read the pinned Makefile and README for all targets.
- [ ] Step 2: Write the page as a grouped reference table.
- [ ] Step 3: Add `// Sources:` block.
- [ ] Step 4: Run `make check`.
- [ ] Step 5: Commit `docs(guide): make targets page`.

### Task 27: Security model

**Page:** `content/modules/ROOT/pages/reference/security.adoc`
**Section:** Reference | **Voice:** reference | **Persona:** both | **Internal:** no
**Outline:** The seven security layers in detail: (1) isolation (VM or namespaces per user), (2) Keycloak OIDC sign-in, (3) owner-only access to web UIs, (4) keys outside the sandbox in default proxy mode; direct mode mounts keys into the VM, (5) default-deny NetworkPolicy + EgressFirewall, (6) fail-closed governance service, (7) OCSF audit events with optional signed receipts. How the layers compose. OpenShell's four enforcement layers (network, filesystem, process, credentials) as the sandbox boundary.
**Facts to verify:**
- Seven SAW layers: `saw:README.md:548-564`
- Four OpenShell enforcement layers: `openshell:docs/security/best-practices.mdx:28-35`
- OCSF audit: `openshell:docs/observability/`
- RBAC roles: `saw:docs/deployment-guide.md:85-92`
- In proxy mode, agents do not receive provider keys, while direct mode mounts keys into the VM: `saw:docs/credential-isolation.md:1-15`
**Content rules:** `require: [seven layers, fail-closed, OCSF]`, `forbid: []`
**Steps:** Follow `page-procedure.md`.

- [ ] Step 1: Read the pinned sources for security.
- [ ] Step 2: Write the page as a layered reference.
- [ ] Step 3: Add `// Sources:` block.
- [ ] Step 4: Add content rules to `guide-rules.yaml`.
- [ ] Step 5: Run `make check`.
- [ ] Step 6: Commit `docs(guide): security model page`.

### Task 28: Troubleshooting

**Page:** `content/modules/ROOT/pages/reference/troubleshooting.adoc`
**Section:** Reference | **Voice:** reference | **Persona:** both | **Internal:** no
**Outline:** Common issues by symptom (VM does not start, login fails, sandbox unreachable, governance blocks an operation, egress denied), diagnostic commands (`make saw-logs`, `make saw-status`, `oc get events`), and fixes. References to the pages that cover each topic in depth.
**Facts to verify:**
- Diagnostic commands: `saw:README.md:526-540`
- Status and logs targets: `saw:README.md:526-540`
**Content rules:** `require: []`, `forbid: []`
**Steps:** Follow `page-procedure.md`.

- [ ] Step 1: Read the pinned sources for troubleshooting hints.
- [ ] Step 2: Write the page as a symptom-to-fix reference.
- [ ] Step 3: Add `// Sources:` block.
- [ ] Step 4: Run `make check`.
- [ ] Step 5: Commit `docs(guide): troubleshooting page`.
