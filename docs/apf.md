# Agent Policy Fabric for VM workspaces

NVIDIA Agent Policy Fabric (APF) supplies a signed policy and provider catalog to OpenShell. The gateway calls APF for sandbox admission and policy changes. Sandboxes send requests to APF's supervisor middleware for the hosts selected in the signed policy. OpenShell still enforces the sandbox policy, including host and filesystem restrictions.

The shared OpenShell interceptor serves workspaces by default. Each APF workspace has its own APF release because the pinned APF chart trusts one OpenShell gateway signing key per listener. This procedure applies to Podman VM workspaces. Container and Kata workspaces use the shared interceptor.

SAW builds the two images and packages the Helm chart from the same [NVIDIA APF source commit](https://github.com/NVIDIA/agent-policy-fabric/tree/5bc7544054b2f23c9fce9c477b2f2bef4d61a18f). Both install paths use public project artifacts pinned by digest. See the [publishing workflow](../.github/workflows/build-apf.yml) for the signing identity and verification job.

## Prepare the policy bundle

1. Create an offline Ed25519 bundle-signing key with `make apf-keys`. Store the seed outside Git. The public trust key goes in `charts/governance-interceptor/files/apf/apf.pub`.
2. Maintain sandbox policy and provider profiles in `charts/governance-policy` and site profiles in `overrides/governance-profiles.yaml`. The bundle builder preserves the Podman gate, audit, and harness mount restrictions. Profiles with unsupported credential fields are reported during signing. The current conversion excludes profiles that use query credentials, such as Gemini.
3. List the exact inspected REST hosts that need APF middleware in `charts/governance-policy/apf-middleware-hosts.yaml`. A listed host must already be present in the sandbox policy or a supported provider profile. An absent file selects no hosts. Put APF content controls under `charts/governance-policy/apf-rules/` as upstream `PolicyRule` YAML documents. These controls apply to the requests the signed policy sends to APF.
4. Run `make apf-bundle` and `make apf-bundle-check`. For Pattern, commit the bundle and public trust key to the deployment branch. If you have a bundle from the previous chart, rebuild it. The builder adopts the upstream archive format and increases its revision.

For an independent check, unpack a bundle you built with SAW and run the pinned NVIDIA compiler:

```sh
apf-compile compile --bundle-path bundle/manifest.yaml --trust-root-dir <public-key-directory>
```

The compiler expects the public key as `apf-dev.pub` in that directory. See [NVIDIA bundle signing](https://docs.nvidia.com/agent-policy-fabric/get-started/your-first-signed-policy).

## Prepare the workspace

Start the VM with the shared interceptor. Wait for installation and SSH access. Run:

```sh
make apf-workspace-inputs OPENSHELL_SAW_NAME=alice
```

The command uses the VM's existing SSH access to read its OpenShell public signing key and key ID. It creates two TLS listener credentials, two trust profiles for distinct audiences, a runtime document-signing seed, and a loopback HTTP token. It saves them under `~/.apf-keys/alice` by default. Use `APF_INPUT_DIR` for another private directory. The command reuses existing inputs for the same gateway identity. The gateway's JWT signing key stays in the VM. See [NVIDIA service authentication](https://docs.nvidia.com/agent-policy-fabric/deployment/configure-service-authentication).

Use separate directories for workspaces on different clusters. If the VM's gateway key changes or the serving certificates need renewal, prepare a new directory, update the secret inputs, and increase the rollout revision. Update the VM's public CA to match before restarting it. Existing runtime files remain valid inputs only for their original gateway key and certificate lifetime.

## Install with Pattern

1. Load the generated `values-secret.yaml` with `VALUES_SECRET=<input-directory>/values-secret.yaml ./pattern.sh make load-secrets`. This file contains paths to local files, and the loader writes only to `hub/saw-alice/apf-runtime`. You can also merge the entry into the deployment's usual secret file.
2. In `overrides/saw-users.yaml`, set `apf.enabled: true` on the existing VM user entry. Leave `apf.enforce` false while Argo installs `saw-alice-apf` and `saw-alice-apf-runtime`. Verify the runtime application is Healthy and the `saw-apf` Deployment is Available in `saw-alice`.
3. Add the public contents of `ca.pem` as `apf.caBundle`, enable `values.networkPolicy.enabled` for the workspace, and set `apf.enforce: true`. Sync the VM application and run `make saw-restart OPENSHELL_SAW_NAME=alice`. The restart interrupts VM sessions.
4. Verify OpenShell registers the APF gateway interceptor and supervisor middleware. The installer disables agent policy proposals before it applies workspace profiles. Verify an admitted sandbox has APF provenance. For each protected destination, check both an allowed and a denied request in APF's middleware audit file.

The workspace values have this shape:

```yaml
users:
  - name: alice
    apf:
      enabled: true
      enforce: true
      caBundle: |
        -----BEGIN CERTIFICATE-----
        <public CA from ca.pem>
        -----END CERTIFICATE-----
    values:
      networkPolicy:
        enabled: true
```

Keep the rest of the user's settings. Use `apf.runtimeRevision` to roll APF after updating external runtime credentials. A signed bundle or trust-root change rolls APF automatically.

## Install with quickstart

```sh
make governance-apf OPENSHELL_SAW_NAME=alice
make saw-create OPENSHELL_SAW_NAME=alice GOVERNANCE_ENGINE=apf
make saw-restart OPENSHELL_SAW_NAME=alice
```

Use the same workspace options as the original `saw-create`, including its provider and custom values. The first command stages the APF inputs and waits for its Deployment. The second refuses to switch the gateway until that Deployment is available. Use `APF_RUNTIME_REVISION` to roll APF after replacing its runtime files.

## Update and roll back

- Re-sign policy updates at a higher revision. To roll back policy, re-sign the earlier content at a higher revision. APF keeps the revision counter in a persistent volume and retains it across pod replacement.
- To switch back to the interceptor with Pattern, set `apf.enforce: false`, sync, and restart the VM. With quickstart, reapply the same workspace with `GOVERNANCE_ENGINE=interceptor`, then restart it.
- Switch the VM back before removing APF resources. The OpenShell gateway refuses to start when it cannot negotiate with a registered extension. APF's admission path and requests to hosts selected for middleware fail closed.
- After an existing VM switches engines, verify policy and provenance on a newly admitted sandbox. Recreate existing sandboxes as needed under the new policy and preserve their workspace data first.
- Retain the policy counter and audit storage for workspaces that will use APF again. When deleting a disposable workspace, remove its namespace and the exact test Vault path.

See the [NVIDIA OpenShell guide](https://docs.nvidia.com/agent-policy-fabric/get-started/add-apf-to-openshell) and [NVIDIA Kubernetes guide](https://docs.nvidia.com/agent-policy-fabric/deployment/kubernetes).
