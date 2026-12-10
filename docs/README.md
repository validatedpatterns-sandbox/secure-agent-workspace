# Secure Agent Workspace — documentation

The Secure Agent Workspace (SAW) runs a per-user AI agent sandbox inside a
KubeVirt VM on OpenShift, deployed with Red Hat Validated Patterns and Argo CD
and governed by an admin-controlled policy. This folder is the reference documentation;
the repository [`README.md`](../README.md) has the pattern overview, the
quickstart, and the supported-provider and secrets tables.

## Start here

| Doc | What it covers |
|---|---|
| [Secure Agent Workspace guide](https://validatedpatterns-sandbox.github.io/secure-agent-workspace/guide/index.html) | Browse the admin, user, architecture, and reference pages |
| [Deployment guide](deployment-guide.md) | End-to-end deployment (GitOps and quickstart), network architecture, operator quick reference, live test |
| [Self-service portal — user guide](rhdh-user-guide.md) | Step-by-step: request a workspace from Red Hat Developer Hub, open its sandbox, and verify each step |

## Architecture & reference

| Doc | What it covers |
|---|---|
| [Architecture alignment](architecture-alignment.md) | How this implementation maps to NVIDIA's Secure Agent Workspace reference design — implemented, partial, and gaps |
| [Credential isolation](credential-isolation.md) | How provider keys and admin mTLS keys stay out of VM root: namespace credential proxy, `-meta` Secrets, per-apply admin CA, saw-relay, migration and rotation |
| [BOM architecture](bom-architecture.md) | Visual overview of how a SAW is assembled from its Bill of Materials |
| [Versioned BOM installer](versioned-bom-installer.md) | The in-VM installer: what runs where, namespaces, upgrading, live inputs, signing, pruning |
| [Provider and driver support matrix](provider-driver-support-matrix.md) | SAW TP validation results for OpenAI, Anthropic, and NVIDIA with Podman and Kubernetes drivers |
| [Self-service portal (RHDH)](self-service-portal.md) | The Developer Hub portal: components, request flow, RBAC, keys, sandbox web UIs, settings |

## Governance (choose one engine)

| Doc | What it covers |
|---|---|
| [Governance interceptor](governance-interceptor.md) | The default engine — policy served from `charts/governance-policy` ConfigMaps |
| [APF governance](apf.md) | NVIDIA Agent Policy Fabric — the same policy served from a signed bundle (monotonic `policy_revision`) |

## Features & how-to

[Optional Trustee setup](trustee.md) explains the global switch, shared
overrides, certificate prerequisites, operator installation, and current scope.
[Registration credential staging](trustee-credential-bridge.md) covers scoped
Vault-to-KBS mappings, automatic reloads, and failure/retirement behavior.
[Confidential supervisor credentials](confidential-supervisor.md) covers the
three hardware profiles, measured launches, native resolution and qualification.

| Doc | What it covers |
|---|---|
| [Harness bundles](harness-bundles.md) | Ship skills, MCP servers and tool plugins into a sandbox |
| [Testing](testing.md) | Run tests, choose fixtures, control runtime, and select CI coverage |
| [Custom inference](custom-inference.md) | Point a SAW at your own OpenAI-compatible server (vLLM, Ollama, …) |
| [Two-profile demo](demo-two-profiles.md) | Personal assistant (VM, on-cluster email/chat/calendar) and an opencode agentic SDLC (container, one GitHub repository) |
| [Container runtime](container-runtime.md) | Podman gateway disks for SAW VMs |
| [Container images](container-images.md) | CI-published images, mirroring, registries, retained Quay dependencies |
| [arm64 clusters](arm64.md) | Run on arm64 (GB200 / Grace): multi-arch images, golden image and interceptor builds |
| [Signing](signing.md) | What is signed and how — installer bundle, BOM components, APF policy, images |

## Operations

| Doc | What it covers |
|---|---|
| [Network troubleshooting](troubleshooting.md) | Debugging egress, NetworkPolicy, EgressFirewall, routes, the credential proxy, relay access and cleanup |

## Common tasks

| I want to… | See |
|---|---|
| Deploy the whole pattern end to end | [deployment-guide](deployment-guide.md) |
| Deploy on an arm64 cluster | [arm64](arm64.md) |
| Let users request their own workspace | [self-service-portal](self-service-portal.md) + [rhdh-user-guide](rhdh-user-guide.md) |
| Create a harness bundle (skills / MCP / tools) | [harness-bundles](harness-bundles.md) |
| Use my own model server | [custom-inference](custom-inference.md) |
| Build or mirror the container images | [container-images](container-images.md) |
| Build or select a supported gateway VM disk | [container-runtime](container-runtime.md) |
| Apply a new installer / OpenShell version to a VM | [versioned-bom-installer → Upgrading](versioned-bom-installer.md#upgrading) |
| Turn on signed policy, or switch governance engine | [apf](apf.md) + [governance-interceptor](governance-interceptor.md) |
| Rotate a provider key, the proxy CA or gateway PKI | [credential-isolation → Migration and rotation](credential-isolation.md#rotation-operations) |
| Sign images, bundles and policy | [signing](signing.md) |
| Debug egress / NetworkPolicy / routes | [troubleshooting](troubleshooting.md) |
| See how this maps to NVIDIA's reference design | [architecture-alignment](architecture-alignment.md) |
