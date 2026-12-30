#!/usr/bin/env python3
"""Assemble one public, reviewed ARO launch profile and guest policy."""

import argparse
import json
import re
from pathlib import Path


MODULES = ("aro-storage.rego", "aro-infrastructure.rego", "aro-launch.rego", "aro-rpc.rego")
PROFILE_FIELDS = {
    "storage", "infrastructure", "process", "bootstrap_json", "sandbox_request", "pause_request",
    "supervisor_request", "remove_timeout_seconds", "guest_details_request", "network_requests", "pause_files",
}
NETWORK_RPCS = {"UpdateInterfaceRequest", "UpdateRoutesRequest", "AddARPNeighborsRequest"}
SANDBOX_FIELDS = {"hostname", "dns", "sandbox_pidns", "guest_hook_path", "kernel_modules"}
PAUSE_FILES = {"resolv.conf": "/etc/resolv.conf", "hostname": "/etc/hostname"}
BOUND_DESTINATIONS = {
    "/run/openshell", "/var/log", "/.openshell/supervisor",
    "/var/run/secrets/openshell", "/var/run/secrets/openshell-tls",
}
BOOTSTRAP_PREFIX = "SAW_CONFIDENTIAL_BOOTSTRAP_JSON="
LAUNCH_ID_PREFIX = "OPENSHELL_SANDBOX_ID="
LAUNCH_UUID = re.compile(r"[a-f0-9]{8}-[a-f0-9]{4}-4[a-f0-9]{3}-[89ab][a-f0-9]{3}-[a-f0-9]{12}\Z")
DNS_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\Z")
INITDATA_ANNOTATION = "io.katacontainers.config.hypervisor.cc_init_data"
CRIO_ANNOTATIONS = "io.kubernetes.cri-o.Annotations"
PAUSE_CGROUP_PREFIXES = ("kubepods", "kubepods-besteffort", "kubepods-burstable")
PAUSE_GENERATED_ANNOTATIONS = {
    f"io.kubernetes.cri-o.{field}" for field in (
        "CgroupParent", "ContainerID", "ContainerName", "Created", "HostName", "HostnamePath", "KubeName",
        "LogPath", "Metadata", "Name", "ResolvPath", "SandboxID", "SandboxName", "ShmPath",
    )
} | {"io.katacontainers.pkg.oci.bundle_path", "io.kubernetes.pod.name", "io.kubernetes.pod.uid"}
PINNED_IMAGE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/-]*@sha256:[a-f0-9]{64}\Z")
REQUIRED_PROJECTION_FILES = {
    "supervisor": {"auth.json", "runtime-descriptor.json"},
    "openshell": {"token"},
    "openshell-tls": {"ca.crt"},
}


def unique_object(pairs):
    result = {}
    for name, value in pairs:
        if name in result:
            raise ValueError("duplicate JSON object field")
        result[name] = value
    return result


def reject_constant(_value):
    raise ValueError("non-JSON number")


def decode(raw):
    return json.loads(raw, object_pairs_hook=unique_object, parse_constant=reject_constant)


def unsigned(value, limit):
    return type(value) is int and 0 <= value <= limit


def mount_options(options, mode):
    conflicting = "rw" if mode == "ro" else "ro"
    return (isinstance(options, list) and all(isinstance(option, str) for option in options)
            and mode in options and conflicting not in options and len(set(options)) == len(options))


def file_metadata(entry):
    return isinstance(entry, dict) and all(unsigned(entry.get(name), 4294967295) for name in ("mode", "uid", "gid"))


def validate_infrastructure(infrastructure):
    if not isinstance(infrastructure, dict) or infrastructure.keys() != REQUIRED_PROJECTION_FILES.keys():
        raise ValueError("expected all three infrastructure projection profiles")
    for name, required_files in REQUIRED_PROJECTION_FILES.items():
        projection = infrastructure[name]
        if (not isinstance(projection, dict) or not mount_options(projection.get("mount_options"), "ro")
                or not all(file_metadata(projection.get(kind)) for kind in ("root", "generation", "link"))):
            raise ValueError("expected reviewed read-only mounts and projection metadata")
        files = projection.get("files")
        if (not isinstance(files, dict) or not required_files <= files.keys()
                or not all(file_metadata(entry) and unsigned(entry.get("max_bytes"), 1048576)
                           and entry["max_bytes"] > 0 for entry in files.values())):
            raise ValueError("expected reviewed projection files and bounded sizes")


def validate_container_template(template, *, supervisor):
    if not isinstance(template, dict) or {"container_id", "exec_id", "storages"} & template.keys():
        raise ValueError("expected a normalized container request")
    oci = template.get("OCI")
    if not isinstance(oci, dict) or not isinstance(oci.get("Root"), dict) or "Path" in oci["Root"]:
        raise ValueError("expected a normalized OCI root")
    if template.get("sandbox_pidns") is not False or template.get("devices") != []:
        raise ValueError("container requests must use a private PID namespace and no attached devices")
    annotations = oci.get("Annotations")
    role = "container" if supervisor else "sandbox"
    if not isinstance(annotations, dict) or annotations.get("io.kubernetes.cri-o.ContainerType") != role:
        raise ValueError("container request role does not match the template")
    if INITDATA_ANNOTATION in annotations:
        raise ValueError("boot initdata must not appear in the container RPC template")
    if CRIO_ANNOTATIONS in annotations:
        envelope = annotations[CRIO_ANNOTATIONS]
        if not isinstance(envelope, str):
            raise ValueError("expected the exact CRI-O annotation JSON string")
        nested = decode(envelope)
        if not isinstance(nested, dict) or not all(isinstance(value, str) for value in nested.values()):
            raise ValueError("expected a CRI-O annotation string map")
        if INITDATA_ANNOTATION in nested:
            raise ValueError("boot initdata must not appear in the CRI-O annotation envelope")
    if supervisor and ("Process" in oci or "io.kubernetes.cri-o.SandboxID" in annotations):
        raise ValueError("supervisor process and sandbox identity are checked separately")
    mounts = oci.get("Mounts")
    if not isinstance(mounts, list) or not all(isinstance(mount, dict) for mount in mounts):
        raise ValueError("expected the complete ordered OCI mount list")
    if any(mount.keys() != {"destination", "source", "type_", "options"}
           or not all(isinstance(mount[field], str) for field in ("destination", "source", "type_"))
           or not isinstance(mount["options"], list)
           or not all(isinstance(option, str) for option in mount["options"]) for mount in mounts):
        raise ValueError("expected the Kata agent mount fields, including type_")
    if not supervisor:
        return
    for destination in BOUND_DESTINATIONS:
        matching = [mount for mount in mounts if mount.get("destination") == destination]
        if len(matching) != 1 or matching[0].get("source") != f"aro:{destination}":
            raise ValueError("expected one normalized source per bound supervisor destination")


def validate_pause_files(files, mounts):
    if (not isinstance(files, dict) or files.keys() - PAUSE_FILES.keys()
            or not all(unsigned(size, 4096) and size > 0 for size in files.values())):
        raise ValueError("expected reviewed pause-only resolver or hostname file sizes")
    for filename, destination in PAUSE_FILES.items():
        matches = [mount for mount in mounts if mount.get("destination") == destination]
        if filename not in files and not matches:
            continue
        if (filename not in files or len(matches) != 1 or matches[0].get("type_") != "bind"
                or matches[0].get("source") != f"aro:pause:{filename}"):
            raise ValueError("expected one bound OCI mount per reviewed pause file")


def validate_pause_crio(identity, hostname, oci):
    if (not isinstance(identity, dict) or identity.keys() != {"cgroup_prefix"}
            or identity["cgroup_prefix"] not in PAUSE_CGROUP_PREFIXES):
        raise ValueError("expected one reviewed CRI-O pause cgroup prefix")
    annotations = oci["Annotations"]
    namespace = annotations.get("io.kubernetes.pod.namespace")
    if (not DNS_LABEL.fullmatch(hostname) or not isinstance(namespace, str) or not DNS_LABEL.fullmatch(namespace)
            or annotations.get("io.kubernetes.cri-o.Namespace") != namespace):
        raise ValueError("expected the exact CRI-O pause namespace and a DNS-label hostname")
    if ("Hostname" in oci or not isinstance(oci.get("Linux"), dict) or "CgroupsPath" in oci["Linux"]
            or PAUSE_GENERATED_ANNOTATIONS & annotations.keys()):
        raise ValueError("expected the exact pause OCI template without generated CRI-O identity fields")


def validate_profile(profile):
    if (not isinstance(profile, dict) or PROFILE_FIELDS - profile.keys()
            or profile.keys() - PROFILE_FIELDS - {"launch_identity", "pause_crio"}):
        raise ValueError("expected a complete ARO launch profile")
    if profile.get("launch_identity", "exact-pod") not in ("exact-pod", "openshell-sandbox-v4"):
        raise ValueError("unsupported ARO launch identity")
    storage = profile["storage"]
    image = storage.get("supervisor_image") if isinstance(storage, dict) else None
    if not isinstance(image, str) or not PINNED_IMAGE.fullmatch(image):
        raise ValueError("expected a digest-qualified supervisor image")
    if (not unsigned(storage.get("shm_bytes"), 9223372036854775807) or storage["shm_bytes"] == 0
            or not unsigned(storage.get("scratch_gid"), 4294967295)
            or not mount_options(storage.get("run_mount_options"), "rw")
            or not mount_options(storage.get("logs_mount_options"), "rw")):
        raise ValueError("expected reviewed scratch and shared memory settings")
    validate_infrastructure(profile["infrastructure"])
    process = profile["process"]
    env = process.get("Env") if isinstance(process, dict) else None
    bootstrap = profile["bootstrap_json"]
    if (not isinstance(bootstrap, str) or not isinstance(decode(bootstrap), dict)
            or not isinstance(env, list) or not all(isinstance(entry, str) for entry in env)
            or [entry for entry in env if entry.startswith(BOOTSTRAP_PREFIX)] != [BOOTSTRAP_PREFIX + bootstrap]):
        raise ValueError("expected exactly one byte-exact public bootstrap in the supervisor process")
    if not isinstance(process.get("Args"), list) or not process["Args"] or process["Args"][0] != "/openshell-supervisor":
        raise ValueError("expected the admitted supervisor command")
    sandbox = profile["sandbox_request"]
    if (not isinstance(sandbox, dict) or sandbox.keys() != SANDBOX_FIELDS
            or not isinstance(sandbox.get("hostname"), str) or not sandbox["hostname"]
            or not isinstance(sandbox["dns"], list) or not all(isinstance(entry, str) for entry in sandbox["dns"])
            or sandbox.get("guest_hook_path") != "" or sandbox.get("kernel_modules") != []
            or sandbox.get("sandbox_pidns") is not False):
        raise ValueError("expected the exact sandbox request with explicit DNS and no hooks or kernel modules")
    if profile.get("launch_identity") == "openshell-sandbox-v4":
        launch_ids = [entry.removeprefix(LAUNCH_ID_PREFIX) for entry in env if entry.startswith(LAUNCH_ID_PREFIX)]
        if (len(launch_ids) != 1 or not LAUNCH_UUID.fullmatch(launch_ids[0])
                or sandbox["hostname"] != f"os-supervisor-{launch_ids[0]}"):
            raise ValueError("expected the same sample OpenShell launch UUID in the sandbox and supervisor")
    validate_container_template(profile["pause_request"], supervisor=False)
    if "pause_crio" in profile:
        validate_pause_crio(profile["pause_crio"], sandbox["hostname"], profile["pause_request"]["OCI"])
    validate_pause_files(profile["pause_files"], profile["pause_request"]["OCI"]["Mounts"])
    validate_container_template(profile["supervisor_request"], supervisor=True)
    if "pause_crio" in profile:
        annotations = profile["supervisor_request"]["OCI"]["Annotations"]
        generated = {"io.kubernetes.cri-o.ContainerID", "io.kubernetes.cri-o.Created", "io.kubernetes.pod.uid"}
        if generated & annotations.keys():
            raise ValueError("expected supervisor identity to come from the bound CRI-O launch")
    guest_details = profile["guest_details_request"]
    if (not isinstance(guest_details, dict) or guest_details.keys() != {"mem_block_size", "mem_hotplug_probe"}
            or not all(type(flag) is bool for flag in guest_details.values())):
        raise ValueError("expected the two exact guest details flags")
    timeout = profile["remove_timeout_seconds"]
    if not unsigned(timeout, 4294967295):
        raise ValueError("expected an exact unsigned removal timeout")
    network = profile["network_requests"]
    if (not isinstance(network, dict) or network.keys() - NETWORK_RPCS
            or not all(isinstance(requests, list) and all(isinstance(request, dict) for request in requests)
                       for requests in network.values())):
        raise ValueError("expected only reviewed network RPC payloads")


def compile_policy(profile):
    validate_profile(profile)
    directory = Path(__file__).resolve().parent / "policy-assets"
    header = "package agent_policy\n\nimport future.keywords.every\nimport future.keywords.if\nimport future.keywords.in\n"
    modules = []
    for name in MODULES:
        lines = (directory / name).read_text(encoding="utf-8").splitlines()
        if not lines or lines[0] != "package agent_policy":
            raise ValueError("unexpected ARO policy module package")
        modules.append("\n".join(line for line in lines[1:] if not line.startswith("import ")).strip())
    data = json.dumps(profile, sort_keys=True, indent=2, allow_nan=False)
    return header + "\n" + "\n\n".join(modules) + "\n\naro_rpc_profile := " + data + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", type=Path, required=True, help="operator-reviewed public ARO RPC profile")
    parser.add_argument("--output", type=Path, required=True, help="new policy file for measured initdata")
    args = parser.parse_args()
    try:
        policy = compile_policy(decode(args.profile.read_text(encoding="utf-8")))
        with args.output.open("x", encoding="utf-8") as output:
            output.write(policy)
    except (OSError, ValueError) as error:
        parser.exit(1, f"ARO policy not assembled: {error}\n")


if __name__ == "__main__":
    main()
