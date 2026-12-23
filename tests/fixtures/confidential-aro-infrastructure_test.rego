package agent_policy

import rego.v1

infra_container := "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
infra_other_container := "cccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccc"
infra_generation := "..2026_12_23_10_55_21.123456789"
infra_replacement := "..2026_12_23_11_00_01.123456789"
infra_dir_metadata := {"mode": 17901, "uid": 0, "gid": 1000870000}
infra_link_metadata := {"mode": 41471, "uid": 0, "gid": 0}
infra_file_metadata := {"mode": 33056, "uid": 0, "gid": 1000870000, "max_bytes": 8192}
infra_readonly := ["ro", "rbind", "rprivate"]
infra_test_profile := {
    "supervisor": infra_config({"runtime-descriptor.json": infra_file_metadata, "auth.json": infra_file_metadata}),
    "openshell": infra_config({"token": infra_file_metadata}),
    "openshell-tls": infra_config({"ca.crt": infra_file_metadata}),
}

infra_config(files) := {
    "root": infra_dir_metadata,
    "generation": infra_dir_metadata,
    "link": infra_link_metadata,
    "mount_options": infra_readonly,
    "files": files,
}

infra_path(container_id, volume) := sprintf("/run/kata-containers/shared/containers/%s-0123456789abcdef-%s", [container_id, volume])

infra_copy(volume, relative, kind, meta, size, target) := {
    "path": sprintf("%s%s", [infra_path(infra_container, volume), relative]),
    "dir_mode": 2147484136,
    "file_type": kind,
    "file_mode": meta.mode,
    "uid": meta.uid,
    "gid": meta.gid,
    "offset": 0,
    "file_size": size,
    "symlink_target": target,
}

infra_mount(volume, destination) := {
    "type_": "bind",
    "source": infra_path(infra_container, volume),
    "destination": destination,
    "options": infra_readonly,
}

infra_launch(mounts) := {
    "container_id": infra_container,
    "OCI": {"Annotations": {"io.kubernetes.cri-o.ContainerType": "container"}, "Mounts": mounts},
}

infra_launch_mounts := [
    infra_mount("supervisor", "/.openshell/supervisor"),
    infra_mount("openshell", "/var/run/secrets/openshell"),
    infra_mount("openshell-tls", "/var/run/secrets/openshell-tls"),
]

test_infrastructure_mounts_require_all_three_exact_readonly_mappings if {
    aro_infra_mounts_match(infra_launch(infra_launch_mounts), infra_test_profile)
    not aro_infra_mounts_match(infra_launch(array.slice(infra_launch_mounts, 0, 2)), infra_test_profile)
    first := infra_launch_mounts[0]
    rest := array.slice(infra_launch_mounts, 1, 3)
    every patch in [
        {"options": ["rw", "rbind", "rprivate"]},
        {"options": ["ro", "rbind"]},
        {"source": infra_path(infra_other_container, "supervisor")},
        {"source": infra_path(infra_container, "openshell")},
        {"source": sprintf("%s/auth.json", [first.source])},
        {"type_": "virtiofs"},
    ] {
        changed := array.concat([object.union(first, patch)], rest)
        not aro_infra_mounts_match(infra_launch(changed), infra_test_profile)
    }
    repeated := array.concat(infra_launch_mounts, [first])
    not aro_infra_mounts_match(infra_launch(repeated), infra_test_profile)
    alias := object.union(first, {"destination": "/other", "source": sprintf("%s/auth.json", [first.source])})
    not aro_infra_mounts_match(infra_launch(array.concat(infra_launch_mounts, [alias])), infra_test_profile)
}

test_copyfile_allows_expected_atomic_projection_entries_and_rotation if {
    root := infra_copy("openshell", "", "Directory", infra_dir_metadata, 0, null)
    data_link := infra_copy("openshell", "/..data", "Symlink", infra_link_metadata, 0, infra_generation)
    token_link := infra_copy("openshell", "/token", "Symlink", infra_link_metadata, 0, "..data/token")
    auth_file := infra_copy("supervisor", sprintf("/%s/auth.json", [infra_generation]), "Regular", infra_file_metadata, 100, null)
    ca_file := infra_copy("openshell-tls", sprintf("/%s/ca.crt", [infra_generation]), "Regular", infra_file_metadata, 1024, null)
    every request in [root, data_link, token_link, auth_file, ca_file] {
        aro_infra_copy_matches(request, infra_test_profile, infra_container)
    }
    every timestamp in [infra_generation, infra_replacement] {
        directory := infra_copy("openshell", sprintf("/%s", [timestamp]), "Directory", infra_dir_metadata, 0, null)
        token_file := infra_copy("openshell", sprintf("/%s/token", [timestamp]), "Regular", infra_file_metadata, 256, null)
        updated := object.union(data_link, {"symlink_target": timestamp})
        aro_infra_copy_matches(directory, infra_test_profile, infra_container)
        aro_infra_copy_matches(token_file, infra_test_profile, infra_container)
        aro_infra_copy_matches(updated, infra_test_profile, infra_container)
    }
}

test_copyfile_refuses_other_volumes_paths_and_profile_keys if {
    token := infra_copy("openshell", sprintf("/%s/token", [infra_generation]), "Regular", infra_file_metadata, 512, null)
    not aro_infra_copy_matches(token, infra_test_profile, infra_other_container)
    every path in [
        infra_path(infra_container, "unapproved"),
        sprintf("%s/token", [infra_path(infra_container, "openshell")]),
        sprintf("%s/%s/../token", [infra_path(infra_container, "openshell"), infra_generation]),
        sprintf("%s/%s/secret", [infra_path(infra_container, "openshell"), infra_generation]),
        sprintf("%s/%s/client-ca.crt", [infra_path(infra_container, "supervisor"), infra_generation]),
        sprintf("%s/%s/token", [infra_path(infra_container, "openshell-tls"), infra_generation]),
    ] {
        not aro_infra_copy_matches(object.union(token, {"path": path}), infra_test_profile, infra_container)
    }
}

test_copyfile_refuses_wrong_sizes_owner_modes_and_link_targets if {
    token := infra_copy("openshell", sprintf("/%s/token", [infra_generation]), "Regular", infra_file_metadata, 512, null)
    every patch in [
        {"offset": 1}, {"file_size": 0}, {"file_size": 8193}, {"file_size": 1048577},
        {"uid": 1}, {"gid": 0}, {"file_mode": 33279}, {"dir_mode": 493}, {"file_type": "Unknown"},
    ] {
        not aro_infra_copy_matches(object.union(token, patch), infra_test_profile, infra_container)
    }
    data_link := infra_copy("openshell", "/..data", "Symlink", infra_link_metadata, 0, infra_generation)
    token_link := infra_copy("openshell", "/token", "Symlink", infra_link_metadata, 0, "..data/token")
    every target in ["/var/run/secrets", "../other", "..data/ca.crt", "..data/token/", "..2026_12_23_10_55_21.123/other"] {
        not aro_infra_copy_matches(object.union(data_link, {"symlink_target": target}), infra_test_profile, infra_container)
        not aro_infra_copy_matches(object.union(token_link, {"symlink_target": target}), infra_test_profile, infra_container)
    }
}
