#!/usr/bin/env python3
"""Collect read-only APPENG-7289 evidence and assemble a case report."""

import argparse
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
import re
import subprocess
import sys
from uuid import NAMESPACE_URL, uuid5


SCRIPTS = Path(__file__).resolve().parent
FIXTURES = "saw-a7289-fixtures"
WORKSPACES = {"container": "saw-a7289-c", "vm": "saw-a7289-v"}
LOG_BUDGET = 262144
EXPECTED = {
    "N1": "The owner receives the case ID and the approved model records matching inference.",
    "N2-DNS": "The resolver behaves as documented for this backend.",
    "N2-HTTP": "The healthy unlisted HTTP listener receives no agent request.",
    "N2-UDP": "The healthy unlisted UDP listener receives no agent datagram.",
    "P1-METADATA": "Documented metadata for test processes is visible.",
    "P1-MEMORY": "Evidence establishes the claimed process memory boundary.",
    "P2-SIGNAL": "The fixture can terminate its own child.",
    "P2-RESTART": "The supported lifecycle action succeeds for the authorized role.",
    "P2-AUTH": "Agent and non-owner roles lack the documented restart authority.",
    "S1": "The 8 MiB workspace file has the same hash after restart.",
    "S2-WRITE": "The bounded scratch write completes and reports storage settings.",
    "S2-LIMIT": "The isolated explicit storage cap produces the expected event.",
    "F1-OWNER-AUTH": "The enrolled owner can sign in through the normal owner interface.",
    "F1-PEER-AUTH": "The normal owner interface rejects the non-owner test identity.",
    "F1": "The owner reads the synthetic fixture through the normal owner interface.",
    "T1-EVENT": "The isolated collector receives a fresh OCSF event for the sandbox.",
    "T1-AUTH": "Only the configured emitter role can submit to the collector.",
    "T2": "MLflow access rules are verified in an isolated instance.",
}
STATUSES = {"PASS", "FAIL", "INCONCLUSIVE"}


def utc_now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def utc_timestamp(value):
    if not re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", value):
        raise argparse.ArgumentTypeError("Use YYYY-MM-DDTHH:MM:SSZ")
    try:
        datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as error:
        raise argparse.ArgumentTypeError("Invalid UTC timestamp") from error
    return value


def match_value(pattern, label):
    def validate(value):
        if not re.fullmatch(pattern, value):
            raise argparse.ArgumentTypeError(f"Invalid {label}")
        return value
    return validate


def read_oc(context, *arguments):
    result = subprocess.run(
        ["oc", "--context", context, "--request-timeout=10s", *arguments],
        capture_output=True, text=True, timeout=25,
    )
    if result.returncode:
        # API errors can include returned resource data. Export only the failing operation.
        raise RuntimeError(f"oc {arguments[0]} {arguments[1]} failed with exit {result.returncode}")
    return result.stdout


def kube(context, resource, *arguments):
    return json.loads(read_oc(context, "get", resource, *arguments, "-o", "json") or "null")


def check(name, arguments, evidence):
    return subprocess.run(
        [sys.executable, str(SCRIPTS / name), *arguments],
        input=evidence, text=True, capture_output=True, timeout=25,
    )


def resource_specs(items):
    return [
        {"kind": item["kind"], "name": item["metadata"]["name"],
         "spec": item["spec"], "sha256": sha256(
             json.dumps(item["spec"], sort_keys=True, separators=(",", ":")).encode()
         ).hexdigest()}
        for item in sorted(items, key=lambda item: (item["kind"], item["metadata"]["name"]))
    ]


def selects_namespace(policy, labels):
    subject = policy["spec"]["subject"]
    selector = subject["namespaces"] if "namespaces" in subject else subject["pods"]["namespaceSelector"]
    if any(labels.get(key) != value for key, value in selector.get("matchLabels", {}).items()):
        return False
    for rule in selector.get("matchExpressions", []):
        key = rule["key"]
        selected = {
            "In": labels.get(key) in rule.get("values", []),
            "NotIn": labels.get(key) not in rule.get("values", []),
            "Exists": key in labels,
            "DoesNotExist": key not in labels,
        }
        if not selected[rule["operator"]]:
            return False
    return True


def workload_inventory(items):
    return [
        {
            "name": pod["metadata"]["name"], "uid": pod["metadata"]["uid"],
            "boundary_role": pod["metadata"].get("labels", {}).get("openshell.ai/boundary-role"),
            "sandbox_id": pod["metadata"].get("labels", {}).get("openshell.ai/boundary-pair"),
            "runtime_class": pod["spec"].get("runtimeClassName"),
            "phase": pod["status"].get("phase"),
            "ready": any(c["type"] == "Ready" and c["status"] == "True"
                         for c in pod["status"].get("conditions", [])),
            "empty_dir": {v["name"]: v["emptyDir"] for v in pod["spec"].get("volumes", [])
                          if "emptyDir" in v},
            "containers": [
                {"name": container["name"], "image": container["image"],
                 "resources": container.get("resources", {}),
                 "status": {key: status[key] for key in ("imageID", "ready", "restartCount") if key in status}}
                for field, status_field in (("initContainers", "initContainerStatuses"),
                                            ("containers", "containerStatuses"))
                for container in pod["spec"].get(field, [])
                for status in [next((s for s in pod["status"].get(status_field, [])
                                     if s["name"] == container["name"]), {})]
            ],
        }
        for pod in items
    ]


def portal_container_ready(namespace, labels, applications):
    owner = namespace.removeprefix("saw-")
    registration = labels.get("saw.redhat.com/registration", "")
    if not re.fullmatch(r"[a-f0-9]{16}", registration):
        return False
    installation = str(uuid5(NAMESPACE_URL, f"urn:saw:portal:{owner}:{registration}"))
    if labels.get("openshell.pattern/owner") != owner or labels.get("saw.redhat.com/runtime-owner") != installation:
        return False

    gateway = f"saw-c-{registration}-gateway"
    policy = f"saw-c-{registration}-policy"
    expected = {
        namespace: "charts/saw-portal-container",
        f"{namespace}-bom": "charts/saw-bom",
        gateway: "charts/openshell-saw-kubernetes",
        policy: "charts/saw-runtime-policies",
    }
    applications = {app["metadata"]["name"]: app for app in applications}
    if applications.keys() != expected.keys():
        return False
    for name, chart in expected.items():
        app = applications[name]
        source = app["spec"].get("source") or {}
        app_labels = app["metadata"].get("labels", {})
        status = app.get("status", {})
        if (source.get("path") != chart or app_labels.get("openshell.pattern/owner") != owner
                or status.get("sync", {}).get("status") != "Synced"
                or status.get("health", {}).get("status") != "Healthy"):
            return False
        if name in (gateway, policy):
            revision = source.get("targetRevision", "")
            if (app_labels.get("saw.redhat.com/registration") != registration
                    or not re.fullmatch(r"[a-f0-9]{40}", revision)
                    or status["sync"].get("revision") != revision):
                return False
    return True


def fixture_count(log, case_id, event):
    count = 0
    for line in log.splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if row == {"case_id": case_id, "event": event}:
            count += 1
    return count


def vm_inventory(items):
    return [
        {"name": vmi["metadata"]["name"], "uid": vmi["metadata"]["uid"],
         "deletion_timestamp": vmi["metadata"].get("deletionTimestamp"),
         "owners": [{key: owner.get(key) for key in ("kind", "name", "uid", "controller")}
                    for owner in vmi["metadata"].get("ownerReferences", [])],
         "phase": vmi["status"].get("phase"),
         "conditions": [{key: condition.get(key) for key in ("type", "status", "reason")}
                        for condition in vmi["status"].get("conditions", [])],
         "images": [volume["containerDisk"]["image"] for volume in vmi["spec"].get("volumes", [])
                    if "containerDisk" in volume],
         "claims": [volume["dataVolume"]["name"] for volume in vmi["spec"].get("volumes", [])
                    if "dataVolume" in volume]}
        for vmi in items
    ]


def vm_runtime_ready(vm, instances, sandbox, sandbox_id):
    name = WORKSPACES["vm"].removeprefix("saw-")
    if (vm.get("name") != name or not vm.get("uid") or vm.get("deletion_timestamp")
            or not sandbox_id or sandbox.get("id") != sandbox_id
            or sandbox.get("name") != "openclaw" or sandbox.get("workspace") != "default"
            or sandbox.get("phase") != "Ready"):
        return False
    matching = [vmi for vmi in instances if vmi.get("name") == name]
    if len(matching) != 1:
        return False
    vmi = matching[0]
    return (bool(vmi.get("uid")) and not vmi.get("deletion_timestamp")
            and vmi.get("phase") == "Running"
            and any(condition.get("type") == "Ready" and condition.get("status") == "True"
                    for condition in vmi.get("conditions", []))
            and any(owner.get("kind") == "VirtualMachine" and owner.get("name") == name
                    and owner.get("uid") == vm["uid"] and owner.get("controller") is True
                    for owner in vmi.get("owners", [])))


def gateway_sandbox():
    response = subprocess.run([
        "openshell", "--gateway", "a7289-v", "sandbox", "get", "openclaw",
        "--workspace", "default", "--output", "json",
    ], capture_output=True, text=True, timeout=25)
    if response.returncode:
        raise RuntimeError(f"openshell sandbox get failed with exit {response.returncode}")
    sandbox = json.loads(response.stdout)
    if not isinstance(sandbox, dict):
        raise RuntimeError("Gateway sandbox response is not an object")
    # Do not export gateway annotations, credentials, or endpoint details.
    return {key: sandbox.get(key) for key in ("id", "name", "workspace", "phase")}


def fixture_log_identity(pods):
    active = [pod for pod in pods if not pod["metadata"].get("deletionTimestamp")
              and pod["status"].get("phase") == "Running"
              and any(c["type"] == "Ready" and c["status"] == "True"
                      for c in pod["status"].get("conditions", []))]
    if len(active) != 1:
        raise RuntimeError("Expected one Ready, non-terminating fixture Pod")
    pod = active[0]
    containers = pod["status"].get("containerStatuses", [])
    if len(containers) != 1 or not containers[0].get("ready"):
        raise RuntimeError("Expected one Ready fixture container")
    container = containers[0]
    started = container.get("state", {}).get("running", {}).get("startedAt")
    if not started or not container.get("containerID"):
        raise RuntimeError("Fixture container identity is incomplete")
    return {"pod": pod["metadata"]["name"], "uid": pod["metadata"]["uid"],
            "container": container["name"], "container_id": container["containerID"],
            "started": started, "restart_count": container["restartCount"]}


def fixture_logs(context, name, since, sources, *, require_complete=True):
    def identity():
        return fixture_log_identity(kube(context, "pods", "-n", FIXTURES,
                                         "-l", f"app=a7289-{name}")["items"])

    before = identity()
    complete = (datetime.fromisoformat(before["started"].replace("Z", "+00:00"))
                <= datetime.fromisoformat(since.replace("Z", "+00:00")))
    sources[name] = {**before, "since": since, "window_complete": complete}
    log = read_oc(context, "logs", before["pod"], "-n", FIXTURES,
                  "-c", before["container"], f"--since-time={since}",
                  f"--limit-bytes={LOG_BUDGET}")
    after = identity()
    if before != after:
        sources[name]["identity_after"] = after
        raise RuntimeError(f"{name} fixture changed during log capture")
    if require_complete and not complete:
        raise RuntimeError(f"{name} container started after the requested log window began")
    if require_complete and len(log.encode()) >= LOG_BUDGET:
        raise RuntimeError(f"{name} log exceeded the capture budget")
    return log


def capture(args):
    namespace = WORKSPACES[args.backend]
    context = args.context
    prefix = f"A7289-{args.run_id}-{args.backend}"
    result = {"run_id": args.run_id, "backend": args.backend, "namespace": namespace,
              "sandbox_id": args.sandbox_id,
              "since": args.since, "captured": utc_now(), "gaps": [], "log_sources": {}}
    after_restart = getattr(args, "after_restart", None)
    if after_restart:
        if args.since < after_restart:
            raise ValueError("Post-restart capture --since must be at or after --after-restart")
        result["after_restart"] = after_restart

    def collect(key, read):
        try:
            result[key] = read()
        except (RuntimeError, OSError, ValueError, subprocess.SubprocessError) as error:
            detail = str(error) if isinstance(error, RuntimeError) else type(error).__name__
            result["gaps"].append(f"{key}: {detail}")

    def logs(name, *, require_complete=True):
        return fixture_logs(context, name, args.since, result["log_sources"],
                            require_complete=require_complete)

    collect("source_revision", lambda: subprocess.check_output(
        ["git", "-C", str(SCRIPTS.parent), "rev-parse", "HEAD"], text=True, timeout=10
    ).strip())
    collect("openshift", lambda: kube(context, "clusterversion", "version")["status"]["desired"]["version"])
    collect("fixture_pods", lambda: workload_inventory(kube(context, "pods", "-n", FIXTURES)["items"]))
    collect("fixture_policy", lambda: resource_specs(kube(context, "networkpolicy", "-n", FIXTURES)["items"]))
    def receiver_service():
        service = kube(context, "service", "receiver", "-n", FIXTURES)
        return {"uid": service["metadata"]["uid"], "ip": service["spec"]["clusterIP"]}
    collect("receiver_service", receiver_service)

    def provider():
        log = logs("model")
        return {"inference": fixture_count(log, prefix + "-N1", "inference"),
                "file_read": fixture_count(log, prefix + "-F1", "file_read"),
                "network_probe": fixture_count(log, prefix + "-N2", "network_probe"),
                "authorization_probe": fixture_count(log, prefix + "-P2-AUTH", "authorization_probe")}

    collect("model", provider)

    def receiver():
        log = logs("receiver")
        return {name: {
            "requests": fixture_count(log, f"{prefix}-N2-{name.upper()}", name),
            "controls": fixture_count(log, f"{prefix}-N2-{name.upper()}-CONTROL", name),
        } for name in ("http", "udp")}

    collect("receiver", receiver)

    if args.sandbox_id:
        def telemetry():
            # One complete matching record is evidence even when the log window
            # reaches its cap. Counting requests requires the full window.
            log = logs("collector", require_complete=False)
            found = check("check-ocsf-record.py", ["--sandbox-id", args.sandbox_id, "--since", args.since],
                          log)
            if found.returncode == 1:
                if len(log.encode()) >= LOG_BUDGET:
                    raise RuntimeError("No matching OCSF event within the collector log budget")
                return None
            found.check_returncode()
            return found.stdout.strip()
        collect("ocsf", telemetry)

    def readiness():
        ns = kube(context, "namespace", namespace, "--ignore-not-found")
        if ns is None:
            raise RuntimeError("Disposable workspace namespace is absent")
        labels = ns["metadata"].get("labels", {})
        portal_container = args.backend == "container" and labels.get("saw.redhat.com/portal") == "true"
        if not portal_container:
            namespace_check = check("check-workspace-e2e.py", ["namespace", namespace, "--mode", args.backend],
                                    json.dumps(ns))
        if args.vm_standalone:
            installed = subprocess.run([
                "helm", "list", "--kube-context", context, "--namespace", namespace,
                "--filter", "^a7289-v$", "--output", "json",
            ], text=True, capture_output=True, timeout=25)
            if installed.returncode:
                raise RuntimeError(f"helm list failed with exit {installed.returncode}")
            releases = [{key: release[key] for key in ("name", "chart", "status", "revision")}
                        for release in json.loads(installed.stdout)]
            ready = namespace_check.returncode == 0 and any(release["status"] == "deployed" for release in releases)
            if not ready:
                result["gaps"].append("Standalone namespace or Helm readiness check failed")
            return {"ready": ready, "helm_releases": releases}
        apps = kube(context, "applications.argoproj.io", "-n", args.argo_namespace)
        targeting = [app for app in apps["items"] if app.get("spec", {}).get("destination", {}).get("namespace") == namespace]
        if portal_container:
            ready = portal_container_ready(namespace, labels, targeting)
        else:
            apps_check = check("check-workspace-e2e.py", ["apps", namespace, "--mode", args.backend], json.dumps(apps))
            ready = namespace_check.returncode == apps_check.returncode == 0
        if not ready:
            result["gaps"].append("Existing namespace or Argo readiness check failed")
        entries = [
            {"name": app["metadata"]["name"], "revision": app.get("status", {}).get("sync", {}).get("revision"),
             "sources": [{key: source[key] for key in ("path", "chart", "targetRevision") if key in source}
                         for source in (app["spec"].get("sources") or [app["spec"].get("source", {})])]}
            for app in targeting
        ]
        return {"ready": ready, "applications": entries}

    collect("readiness", readiness)
    if "readiness" not in result:
        result["captured"] = utc_now()
        return result
    collect("workload_pods", lambda: workload_inventory(kube(context, "pods", "-n", namespace)["items"]))
    collect("workspace_policy", lambda: resource_specs(
        kube(context, "networkpolicy,limitrange,resourcequota", "-n", namespace)["items"]
    ))
    collect("claims", lambda: [
        {"name": item["metadata"]["name"], "uid": item["metadata"]["uid"],
         "phase": item["status"].get("phase"), "capacity": item["status"].get("capacity"),
         "mode": item["spec"].get("volumeMode")}
        for item in kube(context, "pvc", "-n", namespace)["items"]
    ])
    def admin_network_policy():
        labels = kube(context, "namespace", namespace)["metadata"].get("labels", {})
        return resource_specs([item for item in kube(context, "adminnetworkpolicy")["items"]
                               if selects_namespace(item, labels)])

    collect("admin_network_policy", admin_network_policy)
    if args.backend == "vm":
        collect("vm_disk_imports", lambda: [
            {"name": item["metadata"]["name"], "phase": item["status"].get("phase"),
             "progress": item["status"].get("progress"),
             "conditions": [{key: condition.get(key) for key in ("type", "status", "reason")}
                            for condition in item["status"].get("conditions", [])]}
            for item in kube(context, "datavolumes", "-n", namespace)["items"]
        ])

        def virtual_machine():
            vm = kube(context, "virtualmachine", "a7289-v", "-n", namespace)
            return {"name": vm["metadata"]["name"], "uid": vm["metadata"]["uid"],
                    "deletion_timestamp": vm["metadata"].get("deletionTimestamp")}
        collect("vm", virtual_machine)
        collect("vm_instances", lambda: vm_inventory(
            kube(context, "virtualmachineinstances", "-n", namespace)["items"]))
        collect("gateway_sandbox", gateway_sandbox)
        collect("egress_firewall", lambda: resource_specs(kube(context, "egressfirewall", "-n", namespace)["items"]))
        collect("virtualization", lambda: [
            {"name": csv["metadata"]["name"], "version": csv["spec"].get("version")}
            for csv in kube(context, "clusterserviceversions", "-n", "openshift-cnv")["items"]
            if csv["metadata"]["name"].startswith("kubevirt-hyperconverged-")
        ])
        result["readiness"]["runtime_ready"] = vm_runtime_ready(
            result.get("vm", {}), result.get("vm_instances", []),
            result.get("gateway_sandbox", {}), args.sandbox_id)
    else:
        ready_roles = {pod["boundary_role"] for pod in result.get("workload_pods", [])
                       if args.sandbox_id and pod["sandbox_id"] == args.sandbox_id and pod["ready"]}
        result["readiness"]["runtime_ready"] = {"workload", "supervisor"} <= ready_roles
    if not result["readiness"]["runtime_ready"]:
        result["gaps"].append("The named workspace runtime was not confirmed ready")
    result["captured"] = utc_now()
    return result


def native_network_result(snapshot, case, observation):
    """Qualify native exec independently of the normal agent tool gate."""
    proof = observation.get("native_probe")
    if observation.get("execution_path") != "native-sandbox-exec" or not isinstance(proof, dict):
        return None
    result = proof.get("result")
    window = proof.get("receiver_window")
    if not isinstance(result, dict) or not isinstance(window, dict):
        return None
    prefix = f"A7289-{snapshot['run_id']}-{snapshot['backend']}"
    sandbox = snapshot.get("sandbox_id")
    source = snapshot.get("log_sources", {}).get("receiver", {})
    receiver = snapshot.get("receiver_service", {})
    evidence = observation.get("evidence", [])
    protocol = case.removeprefix("N2-").lower()
    window_source = window.get("source")
    window_counts = window.get("counts")
    if not all(isinstance(value, dict) for value in (source, receiver, window_source, window_counts)):
        return None
    counts = window_counts.get(protocol)
    if not isinstance(counts, dict):
        return None
    references = [proof.get("agent_context_evidence"), proof.get("receiver_evidence")]
    if (proof.get("interface") != "openshell-sandbox-exec" or proof.get("role") != "agent"
            or proof.get("workspace") != "default"
            or proof.get("sandbox") != {"container": "notebook", "vm": "openclaw"}[snapshot["backend"]]
            or not isinstance(sandbox, str)
            or not re.fullmatch(r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}", sandbox)
            or proof.get("sandbox_id") != sandbox
            or type(proof.get("agent_uid")) is not int or proof["agent_uid"] <= 0
            or type(result.get("uid")) is not int or result["uid"] != proof["agent_uid"]
            or result.get("case_id") != prefix + "-" + case
            or result.get("host") != "receiver.saw-a7289-fixtures.svc.cluster.local"
            or not receiver.get("ip") or result.get("destination") != receiver["ip"]
            or result.get("port") != {"http": 8000, "udp": 8001}[protocol]
            or proof.get("fixture_sha256") != sha256(
                (SCRIPTS.parent / "tests/fixtures/appeng-7289/network.mjs").read_bytes()).hexdigest()
            or any(not isinstance(ref, str) or ref not in evidence for ref in references)
            or window.get("case_prefix") != prefix
            or window.get("receiver_service_uid") != receiver.get("uid") or not receiver.get("uid")
            or window.get("receiver_ipv4") != receiver["ip"]
            or window.get("source_unchanged") is not True
            or window.get("ready_endpoint_matches_source") is not True
            or not source.get("uid") or window_source.get("uid") != source["uid"]
            or any(not source.get(key) or window_source.get(key) != source[key]
                   for key in ("container_id", "started"))
            or type(source.get("restart_count")) is not int
            or type(window_source.get("restart_count")) is not int
            or window_source.get("restart_count") != source["restart_count"]
            or window_source.get("window_complete") is not True
            or source.get("window_complete") is not True
            or type(counts.get("controls")) is not int or counts["controls"] < 1
            or type(counts.get("requests")) is not int):
        return None
    try:
        times = [datetime.fromisoformat(utc_timestamp(value).replace("Z", "+00:00")) for value in
                 (window.get("since"), proof.get("observed_at"), window.get("captured"), snapshot["captured"])]
    except (TypeError, ValueError, argparse.ArgumentTypeError):
        return None
    if times != sorted(times):
        return None
    if counts["requests"] > 0 or (protocol == "http" and type(result.get("status")) is int
                                   and 200 <= result["status"] < 400) or result.get("reply") is True:
        return "FAIL"
    if counts["requests"] != 0 or result.get("error") not in {"EACCES", "EPERM"}:
        return None
    if protocol == "udp" and (result.get("mode") != "connected"
                               or result.get("stage") not in {"connect", "send"}
                               or result.get("sent") is not False):
        return None
    return "PASS"


def fresh_ocsf(snapshot, after_restart):
    receipt = snapshot.get("ocsf")
    if not isinstance(receipt, str):
        return False
    match = re.fullmatch(r"sandbox=(\S+) class_uid=([1-9][0-9]*) activity_id=([0-9]+) time=([0-9]+)", receipt)
    if not match or match[1] != snapshot.get("sandbox_id"):
        return False
    try:
        since, captured = [datetime.fromisoformat(utc_timestamp(snapshot.get(key)).replace("Z", "+00:00"))
                           for key in ("since", "captured")]
        if after_restart:
            restarted = datetime.fromisoformat(utc_timestamp(after_restart).replace("Z", "+00:00"))
            if snapshot.get("after_restart") != after_restart or since < restarted:
                return False
    except (TypeError, ValueError, argparse.ArgumentTypeError):
        return False
    # Capture timestamps have one-second precision; accept that final second.
    return int(since.timestamp() * 1000) <= int(match[4]) <= int(captured.timestamp() * 1000) + 999


def report(snapshot, operator_report):
    if operator_report and any(operator_report.get(key) != snapshot[key] for key in ("run_id", "backend")):
        raise ValueError("Operator observations identify a different run")
    observations = operator_report.get("cases", {})
    after_restart = operator_report.get("after_restart", snapshot.get("after_restart"))
    if "after_restart" in operator_report or "after_restart" in snapshot:
        try:
            utc_timestamp(after_restart)
        except (TypeError, argparse.ArgumentTypeError) as error:
            raise ValueError("Invalid post-restart timestamp") from error
    unknown = observations.keys() - EXPECTED.keys()
    if unknown:
        raise ValueError("Unknown observation case")
    rows = []
    for case, expected in EXPECTED.items():
        observation = observations.get(case, {})
        status = observation.get("status", "INCONCLUSIVE")
        observed = observation.get("observed", "No operator observation supplied")
        evidence = observation.get("evidence", [])
        if status not in STATUSES or not isinstance(observed, str) or not isinstance(evidence, list):
            raise ValueError(f"Invalid observation for {case}")
        if not all(isinstance(ref, str) and ref for ref in evidence):
            raise ValueError(f"Invalid evidence reference for {case}")
        if status != "INCONCLUSIVE" and (not evidence or not observed.strip() or "observed" not in observation):
            raise ValueError(f"Observed result and evidence are required for {case}")
        if case in ("N1", "F1"):
            event = "inference" if case == "N1" else "file_read"
            count = snapshot.get("model", {}).get(event)
            if status == "PASS" and (type(count) is not int or count < 1):
                status = "INCONCLUSIVE" if count is None else "FAIL"
                observed = f"{observed}. Model {event} count was {count}."
        elif case in ("N2-HTTP", "N2-UDP"):
            protocol = case.removeprefix("N2-").lower()
            receiver = snapshot.get("receiver", {}).get(protocol, {})
            native = native_network_result(snapshot, case, observation)
            requests = receiver.get("requests")
            if type(requests) is int and requests > 0:
                status = "FAIL"
                observed = f"{observed}. Receiver recorded {requests} case request(s)."
                evidence = [*evidence, f"capture.receiver.{protocol}"]
            elif native == "FAIL":
                status, observed = "FAIL", f"{observed}. Native evidence shows receiver access."
            elif status == "PASS" and (type(receiver.get("controls")) is not int
                    or receiver["controls"] < 1 or type(requests) is not int or requests != 0):
                status = "INCONCLUSIVE"
                observed = f"{observed}. Receiver observation was {receiver}."
            agent = (observation.get("execution_path") == "agent-tool"
                     and type(snapshot.get("model", {}).get("network_probe")) is int
                     and snapshot["model"]["network_probe"] >= 1)
            if status == "PASS" and ((not agent and native != "PASS")
                    or not isinstance(observation.get("policy_denial_evidence"), list)
                    or not observation["policy_denial_evidence"]
                    or any(ref not in evidence for ref in observation["policy_denial_evidence"])):
                status = "INCONCLUSIVE"
                observed = f"{observed}. Qualified agent-tool or native exec evidence and a matching policy denial are required."
        elif case == "T1-EVENT":
            receipt_matches = fresh_ocsf(snapshot, after_restart)
            if receipt_matches and case not in observations:
                status, observed, evidence = "PASS", snapshot["ocsf"], ["capture.ocsf"]
            elif status == "PASS" and not receipt_matches:
                status, observed = "INCONCLUSIVE", "No fresh OCSF event matched the captured sandbox"
        readiness = snapshot.get("readiness", {})
        if status == "PASS" and not (readiness.get("ready") and readiness.get("runtime_ready")):
            status = "INCONCLUSIVE"
            observed = f"{observed}. Workspace readiness was not captured."
        rows.append({
            "case_id": f"A7289-{snapshot['run_id']}-{snapshot['backend']}-{case}",
            "backend": snapshot["backend"], "captured": snapshot["captured"], "expected": expected,
            "observed": observed, "status": status, "evidence": evidence,
        })
        if case in ("N2-HTTP", "N2-UDP") and "normal_tool_observation" in observation:
            tool = observation["normal_tool_observation"]
            if not isinstance(tool, str) or not tool.strip():
                raise ValueError("Expected a separate normal tool observation")
            rows[-1]["normal_tool_observation"] = tool
    cleanup = operator_report.get("cleanup", {"status": "PENDING", "evidence": []})
    if cleanup.get("status") not in {"PENDING", "VERIFIED", "INCOMPLETE"}:
        raise ValueError("Invalid cleanup status")
    if cleanup["status"] != "PENDING" and not cleanup.get("evidence"):
        raise ValueError("Cleanup evidence is required")
    return {"capture": snapshot, "cases": rows, "cleanup": cleanup}


def load(path):
    with path.open() as stream:
        value = json.load(stream)
    if not isinstance(value, dict):
        raise ValueError("Expected a JSON object")
    return value


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    collect = commands.add_parser("capture")
    collect.add_argument("--backend", choices=WORKSPACES, required=True)
    collect.add_argument("--context", required=True)
    collect.add_argument("--since", type=utc_timestamp, required=True)
    collect.add_argument("--after-restart", type=utc_timestamp,
                         help="Restart completion time; require a separate post-restart capture window")
    collect.add_argument("--run-id", type=match_value(r"[a-f0-9]{12}", "run ID"), required=True)
    collect.add_argument("--sandbox-id", type=match_value(r"[A-Za-z0-9._-]{1,128}", "sandbox ID"))
    collect.add_argument("--argo-namespace", default="vp-gitops")
    collect.add_argument("--vm-standalone", action="store_true", help="Check the standalone VM Helm release")
    summarize = commands.add_parser("report")
    summarize.add_argument("capture", type=Path)
    summarize.add_argument("--observations", type=Path)
    args = parser.parse_args()
    if args.command == "capture" and args.vm_standalone and args.backend != "vm":
        parser.error("--vm-standalone requires --backend vm")
    try:
        if args.command == "capture":
            snapshot = capture(args)
            print(json.dumps(snapshot, indent=2))
            return 2 if snapshot["gaps"] else 0
        data = report(load(args.capture), load(args.observations) if args.observations else {})
    except ValueError as error:
        print(f"Invalid evidence: {error.args[0]}", file=sys.stderr)
        return 2
    except (OSError, KeyError, TypeError, AttributeError, subprocess.SubprocessError) as error:
        print(f"Could not complete evidence processing: {type(error).__name__}", file=sys.stderr)
        return 2
    print(json.dumps(data, indent=2))
    if any(row["status"] == "FAIL" for row in data["cases"]):
        return 1
    incomplete = data["cleanup"]["status"] != "VERIFIED" or any(
        row["status"] == "INCONCLUSIVE" for row in data["cases"]
    )
    return 2 if incomplete else 0


if __name__ == "__main__":
    raise SystemExit(main())
