package agent_policy

import future.keywords.every
import future.keywords.if
import future.keywords.in

aro_crio_role := "io.kubernetes.cri-o.ContainerType"
aro_containerd_role := "io.kubernetes.cri.container-type"
aro_crio_image := "io.kubernetes.cri-o.ImageName"

aro_sandbox_storage_matches(request, profile) if {
    size := profile.shm_bytes
    size > 0
    floor(size) == size
    options := ["noexec", "nosuid", "nodev", "mode=1777", sprintf("size=%d", [size])]
    request.storages == [aro_storage("ephemeral", "shm", "tmpfs", "/run/kata-containers/sandbox/shm", options, [])]
}

aro_container_storage_matches(request, profile) if {
    regex.match("^[a-zA-Z0-9][a-zA-Z0-9._:/-]*@sha256:[a-f0-9]{64}$", profile.supervisor_image)
    annotations := request.OCI.Annotations
    role := annotations[aro_crio_role]
    object.get(annotations, aro_containerd_role, role) == role

    root := sprintf("/run/kata-containers/%s/rootfs", [request.container_id])
    regex.match(`^[a-f0-9]{64}$`, request.container_id)
    request.OCI.Root.Path == root

    pulls := [storage | some storage in request.storages; storage.driver == "image_guest_pull"]
    count(pulls) == 1
    pull := pulls[0]
    source := aro_pull_source(annotations, role, profile.supervisor_image)
    pull == aro_storage("image_guest_pull", source, "overlay", root, [], pull.driver_options)
    aro_pull_metadata_matches(pull.driver_options, annotations, role)

    scratch := [storage | some storage in request.storages; storage.driver != "image_guest_pull"]
    aro_scratch_matches(scratch, role, request, profile)
}

aro_pull_source(_, role, _) := "pause" if {
    role == "sandbox"
}

aro_pull_source(annotations, role, image) := image if {
    role == "container"
    annotations[aro_crio_image] == image
}

aro_pull_metadata_matches(options, annotations, role) if {
    count(options) == 1
    startswith(options[0], "image_guest_pull=")
    config := json.unmarshal(trim_prefix(options[0], "image_guest_pull="))
    object.keys(config) == {"metadata"}
    metadata := config.metadata
    every value in metadata {
        is_string(value)
    }
    metadata[aro_crio_role] == role
    object.get(metadata, aro_containerd_role, role) == role
    metadata[aro_crio_image] == annotations[aro_crio_image]
}

aro_scratch_matches(storages, role, request, _) if {
    role == "sandbox"
    storages == []
    count(aro_scratch_mounts(request.OCI.Mounts)) == 0
}

aro_scratch_matches(storages, role, request, profile) if {
    role == "container"
    sandbox_id := request.OCI.Annotations["io.kubernetes.cri-o.SandboxID"]
    regex.match(`^[a-f0-9]{64}$`, sandbox_id)
    sandbox_id != request.container_id
    options := aro_scratch_options(profile.scratch_gid)
    run := aro_scratch(sandbox_id, "run", options)
    logs := aro_scratch(sandbox_id, "logs", options)
    count(storages) == 2
    {storage | some storage in storages} == {run, logs}

    mounts := aro_scratch_mounts(request.OCI.Mounts)
    count(mounts) == 2
    run_mount := aro_scratch_mount(run.mount_point, "/run/openshell", profile.run_mount_options)
    logs_mount := aro_scratch_mount(logs.mount_point, "/var/log", profile.logs_mount_options)
    {mount | some mount in mounts} == {run_mount, logs_mount}
}

aro_scratch_options(group) := ["mode=0777"] if {
    group == 0
}

aro_scratch_options(group) := ["mode=0777", sprintf("fsgid=%d", [group])] if {
    group > 0
    group <= 4294967295
    floor(group) == group
}

aro_scratch(sandbox_id, name, options) := aro_storage("local", "local", "local", path, options, []) if {
    path := sprintf("/run/kata-containers/shared/containers/%s/rootfs/local/%s", [sandbox_id, name])
}

aro_scratch_mounts(mounts) := matching if {
    is_array(mounts)
    matching := [mount | some mount in mounts; aro_is_scratch_mount(mount)]
}

aro_is_scratch_mount(mount) if {
    mount.type_ == "local"
}

aro_is_scratch_mount(mount) if {
    mount.destination in {"/run/openshell", "/var/log"}
}

aro_is_scratch_mount(mount) if {
    regex.match("^/run/kata-containers/shared/containers/[^/]+/rootfs/local(/|$)", mount.source)
}

aro_scratch_mount(source, destination, options) := {
    "type_": "local",
    "source": source,
    "destination": destination,
    "options": options,
} if {
    is_array(options)
    every option in options {
        is_string(option)
    }
    count({option | some option in options}) == count(options)
    "rw" in options
    not "ro" in options
}

aro_storage(driver, source, fstype, mount_point, options, driver_options) := {
    "driver": driver,
    "source": source,
    "fstype": fstype,
    "mount_point": mount_point,
    "options": options,
    "driver_options": driver_options,
    "fs_group": null,
    "shared": false,
}
