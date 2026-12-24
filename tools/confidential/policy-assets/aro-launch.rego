package agent_policy

import future.keywords.every
import future.keywords.if
import future.keywords.in

aro_bootstrap_env_prefix := "SAW_CONFIDENTIAL_BOOTSTRAP_JSON="
aro_launch_id_prefix := "OPENSHELL_SANDBOX_ID="
aro_launch_pod_prefix := "os-supervisor-"
aro_launch_uuid_pattern := "^[a-f0-9]{8}-[a-f0-9]{4}-4[a-f0-9]{3}-[89ab][a-f0-9]{3}-[a-f0-9]{12}$"

aro_sandbox_storage_ops(request, profile, state) := [op] if {
    not state.aro_sandbox_id
    not state.aro_projection
    regex.match("^[a-f0-9]{64}$", request.sandbox_id)
    aro_sandbox_storage_matches(request, profile)
    op := {"op": "add", "path": "/pstate/aro_sandbox_id", "value": request.sandbox_id}
}

aro_supervisor_launch_ops(request, profile, state) := ops if {
    aro_container_storage_matches(request, profile.storage)
    request.exec_id == request.container_id
    request.sandbox_pidns == false
    expected := aro_supervisor_expected_process(request, profile, state)
    aro_supervisor_process_matches(request.OCI.Process, expected, profile.bootstrap_json)
    ops := aro_infra_bind_ops(request, profile.infrastructure, state)
}

aro_supervisor_expected_process(_, profile, _) := profile.process if {
    object.get(profile, "launch_identity", "exact-pod") == "exact-pod"
}

aro_supervisor_expected_process(request, profile, state) := expected if {
    profile.launch_identity == "openshell-sandbox-v4"
    annotations := request.OCI.Annotations
    sandbox_uuid := annotations["openshell.ai/sandbox-id"]
    sandbox_uuid == state.aro_openshell_launch_id
    annotations["io.kubernetes.pod.name"] == concat("", [aro_launch_pod_prefix, sandbox_uuid])
    regex.match(aro_launch_uuid_pattern, sandbox_uuid)

    entries := [entry | some entry in profile.process.Env; startswith(entry, aro_launch_id_prefix)]
    count(entries) == 1
    regex.match(aro_launch_uuid_pattern, trim_prefix(entries[0], aro_launch_id_prefix))
    expected_entry := concat("", [aro_launch_id_prefix, sandbox_uuid])
    env := [aro_supervisor_expected_env(entry, entries[0], expected_entry) | some entry in profile.process.Env]
    expected := object.union(profile.process, {"Env": env})
}

aro_supervisor_expected_env(entry, template, expected) := expected if {
    entry == template
}

aro_supervisor_expected_env(entry, template, _) := entry if {
    entry != template
}

aro_supervisor_process_matches(process, expected, bootstrap_json) if {
    is_object(expected)
    process == expected
    is_array(process.Args)
    count(process.Args) > 0
    process.Args[0] != ""
    every arg in process.Args {
        is_string(arg)
    }

    is_array(process.Env)
    names := {name |
        some entry in process.Env
        name := split(entry, "=")[0]
        regex.match("^[A-Za-z_][A-Za-z0-9_]*=", entry)
    }
    count(names) == count(process.Env)
    is_object(json.unmarshal(bootstrap_json))
    bootstrap_entries := [entry | some entry in process.Env; startswith(entry, aro_bootstrap_env_prefix)]
    bootstrap_entries == [concat("", [aro_bootstrap_env_prefix, bootstrap_json])]
}
