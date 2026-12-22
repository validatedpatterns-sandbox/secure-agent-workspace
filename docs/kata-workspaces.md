# Kata workspace qualification

Kata is under private qualification. The application workload Pod uses the
stock OpenShell Kubernetes driver and a local Kata RuntimeClass. Its separate
supervisor Pod runs in the same RuntimeClass, so every sandbox is two Kata VMs:
the supervisor, which handles the agent's network traffic and credentials, never
shares the workload's guest kernel (OpenShell 0.1.10 and later,
`supervisor_runtime_class_name`). The gateway runs as an ordinary Pod. Each data-science slot is a
separate workload Pod. The workspace BOM, images, storage, credential routing,
relay and audit flows are shared with container workspaces.

## Qualification status

The standard OpenShell installation uses the site-approved `saw-kata` RuntimeClass
for ordinary Kata workloads and supervisors. Offline checks cover the generated
configuration. Qualify live worker placement, admission and credential isolation
on the target cluster. The current workspace path rejects confidential Kata and
signed audit receipts. Use the deployed release's hardware and attestation
procedure for existing confidential workspaces. [Container and Kata installation](container-installation.md#install-container-or-kata-workspaces) · [Confidential supervisor](confidential-supervisor.md)

On 2026-11-17, one RHDH data-science Kata canary completed. Both workload
Pods were Ready with the Kata RuntimeClass. Each Pod mapped to a different
host QEMU process. The gateway and both supervisors used the default runtime.
Both owner chat links returned fresh model replies.

On 2026-11-25, on OpenShell 0.1.10, a GitOps-deployed Kata workspace (a
custom-inference user bound to `saw-kata` automatically) passed
`make e2e-workspace DEPLOYMENT_MODE=kata`, next to a container workspace on
the same cluster: Argo CD healthy; the workload and the supervisor each in
`saw-kata`, so two VMs; a real model turn through the custom inference
endpoint; the tool gate denying and recording an `exec`; and OCSF events at
the pattern's collector. Removing and recreating both workspaces through GitOps
also worked.

Subsequent checks covered stop/start and signed APF allow and deny decisions.
See [#226 qualification](https://github.com/validatedpatterns-sandbox/secure-agent-workspace/pull/226)
and [#245 APF verification](https://github.com/validatedpatterns-sandbox/secure-agent-workspace/pull/245).

Qualification remains open for network denial and secret isolation, persistence
across a Pod restart, two Kata owners on one worker, and VM-mode regression.

## Check worker KVM access before installing OSC

Run this from a platform administrator's existing OpenShift login. Supply the
expected API address independently and a selector for the intended worker
pool. The command reads host sysfs through the existing machine-config daemon
on each selected worker. It creates no Pods, operators or machine configs.

```sh
KATA_API_SERVER=https://api.example.com:6443 \
KATA_NODE_SELECTOR='saw.example.com/kata-pool=true' make kata-worker-check
```

Each selected node must report either `UEFI KVM` or `legacy-BIOS KVM`. An
empty selector, a control-plane node, a missing host probe or missing KVM
prevents a pass. The firmware value is context only. Red Hat's OSC guide lists
CPU virtualization flags and KVM modules for node eligibility; it does not
list UEFI as a requirement. This check does not replace OSC node eligibility
checks or a live workload test.
The running Kata handler, guest seccomp behavior, RWX mounts and the OpenShell
supervisor connection require live qualification. Configure eligible workers
before installing OSC. Creating a KataConfig can reboot workers.
[Red Hat OSC node eligibility checks](https://docs.redhat.com/en/documentation/openshift_sandboxed_containers/1.12/html/deploying_openshift_sandboxed_containers_on_bare-metal_servers/install-osc-overview_metal-osc#install-osc-node-eligibility-checks_metal-osc)

## Prepare OpenShift sandboxed containers

The pattern installs the Red Hat OpenShift sandboxed containers Operator in
`openshift-sandboxed-containers-operator` (`values-prod.yaml`: a Namespace, an
OperatorGroup scoped to it, and a Subscription from `redhat-operators` on the
`stable` channel). The operator alone changes no node. Check that the
Subscription has an installed CSV and that the CSV is `Succeeded`:

```bash
make kata-operator-check
```

Check the installed Subscription and CSV even if a Kata CRD or RuntimeClass
already exists. Run `make kata-operator-check` after the Pattern installs its
operators. The operator installation and worker runtime activation are separate.
The KataConfig enables the runtime on a selected pool. For the separate Trustee
installation, see [Trustee setup](trustee.md).

The `saw-kata` application (`charts/saw-kata`) creates the KataConfig below
when enabled, selecting plain workers only (never control-plane nodes, even
where they are schedulable). It is off by default because it reboots the
selected nodes. The switch is `global.kata.enabled`.

On a fresh cluster with the stock Vault loader enabled, `./pattern.sh make install`
defers the Kata and confidential MachineConfig changes until Vault secret loading
succeeds. If that step fails, correct the failure and rerun the installer. The
workers stay on their original runtime until the retry finishes.
Use an administrator session admitted by the Patterns operator for Pattern
updates so the installer can release the hold. The same requirement applies to
`make kata-enable`. Check the session's effective groups with `oc auth whoami`.

For a split install with `make operator-deploy` and manual secret loading, leave
Kata and confidential hardware selection off until Vault setup completes.
With the stock Vault backend, check that the `vault-0` Pod is
Ready and that the Vault bootstrap CronJob has a successful run:

```bash
oc -n vault get pod vault-0
oc -n imperative get cronjob unsealvault-cronjob -o jsonpath='{.status.lastSuccessfulTime}{"\n"}'
```

Finish any remaining secret loading before enabling Kata on the running install:

```bash
make kata-enable          # asks for confirmation; YES=1 skips the prompt
make kata-disable         # removes the runtime again (another reboot)
```

Confidential containers (`global.confidential.enabled` with `amd-snp`,
`intel-tdx` or `azure-peerpods` hardware) need the Kata runtime and turn it on
whatever `global.kata.enabled` says, so `make kata-disable` refuses while they
are on.

`make kata-enable` checks the operator, then probes every plain worker (the
same nodes the KataConfig selects: worker role, not control-plane) for
`/dev/kvm` through its machine-config-daemon pod, and stops without changing
anything if one lacks it. It then shows the cluster and the workers that will
reboot, asks for confirmation, and sets `global.kata.enabled=true` in the
Pattern's `extraParameters`, keeping the other parameters. It needs
cluster-admin. On a single-node cluster, name the node:
`KATA_SINGLE_NODE=<node> make kata-enable`, and see
[Single-node clusters](#single-node-clusters). For a custom worker pool (the chart's `poolSelector` overridden), check it
with `make kata-worker-check` and `KATA_NODE_SELECTOR` (above) and set the
switch in Git after the initial install. A later
`./pattern.sh make install` re-applies `extraParameters` and drops it, so run
`make kata-enable` again after a re-install, or set it in Git instead:

```yaml
# values-global.yaml
global:
  kata:
    enabled: true
```

`make kata-enable` also refuses to start while the Machine Config Operator is
degraded (it could not install the runtime), and after setting the switch it
waits up to 5 minutes for the installation to start, warning if Argo CD has not
created the KataConfig or the operator has not picked it up. Then run
`make kata-status` until it reports ready (about 20 to 40 minutes) before
adding Kata users. To inspect installation progress, use `oc get kataconfig saw-kata-pool -w` and
`oc get mcp`.

### Single-node clusters

On a cluster with one schedulable control-plane node, the operator installs
the Kata runtime on the master pool. Configure the `saw-kata` Application
with `overrides/kata-single-node.example.yaml` as described in its header.
Then verify `make kata-status` and record the reviewed RuntimeClass digest
in the shared [placement settings](#deployment-mode-and-placement). The
RuntimeClass scheduler constraints select the approved node for both Pod roles.

For a qualified confidential workspace, see the
[confidential supervisor guide](confidential-supervisor.md) for its requirements.

Installing the runtime reboots the only node, so the API, Argo CD and Vault
are unavailable for a while (about 20 minutes on one test cluster). Changing
only the RuntimeClass selector does not reboot.
See the [Red Hat installation procedure](https://docs.redhat.com/en/documentation/openshift_sandboxed_containers/1.12/html/deploying_openshift_sandboxed_containers_on_bare-metal_servers/install-osc-overview_metal-osc).

Install the local Kata runtime on an approved worker pool with a platform-owned
`KataConfig`. This example uses the same pool label as the preflight command.
Use the selected cluster's supported OSC version and node eligibility rules.

```yaml
apiVersion: kataconfiguration.openshift.io/v1
kind: KataConfig
metadata:
  name: saw-kata-pool
spec:
  enablePeerPods: false
  checkNodeEligibility: true
  kataConfigPoolSelector:
    matchLabels:
      saw.example.com/kata-pool: "true"
```

Wait for the selected nodes to complete their machine config updates and
reboots. Check `oc get kataconfig`, `oc get mcp`, and
`oc get runtimeclass kata saw-kata -o yaml`. The operator creates the `kata`
class. The `saw-kata` application also creates `saw-kata`, a copy of it (same
handler, pod overhead and `kata-oc` node selector) that carries the
`openshell.ai/sandbox-attachable=true` label OpenShell requires, so nobody
labels the operator's class by hand.

Set the approved placement digest for the shared class after reviewing the pool
and the live class. [Deployment mode and placement](#deployment-mode-and-placement)

## Verify a deployed worker

1. Check the OSC installation and pool. `oc get kataconfig -o yaml` must show
   the intended installed nodes and a ready count equal to the selected count.
   Check `oc get mcp` and `oc get runtimeclass kata -o yaml`. The expected
   handler is `kata`; scheduling must limit Pods to the configured pool.
2. Schedule a restricted nonroot Pod with `runtimeClassName: kata` and a
   disposable filesystem RWX claim. Write and read a marker from the guest.
   Record the Pod UID, actual node, SCC, and guest boot ID.
3. On that node, match the Pod UID with `crictl inspectp` for the sandbox.
   CRI-O can leave the summary runtime handler empty. Its generated OCI
   configuration carries the annotation `io.kubernetes.cri-o.RuntimeHandler`.
   Correlate that value and the QEMU process with the same sandbox ID.
4. Run the pinned OpenShell workload runtime's `/openshell-sandbox capability-probe`
   as a separate Kata Job. Use the workspace's nonroot UID/GID, strict
   supplemental groups, `RuntimeDefault` seccomp, all capabilities dropped,
   privilege escalation disabled, and the stock unprivileged-port sysctl.
   Require exit 0 and `qualified: true`. The executable exercises Landlock,
   seccomp notifications, socket policy and DNS. Gateway creation, supervisor
   authentication and chat require a separate workspace test.

## Deployment mode and placement

Ordinary Kata uses the platform's `saw-kata` RuntimeClass for both the
workload and supervisor. The gateway runs in the standard container runtime.
The reconciler checks the selected class's identity and the approved placement
digest before it starts runtime workloads. Plan a workspace migration if a
change would replace the RuntimeClass or move the deployment to another mode.

The default digest in `overrides/saw-container.yaml` matches the shipped class.
For a reviewed custom pool or single-node installation, compare the class's
handler, overhead and scheduling to the intended site settings, then calculate
its SHA-256 using compact, sorted JSON:

```sh
oc get runtimeclass saw-kata -o json | python3 -c '
import hashlib, json, sys
runtime_class = json.load(sys.stdin)
placement = {key: runtime_class.get(key) for key in ("handler", "overhead", "scheduling")}
print(hashlib.sha256(json.dumps(placement, sort_keys=True, separators=(",", ":")).encode()).hexdigest())
'
```

Record the reviewed digest in `openshellWorkspace.kataRuntimeClassDigest` in
`overrides/saw-container.yaml`. Keep the worker selector limited to the
qualified pool. Workspace owners select the profile and mode. The platform
operator controls RuntimeClass placement.

The Kata gateway uses 900-second provisioning repair, runtime bootstrap and
sandbox attach windows to allow guest startup. If provisioning times out before
the worker runtime is ready, the reconciler waits for gateway cleanup and asks
the gateway to start the recorded sandbox again. This preserves its ID and PVCs.

## Check prerequisites and deploy

1. Check worker KVM access and the installed OSC operator. Enable Kata on the
   intended pool and wait for `make kata-status` to report ready. Compare the
   installed nodes to the pool, check the MachineConfigPool, and review the
   `saw-kata` class before accepting a workspace.
2. Verify the shared Agent Sandbox, Argo OCI, OVN-Kubernetes admission and
   network policy, storage, External Secrets and Vault prerequisites.
   Review the workspace profile's pinned images and provider destination
   policy. [Container and Kata installation](container-installation.md#install-container-or-kata-workspaces)
3. For Git, add the owner to `overrides/saw-users.yaml` with
   `values.deployment.mode: kata` and a configured profile. For Developer Hub,
   enable Kata in `portal.deploymentModes` and use the authenticated workspace
   creation form. Both paths use the shared `openshellWorkspace` settings.

```yaml
users:
  - name: alice
    profiles: [data-science]
    values:
      deployment:
        mode: kata
```

## Verify the workspace

Wait for all three Applications and the runtime status to report readiness.
In each slot, check that the workload and supervisor Pods use `saw-kata` and
landed on qualified nodes. Match each Pod UID to its own host-side CRI-O
sandbox and QEMU process. The browser relay should return a fresh reply for
each slot after the owner signs in. A CUDA slot name identifies a profile
entry. This chat check does not qualify GPU passthrough.

```sh
oc -n vp-gitops get applications.argoproj.io saw-alice saw-alice-gateway saw-alice-bom
oc -n saw-alice get configmap saw-runtime-status
oc -n saw-alice get sandboxes.agents.x-k8s.io
oc -n saw-alice get pods -o wide
make e2e-workspace OPENSHELL_SAW_NAME=alice DEPLOYMENT_MODE=kata
```

If readiness stalls, check the Application sync and health, the runtime status,
the workspace Job and Pod events, and the live RuntimeClass UID and placement
digest. The workspace PKI Job and public trust bootstrap run before the
reconciler. A Pending Pod or blocked mount can point to storage, image pull,
policy or node readiness. Collect that evidence before retrying the request.
[TLS and operator renewal](container-installation.md#workspace-tls-and-operator-renewal)

### Verify stop and start

Record the workload Pod UIDs and the UID and bound PV for each PVC. Write a
distinct marker in each slot. For a Git workspace, set `desiredState: Stopped`
in its user entry and wait for its workloads to exit, then set
`desiredState: Running`. For a Developer Hub workspace, use the corresponding
workspace actions. Check the new Pod UIDs, retained PVCs, marker contents and a
fresh browser reply in each slot.
