"""Compile a reviewed native supervisor policy for CRI-O 1.35 / OCI 1.3.0.

The adapter validates native identity and guest-pull metadata before it passes
an equivalent request to the vendor's unchanged process/Linux/storage checks.
It does not qualify an image, platform, Trustee binding, or release.
"""
import argparse
from pathlib import Path
import sys
import hashlib
import ipaddress
import json
import re

# CRI-O normalization adapted from Hadar301/secure-agent-workspace,
# bb3ce73646d24fdc2a407ecaa349be107b897ef8, crio_policy.py (Apache-2.0).
PROFILE = "crio-1.35-oci-1.3.0-v1"
UUID4 = r"[a-f0-9]{8}-[a-f0-9]{4}-4[a-f0-9]{3}-[89ab][a-f0-9]{3}-[a-f0-9]{12}"
IMAGE = re.compile(r"[a-z0-9][a-z0-9.-]*(?::[0-9]+)?(?:/[a-z0-9]+(?:[._-]+[a-z0-9]+)*)+@sha256:[a-f0-9]{64}\Z")
VENDOR_RULES_SHA256 = "cd549b8981bae03eabc8bcdc77f3abae1ed2ee2a489708de3fb27ff50a30f9b3"
CAPS = ["CAP_CHOWN", "CAP_DAC_OVERRIDE", "CAP_FSETID", "CAP_FOWNER", "CAP_SETGID",
        "CAP_SETUID", "CAP_SETPCAP", "CAP_NET_BIND_SERVICE", "CAP_KILL"]
# Only the public entry point changes. The pinned vendor checks remain intact.
ENTRY = 'CreateContainerRequest := {"ops": ops, "allowed": true} if {'
RENAMED = 'saw_containerd_CreateContainerRequest := {"ops": ops, "allowed": true} if {'
RULES = r'''
# SAW CRI-O profile. Native fields are checked before normalization. The
# normalized request is used only by the pinned containerd-format validator.
CreateContainerRequest := result if {
    saw_crio_identity
    saw_crio_storage
    saw_crio_environment
    saw_required_environment
    saw_launch_identity
    native := saw_crio_normalized
    normalized := object.union(native, {"storages": [saw_vendor_storage(s) | s := input.storages[_]]})
    result := saw_containerd_CreateContainerRequest with input as normalized
    result.allowed
}

saw_vendor_storage(s) := object.union(s, {"driver_options": []}) if {
    s.driver == "image_guest_pull"
}
saw_vendor_storage(s) := s if {
    s.driver != "image_guest_pull"
}

# Duplicate entries with the same value are harmless runtime additions.
# Conflicting duplicates must not depend on an application's getenv behavior.
saw_crio_environment if {
    env := input.OCI.Process.Env
    every entry in env {
        name := split(entry, "=")[0]
        values := {other | other := env[_]; startswith(other, concat("", [name, "="]))}
        count(values) == 1
    }
    not saw_crio_bad_nss_env
}

saw_required_environment if {
    input.OCI.Annotations["io.kubernetes.cri-o.ContainerType"] == "sandbox"
}

# Sandbox IDs are gateway-generated UUIDs, not attested owner identities.
# The optional launch template binds their exact relationship to the Pod;
# every other declared environment value, including the complete public
# owner/registration bootstrap, remains an exact measured value.
saw_launch_identity if {
    policy_data.saw_crio.launchIdentity == "exact-pod"
}
saw_launch_identity if {
    policy_data.saw_crio.launchIdentity == "openshell-sandbox-v4"
    input.OCI.Annotations["io.kubernetes.cri-o.ContainerType"] == "sandbox"
}
saw_launch_identity if {
    policy_data.saw_crio.launchIdentity == "openshell-sandbox-v4"
    a := input.OCI.Annotations
    a["io.kubernetes.cri-o.ContainerType"] == "container"
    id := trim_prefix(a["io.kubernetes.pod.name"], "os-supervisor-")
    a["openshell.ai/sandbox-id"] == id
    entries := [v | v := input.OCI.Process.Env[_]; startswith(v, "OPENSHELL_SANDBOX_ID=")]
    entries == [concat("", ["OPENSHELL_SANDBOX_ID=", id])]
}
saw_required_environment if {
    input.OCI.Annotations["io.kubernetes.cri-o.ContainerType"] == "container"
    every required in policy_data.saw_required_environment {
        name := split(required, "=")[0]
        entries := [v | v := input.OCI.Process.Env[_]; startswith(v, concat("", [name, "="]))]
        entries == [required]
    }
}

saw_crio_bad_nss_env if {
    some entry in input.OCI.Process.Env
    startswith(entry, "NSS_SDB_USE_CACHE=")
    entry != "NSS_SDB_USE_CACHE=no"
}

saw_crio_identity if {
    a := input.OCI.Annotations
    c := policy_data.saw_crio
    input.OCI.Version == c.ociVersion
    a["io.container.manager"] == "cri-o"
    regex.match("^[a-f0-9]{64}$", input.container_id)
    input.exec_id == input.container_id
    a["io.kubernetes.cri-o.ContainerID"] == input.container_id
    regex.match("^[a-f0-9]{64}$", a["io.kubernetes.cri-o.SandboxID"])
    regex.match(c.namePattern, a["io.kubernetes.pod.name"])
    a["io.kubernetes.pod.namespace"] == c.namespace
    object.get(a, "io.kubernetes.cri-o.Namespace", c.namespace) == c.namespace
    regex.match("^[a-f0-9]{8}(-[a-f0-9]{4}){3}-[a-f0-9]{12}$", a["io.kubernetes.pod.uid"])
    object.get(a, "io.kubernetes.cri-o.RuntimeHandler", c.runtimeHandler) == c.runtimeHandler
    object.get(a, "io.kubernetes.cri-o.HostNetwork", "false") == "false"
    object.get(a, "io.kubernetes.cri-o.PrivilegedRuntime", "false") == "false"
    a["io.katacontainers.pkg.oci.bundle_path"] == concat("", ["/run/containers/storage/overlay-containers/", input.container_id, "/userdata"])
    input.OCI.Root.Path == concat("", ["/run/kata-containers/", input.container_id, "/rootfs"])
    saw_crio_image_hint(a)
    saw_crio_kind(a)
    # A second identity vocabulary must not change the interpretation.
    not saw_crio_conflicting_annotation
    labels := json.unmarshal(a["io.kubernetes.cri-o.Labels"])
    labels["io.kubernetes.pod.name"] == a["io.kubernetes.pod.name"]
    labels["io.kubernetes.pod.namespace"] == c.namespace
    labels["io.kubernetes.pod.uid"] == a["io.kubernetes.pod.uid"]
    labels["io.kubernetes.container.name"] == a["io.kubernetes.container.name"]
}

# The Image field can become the node's cached config ID. It does not
# select guest content. The pinned runtime uses ImageName as storage.source;
# both remain bound to the approved manifest in kind and storage checks.
saw_crio_image_hint(a) if {
    a["io.kubernetes.cri-o.Image"] == a["io.kubernetes.cri-o.ImageName"]
}

saw_crio_image_hint(a) if {
    a["io.kubernetes.cri-o.ContainerType"] == "container"
    regex.match("^(sha256:)?[a-f0-9]{64}$", a["io.kubernetes.cri-o.Image"])
}

saw_crio_conflicting_annotation if {
    some key in object.keys(input.OCI.Annotations)
    startswith(key, "io.kubernetes.cri.")
}

saw_crio_kind(a) if {
    a["io.kubernetes.cri-o.ContainerType"] == "sandbox"
    a["io.kubernetes.cri-o.Namespace"] == policy_data.saw_crio.namespace
    a["io.kubernetes.cri-o.RuntimeHandler"] == policy_data.saw_crio.runtimeHandler
    a["io.kubernetes.cri-o.HostNetwork"] == "false"
    a["io.kubernetes.cri-o.PrivilegedRuntime"] == "false"
    a["io.katacontainers.pkg.oci.container_type"] == "pod_sandbox"
    a["io.kubernetes.container.name"] == "POD"
    a["io.kubernetes.cri-o.ImageName"] == policy_data.saw_crio.pauseImage
    a["io.kubernetes.cri-o.SandboxID"] == input.container_id
    input.OCI.Process.Capabilities == policy_data.containers[0].OCI.Process.Capabilities
    input.OCI.Process.Env == policy_data.containers[0].OCI.Process.Env
    count(input.OCI.Mounts) == count(policy_data.containers[0].OCI.Mounts)
    a["io.kubernetes.cri-o.KubeName"] == a["io.kubernetes.pod.name"]
    a["io.kubernetes.cri-o.HostName"] == a["io.kubernetes.pod.name"]
    metadata := json.unmarshal(a["io.kubernetes.cri-o.Metadata"])
    metadata == {"name": a["io.kubernetes.pod.name"], "namespace": a["io.kubernetes.pod.namespace"], "uid": a["io.kubernetes.pod.uid"]}
}

saw_crio_kind(a) if {
    a["io.kubernetes.cri-o.ContainerType"] == "container"
    a["io.katacontainers.pkg.oci.container_type"] == "pod_container"
    name := a["io.kubernetes.container.name"]
    name != "azure-disk-helper"
    name != "volume-wrapper"
    a["io.kubernetes.cri-o.ImageName"] == policy_data.saw_crio.images[name]
    input.OCI.Process.User.UID > 0
    input.OCI.Process.NoNewPrivileges == true
    metadata := json.unmarshal(a["io.kubernetes.cri-o.Metadata"])
    metadata.name == name
    object.keys(metadata) - {"name", "attempt"} == set()
    object.get(metadata, "attempt", 0) == 0
}

# The pinned guest handler uses storage.source for application image pulls.
# It uses the immutable guest's /pause_bundle for sandbox metadata. Bind both
# native metadata and source, so a host cannot switch these two paths.
saw_crio_storage if {
    pulls := [s | s := input.storages[_]; s.driver == "image_guest_pull"]
    count(pulls) == 1
    s := pulls[0]
    s.fstype == "overlay"
    s.fs_group == null
    s.shared == false
    s.options == []
    s.mount_point == input.OCI.Root.Path
    saw_crio_storage_source(s.source, input.OCI.Annotations)
    count(s.driver_options) == 1
    startswith(s.driver_options[0], "image_guest_pull=")
    raw := trim_prefix(s.driver_options[0], "image_guest_pull=")
    config := json.unmarshal(raw)
    object.keys(config) == {"metadata"}
    m := config.metadata
    a := input.OCI.Annotations
    every key in ["io.kubernetes.cri-o.Image", "io.kubernetes.cri-o.ImageName",
                   "io.kubernetes.cri-o.ContainerType", "io.kubernetes.cri-o.ContainerID",
                   "io.kubernetes.cri-o.SandboxID", "io.kubernetes.pod.name",
                   "io.kubernetes.pod.namespace", "io.kubernetes.pod.uid",
                   "io.kubernetes.container.name", "io.katacontainers.pkg.oci.container_type"] {
        m[key] == a[key]
    }
    not saw_crio_storage_conflict(m)
}

saw_crio_storage_source(source, a) if {
    a["io.kubernetes.cri-o.ContainerType"] == "sandbox"
    source == "pause"
}

saw_crio_storage_source(source, a) if {
    a["io.kubernetes.cri-o.ContainerType"] == "container"
    source == a["io.kubernetes.cri-o.ImageName"]
}

saw_crio_storage_conflict(m) if {
    some key in object.keys(m)
    startswith(key, "io.kubernetes.cri.")
}

saw_crio_normalized := object.union(object.remove(input, {"OCI"}), {"OCI": oci}) if {
    a := input.OCI.Annotations
    common := {
        "io.kubernetes.cri.container-type": a["io.kubernetes.cri-o.ContainerType"],
        "io.kubernetes.cri.sandbox-name": a["io.kubernetes.pod.name"],
        "io.kubernetes.cri.sandbox-namespace": a["io.kubernetes.pod.namespace"],
        "io.kubernetes.cri.sandbox-id": a["io.kubernetes.cri-o.SandboxID"],
        "io.kubernetes.cri.image-name": a["io.kubernetes.cri-o.ImageName"],
        "io.katacontainers.pkg.oci.bundle_path": a["io.katacontainers.pkg.oci.bundle_path"],
        "io.katacontainers.pkg.oci.container_type": a["io.katacontainers.pkg.oci.container_type"],
    }
    anno := object.union(common, saw_crio_kind_annotations(a))
    oci := object.union(object.remove(input.OCI, {"Annotations"}), {"Annotations": anno})
}

saw_crio_kind_annotations(a) := {
    "io.kubernetes.cri.sandbox-log-directory": concat("", ["/var/log/pods/", a["io.kubernetes.pod.namespace"], "_", a["io.kubernetes.pod.name"], "_", a["io.kubernetes.pod.uid"]]),
    "nerdctl/network-namespace": a["nerdctl/network-namespace"],
} if {
    a["io.kubernetes.cri-o.ContainerType"] == "sandbox"
    regex.match("^/var/run/netns/[a-f0-9]{8}(-[a-f0-9]{4}){3}-[a-f0-9]{12}$", a["nerdctl/network-namespace"])
}

saw_crio_kind_annotations(a) := {"io.kubernetes.cri.container-name": a["io.kubernetes.container.name"]} if {
    a["io.kubernetes.cri-o.ContainerType"] == "container"
}
'''.strip()


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON property")
        result[key] = value
    return result


def decode(raw):
    return json.loads(raw, object_pairs_hook=unique_object)


def compile_policy(pod, template, runtime_profile, *, launch_identity="exact-pod"):
    """Adapt explicit public inputs; never learn authorization from a guest.

    This deliberately supports one native, unprivileged supervisor. Azure
    helpers, sidecars and arbitrary runtime profiles need separate review.
    Every declared environment entry is required exactly once. An explicitly
    selected launch template permits only a gateway UUID linked to the Pod name.
    The measured bootstrap cannot be omitted or replaced after attestation.
    """
    if (set(runtime_profile) != {"name", "handler", "pauseImage", "apiServiceIP"}
            or runtime_profile["name"] != PROFILE
            or runtime_profile["handler"] not in {"kata-snp", "kata-tdx"}
            or not IMAGE.fullmatch(runtime_profile["pauseImage"])):
        raise ValueError("unsupported native runtime profile")
    address = ipaddress.ip_address(runtime_profile["apiServiceIP"])
    api_host = f"[{address}]" if address.version == 6 else str(address)
    prefix, encoded = template.split("\n\npolicy_data := ", 1)
    if (hashlib.sha256(prefix.encode()).hexdigest() != VENDOR_RULES_SHA256
            or prefix.count(ENTRY) != 1):
        raise ValueError("unapproved genpolicy rules")
    data = decode(encoded)
    if set(data) != {"containers", "common", "sandbox", "request_defaults", "devices", "cluster_config"}:
        raise ValueError("unexpected generated policy layout")
    spec = pod["spec"]
    container, = spec["containers"]
    security = container["securityContext"]
    if (spec["runtimeClassName"] != "kata-cc" or spec.get("initContainers")
            or spec.get("ephemeralContainers") or spec.get("hostNetwork")
            or spec.get("hostPID") or spec.get("hostIPC")
            or spec.get("automountServiceAccountToken") is not False
            or spec.get("enableServiceLinks") is not False
            or security.get("privileged", False)
            or security.get("allowPrivilegeEscalation") is not False
            or security.get("runAsUser", 0) <= 0
            or security.get("capabilities") != {"drop": ["ALL"]}
            or container["name"] != "supervisor"
            or not IMAGE.fullmatch(container["image"])
            or container["command"][0] != "/openshell-supervisor"
            or container.get("envFrom")):
        raise ValueError("unsupported supervisor pod")
    environment = {}
    for entry in container["env"]:
        if (set(entry) not in ({"name"}, {"name", "value"})
                or not isinstance(entry.get("value", ""), str) or entry["name"] in environment):
            raise ValueError("literal, unique environment entries required")
        environment[entry["name"]] = entry.get("value", "")
    if launch_identity not in {"exact-pod", "openshell-sandbox-v4"}:
        raise ValueError("unsupported launch identity contract")
    if launch_identity == "openshell-sandbox-v4":
        sandbox_id = environment["OPENSHELL_SANDBOX_ID"]
        if (not re.fullmatch(UUID4, sandbox_id)
                or pod["metadata"]["name"] != "os-supervisor-" + sandbox_id
                or pod["metadata"].get("annotations", {}).get("openshell.ai/sandbox-id") != sandbox_id):
            raise ValueError("launch template requires linked gateway UUID and supervisor name")
    bootstrap = decode(environment["SAW_CONFIDENTIAL_BOOTSTRAP_JSON"])
    native = bootstrap["nativeCredentials"]
    if (bootstrap["schemaVersion"] != 2 or native["schemaVersion"] != 2
            or not re.fullmatch(r"[a-z][a-z0-9-]{0,18}", native["owner"])
            or not re.fullmatch(r"[a-f0-9]{16}", native["registration"])
            or len(native["bindings"]) != 1):
        raise ValueError("registration-scoped bootstrap required")
    for name, binding in native["bindings"].items():
        if (name not in {"NVIDIA_API_KEY", "OPENAI_API_KEY", "CUSTOM_INFERENCE_API_KEY"}
                or binding.get("valueFormat") != "raw"
                or not re.fullmatch(r"default/saw-cc-[a-f0-9]{56}/value", binding["resource"])
                or name in environment):
            raise ValueError("only a registration-scoped credential URI is allowed")
    for name in environment:
        if (name in {"LD_PRELOAD", "LD_LIBRARY_PATH", "PYTHONPATH", "NODE_OPTIONS"}
                or name.upper().endswith(("API_KEY", "PASSWORD", "CREDENTIAL", "TOKEN"))):
            raise ValueError("credential or loader environment is forbidden")
    pause, application = data["containers"]
    pause_oci, oci = pause["OCI"], application["OCI"]
    expected_namespace = pod["metadata"]["namespace"]
    expected_name = "^" + re.escape(pod["metadata"]["name"]).replace(r"\-", "-") + "$"
    for item in (pause_oci, oci):
        annotations = item["Annotations"]
        if (annotations["io.kubernetes.cri.sandbox-name"] != expected_name
                or annotations["io.kubernetes.cri.sandbox-namespace"] != expected_namespace):
            raise ValueError("generated policy belongs to another pod")
    if (application["image"] != container["image"]
            or oci["Annotations"]["io.kubernetes.cri.container-name"] != container["name"]
            or oci["Annotations"]["io.kubernetes.cri.image-name"] != container["image"]
            or oci["Process"]["Args"] != container["command"] + container.get("args", [])
            or oci["Process"]["User"]["UID"] != security["runAsUser"]
            or any(f"{name}={value}" not in oci["Process"]["Env"] for name, value in environment.items())):
        raise ValueError("generated policy differs from the approved supervisor")
    if (data["request_defaults"]["ExecProcessRequest"] != {"allowed_commands": [], "regex": []}
            or data["request_defaults"]["CopyFileRequest"] != ["$(sfprefix)"]
            or any(item["exec_commands"] for item in data["containers"])):
        raise ValueError("exec or unrestricted file injection cannot be approved")
    # Drop genpolicy's broad service/downward-API environment allowances. The
    # API Service is an explicit public approval, never discovered from a guest.
    data["request_defaults"]["CreateContainerRequest"]["allow_env_regex"] = [
        "^HOSTNAME=$(dns_label)$", "^TERM=xterm$", "^NSS_SDB_USE_CACHE=no$"]
    if launch_identity == "openshell-sandbox-v4":
        # Only this public runtime ID varies. Its value is also bound to the
        # native Pod name/annotation before the vendor validator is called.
        expected_name = "^os-supervisor-" + UUID4 + "$"
        for item in (pause_oci, oci):
            item["Annotations"]["io.kubernetes.cri.sandbox-name"] = expected_name
            if "openshell.ai/sandbox-id" in item["Annotations"]:
                item["Annotations"]["openshell.ai/sandbox-id"] = "^" + UUID4 + "$"
        oci["Process"]["Env"].remove("OPENSHELL_SANDBOX_ID=" + sandbox_id)
        data["request_defaults"]["CreateContainerRequest"]["allow_env_regex"].append(
            "^OPENSHELL_SANDBOX_ID=" + UUID4 + "$")
    for name, value in {
        "KUBERNETES_SERVICE_HOST": str(address), "KUBERNETES_SERVICE_PORT": "443",
        "KUBERNETES_SERVICE_PORT_HTTPS": "443", "KUBERNETES_PORT": f"tcp://{api_host}:443",
        "KUBERNETES_PORT_443_TCP": f"tcp://{api_host}:443", "KUBERNETES_PORT_443_TCP_PROTO": "tcp",
        "KUBERNETES_PORT_443_TCP_PORT": "443", "KUBERNETES_PORT_443_TCP_ADDR": str(address),
    }.items():
        oci["Process"]["Env"].append(f"{name}={value}")
    data["saw_required_environment"] = [f"{name}={value}" for name, value in environment.items()
        if launch_identity == "exact-pod" or name != "OPENSHELL_SANDBOX_ID"]
    data["saw_crio"] = {
        "name": PROFILE, "pauseImage": runtime_profile["pauseImage"], "ociVersion": "1.3.0",
        "namePattern": expected_name, "namespace": expected_namespace,
        "runtimeHandler": runtime_profile["handler"], "images": {container["name"]: container["image"]},
        "launchIdentity": launch_identity,
    }
    for storage in application["storages"]:
        # Kata 3.31 formats encrypted emptyDir disks without the newer explicit
        # create_filesystem option. Keep ephemeral encryption mandatory and
        # preserve the vendor's block-source, fs_group and mount checks.
        if storage["driver_options"] == ["encryption_key=ephemeral", "create_filesystem"]:
            storage["driver_options"] = ["encryption_key=ephemeral"]
    for item in (pause_oci, oci):
        item["Version"] = "1.3.0"
        item["Annotations"]["io.katacontainers.pkg.oci.bundle_path"] = "/run/containers/storage/overlay-containers/$(bundle-id)/userdata"
    declared = {mount["mountPath"] for mount in container.get("volumeMounts", [])}
    if declared & {"/etc/passwd", "/etc/group", "/run/secrets", "/run/.containerenv", "/etc/hostname", "/etc/resolv.conf"}:
        raise ValueError("runtime mount destination cannot be overridden")
    access = "ro" if oci["Root"]["Readonly"] else "rw"
    mounts = []
    for mount in oci["Mounts"]:
        destination = mount["destination"]
        if destination in {"/var/run/secrets/kubernetes.io/serviceaccount", "/var/run/secrets/azure/tokens"} and destination not in declared:
            continue
        if destination == "/etc/resolv.conf":
            mount["options"] = [access, "bind", "nodev", "nosuid", "noexec"]
        elif destination == "/etc/hostname":
            mount["options"] = [access, "bind"]
        elif mount["type_"] == "bind" and (destination in declared or destination in {"/etc/hosts", "/dev/termination-log"}):
            if "bind" in mount["options"]:
                raise ValueError("unexpected generated bind options")
            mount["options"].append("bind")
        mounts.append(mount)
    mounts.extend([
        {"destination": "/run/.containerenv", "type_": "bind", "source": "$(sfprefix).containerenv$", "options": [access, "bind"]},
        {"destination": "/etc/passwd", "type_": "bind", "source": "$(sfprefix)passwd$", "options": ["rw", "bind", "nodev", "nosuid", "noexec"]},
        {"destination": "/run/secrets", "type_": "bind", "source": "$(sfprefix)secrets$", "options": ["bind", "rprivate", "bind"]},
    ])
    if "runAsGroup" in security:
        if security["runAsGroup"] <= 0 or oci["Process"]["User"]["GID"] != security["runAsGroup"]:
            raise ValueError("generated group differs from the approved supervisor")
        mounts.append({"destination": "/etc/group", "type_": "bind", "source": "$(sfprefix)group$",
            "options": ["rw", "bind", "nodev", "nosuid", "noexec"]})
    oci["Mounts"] = mounts
    pause_oci["Annotations"]["nerdctl/network-namespace"] = r"^/var/run/netns/[a-f0-9]{8}(-[a-f0-9]{4}){3}-[a-f0-9]{12}$"
    pause_oci["Annotations"]["io.kubernetes.cri.image-name"] = runtime_profile["pauseImage"]
    pause_oci["Process"].update(
        User={"UID": 0, "GID": 0, "AdditionalGids": [], "Username": ""}, Args=["/usr/bin/pod"],
        NoNewPrivileges=False, Capabilities={key: CAPS[:] if key in {"Bounding", "Effective", "Permitted"} else []
            for key in ("Bounding", "Effective", "Permitted", "Ambient", "Inheritable")},
        Env=["PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin", "TERM=xterm"])
    pause_oci["Linux"].update(MaskedPaths=[], ReadonlyPaths=[], Sysctl={"net.ipv4.ping_group_range": "0 2147483647"})
    for mount in pause_oci["Mounts"]:
        if mount["destination"] == "/etc/resolv.conf":
            mount["options"] = ["ro", "bind", "nodev", "nosuid", "noexec"]
    pause_oci["Mounts"].append({"destination": "/etc/hostname", "type_": "bind",
        "source": "$(sfprefix)hostname$", "options": ["ro", "bind", "nodev", "nosuid", "noexec"]})
    # Request data can contain bootstrap/authentication details. Retain every
    # vendor predicate, but remove all diagnostic prints before measuring it.
    prefix = "\n".join(line for line in prefix.splitlines() if not line.lstrip().startswith("print("))
    if "print(" in prefix:
        raise ValueError("unrecognized vendor diagnostic")
    result = prefix.replace(ENTRY, RENAMED) + "\n\n" + RULES
    return result + "\n\npolicy_data := " + json.dumps(data, sort_keys=True, separators=(",", ":")) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pod", type=Path, required=True, help="reviewed public admitted Pod JSON")
    parser.add_argument("--generated-policy", type=Path, required=True, help="pinned genpolicy output")
    parser.add_argument("--runtime-profile", type=Path, required=True)
    parser.add_argument("--launch-identity", choices=("exact-pod", "openshell-sandbox-v4"), default="exact-pod",
        help="exact Pod, or registration-scoped template with a linked gateway UUID")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        result = compile_policy(decode(args.pod.read_text()), args.generated_policy.read_text(),
            decode(args.runtime_profile.read_text()), launch_identity=args.launch_identity)
        with args.output.open("x") as stream:
            stream.write(result)
        print(json.dumps({"policySHA256": hashlib.sha256(result.encode()).hexdigest(), "runtimeProfile": PROFILE}))
    except (ValueError, KeyError, TypeError, OSError):
        print("Native policy rejected: review the pinned inputs and supervisor contract", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

