package agent_policy

import rego.v1

rpc_sandbox_config := {
    "hostname": "os-supervisor-fixture",
    "dns": ["nameserver 172.30.0.10"],
    "guest_hook_path": "",
    "kernel_modules": [],
    "sandbox_pidns": false,
}
rpc_sandbox := object.union(launch_sandbox, rpc_sandbox_config)
rpc_pause := object.union(pause, {"exec_id": sandbox_id, "sandbox_pidns": false, "devices": []})
rpc_supervisor := object.union(launch_request, {"devices": []})
rpc_route := {"routes": {"Routes": [{"dest": "192.0.2.0/24", "device": "eth0"}]}}

rpc_reviewed_mounts := [
    fixture_mount("aro:/run/openshell", "/run/openshell"),
    fixture_mount("aro:/var/log", "/var/log"),
    {"type_": "bind", "source": "aro:/.openshell/supervisor", "destination": "/.openshell/supervisor", "options": infra_readonly},
    {"type_": "bind", "source": "aro:/var/run/secrets/openshell", "destination": "/var/run/secrets/openshell", "options": infra_readonly},
    {"type_": "bind", "source": "aro:/var/run/secrets/openshell-tls", "destination": "/var/run/secrets/openshell-tls", "options": infra_readonly},
]
rpc_test_profile := object.union(launch_profile, {
    "sandbox_request": rpc_sandbox_config,
    "pause_request": {
        "devices": [],
        "sandbox_pidns": false,
        "OCI": {"Annotations": pause.OCI.Annotations, "Root": {}, "Mounts": []},
    },
    "pause_files": {},
    "supervisor_request": {
        "devices": [],
        "sandbox_pidns": false,
        "OCI": {
            "Root": {},
            "Annotations": {"io.kubernetes.cri-o.ContainerType": "container", "io.kubernetes.cri-o.ImageName": profile.supervisor_image},
            "Mounts": rpc_reviewed_mounts,
        },
    },
    "remove_timeout_seconds": 0,
    "guest_details_request": {"mem_block_size": true, "mem_hotplug_probe": true},
    "network_requests": {"UpdateRoutesRequest": [rpc_route]},
})

rpc_decisions := {
    "AllowRequestsFailingPolicy": AllowRequestsFailingPolicy,
    "AddARPNeighborsRequest": AddARPNeighborsRequest,
    "CopyFileRequest": CopyFileRequest,
    "CreateContainerRequest": CreateContainerRequest,
    "CreateSandboxRequest": CreateSandboxRequest,
    "DestroySandboxRequest": DestroySandboxRequest,
    "ExecProcessRequest": ExecProcessRequest,
    "GuestDetailsRequest": GuestDetailsRequest,
    "ReadStreamRequest": ReadStreamRequest,
    "RemoveContainerRequest": RemoveContainerRequest,
    "SetPolicyRequest": SetPolicyRequest,
    "SignalProcessRequest": SignalProcessRequest,
    "StartContainerRequest": StartContainerRequest,
    "UpdateInterfaceRequest": UpdateInterfaceRequest,
    "UpdateRoutesRequest": UpdateRoutesRequest,
    "WaitProcessRequest": WaitProcessRequest,
    "WriteStreamRequest": WriteStreamRequest,
}

rpc_check(endpoint, request, state) := result if {
    result := rpc_decisions[endpoint] with input as request with data.pstate as state with data.agent_policy.aro_rpc_profile as rpc_test_profile
}

rpc_apply(endpoint, request, state) := updated if {
    result := rpc_check(endpoint, request, state)
    result.allowed
    count(result.ops) == 1
    op := result.ops[0]
    op.op == "add"
    startswith(op.path, "/pstate/")
    key := trim_prefix(op.path, "/pstate/")
    not contains(key, "/")
    updated := object.union(state, {key: op.value})
}

rpc_sandbox_state := rpc_apply("CreateSandboxRequest", rpc_sandbox, {})
rpc_pause_bound := rpc_apply("CreateContainerRequest", rpc_pause, rpc_sandbox_state)
rpc_pause_started := rpc_apply("StartContainerRequest", {"container_id": sandbox_id}, rpc_pause_bound)
rpc_partial := rpc_apply("CopyFileRequest", launch_root("supervisor"), rpc_pause_started)
rpc_copy_state := state if {
    token_root := rpc_apply("CopyFileRequest", launch_root("openshell"), rpc_partial)
    state := rpc_apply("CopyFileRequest", launch_root("openshell-tls"), token_root)
}
rpc_bound := rpc_apply("CreateContainerRequest", rpc_supervisor, rpc_copy_state)

test_aro_rpc_state_binds_sandbox_then_pause_then_supervisor if {
    rpc_sandbox_state == {"aro_sandbox_id": sandbox_id}
    rpc_pause_bound.aro_pause_bound
    rpc_pause_started.aro_pause_started
    rpc_partial.aro_projection.phase == "copying"
    rpc_bound.aro_projection.phase == "bound"
    rpc_bound.aro_projection.container_id == supervisor_id
    rpc_check("CreateSandboxRequest", rpc_sandbox, rpc_sandbox_state) == false
    rpc_check("CreateContainerRequest", rpc_pause, rpc_pause_bound) == false
    rpc_check("CreateContainerRequest", rpc_supervisor, rpc_partial) == false
    rpc_check("StartContainerRequest", {"container_id": supervisor_id}, rpc_copy_state) == false
    rpc_check("CopyFileRequest", launch_root("supervisor"), rpc_pause_bound) == false
    started := rpc_apply("StartContainerRequest", {"container_id": supervisor_id}, rpc_bound)
    started.aro_supervisor_started
    rpc_check("StartContainerRequest", {"container_id": supervisor_id}, started) == false
}

test_aro_rpc_pins_explicit_empty_remote_dns if {
    remote_request := object.union(rpc_sandbox, {"dns": []})
    profile := object.union(rpc_test_profile, {"sandbox_request": object.remove(remote_request, {"sandbox_id", "storages"})})
    decision := CreateSandboxRequest with input as remote_request with data.pstate as {} with data.agent_policy.aro_rpc_profile as profile
    decision.allowed
    with_pod_dns := CreateSandboxRequest with input as rpc_sandbox with data.pstate as {} with data.agent_policy.aro_rpc_profile as profile
    with_pod_dns == false
    omitted_dns := object.remove(remote_request, {"dns"})
    missing := CreateSandboxRequest with input as omitted_dns with data.pstate as {} with data.agent_policy.aro_rpc_profile as profile
    missing == false
}

test_aro_rpc_guest_details_is_exact_and_only_between_sandbox_and_pause if {
    request := rpc_test_profile.guest_details_request
    rpc_check("GuestDetailsRequest", request, rpc_sandbox_state)
    rpc_check("GuestDetailsRequest", request, {}) == false
    rpc_check("GuestDetailsRequest", request, rpc_pause_bound) == false
    rpc_check("GuestDetailsRequest", object.union(request, {"mem_hotplug_probe": false}), rpc_sandbox_state) == false
    rpc_check("GuestDetailsRequest", {"mem_block_size": true}, rpc_sandbox_state) == false
}

rpc_pause_share(name) := sprintf("/run/kata-containers/shared/containers/%s-0123456789abcdef-%s", [sandbox_id, name])
rpc_pause_mount(source, destination) := {"source": source, "destination": destination, "type_": "bind", "options": ["ro", "rbind"]}
rpc_pause_file_stat := {"file_type": "Regular", "file_mode": 33188, "dir_mode": 2147484136, "uid": 0, "gid": 0, "offset": 0, "symlink_target": null}
rpc_pause_resolver := object.union(rpc_pause_file_stat, {"path": rpc_pause_share("resolv.conf"), "file_size": 42})
rpc_pause_hostname := object.union(rpc_pause_file_stat, {"path": rpc_pause_share("hostname"), "file_size": 26})

rpc_pause_with_mounts(mounts) := object.union(rpc_pause, {"OCI": object.union(rpc_pause.OCI, {"Mounts": mounts})})

rpc_pause_profile := profile if {
    template := rpc_test_profile.pause_request
    mounts := [rpc_pause_mount("aro:pause:resolv.conf", "/etc/resolv.conf"), rpc_pause_mount("aro:pause:hostname", "/etc/hostname")]
    expected := object.union(template, {"OCI": object.union(template.OCI, {"Mounts": mounts})})
    profile := object.union(rpc_test_profile, {"pause_files": {"resolv.conf": 42, "hostname": 26}, "pause_request": expected})
}

rpc_pause_fixture_decision(endpoint, request, state) := decision if {
    decision := rpc_decisions[endpoint] with input as request with data.pstate as state with data.agent_policy.aro_rpc_profile as rpc_pause_profile
}

rpc_pause_fixture_copy(request, state) := updated if {
    decision := rpc_pause_fixture_decision("CopyFileRequest", request, state)
    decision.allowed
    decision.ops[0].path == "/pstate/aro_pause_copies"
    updated := object.union(state, {"aro_pause_copies": decision.ops[0].value})
}

test_aro_rpc_pause_mounts_bind_exact_prior_copies if {
    mounts := [rpc_pause_mount(rpc_pause_resolver.path, "/etc/resolv.conf"), rpc_pause_mount(rpc_pause_hostname.path, "/etc/hostname")]
    request := rpc_pause_with_mounts(mounts)
    first := rpc_pause_fixture_copy(rpc_pause_resolver, rpc_sandbox_state)
    copied := rpc_pause_fixture_copy(rpc_pause_hostname, first)
    expected := {"allowed": true, "ops": [{"op": "add", "path": "/pstate/aro_pause_bound", "value": true}]}
    rpc_pause_fixture_decision("CreateContainerRequest", request, copied) == expected
    rpc_pause_fixture_decision("CreateContainerRequest", request, first) == false
    wrong := rpc_pause_mount(rpc_pause_share("other"), "/etc/resolv.conf")
    rpc_pause_fixture_decision("CreateContainerRequest", rpc_pause_with_mounts([wrong, mounts[1]]), copied) == false
    rpc_pause_fixture_decision("CreateContainerRequest", rpc_pause_with_mounts([mounts[1], mounts[0]]), copied) == false
}

test_aro_rpc_pause_copies_are_bounded_and_not_reusable if {
    source := rpc_pause_resolver
    copy := rpc_pause_fixture_copy(source, rpc_sandbox_state)
    every state in [{}, copy, rpc_pause_bound, object.union(rpc_sandbox_state, {"aro_destroyed": true})] {
        rpc_pause_fixture_decision("CopyFileRequest", source, state) == false
    }
    every patch in [
        {"file_size": 43}, {"offset": 1}, {"uid": 1000}, {"file_mode": 33279},
        {"file_type": "Symlink", "symlink_target": "hostname"},
        {"path": rpc_pause_share("secrets")}, {"path": replace(source.path, sandbox_id, supervisor_id)},
        {"path": concat("/", [source.path, "extra"])}, {"data": [1]},
    ] {
        rpc_pause_fixture_decision("CopyFileRequest", object.union(source, patch), rpc_sandbox_state) == false
    }
}

test_aro_rpc_rejects_unreviewed_sandbox_pause_and_supervisor_fields if {
    every patch in [
        {"dns": ["nameserver 192.0.2.99"]}, {"guest_hook_path": "/unreviewed"},
        {"sandbox_pidns": true}, {"kernel_modules": [{"name": "unreviewed"}]}, {"unknown": true},
    ] {
        rpc_check("CreateSandboxRequest", object.union(rpc_sandbox, patch), {}) == false
    }
    root := object.union(rpc_pause.OCI.Root, {"Readonly": true})
    changed_pause := object.union(rpc_pause, {"OCI": object.union(rpc_pause.OCI, {"Root": root})})
    rpc_check("CreateContainerRequest", changed_pause, rpc_sandbox_state) == false
    every extra in [
        {"devices": [{}]}, {"shared_mounts": [{}]}, {"stdin_port": 1},
        {"string_user": {"uid": "0"}}, {"unknown": true},
    ] {
        rpc_check("CreateContainerRequest", object.union(rpc_supervisor, extra), rpc_copy_state) == false
    }
    reordered := array.concat([rpc_supervisor.OCI.Mounts[1], rpc_supervisor.OCI.Mounts[0]], array.slice(rpc_supervisor.OCI.Mounts, 2, 5))
    extra_mount := {"type_": "bind", "source": "/unreviewed", "destination": "/unreviewed", "options": ["ro"]}
    every change in [
        {"Mounts": reordered}, {"Mounts": array.concat(rpc_supervisor.OCI.Mounts, [extra_mount])},
        {"Hooks": {"prestart": [{}]}}, {"Root": object.union(rpc_supervisor.OCI.Root, {"Readonly": true})},
        {"Annotations": object.union(rpc_supervisor.OCI.Annotations, {"unreviewed": "fixture"})},
    ] {
        mutated := object.union(rpc_supervisor, {"OCI": object.union(rpc_supervisor.OCI, change)})
        rpc_check("CreateContainerRequest", mutated, rpc_copy_state) == false
    }
}

test_aro_rpc_content_access_denied_and_lifecycle_scoped_to_bound_containers if {
    every endpoint in ["ExecProcessRequest", "SetPolicyRequest", "ReadStreamRequest", "WriteStreamRequest", "AllowRequestsFailingPolicy"] {
        rpc_check(endpoint, {"container_id": supervisor_id, "exec_id": supervisor_id}, rpc_bound) == false
    }
    signal := {"container_id": supervisor_id, "exec_id": supervisor_id, "signal": 15}
    rpc_check("SignalProcessRequest", signal, rpc_bound)
    rpc_check("SignalProcessRequest", object.union(signal, {"container_id": infra_other_container}), rpc_bound) == false
    rpc_check("SignalProcessRequest", object.union(signal, {"signal": 19}), rpc_bound) == false
    rpc_check("WaitProcessRequest", object.remove(signal, {"signal"}), rpc_bound)
    removed := rpc_apply("RemoveContainerRequest", {"container_id": supervisor_id, "timeout": 0}, rpc_bound)
    removed.aro_supervisor_removed
    rpc_check("SignalProcessRequest", signal, removed) == false
    rpc_check("CopyFileRequest", launch_root("supervisor"), removed) == false
    destroyed := rpc_apply("DestroySandboxRequest", {}, removed)
    rpc_check("StartContainerRequest", {"container_id": sandbox_id}, destroyed) == false
    rpc_check("CreateSandboxRequest", rpc_sandbox, destroyed) == false
}

test_aro_rpc_network_requests_require_reviewed_payload_and_bound_pause if {
    rpc_check("UpdateRoutesRequest", rpc_route, rpc_sandbox_state) == false
    rpc_check("UpdateRoutesRequest", rpc_route, rpc_pause_bound)
    rpc_check("UpdateRoutesRequest", object.union(rpc_route, {"routes": {"Routes": []}}), rpc_pause_bound) == false
    rpc_check("UpdateInterfaceRequest", {"interface": {}}, rpc_pause_bound) == false
    rpc_check("AddARPNeighborsRequest", {"neighbors": {}}, rpc_pause_bound) == false
}

test_aro_rpc_binds_one_replacement_hostname_to_guest_state if {
    sample := object.union(rpc_sandbox_config, {"hostname": "os-supervisor-01234567-89ab-4cde-8fab-0123456789ab"})
    approved := object.union(rpc_test_profile, {"launch_identity": "openshell-sandbox-v4", "sandbox_request": sample})
    launch_id := "12345678-9abc-4def-8abc-123456789abc"
    request := object.union(rpc_sandbox, {"hostname": sprintf("os-supervisor-%s", [launch_id])})
    decision := CreateSandboxRequest with input as request with data.pstate as {} with data.agent_policy.aro_rpc_profile as approved
    decision == {"allowed": true, "ops": [aro_rpc_op("aro_sandbox_id", sandbox_id), aro_rpc_op("aro_openshell_launch_id", launch_id)]}
    rpc_check("CreateSandboxRequest", request, {}) == false
    wrong_prefix := object.union(request, {"hostname": sprintf("arbitrary-%s", [launch_id])})
    wrong_dns := object.union(request, {"dns": ["nameserver 192.0.2.1"]})
    every invalid in [wrong_prefix, wrong_dns, rpc_sandbox] {
        denied := CreateSandboxRequest with input as invalid with data.pstate as {} with data.agent_policy.aro_rpc_profile as approved
        denied == false
    }
}

rpc_crio_fixed_annotations := object.union(pause.OCI.Annotations, {
    "io.kubernetes.cri-o.Namespace": "fixture",
    "io.kubernetes.pod.namespace": "fixture",
    "io.kubernetes.cri-o.Annotations": "{\"io.kubernetes.pod.terminationGracePeriod\":\"30\"}",
    "io.kubernetes.cri-o.Labels": "reviewed-opaque-label-bytes",
    "io.kubernetes.cri-o.CNIResult": "reviewed-opaque-network-metadata",
})

rpc_crio_launch_id := "12345678-9abc-4def-8abc-123456789abc"
rpc_crio_hostname := "os-supervisor-12345678-9abc-4def-8abc-123456789abc"
rpc_crio_pod_uid := "23456789-abcd-4ef0-9abc-234567890abc"
rpc_crio_parent := "kubepods-besteffort-pod23456789_abcd_4ef0_9abc_234567890abc.slice"
rpc_crio_userdata := sprintf("/run/containers/storage/overlay-containers/%s/userdata", [sandbox_id])
rpc_crio_name := "k8s_os-supervisor-12345678-9abc-4def-8abc-123456789abc_fixture_23456789-abcd-4ef0-9abc-234567890abc_0"

rpc_crio_annotations := object.union(rpc_crio_fixed_annotations, {
    "io.kubernetes.cri-o.Created": "2026-12-23T04:05:06.123456789Z",
    "io.katacontainers.pkg.oci.bundle_path": rpc_crio_userdata,
    "io.kubernetes.cri-o.CgroupParent": rpc_crio_parent,
    "io.kubernetes.cri-o.ContainerID": sandbox_id,
    "io.kubernetes.cri-o.ContainerName": "k8s_POD_os-supervisor-12345678-9abc-4def-8abc-123456789abc_fixture_23456789-abcd-4ef0-9abc-234567890abc_0",
    "io.kubernetes.cri-o.HostName": rpc_crio_hostname,
    "io.kubernetes.cri-o.HostnamePath": sprintf("%s/hostname", [rpc_crio_userdata]),
    "io.kubernetes.cri-o.KubeName": rpc_crio_hostname,
    "io.kubernetes.cri-o.LogPath": sprintf("/var/log/pods/%s_%s_%s/%s.log", ["fixture", rpc_crio_hostname, rpc_crio_pod_uid, sandbox_id]),
    "io.kubernetes.cri-o.Metadata": "{\"name\":\"os-supervisor-12345678-9abc-4def-8abc-123456789abc\",\"uid\":\"23456789-abcd-4ef0-9abc-234567890abc\",\"namespace\":\"fixture\"}",
    "io.kubernetes.cri-o.Name": rpc_crio_name,
    "io.kubernetes.cri-o.ResolvPath": sprintf("%s/resolv.conf", [rpc_crio_userdata]),
    "io.kubernetes.cri-o.SandboxID": sandbox_id,
    "io.kubernetes.cri-o.SandboxName": rpc_crio_name,
    "io.kubernetes.cri-o.ShmPath": sprintf("%s/shm", [rpc_crio_userdata]),
    "io.kubernetes.pod.name": rpc_crio_hostname,
    "io.kubernetes.pod.uid": rpc_crio_pod_uid,
})

rpc_crio_profile := profile if {
    template := rpc_test_profile.pause_request
    profile := object.union(rpc_test_profile, {
        "launch_identity": "openshell-sandbox-v4",
        "sandbox_request": object.union(rpc_sandbox_config, {"hostname": "os-supervisor-01234567-89ab-4cde-8fab-0123456789ab"}),
        "pause_crio": {"cgroup_prefix": "kubepods-besteffort"},
        "pause_request": object.union(template, {"OCI": object.union(template.OCI, {
            "Annotations": rpc_crio_fixed_annotations, "Linux": {"Namespaces": []}, "Process": {"Args": ["/usr/bin/pod"]},
        })}),
    })
}

rpc_crio_state := {"aro_sandbox_id": sandbox_id, "aro_openshell_launch_id": rpc_crio_launch_id}
rpc_crio_pause := object.union(rpc_pause, {"OCI": object.union(rpc_pause.OCI, {
    "Annotations": rpc_crio_annotations, "Hostname": rpc_crio_hostname, "Process": {"Args": ["/usr/bin/pod"]},
    "Linux": {"CgroupsPath": sprintf("%s:crio:%s", [rpc_crio_parent, sandbox_id]), "Namespaces": []},
})})

test_aro_rpc_constructs_exact_pause_identity_for_bound_replacement_hostname if {
    decision := CreateContainerRequest with input as rpc_crio_pause with data.pstate as rpc_crio_state with data.agent_policy.aro_rpc_profile as rpc_crio_profile
    decision == {"allowed": true, "ops": [aro_rpc_op("aro_pause_bound", {"pod_uid": rpc_crio_pod_uid})]}
    old_state := object.union(rpc_crio_state, {"aro_openshell_launch_id": "01234567-89ab-4cde-8fab-0123456789ab"})
    old_decision := CreateContainerRequest with input as rpc_crio_pause with data.pstate as old_state with data.agent_policy.aro_rpc_profile as rpc_crio_profile
    old_decision == false
}

test_aro_rpc_denies_changed_pause_aliases_and_opaque_annotations if {
    every mutation in [
        {"io.kubernetes.cri-o.Created": "not-a-timestamp"},
        {"io.kubernetes.cri-o.Created": "2026-12-23T04:05:06Z extra"},
        {"io.kubernetes.cri-o.ContainerID": supervisor_id},
        {"io.kubernetes.cri-o.HostnamePath": "/etc/hostname"},
        {"io.kubernetes.pod.uid": "655afd4e-8e41-4fab-8dee-f43e9cf3fc6b"},
        {"io.kubernetes.cri-o.CgroupParent": "kubepods.slice"},
        {"io.kubernetes.cri-o.Namespace": "foreign"},
        {"io.kubernetes.cri-o.Annotations": "{\"io.katacontainers.config.hypervisor.cc_init_data\":\"synthetic-initdata\",\"io.kubernetes.pod.terminationGracePeriod\":\"30\"}"},
        {"io.katacontainers.config.hypervisor.cc_init_data": "synthetic-initdata"},
        {"io.kubernetes.cri-o.Annotations": "{\"io.kubernetes.pod.terminationGracePeriod\":\"31\"}"},
        {"io.kubernetes.cri-o.Labels": "changed-labels"},
        {"io.kubernetes.cri-o.CNIResult": "changed-network"},
        {"io.kubernetes.cri-o.Unreviewed": "new"},
    ] {
        oci := object.union(rpc_crio_pause.OCI, {"Annotations": object.union(rpc_crio_annotations, mutation)})
        request := object.union(rpc_crio_pause, {"OCI": oci})
        decision := CreateContainerRequest with input as request with data.pstate as rpc_crio_state with data.agent_policy.aro_rpc_profile as rpc_crio_profile
        decision == false
    }
}

test_aro_rpc_supervisor_requires_the_bound_pause_pod_uid if {
    approved := object.union(rpc_test_profile, {"pause_crio": rpc_crio_profile.pause_crio})
    state := object.union(rpc_copy_state, {"aro_pause_bound": {"pod_uid": rpc_crio_pod_uid}})
    identity := {
        "io.kubernetes.cri-o.ContainerID": supervisor_id,
        "io.kubernetes.cri-o.Created": "2026-12-23T04:05:07Z",
        "io.kubernetes.pod.uid": rpc_crio_pod_uid,
    }
    request := object.union(rpc_supervisor, {"OCI": {"Annotations": identity}})
    allowed := CreateContainerRequest with input as request with data.pstate as state with data.agent_policy.aro_rpc_profile as approved
    allowed.allowed
    every mutation in [
        {"io.kubernetes.pod.uid": rpc_crio_launch_id},
        {"io.kubernetes.cri-o.ContainerID": sandbox_id},
        {"io.kubernetes.cri-o.Created": "2026-12-23T27:05:07Z"},
        {"unknown": "not-reviewed"},
    ] {
        changed := object.union(request, {"OCI": {"Annotations": mutation}})
        denied := CreateContainerRequest with input as changed with data.pstate as state with data.agent_policy.aro_rpc_profile as approved
        denied == false
    }
}

test_aro_rpc_crio_pause_keeps_the_process_and_linux_settings_exact if {
    every mutation in [
        {"Hostname": "another-pod"},
        {"Process": {"Args": ["/bin/sh"]}},
        {"Linux": {"CgroupsPath": "kubepods.slice:crio:wrong"}},
        {"Linux": {"Namespaces": [{"Type": "mount"}]}},
    ] {
        request := object.union(rpc_crio_pause, {"OCI": object.union(rpc_crio_pause.OCI, mutation)})
        decision := CreateContainerRequest with input as request with data.pstate as rpc_crio_state with data.agent_policy.aro_rpc_profile as rpc_crio_profile
        decision == false
    }
}
