package agent_policy

import rego.v1

launch_sandbox := {"sandbox_id": sandbox_id, "storages": [fixture_shm]}
launch_bootstrap := `{"purpose":"supervisor"}`
launch_process := {
    "Args": ["/openshell-supervisor", "--fixture"],
    "Env": ["HOME=/home/sandbox", sprintf("SAW_CONFIDENTIAL_BOOTSTRAP_JSON=%s", [launch_bootstrap])],
    "User": {"UID": 1000870000, "GID": 1000870000, "AdditionalGids": [1000870000]},
    "Cwd": "/",
    "NoNewPrivileges": true,
}
launch_profile := {
    "storage": profile,
    "infrastructure": infra_test_profile,
    "bootstrap_json": launch_bootstrap,
    "process": launch_process,
}
launch_request := object.union(supervisor, {"OCI": oci, "exec_id": supervisor_id, "sandbox_pidns": false}) if {
    mounts := array.concat(supervisor.OCI.Mounts, infra_launch_mounts)
    oci := object.union(supervisor.OCI, {"Mounts": mounts, "Process": launch_process})
}

launch_patch(state, ops) := object.union(state, {key: op.value}) if {
    count(ops) == 1
    op := ops[0]
    op.op == "add"
    startswith(op.path, "/pstate/")
    key := trim_prefix(op.path, "/pstate/")
    key in {"aro_sandbox_id", "aro_projection"}
}

launch_root(volume) := infra_copy(volume, "", "Directory", infra_dir_metadata, 0, null)

launch_root_state(state, volume) := launch_patch(state, ops) if {
    ops := aro_infra_copy_ops(launch_root(volume), infra_test_profile, state)
}

launch_ready_state := state if {
    sandbox_ops := aro_sandbox_storage_ops(launch_sandbox, profile, {})
    sandbox_state := launch_patch({}, sandbox_ops)
    supervisor_state := launch_root_state(sandbox_state, "supervisor")
    token_state := launch_root_state(supervisor_state, "openshell")
    state := launch_root_state(token_state, "openshell-tls")
}

launch_with_oci(changes) := object.union(launch_request, {"OCI": object.union(launch_request.OCI, changes)})

test_copyfile_reserves_one_provisional_volume_root_at_a_time if {
    sandbox_ops := aro_sandbox_storage_ops(launch_sandbox, profile, {})
    sandbox_state := launch_patch({}, sandbox_ops)
    not aro_sandbox_storage_ops(launch_sandbox, profile, sandbox_state)
    not aro_sandbox_storage_ops(object.union(launch_sandbox, {"sandbox_id": "invalid"}), profile, {})
    not aro_infra_copy_ops(launch_root("openshell"), infra_test_profile, {})
    not aro_infra_copy_ops(object.union(launch_root("openshell"), {"path": infra_path(sandbox_id, "openshell")}), infra_test_profile, sandbox_state)
    token := infra_copy("openshell", sprintf("/%s/token", [infra_generation]), "Regular", infra_file_metadata, 256, null)
    not aro_infra_copy_ops(token, infra_test_profile, sandbox_state)
    token_state := launch_root_state(sandbox_state, "openshell")
    token_state.aro_projection == {
        "container_id": infra_container,
        "phase": "copying",
        "roots": {"openshell": infra_path(infra_container, "openshell")},
    }
    aro_infra_copy_ops(token, infra_test_profile, token_state) == []
    not aro_infra_copy_ops(launch_root("openshell"), infra_test_profile, token_state)
    other_root := object.union(launch_root("supervisor"), {"path": infra_path(infra_other_container, "supervisor")})
    not aro_infra_copy_ops(other_root, infra_test_profile, token_state)
    same_volume_new_root := replace(launch_root("openshell").path, "0123456789abcdef", "0123456789abcdee")
    not aro_infra_copy_ops(object.union(launch_root("openshell"), {"path": same_volume_new_root}), infra_test_profile, token_state)
    not aro_supervisor_launch_ops(launch_request, launch_profile, token_state)
}

test_supervisor_binds_only_the_validated_storage_process_and_projected_roots if {
    ops := aro_supervisor_launch_ops(launch_request, launch_profile, launch_ready_state)
    bound := launch_patch(launch_ready_state, ops)
    bound.aro_projection == object.union(launch_ready_state.aro_projection, {"phase": "bound"})
    not aro_supervisor_launch_ops(launch_request, launch_profile, bound)
    not aro_supervisor_launch_ops(pause, launch_profile, launch_ready_state)
    not aro_supervisor_launch_ops(object.union(launch_request, {"storages": [launch_request.storages[0]]}), launch_profile, launch_ready_state)
    not aro_supervisor_launch_ops(object.union(launch_request, {"exec_id": sandbox_id}), launch_profile, launch_ready_state)
    not aro_supervisor_launch_ops(object.union(launch_request, {"sandbox_pidns": true}), launch_profile, launch_ready_state)
    wrong_sandbox := object.union(launch_request.OCI.Annotations, {"io.kubernetes.cri-o.SandboxID": infra_other_container})
    not aro_infra_bind_ops(launch_with_oci({"Annotations": wrong_sandbox}), infra_test_profile, launch_ready_state)
    mounts := [object.union(mount, {"source": replace(mount.source, "0123456789abcdef", "0123456789abcdee")}) | some mount in launch_request.OCI.Mounts]
    wrong_roots := launch_with_oci({"Mounts": mounts})
    aro_infra_mounts_match(wrong_roots, infra_test_profile)
    not aro_supervisor_launch_ops(wrong_roots, launch_profile, launch_ready_state)
}

test_bound_projections_accept_rotation_only_inside_the_existing_roots if {
    ops := aro_supervisor_launch_ops(launch_request, launch_profile, launch_ready_state)
    bound := launch_patch(launch_ready_state, ops)
    directory := infra_copy("openshell", sprintf("/%s", [infra_replacement]), "Directory", infra_dir_metadata, 0, null)
    token := infra_copy("openshell", sprintf("/%s/token", [infra_replacement]), "Regular", infra_file_metadata, 256, null)
    link := infra_copy("openshell", "/..data", "Symlink", infra_link_metadata, 0, infra_replacement)
    every copy in [directory, token, link] {
        aro_infra_copy_ops(copy, infra_test_profile, bound) == []
        other_path := replace(copy.path, infra_container, infra_other_container)
        alternate_root := replace(copy.path, "0123456789abcdef", "0123456789abcdee")
        not aro_infra_copy_ops(object.union(copy, {"path": other_path}), infra_test_profile, bound)
        not aro_infra_copy_ops(object.union(copy, {"path": alternate_root}), infra_test_profile, bound)
    }
    not aro_infra_copy_ops(launch_root("openshell"), infra_test_profile, bound)
}

test_supervisor_process_rejects_changed_command_environment_and_identity if {
    every changes in [
        {"Args": ["/bin/sh"]},
        {"Env": ["HOME=/home/sandbox", `SAW_CONFIDENTIAL_BOOTSTRAP_JSON={"purpose":"other"}`]},
        {"Env": array.concat(launch_process.Env, ["AWS_SECRET_ACCESS_KEY=unapproved-fixture"])},
        {"User": object.union(launch_process.User, {"UID": 0})},
        {"NoNewPrivileges": false},
    ] {
        changed := launch_with_oci({"Process": object.union(launch_process, changes)})
        not aro_supervisor_launch_ops(changed, launch_profile, launch_ready_state)
    }
    not aro_supervisor_launch_ops(launch_with_oci({"Process": null}), launch_profile, launch_ready_state)
}

test_measured_process_requires_one_canonical_bootstrap_entry if {
    every env in [
        ["HOME=/home/sandbox"],
        array.concat(launch_process.Env, [launch_process.Env[1]]),
        array.concat(launch_process.Env, [" SAW_CONFIDENTIAL_BOOTSTRAP_JSON={}"]),
        array.concat(launch_process.Env, ["HOME=/other"]),
    ] {
        changed := object.union(launch_process, {"Env": env})
        not aro_supervisor_process_matches(changed, changed, launch_bootstrap)
    }
    not aro_supervisor_process_matches(launch_process, launch_process, "not JSON")
}

test_dynamic_launch_id_must_link_one_uuid_to_the_supervisor_pod_and_environment if {
    template_uuid := "01234567-89ab-4cde-8fab-0123456789ab"
    runtime_uuid := "12345678-9abc-4def-8abc-123456789abc"
    template_env := array.concat(launch_process.Env, [sprintf("OPENSHELL_SANDBOX_ID=%s", [template_uuid])])
    template := object.union(launch_process, {"Env": template_env})
    approved := object.union(launch_profile, {"process": template, "launch_identity": "openshell-sandbox-v4"})
    runtime_env := array.concat(launch_process.Env, [sprintf("OPENSHELL_SANDBOX_ID=%s", [runtime_uuid])])
    runtime_process := object.union(launch_process, {"Env": runtime_env})
    annotations := object.union(launch_request.OCI.Annotations, {
        "openshell.ai/sandbox-id": runtime_uuid,
        "io.kubernetes.pod.name": sprintf("os-supervisor-%s", [runtime_uuid]),
    })
    runtime := launch_with_oci({"Annotations": annotations, "Process": runtime_process})
    runtime_state := object.union(launch_ready_state, {"aro_openshell_launch_id": runtime_uuid})
    aro_supervisor_launch_ops(runtime, approved, runtime_state)
    not aro_supervisor_launch_ops(runtime, approved, launch_ready_state)
    not aro_supervisor_launch_ops(runtime, approved, object.union(runtime_state, {"aro_openshell_launch_id": template_uuid}))
    not aro_supervisor_launch_ops(runtime, object.union(approved, {"launch_identity": "exact-pod"}), runtime_state)
    not aro_supervisor_launch_ops(runtime, object.union(approved, {"launch_identity": "unknown"}), runtime_state)
    not aro_supervisor_launch_ops(launch_with_oci({"Annotations": annotations, "Process": template}), approved, runtime_state)
    not aro_supervisor_launch_ops(launch_with_oci({"Process": runtime_process}), approved, runtime_state)

    mismatch := object.union(annotations, {"io.kubernetes.pod.name": sprintf("os-supervisor-%s", [template_uuid])})
    not aro_supervisor_launch_ops(launch_with_oci({"Annotations": mismatch, "Process": runtime_process}), approved, runtime_state)
    changed_env := array.concat(["HOME=/other"], array.slice(runtime_env, 1, count(runtime_env)))
    changed_process := object.union(runtime_process, {"Env": changed_env})
    not aro_supervisor_launch_ops(launch_with_oci({"Annotations": annotations, "Process": changed_process}), approved, runtime_state)
    invalid_uuid := "12345678-9abc-1def-8abc-123456789abc"
    invalid_annotations := object.union(annotations, {
        "openshell.ai/sandbox-id": invalid_uuid,
        "io.kubernetes.pod.name": sprintf("os-supervisor-%s", [invalid_uuid]),
    })
    invalid_process := object.union(launch_process, {"Env": array.concat(launch_process.Env, [sprintf("OPENSHELL_SANDBOX_ID=%s", [invalid_uuid])])})
    not aro_supervisor_launch_ops(launch_with_oci({"Annotations": invalid_annotations, "Process": invalid_process}), approved, runtime_state)
}
