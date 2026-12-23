# Container workspaces

Container and ordinary Kata workspaces use the same pinned OpenShell gateway
chart, workspace companion and BOM. The workspace's namespace is
`saw-<name>`. Use a Git entry in `overrides/saw-users.yaml` or an
authenticated Developer Hub request to create it. VM workspaces use their
existing path.
[Install Container or Kata workspaces](container-installation.md#install-container-or-kata-workspaces)

The ARO foundation does not enable confidential workspace enrollment. The
[fresh ARO runbook](aro-confidential-supervisor.md) describes the follow-up
qualification required before an attested Peer Pod supervisor can receive a
provider credential.

## Architecture and ownership

| Component | Responsibility |
| --- | --- |
| Git intake or Developer Hub | Declares the owner's workspace and selected profile. Developer Hub stores its request in a workspace registry; Git declares the user directly. Both use site-owned profile, issuer, network and placement settings. |
| `saw-<name>` | The Pattern's companion Application deploys workspace trust, network and admission controls, ExternalSecrets, the mounted reconciler, and per-slot browser relays. |
| `saw-<name>-gateway` | Argo renders the pinned upstream OCI chart for the OpenShell gateway. The gateway manages sandbox resources and the authenticated OpenShell API. |
| `saw-<name>-bom` | Declares the workspace's approved profile and sandbox inputs. |
| Mounted reconciler | Reads desired state and approved profile inputs. It uses a dedicated operator identity to reconcile providers, owner membership and each sandbox through the gateway. |
| Agent Sandbox and the runtime | The Agent Sandbox controller and OpenShell materialize each sandbox. Kata uses the approved RuntimeClass for both workload and supervisor Pods; the gateway runs in the ordinary cluster runtime. |

## Trust and data paths

The workspace gateway and its client trust use workspace TLS. The reconciler
has a scoped operator identity. Sandbox supervisors receive a CA-only
projection. The gateway and relay validate the configured Keycloak issuer.
Each browser relay checks the owner and opens the upstream connection to the
workspace gateway. Provider values come from Vault through External Secrets;
the sandbox receives access through its approved provider binding.
[TLS and operator renewal](container-installation.md#workspace-tls-and-operator-renewal)

Network and admission policies scope Kubernetes API and inference traffic.
The default governance interceptor applies policy to gateway requests and
fails closed when unavailable. The gateway and supervisors can export
OCSF events to the platform collector. Local sandbox audit follows the
workspace data lifecycle.
[Networking and storage](container-installation.md#configure-workspace-networking-and-storage) ·
[Governance interceptor](governance-interceptor.md)

## Lifecycle

Use the Git user entry or the Developer Hub workspace page to stop, start or
remove a workspace. A stop drains the workload and supervisor Pods. Check
the sandbox IDs, PVC UIDs and stored data after a start. Removal defaults to
pruning the workspace Applications and namespace. Verify the relay cleanup
separately; failed hooks can leave retained receipts or Keycloak clients.
[Retire a workspace](container-installation.md#retire-a-workspace)

## Current boundaries

A new Container or Kata workspace uses one approved profile. Keep deployment
mode fixed for its lifetime. A move between VM, Container and Kata requires
a separately qualified migration. Both governance engines use ordinary
Container or Kata isolation and local audit storage. The workspace chart
rejects confidential Kata and signed external audit receipts. Installing
Trustee alone outside this workspace path does not enable either feature.
Consult the earlier architecture only for existing confidential deployments.
[Earlier architecture](https://github.com/validatedpatterns-sandbox/secure-agent-workspace/blob/a596bb5a2f9cc161c1f9fce6b655deaa41573eb2/docs/container-workspaces.md) ·
[Kata qualification](kata-workspaces.md)
