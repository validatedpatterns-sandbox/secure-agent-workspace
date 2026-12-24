package agent_policy

import future.keywords.if
import future.keywords.in

aro_infra_volumes := {
    "supervisor": {
        "destination": "/.openshell/supervisor",
        "files": {"runtime-descriptor.json", "auth.json", "proxy-ca.crt", "proxy-ca.key", "client-ca.crt", "upstream-proxy-ca.pem"},
    },
    "openshell": {"destination": "/var/run/secrets/openshell", "files": {"token"}},
    "openshell-tls": {"destination": "/var/run/secrets/openshell-tls", "files": {"ca.crt"}},
}
aro_infra_share := "/run/kata-containers/shared/containers/"

aro_infra_mounts_match(request, profile) if {
    is_object(aro_infra_mount_roots(request, profile))
}

aro_infra_mount_roots(request, profile) := roots if {
    regex.match("^[a-f0-9]{64}$", request.container_id)
    request.OCI.Annotations["io.kubernetes.cri-o.ContainerType"] == "container"
    roots := {volume: source |
        some volume, definition in aro_infra_volumes
        source := aro_infra_mount_root(request, profile, volume, definition.destination)
    }
    object.keys(roots) == object.keys(aro_infra_volumes)
}

aro_infra_mount_root(request, profile, volume, destination) := source if {
    mounts := [mount | some mount in request.OCI.Mounts; aro_infra_mount_candidate(mount, volume, destination)]
    count(mounts) == 1
    mount := mounts[0]
    mount.destination == destination
    mount.type_ == "bind"
    source := mount.source
    startswith(source, aro_infra_share)
    name := trim_prefix(source, aro_infra_share)
    aro_infra_directory(name, request.container_id) == volume
    mount.options == profile[volume].mount_options
    "ro" in mount.options
    not "rw" in mount.options
}

aro_infra_mount_candidate(mount, _, destination) if {
    mount.destination == destination
}

aro_infra_mount_candidate(mount, volume, _) if {
    pattern := sprintf("^%s[a-f0-9]{64}-[a-f0-9]{16}-%s(/|$)", [aro_infra_share, volume])
    regex.match(pattern, mount.source)
}

aro_infra_copy_matches(request, profile, container_id) if {
    regex.match("^[a-f0-9]{64}$", container_id)
    startswith(request.path, aro_infra_share)
    segments := split(trim_prefix(request.path, aro_infra_share), "/")
    volume := aro_infra_directory(segments[0], container_id)
    request.offset == 0
    request.dir_mode == 2147484136
    relative := array.slice(segments, 1, count(segments))
    aro_infra_copy_entry(request, relative, profile[volume], aro_infra_volumes[volume].files)
}

aro_infra_copy_ops(request, profile, state) := ops if {
    regex.match("^[a-f0-9]{64}$", state.aro_sandbox_id)
    startswith(request.path, aro_infra_share)
    name := split(trim_prefix(request.path, aro_infra_share), "/")[0]
    container_id := substring(name, 0, 64)
    container_id != state.aro_sandbox_id
    volume := aro_infra_directory(name, container_id)
    aro_infra_copy_matches(request, profile, container_id)
    binding := object.get(state, "aro_projection", {"container_id": container_id, "phase": "copying", "roots": {}})
    binding.container_id == container_id
    root := concat("", [aro_infra_share, name])
    ops := aro_infra_copy_root_ops(request, binding, volume, root)
}

aro_infra_copy_root_ops(request, binding, volume, root) := [aro_infra_binding_op(updated)] if {
    binding.phase == "copying"
    not binding.roots[volume]
    request.path == root
    updated := object.union(binding, {"roots": object.union(binding.roots, {volume: root})})
}

aro_infra_copy_root_ops(request, binding, volume, root) := [] if {
    binding.phase in {"copying", "bound"}
    binding.roots[volume] == root
    request.path != root
}

aro_infra_bind_ops(request, profile, state) := [aro_infra_binding_op(updated)] if {
    binding := state.aro_projection
    binding.phase == "copying"
    binding.container_id == request.container_id
    request.container_id != state.aro_sandbox_id
    request.OCI.Annotations["io.kubernetes.cri-o.SandboxID"] == state.aro_sandbox_id
    binding.roots == aro_infra_mount_roots(request, profile)
    updated := object.union(binding, {"phase": "bound"})
}

aro_infra_binding_op(binding) := {"op": "add", "path": "/pstate/aro_projection", "value": binding}

aro_infra_directory(name, container_id) := volume if {
    some volume in object.keys(aro_infra_volumes)
    regex.match(sprintf("^%s-[a-f0-9]{16}-%s$", [container_id, volume]), name)
}

aro_infra_copy_entry(request, relative, settings, _) if {
    relative == []
    aro_infra_metadata_matches(request, settings.root, "Directory")
    request.file_size == 0
    request.symlink_target == null
}

aro_infra_copy_entry(request, relative, settings, _) if {
    count(relative) == 1
    aro_infra_timestamp(relative[0])
    aro_infra_metadata_matches(request, settings.generation, "Directory")
    request.file_size == 0
    request.symlink_target == null
}

aro_infra_copy_entry(request, relative, settings, files) if {
    count(relative) == 2
    aro_infra_timestamp(relative[0])
    filename := relative[1]
    filename in files
    entry := settings.files[filename]
    aro_infra_metadata_matches(request, entry, "Regular")
    request.symlink_target == null
    request.file_size > 0
    request.file_size <= entry.max_bytes
    request.file_size <= 1048576
}

aro_infra_copy_entry(request, relative, settings, _) if {
    relative == ["..data"]
    aro_infra_metadata_matches(request, settings.link, "Symlink")
    request.file_size == 0
    aro_infra_timestamp(request.symlink_target)
}

aro_infra_copy_entry(request, relative, settings, files) if {
    count(relative) == 1
    filename := relative[0]
    filename in files
    is_object(settings.files[filename])
    aro_infra_metadata_matches(request, settings.link, "Symlink")
    request.file_size == 0
    request.symlink_target == sprintf("..data/%s", [filename])
}

aro_infra_metadata_matches(request, expected, kind) if {
    request.file_type == kind
    request.file_mode == expected.mode
    request.uid == expected.uid
    request.gid == expected.gid
}

aro_infra_timestamp(name) if {
    regex.match("^\\.\\.[0-9]{4}(_[0-9]{2}){5}\\.[0-9]{1,10}$", name)
}
