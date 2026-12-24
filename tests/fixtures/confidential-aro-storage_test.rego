package agent_policy

import rego.v1

profile := {
    "supervisor_image": "registry.example.test/supervisor@sha256:cccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccc",
    "shm_bytes": 67108864,
    "scratch_gid": 1000870000,
    "run_mount_options": ["rw", "rbind", "rprivate"],
    "logs_mount_options": ["rw", "rbind", "rprivate"],
}
sandbox_id := "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
supervisor_id := "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"

fixture_shm := {
    "driver": "ephemeral",
    "driver_options": [],
    "source": "shm",
    "fstype": "tmpfs",
    "mount_point": "/run/kata-containers/sandbox/shm",
    "options": ["noexec", "nosuid", "nodev", "mode=1777", "size=67108864"],
    "fs_group": null,
    "shared": false,
}

fixture_pull(source, root, metadata) := {
    "driver": "image_guest_pull",
    "driver_options": [sprintf("image_guest_pull=%s", [json.marshal({"metadata": metadata})])],
    "source": source,
    "fstype": "overlay",
    "mount_point": root,
    "options": [],
    "fs_group": null,
    "shared": false,
}

fixture_local(name, options) := {
    "driver": "local",
    "driver_options": [],
    "source": "local",
    "fstype": "local",
    "mount_point": sprintf("/run/kata-containers/shared/containers/%s/rootfs/local/%s", [sandbox_id, name]),
    "options": options,
    "fs_group": null,
    "shared": false,
}

fixture_mount(source, destination) := {"type_": "local", "source": source, "destination": destination, "options": ["rw", "rbind", "rprivate"]}

pause := {"container_id": sandbox_id, "OCI": oci, "storages": [fixture_pull("pause", root, annotations)]} if {
    root := sprintf("/run/kata-containers/%s/rootfs", [sandbox_id])
    annotations := {
        "io.kubernetes.cri-o.ContainerType": "sandbox",
        "io.kubernetes.cri-o.ImageName": "registry.example.test/worker-pause:fixture",
    }
    oci := {"Annotations": annotations, "Root": {"Path": root}, "Mounts": []}
}

supervisor := {"container_id": supervisor_id, "OCI": oci, "storages": [pull, run, logs]} if {
    root := sprintf("/run/kata-containers/%s/rootfs", [supervisor_id])
    annotations := {
        "io.kubernetes.cri-o.ContainerType": "container",
        "io.kubernetes.cri-o.ImageName": profile.supervisor_image,
        "io.kubernetes.cri-o.SandboxID": sandbox_id,
    }
    pull := fixture_pull(profile.supervisor_image, root, annotations)
    run := fixture_local("run", ["mode=0777", "fsgid=1000870000"])
    logs := fixture_local("logs", ["mode=0777", "fsgid=1000870000"])
    mounts := [fixture_mount(run.mount_point, "/run/openshell"), fixture_mount(logs.mount_point, "/var/log")]
    oci := {"Annotations": annotations, "Root": {"Path": root}, "Mounts": mounts}
}

supervisor_with_pull(pull) := object.union(supervisor, {"storages": [pull, supervisor.storages[1], supervisor.storages[2]]})

supervisor_with_image(image) := object.union(request, {"OCI": object.union(supervisor.OCI, {"Annotations": annotations})}) if {
    annotations := object.union(supervisor.OCI.Annotations, {"io.kubernetes.cri-o.ImageName": image})
    request := supervisor_with_pull(fixture_pull(image, supervisor.OCI.Root.Path, annotations))
}

test_sandbox_setup_matches_only_shm if {
    aro_sandbox_storage_matches({"storages": [fixture_shm]}, profile)
    not aro_sandbox_storage_matches({"storages": []}, profile)
    not aro_sandbox_storage_matches({"storages": [fixture_shm, pause.storages[0]]}, profile)
    not aro_sandbox_storage_matches({"storages": [object.union(fixture_shm, {"options": ["size=67108864"]})]}, profile)
    not aro_sandbox_storage_matches({"storages": [fixture_shm]}, object.union(profile, {"shm_bytes": 1}))
}

test_embedded_pause_and_pinned_supervisor_have_distinct_storage if {
    aro_container_storage_matches(pause, profile)
    aro_container_storage_matches(supervisor, profile)
    extra := object.union(pause, {"storages": [pause.storages[0], fixture_shm]})
    not aro_container_storage_matches(extra, profile)
}

test_supervisor_requires_the_exact_approved_reference_in_oci_and_pull_source if {
    foreign := replace(profile.supervisor_image, "/supervisor@", "/foreign@")
    not aro_container_storage_matches(supervisor_with_image(foreign), profile)
    not aro_container_storage_matches(supervisor_with_pull(object.union(supervisor.storages[0], {"source": "pause"})), profile)
    tag := "registry.example.test/supervisor:tag"
    not aro_container_storage_matches(supervisor_with_image(tag), object.union(profile, {"supervisor_image": tag}))
    spaced := replace(profile.supervisor_image, "/supervisor@", "/super visor@")
    not aro_container_storage_matches(supervisor_with_image(spaced), object.union(profile, {"supervisor_image": spaced}))
}

test_oci_and_pull_metadata_cannot_choose_different_roles if {
    every patch in [
        {"io.kubernetes.cri-o.ContainerType": "sandbox"},
        {"io.kubernetes.cri.container-type": "sandbox"},
        {"io.kubernetes.cri-o.ImageName": "registry.example.test/unapproved:latest"},
    ] {
        metadata := object.union(supervisor.OCI.Annotations, patch)
        pull := fixture_pull(profile.supervisor_image, supervisor.OCI.Root.Path, metadata)
        not aro_container_storage_matches(supervisor_with_pull(pull), profile)
    }
    conflict := object.union(supervisor.OCI.Annotations, {"io.kubernetes.cri.container-type": "sandbox"})
    request := object.union(supervisor, {"OCI": object.union(supervisor.OCI, {"Annotations": conflict})})
    not aro_container_storage_matches(request, profile)
}

test_guest_pull_has_one_matching_root_and_one_parseable_config if {
    every patch in [
        {"mount_point": "/run/kata-containers/unapproved/rootfs"},
        {"shared": true},
        {"fs_group": {"group_id": 0}},
        {"driver_options": []},
        {"driver_options": ["image_guest_pull=not-json"]},
        {"driver_options": array.concat(supervisor.storages[0].driver_options, supervisor.storages[0].driver_options)},
    ] {
        request := supervisor_with_pull(object.union(supervisor.storages[0], patch))
        not aro_container_storage_matches(request, profile)
    }
    extra := object.union(supervisor, {"storages": array.concat(supervisor.storages, [supervisor.storages[0]])})
    not aro_container_storage_matches(extra, profile)
}

test_only_the_two_distinct_pinned_scratch_storages_match if {
    every volume in [
        supervisor.storages[1],
        fixture_local("unexpected", ["mode=0777", "fsgid=1000870000"]),
        fixture_local("logs", ["mode=0777", "fsgid=0"]),
        object.union(supervisor.storages[2], {"driver": "ephemeral"}),
        object.union(supervisor.storages[2], {"mount_point": replace(supervisor.storages[2].mount_point, sandbox_id, supervisor_id)}),
    ] {
        changed := object.union(supervisor, {"storages": [supervisor.storages[0], supervisor.storages[1], volume]})
        not aro_container_storage_matches(changed, profile)
    }
    missing := object.union(supervisor, {"storages": [supervisor.storages[0], supervisor.storages[1]]})
    not aro_container_storage_matches(missing, profile)
    root_group := object.union(supervisor, {"storages": [supervisor.storages[0], fixture_local("run", ["mode=0777"]), fixture_local("logs", ["mode=0777"])]})
    not aro_container_storage_matches(root_group, profile)
    aro_container_storage_matches(root_group, object.union(profile, {"scratch_gid": 0}))
}

test_scratch_storages_bind_only_to_the_exact_writable_oci_mounts if {
    run := supervisor.OCI.Mounts[0]
    logs := supervisor.OCI.Mounts[1]
    every mounts in [
        [run],
        [run, object.union(logs, {"source": run.source})],
        [run, object.union(logs, {"options": ["ro", "rbind", "rprivate"]})],
        [run, object.union(logs, {"type_": "bind"})],
        [run, logs, object.union(logs, {"destination": "/unapproved", "type_": "bind"})],
        [run, logs, object.union(logs, {"source": "/unapproved", "type_": "bind"})],
    ] {
        request := object.union(supervisor, {"OCI": object.union(supervisor.OCI, {"Mounts": mounts})})
        not aro_container_storage_matches(request, profile)
    }
    pause_with_mount := object.union(pause, {"OCI": object.union(pause.OCI, {"Mounts": [run]})})
    not aro_container_storage_matches(pause_with_mount, profile)
}
