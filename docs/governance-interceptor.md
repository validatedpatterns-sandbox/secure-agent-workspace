# Governance Interceptor — Policy Enforcement Flow

## Overview

The governance interceptor enforces admin-controlled policies on AI agent sandboxes. It runs as a Kubernetes pod and intercepts gRPC calls from the OpenShell gateway to enforce which providers, sandbox configurations, and operations are allowed.

The architecture separates **policy data** from the **interceptor application**, allowing admins to add or remove provider profiles by simply dropping YAML files into a Git repository.

## Architecture

```
+-----------------------------+
|  Git Repository             |
|  charts/governance-policy/  |
|    profiles/github.yaml     |
|    profiles/nvidia.yaml     |
|    profiles/slack.yaml      |
|    policy.yaml              |
+----------+------------------+
           | git push
           v
+-----------------------------+
|  ArgoCD                     |
|  governance-policy app      |
+----------+------------------+
           | sync
           v
+-----------------------------+      +---------------------------------+
| ConfigMaps                  |      |  governance-interceptor pod     |
|  governance-interceptor-    | ---> |    mounts /config/policy/       |
|    policy (sandbox policy)  |      |    mounts /config/profiles/     |
|  governance-interceptor-    |      |    file watcher detects changes |
|    profiles (provider YAML) |      |    reloads policy in-place      |
+-----------------------------+      +----------+----------------------+
                                                |
                                                | gRPC: Describe / Evaluate
                                                | push propagation on reload
                                                v
                                     +----------------------------+
                                     |  OpenShell Gateway (VM)    |
                                     |    intercepts CreateSandbox|
                                     |    intercepts CreateProvider|
                                     |    intercepts UpdateConfig  |
                                     |    allow / deny + audit log |
                                     +----------------------------+
```

## Components

### governance-policy chart

Contains only policy data — no application code.

- `policy.yaml` — sandbox filesystem and process policy (landlock rules, read-only paths, run-as-user)
- `profiles/*.yaml` — provider profile definitions (one file per provider)
- `templates/configmap.yaml` — Helm template that auto-discovers all `profiles/*.yaml` via glob

The ConfigMap template uses `{{ .Files.Glob "profiles/*.yaml" }}` to include every profile file automatically. Adding a new provider is just dropping a YAML file — no `values.yaml` edit needed.

**Two ConfigMaps are created:**

| ConfigMap | Content | Mount path |
|---|---|---|
| `governance-interceptor-policy` | `policy.yaml` (sandbox policy) | `/config/policy/` |
| `governance-interceptor-profiles` | All `profiles/*.yaml` files and the `deploymentProfiles` value | `/config/profiles/` |

### governance-interceptor chart

Contains the interceptor application deployment.

- Deployment pulls the interceptor container image
- Mounts both ConfigMaps as directory volumes (not subPath — enables kubelet auto-sync)
- Exposes a gRPC service on port 18081
- The interceptor connects back to the gateway endpoint for push propagation

### Provider profile format

Each profile is a YAML file named after the provider ID (filename = profile ID on the gateway).
Profiles use OpenShell's provider profile schema. Set `id` to the filename: the interceptor
overwrites it from the filename anyway, but OpenShell's own parser requires it.

All profiles live in the `governance-policy` chart, the only place one is defined:
`profiles/*.yaml` (the pattern's catalog) and `deploymentProfiles` (a deployment's own, such
as its custom inference host), served together from the `governance-interceptor-profiles`
ConfigMap. A deployment sets `deploymentProfiles` in `overrides/governance-profiles.yaml`,
the values file the `governance-policy` application adds (`values-prod.yaml`
`extraValueFiles`); `make apf-bundle` signs the same merge. A deployment profile cannot reuse a
shipped id, its id is at most 19 characters (it is the OpenShell provider type and name), and
every endpoint states `host`, `port`, `protocol` and `enforcement`; the chart refuses to
render otherwise. The gateway always takes its profiles from the interceptor; there is no
deployment without it, and the installer imports none.

### Upgrading from `overrides/governance-profiles/`

Earlier releases published a deployment's own profiles from a kustomize directory,
`overrides/governance-profiles/`, through a second application
(`governance-extra-profiles`) and a second ConfigMap projected into the interceptor. Both
are gone. Before syncing this release:

1. **Move your profiles.** Copy each profile in your fork's `overrides/governance-profiles/`
   into `deploymentProfiles` in `overrides/governance-profiles.yaml`, keyed by its id. For
   `custom-inference`, `endpoints` alone is enough (the chart supplies the rest). Nothing
   reads the old directory: a `custom-inference` host left there comes back as the chart's
   placeholder, `api.inference.example.com`, and its providers are refused
   (`ProviderProfileMismatch` in containers) until the host is set again.
2. **Re-approve container boundaries.** The reviewed boundary of a container workspace
   hashes the interceptor Deployment and the `governance-interceptor-profiles` ConfigMap.
   This release changes both (no projected volume; the deployment profiles move into that
   ConfigMap), so every enrolled container workspace reports `ChangedBoundary` until the
   platform owner approves the new fingerprints, whether or not it uses a deployment
   profile. Plan that review before rollout. From now on a deployment profile is inside the
   reviewed boundary, so each later change to `overrides/governance-profiles.yaml` needs the
   same approval (previously its ConfigMap was outside it).
3. **VM installers** need no image change: the signed manifest covers the same files as
   before, so golden images' `verify-bundle` accepts the new bundle under `enforce`.
   Profiles earlier installers imported stay while a provider of their type remains (see
   [Removing things from a profile](versioned-bom-installer.md#removing-things-from-a-profile)).

```yaml
id: github
display_name: GitHub
description: GitHub API and Git operations
category: source_control
endpoints:
  - host: api.github.com
    port: 443
    protocol: rest
    enforcement: enforce
    access: read-write
binaries: [/usr/bin/gh, /usr/local/bin/gh]
```

## gRPC Protocol

The interceptor implements the `GatewayInterceptor` gRPC service with three RPCs:

### Describe

Called by the gateway at startup and on refresh. Returns the interceptor's manifest — which RPCs it wants to intercept and what phases it operates in.

```
Gateway ---Describe---> Interceptor
       <---Manifest---
```

The manifest declares bindings:
- `CreateSandbox` — phases: `modify_operation`, `validate`
- `CreateProvider` — phase: `validate`
- `UpdateConfig` — phase: `validate`
- `SubmitPolicyAnalysis` — phase: `validate`

### Evaluate

Called on every intercepted gRPC request. The interceptor receives the operation payload and returns an allow/deny decision with optional patches.

```
User ---CreateProvider---> Gateway ---Evaluate---> Interceptor
                                  <---allow/deny--
     <---success/error---
```

For `CreateSandbox`, the interceptor operates in two phases:
1. **modify_operation** — injects signed sandbox policy (filesystem rules, landlock config, process constraints) as patches to the request
2. **validate** — verifies the sandbox configuration meets governance requirements

For `CreateProvider`, the interceptor checks if the provider type matches an approved profile. If the provider type is not in the loaded profiles, the request is denied.

### SnapshotProviderProfiles

Called by the gateway to fetch the current set of provider profiles from the interceptor. This is how the gateway's `provider list-profiles` command gets its data.

## Policy Propagation Flow

### Adding a new provider profile

1. Admin creates `charts/governance-policy/profiles/jira.yaml`
   and adds each exact external endpoint host to `charts/openshell-saw/values.yaml`
   `egress.allow` (or `egress.extraAllow` for a site-specific host). An in-cluster
   endpoint also needs `networkPolicy.extraEgress` for its namespace, pods, and
   port. CI checks shipped profile hosts and ports against the chart allowlist.
2. Admin commits and pushes to Git
3. ArgoCD detects the change and syncs the `governance-policy` application
4. The `governance-interceptor-profiles` ConfigMap is updated with the new key
5. Kubelet syncs the mounted ConfigMap volume into the interceptor pod (~60s)
6. The interceptor's file watcher detects the change and reloads policy in-place
7. The interceptor pushes the updated manifest to the gateway via the gateway endpoint
8. The gateway now enforces the new profile — no restart needed

Typical end-to-end propagation: **15–60 seconds**.

### Removing a provider profile

Same flow in reverse — delete the file, push, and the profile is removed from enforcement.

### How the gateway connects

The gateway VM is configured via `gateway.toml` (rendered by the openshell-saw chart's cloud-init):

```toml
[openshell]
version = 2              # OpenShell 0.1.x gateway.toml schema

[openshell.gateway]
compute_driver = "podman"
provider_profile_sources = [
  { type = "interceptor", name = "governance" },
]

[[openshell.gateway.interceptors]]
name           = "governance"
grpc_endpoint  = "http://governance-interceptor.<namespace>.svc.cluster.local:18081"
failure_policy = "fail_closed"
binding_policy = "allowlist"

[[openshell.gateway.interceptors.bindings]]
rpc = "openshell.v1.OpenShell/CreateSandbox"
phases = ["modify_operation", "validate"]

[[openshell.gateway.interceptors.bindings]]
rpc = "openshell.v1.OpenShell/CreateProvider"
phases = ["validate"]
```

The interceptor must be built from the same OpenShell release as the gateways (0.1.x negotiates `PeerMetadata`), and for 0.1.x (0.1.10 included) it carries a two-line patch for [NVIDIA/OpenShell#3929](https://github.com/NVIDIA/OpenShell/issues/3929): it keeps only the profile-signature annotation, because the gateway hashes profiles with more than one annotation non-deterministically and no sandbox with a provider becomes ready. See `image-builder-charts/helm/governance-interceptor-image/files/Dockerfile`.

The `binding_policy = "allowlist"` means only the explicitly listed RPCs are intercepted. The `failure_policy = "fail_closed"` means if the interceptor is unreachable, all intercepted operations are denied.

## Tool actions

The interceptor above does not see a tool call. The gateway only forwards the RPCs bound in its configuration (`CreateSandbox`, `CreateProvider`, `UpdateConfig`, `SubmitPolicyAnalysis`), and its timeout is too short for a person to approve something. Agent tool calls run inside the sandbox.

`charts/governance-policy/tool-actions.yaml` is the tool policy (`allow`, `deny`, or `approval` per tool; `whenCommandMatches` narrows `exec`). The installer disk carries an identical copy. It names no harness tools: an enrolled harness adds rules for its own MCP tools from its `harness.yaml` ([tool actions](harness-bundles.md#tool-actions-for-the-bundles-mcp-tools)), after the base rules. `saw-apply` fills a `saw-gate-*` podman volume on the host with this policy and those rules, the signed-in identity (`username` from `accessControl.owner`, `subject` from the resolved `ownerSubject`), and the plugin tree. Every OpenClaw and NemoClaw sandbox mounts it read-only at `/sandbox/.saw/trusted`. A generic toolbox sandbox gets no gate.

OpenClaw loads `saw-tool-gate` from `/sandbox/.saw/trusted/plugin` through `plugins.load.paths`. The installer appends it to a restrictive `plugins.allow`, enables it, and verifies that OpenClaw reports it loaded from the trusted mount. Each policy read is hashed against a SHA-256 constant embedded in the mounted plugin. A mismatch denies the call with rule `policy-hash`.

- The default action is `deny`. The explicit read-only allowlist covers `read`, memory reads, session inspection, and `exec` for `git status`, `git diff`, `git log`, and `git show`. `message`, `git push`, `gh pr merge`, `rm`, `kubectl delete`, and `oc delete` require approval. Unknown tools deny.
- The daily briefing allows exactly `slack-reader__new_messages`, `slack-reader__channels`, `gmail-reader__new_messages`, and `briefing-writer__save_briefing`. The writer saves only today's briefing; generic `write` stays denied. `exec` for `openclaw cron list` is allowed, as are `--help` and `<command> --help`, while `openclaw cron add`/`create`, `edit`, `rm`/`remove`/`delete`, `enable`, `disable` and `run` require approval (`openclaw automations` is the same). That card also offers **Allow always**: later automation changes then run without asking until the gateway restarts or the policy changes, and each is still audited (`approval.mode: remembered`). No other approval rule offers it. Scheduled updates use only the allowed readers and writer.
- `openclaw agents set-identity` always requires approval. Its identity-file and avatar arguments can read outside the workspace or fetch remote content, and it rewrites `openclaw.json`; `tools.fs.workspaceOnly` does not constrain this CLI command. Denial, cancellation and timeout block execution.
- `tool_search` and `tool_call` are allowed for discovery and dispatch. Live testing on OpenClaw 2026.9.2 (`3928bad`) with only these dispatcher rules produced separate `default`/`deny` audit records for `slack-reader__new_messages` and `gmail-reader__new_messages`. Every dispatched target therefore still needs its own rule. Recheck that behavior when upgrading OpenClaw; do not allow a dispatcher that bypasses target hooks.
- `exec` matches the command at its start after normalizing whitespace, leading assignments, and the executable basename. Empty commands deny as `exec-unreadable`; shell operators and opaque wrappers such as `sh -c` deny as `exec-opaque`. A trailing `2>&1` is ignored. Each denial tells the agent how to retry (one command per call), or that an unlisted command should not be retried in another form; an unlisted command also lists the accepted commands that start with the same two words, such as `openclaw automations`.
- Every call appends one JSON line to `/sandbox/.saw/audit/tool-actions.jsonl`, a separate `saw-audit-*` volume. The directory is not writable by the sandbox user, and the log file is append-only (`chattr +a`). The same line goes to gateway stderr for `podman logs`. Each line includes the user, OpenClaw session task id, `policyHash`, rule, and decision. An optional `/sandbox/.saw/current-task.json` `title` is copied onto that record.
- `allow` runs the tool after the audit append succeeds.
- `deny` blocks it.
- `approval` pauses the tool (`requireApproval`) until the signed-in user approves in the session. Timeout and cancel are recorded as rejected and the tool does not run.
- A missing policy, either missing identity field, a missing session, or a failed audit append blocks the call. Missing owner or subject also fails the installer apply before the OpenClaw gateway starts.

### Review an approval from a background turn

The SAW OpenClaw image with the background approval patch can hold an embedded
tool call from a scheduled or event-initiated turn for up to 120 seconds. Open
**Approvals** in the workspace Control UI to
review the job or event, operation, and deadline. **Allow once** releases the
held call. **Deny**, expiry, and cancelling the run close the request. A Gateway
restart closes pending requests. If the owner route is unavailable, start an
interactive turn to request the operation again.

The Gateway records the approval result in the scheduled run history or the
event session. The tool-action log uses `backgroundApproval.id` to link the
approval request, decision, and release outcome. The `approved` record captures
the owner's decision. After the audit writer acknowledges it, the Gateway
checks the run, owner, policy, and deadline again. The `backgroundRelease`
field reports `released` when the Gateway invokes the tool. It reports
`blocked` with the reason when the call stops at this stage. If the release
record cannot be written, the Gateway logs a warning. A missing release record
leaves the dispatch outcome unknown. Check the tool result for the operation's
outcome.

Confinement repair stops the agent before changing its mounted policy. If guest exec cannot confirm the stop, the installer stops the workload on the host and saves a durable confinement hold. Later applies preserve that sandbox and its files instead of treating `Completed` as a reason to delete it. Recover and start the existing sandbox in place, then reapply; successful verification and agent startup clear the hold. A repaired, previously configured agent is resumed even without a usable provider, keeping its existing model and credentials. See [the release guide](openshell-016-release.md#installer-and-tool-permissions) for the stop-record location.

The mounted plugin and policy are read-only to the agent. The installer recreates an existing agent sandbox missing its gate or audit mount, archiving and verifying its `/sandbox` files before deletion and restoring them into the replacement. If archiving fails, it keeps the existing sandbox and reports the error. The writable `openclaw.json` can still be changed between applies; the next apply checks the loaded plugin again. This is not a cluster OCSF pipeline.

### Host-executed automations

OpenClaw runs some automations as the gateway process itself, not as a tool call: command and script payloads, condition triggers, `on-exit` schedules and gateway-hosted `stream` sources. The tool gate sees the `openclaw automations` command that creates or runs one (it needs approval, above), but not the command the job then runs. Once a job is approved, or **Allow always** is on, an agent with gateway access can run arbitrary commands with the gateway's privileges.

SAW therefore starts every OpenClaw gateway with `OPENCLAW_DISABLE_CRON_HOST_EXECUTION=1`. OpenClaw reads it only at launch, and gateway configuration cannot change it. With it set, the gateway refuses those job kinds, including saved jobs and manual runs. Scheduled agent turns still run, and refused jobs can still be disabled or removed. `cron.enabled: false` and `OPENCLAW_SKIP_CRON=1` are not enough on their own: they do not stop a manual run.

- **VM workspaces:** the gateway's keep-alive supervisor (`saw-gateway-supervise.sh`) is part of the gate bundle, on the read-only `/sandbox/.saw/trusted` mount, so the agent cannot edit how its gateway starts. Earlier releases wrote it into the writable `/sandbox/.openclaw/state`; the installer now deletes that copy and never runs it. If the gate mount is missing, the gateway is not started.
- **Container workspaces:** `openclaw.sh` exports the variable before `exec openclaw gateway run`. The gateway is the container's main process, so the agent cannot change its environment; if it is killed, the pod restarts it with the same command. The compiler refuses an `openclaw.sh` that does not set the variable exactly once.
- **Verification:** `saw-apply` checks that each running gateway descends from the supervisor on the trusted mount (following `PPid` in `/proc/<pid>/status` and each parent's `cmdline`), and that no supervisor runs from anywhere else. The gate volume's digest check pins that supervisor's text, and with it the gateway's launch environment. The installer cannot read the gateway's `/proc/<pid>/environ` directly: each `openshell sandbox exec` session runs in its own Landlock domain, and the kernel refuses another process's `environ` even for the same user. The pattern e2e (`HOST_EXEC_CANARY_SCRIPT` in `scripts/ci/pattern_e2e.py`) tries to create and run a command automation that touches a canary file, and fails if the canary appears.
- **Opt-in:** a trusted deployment that needs these job kinds sets `allowHostExecutedAutomations: true` on the OpenClaw or NemoClaw sandbox in its profile. Only a real YAML `true` counts. In VM workspaces, changing it refills the gate volume and restarts the gateway. In container workspaces, it changes the compiled startup command; existing plan-pinned enrollments stop with `CompiledPlanMismatch` before reconciliation and require re-enrollment. The same applies when upgrading to a runtime image with this change. Re-enrollment removes the old workspace storage by default; follow the [container re-enrollment procedure](container-installation.md#re-enrollment-after-a-compiled-plan-change).

Residual risk: the supervisor and the gateway run as the sandbox user, so an agent that can run arbitrary commands could still stop them and start its own gateway without the variable. The read-only supervisor and the verification above catch an edited launch and a gateway that was restarted without the switch on the next apply, but they cannot prevent that by themselves. The tool gate's `exec` policy (no `sh -c`, no unlisted commands) is what keeps the agent from doing it.

The gate tests live in `charts/openshell-saw/files/installer/tool-gate.test.mjs`
and `tests/installer/test_tool_gate.py`. They run in `make test` and CI.
`make test TEST_PATHS=tests/installer/test_tool_gate.py` runs the focused
tool-action gate tests and requires Node. See the
[testing guide](testing.md) for required tools and CI coverage.

## Audit Trail

Every interceptor decision is logged by the gateway:

```
gateway interceptor evaluated
  interceptor=governance
  binding_id=govern-create-provider
  phase="validate"
  service=openshell.v1.OpenShell
  method=CreateProvider
  decision="allow"    # or "deny"
  patch_count=0
  log_annotations={}
```

## Operations

### List active profiles

```bash
make governance-profile-list OPENSHELL_SAW_NAME=alice
```

### Add a profile from a YAML file

```bash
make governance-profile-create OPENSHELL_SAW_NAME=alice \
  PROFILE_NAME=jira PROFILE_FILE=/path/to/jira.yaml
```

### Remove a profile

```bash
make governance-profile-remove OPENSHELL_SAW_NAME=alice \
  PROFILE_NAME=github
```

### Restore a previously removed profile

```bash
make governance-profile-add OPENSHELL_SAW_NAME=alice \
  PROFILE_NAME=github
```

### Run the full demo

```bash
make governance-demo OPENSHELL_SAW_NAME=alice
```

### Applying profile changes

`governance-profile-add`, `governance-profile-remove`, and `governance-profile-create` run `scripts/governance-profile.sh`, which edits `charts/governance-policy/profiles/`, commits, and runs `git push origin HEAD`, then waits for Argo CD to sync the `governance-policy` application. This is the GitOps (Option A) path. For a reviewed policy change, edit the files on a branch and open a pull request instead; these helpers push directly. Argo CD must follow the branch containing the merged change.

On the quickstart path (Option B), governance-policy is installed with Helm, not Argo CD, so a push does not change the cluster. Edit the profiles under `charts/governance-policy/profiles/` and re-apply the chart:

```bash
helm upgrade --install governance-policy charts/governance-policy \
  --namespace openshell-agents
```

`make governance-profile-list` lists local profiles without a name. Set
`OPENSHELL_SAW_NAME` to query that gateway. Direct calls to
`scripts/governance-profile.sh` accept `OPENSHELL_SAW_NAME` or the existing
`SAW_NAME` input. If both name different gateways, the script stops before it
reads or changes a profile. Profile changes require a gateway name.
