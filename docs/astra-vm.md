# Astra VM blueprint

Use one platform repository and one golden disk per architecture. Add an entry
to `overrides/saw-users.yaml` for each VM, not a branch or build per user.
Argo CD renders the VM, installer and profile ConfigMaps. Cloud-init starts
the guest installer; systemd reconciles later changes to the mounted inputs.
SSH is for diagnostics, not provisioning.

## Prepare once

1. Follow the [cluster setup](../README.md#1-fork-and-clone). `make saw-init`
   checks prerequisites and mirrors the published gateway image. Keep keys in
   the documented local files and Vault, never in user YAML or the disk.
2. Push the deployment branch and run `./pattern.sh make install` from it
   (add `WEB_SEARCH_ENABLED=false` without a Brave key). Wait for Virtualization,
   Keycloak and secret synchronization. Run `make virtiofs-check` before enrollment.
   On a fresh cluster, the [ingress CA job](deployment-guide.md) runs every ten
   minutes. A VM waiting for `saw-ingress-ca` can start once that Secret syncs.
3. To build instead of mirror, use `make gateway-build-podman` in a dedicated
   build environment. The [image chart](../image-builder-charts/helm/openshell-gateway-image)
   customizes a Fedora Cloud qcow2 with `virt-customize` and publishes it to
   `openshell-gateway:latest`. The target replaces existing build and golden
   image resources. Publish the tested artifact to a registry accessible to
   the cluster. To pin new disks, set `defaults.openshellSaw.source.registryURL`
   in the users file to `docker://<registry>/<repository>@sha256:<digest>`.
   A per-user `values.source.registryURL` takes precedence. CDI imports the
   disk once; changing the source does not upgrade existing disks.

## Enroll and update

Merge the user from [the example](../examples/saw/astra-vm.yaml) into `users`.
It uses NVIDIA inference, OpenClaw with the `ds-default` harness, NemoClaw and a
generic `research` sandbox. Change the user name, run `make keycloak-add-users`,
then commit and push the users file. Repeat with a different name for another VM.

Edit that same entry and push to change a running VM:

- `sandboxOverrides` targets a profile sandbox by `workspace` and `name`.
  Use `enabled` to toggle it. A new name requires `from`, an original template
  in that workspace, even a disabled one. Copies start enabled, inherit provider,
  policy and setup settings, and do not publish another UI route. Overrides
  cannot chain, change providers, or inject setup commands.
- `image` must be digest-pinned and wins over the older name-only
  `imageOverrides`. With `values.vm.reconcileSandboxImages: true`, digest
  changes also replace managed NemoClaw and generic sandboxes. Expect a short
  interruption to the affected sandbox. The installer preserves `/sandbox`,
  not other container files or running processes. Use compatible images.
- With `harnessEnabled: true`, set an agent's `harnessRef` to `{name: ds-default}`
  for an inline bundle or `{image: "<registry>/<bundle>@sha256:<digest>"}` for
  an OCI bundle. Select a whole [skills and tools bundle](harness-bundles.md)
  compatible with the profile's providers. Required harnesses cannot be replaced.
  OpenClaw reads it from `/sandbox/harness` read-only. Updating it may restart
  the agent. Keep signature and governance checks in place.

Set `values.vm.liveInputs: true` **before creating the VM**. An ISO-based VM
needs reprovisioning to adopt the live bootstrap; back up its data first.
Without live inputs, restart to consume a new ConfigMap. Changing VM devices,
secret mounts or UI routes is not a content-only update. See [live input
limits](versioned-bom-installer.md#live-inputs).

## Verify or roll back

Check `oc -n vp-gitops get application saw-alice saw-alice-bom` and
`make saw-status OPENSHELL_SAW_NAME=alice`. Wait for the new inputs to reach
the guest and `inputs.upToDate` to be true. Argo sync alone is insufficient.
Use `make saw-restart-pending` to identify VM template changes.

Revert the relevant Git edit and let the guest reapply the earlier pin or
bundle. Reverting an image does not undo data format changes. Removing an
override restores the profile default; removing a copy or disabling a sandbox
does **not** delete it under the default report-only prune policy. Keep that
default unless deletion has been separately reviewed.
