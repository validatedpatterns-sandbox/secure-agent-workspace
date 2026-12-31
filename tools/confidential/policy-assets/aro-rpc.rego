package agent_policy

import future.keywords.if
import future.keywords.in

default AllowRequestsFailingPolicy := false
default AddARPNeighborsRequest := false
default CopyFileRequest := false
default CreateContainerRequest := false
default CreateSandboxRequest := false
default DestroySandboxRequest := false
default ExecProcessRequest := false
default GetOOMEventRequest := false
default GuestDetailsRequest := false
default ReadStreamRequest := false
default RemoveContainerRequest := false
default SetPolicyRequest := false
default SignalProcessRequest := false
default StartContainerRequest := false
default UpdateInterfaceRequest := false
default UpdateRoutesRequest := false
default WaitProcessRequest := false
default WriteStreamRequest := false
default aro_rpc_profile := {}

aro_rpc_profile_value := data.agent_policy.aro_rpc_profile
aro_rpc_state := data.pstate
aro_rpc_pause_destinations := {"resolv.conf": "/etc/resolv.conf", "hostname": "/etc/hostname"}

CreateSandboxRequest := aro_rpc_allow(ops) if {
    not aro_rpc_state.aro_destroyed
    input.guest_hook_path == ""
    input.kernel_modules == []
    input.sandbox_pidns == false
    object.remove(input, {"sandbox_id", "storages", "hostname"}) == object.remove(aro_rpc_profile_value.sandbox_request, {"hostname"})
    storage_ops := aro_sandbox_storage_ops(input, aro_rpc_profile_value.storage, aro_rpc_state)
    identity_ops := aro_rpc_sandbox_identity_ops(input, aro_rpc_profile_value)
    ops := array.concat(storage_ops, identity_ops)
}

aro_rpc_sandbox_identity_ops(request, profile) := [] if {
    object.get(profile, "launch_identity", "exact-pod") == "exact-pod"
    request.hostname == profile.sandbox_request.hostname
}

aro_rpc_sandbox_identity_ops(request, profile) := [aro_rpc_op("aro_openshell_launch_id", launch_id)] if {
    profile.launch_identity == "openshell-sandbox-v4"
    startswith(request.hostname, aro_launch_pod_prefix)
    launch_id := trim_prefix(request.hostname, aro_launch_pod_prefix)
    regex.match(aro_launch_uuid_pattern, launch_id)
}

CreateContainerRequest := aro_rpc_allow([aro_rpc_op("aro_pause_bound", binding)]) if {
    not aro_rpc_state.aro_destroyed
    not aro_rpc_state.aro_pause_bound
    input.container_id == aro_rpc_state.aro_sandbox_id
    input.OCI.Annotations[aro_crio_role] == "sandbox"
    aro_rpc_container_envelope(input)
    aro_container_storage_matches(input, aro_rpc_profile_value.storage)
    aro_rpc_container_request(input, "sandbox", aro_rpc_profile_value) == aro_rpc_expected_pause(input, aro_rpc_profile_value)
    binding := aro_rpc_pause_binding(input, aro_rpc_profile_value)
}

aro_rpc_pause_binding(_, profile) := true if {
    not profile.pause_crio
}

aro_rpc_pause_binding(request, profile) := {"pod_uid": request.OCI.Annotations["io.kubernetes.pod.uid"]} if {
    profile.pause_crio
}

aro_rpc_created(annotations) := created if {
    created := annotations["io.kubernetes.cri-o.Created"]
    regex.match(`^[0-9]{4}-(0[1-9]|1[0-2])-(0[1-9]|[12][0-9]|3[01])T([01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9](\.[0-9]{1,9})?Z$`, created)
}

aro_rpc_expected_pause(_, profile) := profile.pause_request if {
    not profile.pause_crio
}

aro_rpc_expected_pause(request, profile) := object.union(template, {"OCI": oci}) if {
    profile.pause_crio
    template := profile.pause_request
    sandbox_id := aro_rpc_state.aro_sandbox_id
    regex.match("^[a-f0-9]{64}$", sandbox_id)
    hostname := aro_rpc_pause_hostname(profile)
    pod_uid := request.OCI.Annotations["io.kubernetes.pod.uid"]
    regex.match(aro_launch_uuid_pattern, pod_uid)
    annotations := template.OCI.Annotations
    namespace := annotations["io.kubernetes.pod.namespace"]
    parent := sprintf("%s-pod%s.slice", [profile.pause_crio.cgroup_prefix, replace(pod_uid, "-", "_")])
    cgroups_path := sprintf("%s:crio:%s", [parent, sandbox_id])
    userdata := sprintf("/run/containers/storage/overlay-containers/%s/userdata", [sandbox_id])
    sandbox_name := sprintf("k8s_%s_%s_%s_0", [hostname, namespace, pod_uid])
    generated := {
        "io.katacontainers.pkg.oci.bundle_path": userdata,
        "io.kubernetes.cri-o.CgroupParent": parent,
        "io.kubernetes.cri-o.ContainerID": sandbox_id,
        "io.kubernetes.cri-o.Created": aro_rpc_created(request.OCI.Annotations),
        "io.kubernetes.cri-o.ContainerName": sprintf("k8s_POD_%s_%s_%s_0", [hostname, namespace, pod_uid]),
        "io.kubernetes.cri-o.HostName": hostname,
        "io.kubernetes.cri-o.HostnamePath": sprintf("%s/hostname", [userdata]),
        "io.kubernetes.cri-o.KubeName": hostname,
        "io.kubernetes.cri-o.LogPath": sprintf("/var/log/pods/%s_%s_%s/%s.log", [namespace, hostname, pod_uid, sandbox_id]),
        "io.kubernetes.cri-o.Metadata": sprintf("{\"name\":\"%s\",\"uid\":\"%s\",\"namespace\":\"%s\"}", [hostname, pod_uid, namespace]),
        "io.kubernetes.cri-o.Name": sandbox_name,
        "io.kubernetes.cri-o.ResolvPath": sprintf("%s/resolv.conf", [userdata]),
        "io.kubernetes.cri-o.SandboxID": sandbox_id,
        "io.kubernetes.cri-o.SandboxName": sandbox_name,
        "io.kubernetes.cri-o.ShmPath": sprintf("%s/shm", [userdata]),
        "io.kubernetes.pod.name": hostname,
        "io.kubernetes.pod.uid": pod_uid,
    }
    object.keys(annotations) & object.keys(generated) == set()
    not "Hostname" in object.keys(template.OCI)
    not "CgroupsPath" in object.keys(template.OCI.Linux)
    oci := object.union(template.OCI, {
        "Hostname": hostname,
        "Linux": object.union(template.OCI.Linux, {"CgroupsPath": cgroups_path}),
        "Annotations": object.union(annotations, generated),
    })
}

aro_rpc_pause_hostname(profile) := profile.sandbox_request.hostname if {
    object.get(profile, "launch_identity", "exact-pod") == "exact-pod"
}

aro_rpc_pause_hostname(profile) := sprintf("%s%s", [aro_launch_pod_prefix, launch_id]) if {
    profile.launch_identity == "openshell-sandbox-v4"
    launch_id := aro_rpc_state.aro_openshell_launch_id
    regex.match(aro_launch_uuid_pattern, launch_id)
}

CopyFileRequest := aro_rpc_allow([aro_rpc_op("aro_pause_copies", updated)]) if {
    not aro_rpc_state.aro_destroyed
    not aro_rpc_state.aro_pause_bound
    sandbox_id := aro_rpc_state.aro_sandbox_id
    regex.match("^[a-f0-9]{64}$", sandbox_id)
    some name, size in aro_rpc_profile_value.pause_files
    aro_rpc_pause_destinations[name]
    expression := sprintf("^%s%s-[a-f0-9]{16}-%s$", [aro_infra_share, sandbox_id, replace(name, ".", "[.]")])
    regex.match(expression, input.path)
    object.remove(input, {"path"}) == {
        "file_type": "Regular", "file_mode": 33188, "dir_mode": 2147484136,
        "uid": 0, "gid": 0, "offset": 0, "file_size": size, "symlink_target": null,
    }
    copies := object.get(aro_rpc_state, "aro_pause_copies", {})
    not copies[name]
    updated := object.union(copies, {name: input.path})
}

CopyFileRequest := aro_rpc_allow(ops) if {
    not aro_rpc_state.aro_destroyed
    aro_rpc_state.aro_pause_started
    not aro_rpc_state.aro_pause_removed
    not aro_rpc_state.aro_supervisor_removed
    ops := aro_infra_copy_ops(input, aro_rpc_profile_value.infrastructure, aro_rpc_state)
}

CreateContainerRequest := aro_rpc_allow(ops) if {
    not aro_rpc_state.aro_destroyed
    aro_rpc_state.aro_pause_started
    not aro_rpc_state.aro_pause_removed
    not aro_rpc_state.aro_supervisor_removed
    input.OCI.Annotations[aro_crio_role] == "container"
    aro_rpc_container_envelope(input)
    ops := aro_supervisor_launch_ops(input, aro_rpc_profile_value, aro_rpc_state)
    aro_rpc_container_request(input, "container", aro_rpc_profile_value) == aro_rpc_expected_supervisor(input, aro_rpc_profile_value)
}

aro_rpc_expected_supervisor(_, profile) := profile.supervisor_request if {
    not profile.pause_crio
}

aro_rpc_expected_supervisor(request, profile) := object.union(profile.supervisor_request, {"OCI": {"Annotations": generated}}) if {
    profile.pause_crio
    generated := {
        "io.kubernetes.cri-o.ContainerID": request.container_id,
        "io.kubernetes.cri-o.Created": aro_rpc_created(request.OCI.Annotations),
        "io.kubernetes.pod.uid": aro_rpc_state.aro_pause_bound.pod_uid,
    }
    object.keys(profile.supervisor_request.OCI.Annotations) & object.keys(generated) == set()
}

StartContainerRequest := aro_rpc_allow([aro_rpc_op(key, true)]) if {
    input == {"container_id": input.container_id}
    role := aro_rpc_role(input.container_id)
    not aro_rpc_state.aro_pause_removed
    key := sprintf("aro_%s_started", [role])
    not aro_rpc_state[key]
}

SignalProcessRequest if {
    aro_rpc_role(input.container_id)
    input.signal in {9, 15}
    input.exec_id in {"", input.container_id}
    input == {"container_id": input.container_id, "exec_id": input.exec_id, "signal": input.signal}
}

WaitProcessRequest if {
    aro_rpc_role(input.container_id)
    input == {"container_id": input.container_id, "exec_id": input.container_id}
}

RemoveContainerRequest := aro_rpc_allow([aro_rpc_op(key, true)]) if {
    role := aro_rpc_role(input.container_id)
    input == {"container_id": input.container_id, "timeout": aro_rpc_profile_value.remove_timeout_seconds}
    key := sprintf("aro_%s_removed", [role])
}

DestroySandboxRequest := aro_rpc_allow([aro_rpc_op("aro_destroyed", true)]) if {
    not aro_rpc_state.aro_destroyed
    input == {}
}

GetOOMEventRequest if {
    not aro_rpc_state.aro_destroyed
    input == {}
}

GuestDetailsRequest if {
    not aro_rpc_state.aro_destroyed
    aro_rpc_state.aro_sandbox_id
    not aro_rpc_state.aro_pause_bound
    input == aro_rpc_profile_value.guest_details_request
}

UpdateInterfaceRequest if {
    aro_rpc_network_matches("UpdateInterfaceRequest", input)
}

UpdateRoutesRequest if {
    aro_rpc_network_matches("UpdateRoutesRequest", input)
}

AddARPNeighborsRequest if {
    aro_rpc_network_matches("AddARPNeighborsRequest", input)
}

aro_rpc_network_matches(endpoint, request) if {
    not aro_rpc_state.aro_destroyed
    aro_rpc_state.aro_pause_bound
    not aro_rpc_state.aro_pause_removed
    request in aro_rpc_profile_value.network_requests[endpoint]
}

aro_rpc_role(container_id) := "pause" if {
    not aro_rpc_state.aro_destroyed
    aro_rpc_state.aro_pause_bound
    not aro_rpc_state.aro_pause_removed
    container_id == aro_rpc_state.aro_sandbox_id
}

aro_rpc_role(container_id) := "supervisor" if {
    not aro_rpc_state.aro_destroyed
    not aro_rpc_state.aro_supervisor_removed
    aro_rpc_state.aro_projection.phase == "bound"
    container_id == aro_rpc_state.aro_projection.container_id
}

aro_rpc_container_envelope(request) if {
    request.exec_id == request.container_id
    request.sandbox_pidns == false
    request.devices == []
    object.get(request, "shared_mounts", []) == []
    object.get(request, "string_user", null) == null
    object.get(request, "stdin_port", 0) == 0
    object.get(request, "stdout_port", 0) == 0
    object.get(request, "stderr_port", 0) == 0
}

aro_rpc_container_request(request, role, profile) := normalized if {
    oci := request.OCI
    root := object.remove(oci.Root, {"Path"})
    annotations := aro_rpc_annotations(oci.Annotations, role, profile)
    normalized_oci := aro_rpc_oci(oci, role, root, annotations, profile)
    normalized := object.union(object.remove(request, {"container_id", "exec_id", "storages", "OCI"}), {"OCI": normalized_oci})
}

aro_rpc_oci(oci, role, root, annotations, profile) := object.union(rest, {"Root": root, "Annotations": annotations, "Mounts": mounts}) if {
    role == "sandbox"
    copies := object.get(aro_rpc_state, "aro_pause_copies", {})
    object.keys(copies) == object.keys(profile.pause_files)
    mounts := [aro_rpc_pause_mount(mount, copies) | some mount in oci.Mounts]
    count(mounts) == count(oci.Mounts)
    rest := object.remove(oci, {"Root", "Annotations", "Mounts"})
}

aro_rpc_oci(oci, role, root, annotations, _) := normalized if {
    role == "container"
    mounts := [aro_rpc_reviewed_mount(mount) | some mount in oci.Mounts]
    count(mounts) == count(oci.Mounts)
    rest := object.remove(oci, {"Process", "Root", "Annotations", "Mounts"})
    normalized := object.union(rest, {"Root": root, "Annotations": annotations, "Mounts": mounts})
}

aro_rpc_pause_mount(mount, copies) := object.union(mount, {"source": sprintf("aro:pause:%s", [name])}) if {
    some name, destination in aro_rpc_pause_destinations
    mount.destination == destination
    mount.type_ == "bind"
    mount.source == copies[name]
}

aro_rpc_pause_mount(mount, _) := mount if {
    not mount.destination in {destination | some _, destination in aro_rpc_pause_destinations}
}

aro_rpc_reviewed_mount(mount) := object.union(mount, {"source": sprintf("aro:%s", [mount.destination])}) if {
    mount.destination in aro_rpc_bound_destinations
}

aro_rpc_reviewed_mount(mount) := mount if {
    not mount.destination in aro_rpc_bound_destinations
}

aro_rpc_bound_destinations := {definition.destination | some definition in aro_infra_volumes} | {"/run/openshell", "/var/log"}

aro_rpc_annotations(annotations, role, _) := annotations if {
    role == "sandbox"
}

aro_rpc_annotations(annotations, role, profile) := object.remove(annotations, {"io.kubernetes.cri-o.SandboxID"}) if {
    role == "container"
    object.get(profile, "launch_identity", "exact-pod") == "exact-pod"
}

aro_rpc_annotations(annotations, role, profile) := normalized if {
    role == "container"
    profile.launch_identity == "openshell-sandbox-v4"
    normalized := object.remove(annotations, {"io.kubernetes.cri-o.SandboxID", "io.kubernetes.pod.name", "openshell.ai/sandbox-id"})
}

aro_rpc_allow(ops) := {"allowed": true, "ops": ops}

aro_rpc_op(key, value) := {"op": "add", "path": sprintf("/pstate/%s", [key]), "value": value}
