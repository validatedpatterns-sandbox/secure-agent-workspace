# Secure Agent Workspace guide spec

## Why

**Problem.** AI agents are most useful when they can read files, install packages, call APIs, and use credentials, but they should get that capability without unrestricted access to your data, secrets, or network. (`openshell:README.md:24`) Teams that want to give each user such an agent on a shared cluster also need sign-in, owner-only access, and provider keys kept outside the agent. (`saw:README.md:3-6`)

**Outcome.** A platform administrator finishes this guide with a running SAW deployment on OpenShift where every user gets an isolated agent workspace, provider keys stay outside the agent, a fail-closed governance service approves gateway operations, and container gateways and sandboxes export OCSF audit events (best-effort). (`saw:README.md:3-6`, `saw:README.md:566-583`, `saw:docs/governance-interceptor.md:195-230`) A user finishes the guide able to sign in, pick an inference provider, and work with an AI agent through a browser, a terminal, or a GUI, inside a workspace whose boundaries they do not need to manage. (`saw:README.md:3-6`, `saw:README.md:339-363`, `saw:README.md:376-388`) A platform or AI engineer finishes it able to extend the deployment with custom inference, GPU and arm64 clusters, the Kata runtime, and their own images and harness bundles. (`saw:README.md:296-305`, `saw:README.md:401-404`, `saw:docs/gpu-passthrough.md:3-11`, `saw:docs/arm64.md:3`, `saw:docs/container-images.md:3-6`, `saw:docs/harness-bundles.md:3-8`)

**Components.**

- *Secure Agent Workspace (SAW)* is a Red Hat Validated Pattern that deploys and manages isolated AI agent workspaces on OpenShift. It wires together identity, secrets, governance, and GitOps so that each user's agent runs inside its own boundary with only the access the platform administrator approved. (`saw:README.md:3-6`, `saw:README.md:16-18`)
- *OpenShell* is an open-source runtime that runs autonomous AI agents inside sandboxes with kernel-level enforcement. It has three parts: a gateway that manages sandbox lifecycles, a supervisor on the trusted side of the sandbox boundary that mediates gateway communication, and the sandbox itself where the agent runs. OpenShell supplies credential placeholders to agents and adds the real credentials only to requests for approved endpoints. (`openshell:README.md:24`, `openshell:docs/about/architecture.mdx:13-24`)
- *SAW proxy mode*, the default, keeps provider keys in a credential proxy in the workspace namespace, outside the VM; SAW also offers a direct mode that places provider keys in the VM. (`saw:docs/credential-isolation.md:1-15`)
- *OpenClaw* is the AI agent a workspace runs; in a `nemoclaw` sandbox, NemoClaw starts and manages the agent. No pinned source of their own defines them further (open question). (`saw:README.md:4`, `saw:README.md:69`, `saw:docs/bom-architecture.md:136`)
- *OpenShift* is Red Hat's Kubernetes container platform. SAW uses OpenShift Virtualization for VM workspaces, optionally OpenShift sandboxed containers (Kata), which run containerized applications in lightweight virtual machines, for container workspaces, and OVN-Kubernetes for the egress firewall and network policy. (`openshift-docs:welcome/ocp-overview.adoc:12-26`, `openshift-docs:sandboxed_containers/about-openshift-sandboxed-containers.adoc:10`, `saw:README.md:8-14`, `saw:docs/deployment-guide.md:406`)

**Fit.** SAW is the deployment and integration layer. Argo CD deploys the platform from your fork: operators, Vault, External Secrets, Keycloak, the governance service and the self-service portal, and each user entry becomes a workspace. OpenShell supplies the sandbox runtime and gateway; OpenShift supplies the cluster and the workspace backends. (`saw:README.md:60-72`, `saw:docs/container-workspaces.md:38-53`, `openshell:docs/security/best-practices.mdx:28-35`)

**Why this combination.** OpenShell can run standalone or in a Kubernetes deployment, with authentication and policy controls. SAW provides an OpenShift pattern that integrates the runtime with per-user workspaces, identity, secrets, governance, and GitOps, where everything, including users, comes from Git. Choose the pattern when you want these components deployed and managed together, rather than assembling and operating each integration separately. (`saw:README.md:60-72`, `saw:README.md:566-582`, `openshell:docs/kubernetes/openshift.mdx:30-39`, `openshell:docs/how-it-works/policies/overview.mdx:11-14`, `openshell:docs/how-it-works/gateways/authentication.mdx:283-298`)

**Status and limits.** SAW is a Red Hat Validated Pattern. It requires OpenShift 4.22 or later on x86_64 or arm64 with OVN-Kubernetes and cluster-admin access for the install. Each VM workspace needs 4 CPU, 8 GiB RAM, and 40 GiB storage; the platform itself needs at least 8 CPU, 16 GiB RAM, and 50 GiB storage. Kata is under private qualification, and the confidential supervisor is under qualification. (`saw:README.md:16-18`, `saw:README.md:88-99`, `saw:docs/kata-workspaces.md:3`, `saw:docs/confidential-supervisor.md:7-10`)

## Start page outline

1. Outcome first: what a running SAW deployment gives the organization (Problem + Outcome slots).
2. What the parts are: one definition each for SAW, OpenShell, OpenShift, and the supported SAW agent types, OpenClaw and NemoClaw (Components slot), each passing the four definition tests.
3. How they fit and why together: SAW as the deployment pattern, OpenShell as the sandbox runtime, and OpenShift as the platform (Fit + Why this combination slots), with the `saw-architecture` diagram.
4. Ways to run it: full deployment (Validated Patterns + Argo CD) or quickstart (single VM, no Argo CD), with links to the respective pages.
5. Status and limits: Validated Pattern status, cluster requirements.
6. Where to go next: one entry per persona (admin: start with prerequisites; user: start with getting started), then the baseline note.

## Purpose

This guide teaches platform administrators how to deploy, configure, and operate SAW on OpenShift, teaches users how to sign in and use agent workspaces for their daily work, and teaches platform and AI engineers how to extend SAW: custom inference profiles, GPU and arm64 clusters, the Kata and confidential runtimes, and the images and harness bundles that workspaces run.

## Persona journeys

**Administrator.** Starts with the prerequisites (cluster, tools, accounts), installs SAW through the full or quickstart path, adds users and configures their workspaces, sets governance profiles and network policies, manages credentials, and operates the platform day to day (monitoring, upgrades, teardown).

**User.** Starts with signing in and configuring their workspace, then uses an agent through the browser, terminal, or GUI, picks an inference provider, and optionally creates workspaces through the self-service portal.

**Platform/AI engineer.** Starts from a running SAW deployment and extends it: authors custom inference profiles, enables GPU passthrough and arm64 clusters, turns on the Kata runtime and the confidential supervisor with Trustee, and builds, signs, and pins the container images and harness bundles that workspaces run.

## Pages

### Overview section (concepts voice)

1. **Start page** (`content/modules/ROOT/pages/index.adoc`). The why card content (see outline above). Follows `overview-contract.md`.

2. **Architecture** (`content/modules/ROOT/pages/architecture.adoc`). The three OpenShell components (gateway, supervisor, sandbox) and how SAW wires them into OpenShift. The three workspace backends (VM, Container, Kata) and their isolation trade-offs. Namespace layout. The `saw-architecture` and `workspace-isolation` diagrams. Source hints: `saw:README.md:66-82`, `saw:README.md:9-15`, `openshell:docs/about/architecture.mdx:18-24`.

### Admin guide section (technical voice)

3. **Admin overview** (`content/modules/ROOT/pages/admin/index.adoc`). What the administrator achieves in this section and why it matters. Follows `overview-contract.md`. Source hints: `saw:README.md:1-6`.

4. **Prerequisites** (`content/modules/ROOT/pages/admin/prerequisites.adoc`). Cluster requirements (OpenShift version, CNI, CPU/RAM/storage), required CLI tools (`oc`, `helm`, `jq`, `curl`, `openssl`, `uv`, Podman, `openshell`), accounts and access (cluster-admin, inference provider API keys). Source hints: `saw:README.md:89-102`.

5. **Installation** (`content/modules/ROOT/pages/admin/installation.adoc`). The five-step install with Validated Patterns and Argo CD: fork and clone, `oc login`, `make saw-init`, add API keys, `./pattern.sh make install`. Each step with copy-paste commands and a Check line. The five deployment phases as context. Source hints: `saw:README.md:114-164`, `saw:docs/deployment-guide.md:66-247`.

6. **Quickstart** (`content/modules/ROOT/pages/admin/quickstart.adoc`). Single VM workspace without Argo CD using Make targets. When to use this path (evaluation, demos) versus the full install. Source hints: `saw:README.md:456-505`.

7. **User management** (`content/modules/ROOT/pages/admin/user-management.adoc`). Adding users to `overrides/saw-users.yaml`, creating Keycloak accounts (`make keycloak-add-users`), setting passwords, removing users (with `pruneOnRemove`), Keycloak hardening. Source hints: `saw:README.md:166-192`, `saw:README.md:293-299`, `saw:README.md:576-601`.

8. **Governance** (`content/modules/ROOT/pages/admin/governance.adoc`). What the governance interceptor does (fail-closed evaluation of explicitly bound control-plane RPCs). Managing profiles with `make governance-profile-add/remove/create/list`. Profile YAML structure. The `governance-flow` diagram. Source hints: `saw:docs/deployment-guide.md:539-547`, `openshell:docs/how-it-works/policies/overview.mdx:14-33`.

9. **Credential management** (`content/modules/ROOT/pages/admin/credentials.adoc`). How provider keys flow through the credential proxy in default proxy mode, and how direct mode mounts keys into the VM. The `credential-flow` diagram. Source hints: `saw:docs/credential-isolation.md:1-15`, `openshell:docs/about/architecture.mdx:15`.

10. **Network security** (`content/modules/ROOT/pages/admin/network-security.adoc`). Default-deny NetworkPolicy per namespace. EgressFirewall with exact hostnames. How to add or remove allowed egress targets. The `network-security` diagram. Source hints: `saw:docs/deployment-guide.md:399-461`, `openshell:docs/security/best-practices.mdx:50-51`.

11. **Day-2 operations** (`content/modules/ROOT/pages/admin/day2.adoc`). Monitoring (`make saw-list`, `make saw-status`, `make saw-logs`), upgrading (git pull and push), uninstalling (remove workspaces first, then pattern-uninstall or quickstart-delete). Source hints: `saw:README.md:507-540`.

### User guide section (technical voice)

12. **User overview** (`content/modules/ROOT/pages/user/index.adoc`). What the User achieves in this section and why it matters. Follows `overview-contract.md`. Source hints: `saw:README.md:306-316`.

13. **Getting started** (`content/modules/ROOT/pages/user/getting-started.adoc`). Signing in via Keycloak (`make login`), configuring the workspace (`make saw-configure`), verifying access. Source hints: `saw:README.md:306-316`.

14. **Using agents** (`content/modules/ROOT/pages/user/using-agents.adoc`). The four access methods: browser UI (`make sandbox-ui`), terminal UI (`make openclaw-tui` or `make nemoclaw-tui`), GUI (`make openclaw-gui`), and shell (`openshell sandbox exec`). When to use each. Source hints: `saw:README.md:325-330`.

15. **Inference providers** (`content/modules/ROOT/pages/user/inference-providers.adoc`). Supported providers (NVIDIA Build, Gemini, Anthropic, OpenAI, OpenRouter, Ollama, custom). How to configure a provider. Source hints: `saw:README.md:349-358`.

16. **Self-service portal** (`content/modules/ROOT/pages/user/self-service.adoc`). Creating and deleting workspaces through Red Hat Developer Hub. Choosing a deployment backend (VM, Container, Kata) and a SAW-BOM profile. Source hints: `saw:docs/self-service-portal.md:1-9`.

17. **Workspace backends** (`content/modules/ROOT/pages/user/workspace-backends.adoc`). VM (default, strongest isolation, slower start), Container (Kubernetes pods, faster starts), Kata (VM-backed pod isolation). How to choose. The `workspace-isolation` diagram. Source hints: `saw:README.md:9-15`.

### Platform/AI engineer section (technical voice)

Added by the 2026-12-15 evolve run. Persona `platform`, entry page `platform/index`.

24. **Platform overview** (`content/modules/ROOT/pages/platform/index.adoc`). What a platform or AI engineer achieves in this section and when they need it (after the Administrator has a running deployment). Follows `overview-contract.md`. Source hints: `saw:README.md`, `saw:docs/README.md`.

25. **Custom inference** (`content/modules/ROOT/pages/platform/custom-inference.adoc`). Authoring a custom inference profile: the SAW-BOM profile files, the provider and sandbox settings, the governance profile it needs, and how users then select it. Source hints: `saw:docs/custom-inference.md`, `saw:charts/saw-bom/profiles/custom-inference/`, `saw:README.md` (Custom inference provider).

26. **GPU and arm64** (`content/modules/ROOT/pages/platform/gpu-and-arm64.adoc`). GPU passthrough to workspaces and running SAW on arm64 clusters: requirements, settings, and checks. Source hints: `saw:docs/gpu-passthrough.md`, `saw:docs/arm64.md`.

27. **Kata and confidential workspaces** (`content/modules/ROOT/pages/platform/kata-confidential.adoc`). Enabling the Kata runtime (`make kata-enable`, `make kata-status`), single-node limits, the confidential supervisor, and Trustee attestation and the credential bridge, with what each adds over the default backends. Source hints: `saw:docs/kata-workspaces.md`, `saw:docs/confidential-supervisor.md`, `saw:docs/trustee.md`, `saw:docs/trustee-credential-bridge.md`.

28. **APF governance** (`content/modules/ROOT/pages/platform/apf-governance.adoc`), deferred (open question 3). Planned scope, to be revised once the APF scope is settled: the signed policy bundle, `make apf-keys`, `make apf-bundle`, workspace inputs, and how it differs from the shared governance interceptor. Source hints: `saw:docs/apf.md`, `saw:README.md` (Governance with APF).

29. **Images and harness bundles** (`content/modules/ROOT/pages/platform/images-and-bundles.adoc`). The container images workspaces run, how they are built and pinned by digest, harness bundles, and image signing and verification. Source hints: `saw:docs/container-images.md`, `saw:docs/harness-bundles.md`, `saw:docs/signing.md`.

### Reference section (reference voice)

18. **Reference overview** (`content/modules/ROOT/pages/reference/index.adoc`). Index of reference pages. Follows `overview-contract.md`.

19. **Configuration reference** (`content/modules/ROOT/pages/reference/configuration.adoc`). `values-global.yaml`, `values-prod.yaml`, `values-secret.yaml.template`, `overrides/saw-users.yaml`, `overrides/governance-profiles/`. Key settings and their effects. Source hints: `saw:README.md:627-647`.

20. **SAW-BOM profiles** (`content/modules/ROOT/pages/reference/bom-profiles.adoc`). The four profiles (`data-science`, `custom-inference`, `personal-assistant`, `ci-nvidia`) with their workspace, sandbox, and provider settings. How to create a custom profile. Source hints: `saw:charts/saw-bom/profiles/`.

21. **Make targets** (`content/modules/ROOT/pages/reference/make-targets.adoc`). All Make targets grouped by function (setup, user management, workspace operations, Keycloak, governance, monitoring, testing, cleanup). Source hints: `saw:README.md` (scattered), `saw:Makefile`.

22. **Security model** (`content/modules/ROOT/pages/reference/security.adoc`). The seven security layers in detail: isolation, identity, owner-only access, credential isolation, network policy, governance, audit. How they compose. Source hints: `saw:README.md:548-564`, `openshell:docs/security/best-practices.mdx:28-35`.

23. **Troubleshooting** (`content/modules/ROOT/pages/reference/troubleshooting.adoc`). Common issues by symptom, diagnostic commands, and fixes. Source hints: `saw:README.md:526-540`.

## Diagrams

| Name | What it shows | Used on |
|---|---|---|
| `saw-architecture` | High-level SAW architecture: OpenShell gateway, supervisor, and sandbox inside an OpenShift cluster, with Keycloak, Vault/External Secrets, Argo CD, and the user's workstation. Connections show which component calls which. | Start page, Architecture |
| `workspace-isolation` | The three workspace backends (VM, Container, Kata) side by side, showing the isolation boundary of each: a full VM with its own kernel, a Pod with network and namespace isolation, and a Kata Pod with a lightweight VM around the container. | Architecture, Workspace backends |
| `credential-flow` | The path of a provider key from `values-secret.yaml` through Vault, External Secrets Operator, the namespace credential proxy, and into the outbound HTTPS request, with the sandbox boundary drawn to show the key never crosses it. | Credential management |
| `network-security` | A SAW namespace with default-deny NetworkPolicy and EgressFirewall, showing allowed egress targets (inference provider, Quay, GHCR, governance endpoint) and blocked traffic. | Network security |
| `governance-flow` | The governance interceptor sitting between the sandbox and the gateway, checking each operation against the active profile before forwarding or blocking it. | Governance |

## Captured visuals

None proposed. All SAW user-facing interfaces (Keycloak login, Red Hat Developer Hub portal, OpenClaw TUI and GUI, sandbox browser UI) run inside the OpenShift platform and cannot be started in a throwaway container environment. The `openshell` CLI can run standalone, but in the SAW context users interact through Make targets that connect to a running cluster. See open questions.

## Internal part

None.

## Open questions

1. **Platform-only UIs.** Captured visuals are out of scope because SAW's UIs run only inside OpenShift. If the author has access to a running SAW deployment, screenshots could be added manually. Alternatively, the openshell CLI running locally (not in the SAW context) could demonstrate sandbox creation and policy enforcement, but that would show OpenShell standalone rather than SAW.

2. **OpenShift version discrepancy.** SAW requires OpenShift 4.22+ (`saw:README.md:89-100`), while OpenShell documents 4.19+ (`openshell:docs/kubernetes/openshift.mdx:24-26`). SAW's higher requirement likely comes from other dependencies (Virtualization operator version, RHBK version). The guide should state SAW's requirement (4.22+) and note it subsumes OpenShell's requirement.

3. **Governance interceptor vs. APF.** Author decision 2026-12-15 (ruling R14): until the APF scope in SAW PR #228 is settled, pages say only that the shared governance interceptor governs all workspaces by default, container and Kata workspaces always use it, and APF is available for VM workspaces only. The APF governance page is deferred.

4. **OpenClaw and NemoClaw sources.** Neither has a pinned source of its own in the baseline, so pages define them only by their role in SAW (`saw:README.md:4,69`, `saw:docs/bom-architecture.md:136`). Pin their repositories or documentation to define them fully.

## Approaches

One approach: a linear guide following the deployment lifecycle (admin) and usage lifecycle (user), with shared overview and reference sections. This matches the natural flow (the admin must deploy before users can use it) and the two personas. There is no alternative that serves both personas better; a single-persona guide would leave half the audience without a path.
