"""Reconcile the site-selected OpenShell BOM using a mounted operator certificate."""

import base64
from contextlib import contextmanager
import copy
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import threading
import time
import uuid

from .adapters import (ApiError, DNS_SUBDOMAIN, GrpcGateway, InputError, KubernetesClient,
                       KubernetesResourceVerifier, load_unique_json)
from .compiler import ContractError, OWNER, compile_profile_files, digest
from .core import shared
from .prepare_gate import publish_model
from .reconcile import Busy, Reconciler, RpcError, StateStore


DESIRED = "saw-workspace-desired"
OWNER_SOURCE = "saw-owner-subject"
BOM = "saw-bom-profiles"
STATUS = "saw-runtime-status"
IDLE_SECONDS = 30
PENDING_SECONDS = 5
BOUNDARY_IDLE_SECONDS = 60
BOUNDARY_MUTATION_SECONDS = 10
ADMISSION_SUFFIXES = ("sandbox-pods", "sandbox-templates", "driver-secrets", "bootstrap-writes",
                      "driver-pod-deletes", "driver-services", "driver-network-policies")


def fail(reason):
    raise InputError(reason)


def identifier(value):
    if not isinstance(value, str) or str(uuid.UUID(value)) != value or not uuid.UUID(value).int:
        fail("IdentityConflict")
    return value


def resource_name(value):
    if not isinstance(value, str) or not DNS_SUBDOMAIN.fullmatch(value):
        fail("InvalidInputs")
    return value


def relay_configmap(namespace, slot):
    return "saw-relay-subject-" + hashlib.sha256(f"{namespace}/{slot}".encode()).hexdigest()[:16]


class MountedGateway:
    def __init__(self, endpoint, directory, factory=GrpcGateway):
        self.endpoint, self.directory, self.factory = endpoint, Path(directory), factory

    @contextmanager
    def open(self):
        # Use one kubelet AtomicWriter generation even if ..data changes while
        # reading. A concurrent cleanup is retried on the next pass.
        try:
            root = self.directory.resolve(strict=True)
            generation = (root / "..data").resolve(strict=True)
            if generation.parent != root or not generation.is_dir():
                fail("ClientCertificatePending")
            gateway = self.factory(self.endpoint, *(generation / k for k in ("ca.crt", "tls.crt", "tls.key")))
        except (OSError, ContractError):
            fail("ClientCertificatePending")
        try:
            yield gateway
        finally:
            gateway.close()


class GuardedGateway:
    def __init__(self, gateway, check):
        self.gateway, self.check = gateway, check

    def call(self, method, request):
        if not method.startswith(("Get", "List")):
            self.check()
        return self.gateway.call(method, request)


class MountedController:
    def __init__(self, config, api, state_directory, identity_directory, *,
                 gateway_factory=GrpcGateway, verify_boundary=None, gate_directory="/gates"):
        self.config, self.api = config, api
        self.namespace = resource_name(config["namespace"])
        self.gateway_name = resource_name(config["gateway"])
        if not self.namespace.startswith("saw-") or self.gateway_name != self.namespace + "-gateway":
            fail("InvalidInputs")
        self.base = "/api/v1/namespaces/" + self.namespace
        self.state = StateStore(Path(state_directory) / "frontend")
        self.core_state = Path(state_directory) / "core"
        self.gate_directory = Path(gate_directory)
        self.connection = MountedGateway(f"https://{self.gateway_name}.{self.namespace}.svc:8080",
                                         identity_directory, gateway_factory)
        self.verify_boundary = verify_boundary or self._verify_boundary
        self.boundary_cache = None
        self.monotonic = time.monotonic
        self.credentials = {}
        for binding in config["compiler"].get("credentialBindings", []):
            secret = resource_name(binding["secret"])
            if secret.startswith((self.gateway_name + "-", "ui-", "os-", "openshell-")):
                fail("ProviderRejected")
            keys = self.credentials.setdefault(secret, set())
            keys.add(binding["key"])
            if binding.get("refresh") == "oauth2_refresh_token":
                keys.update(("client_id", "client_secret", "refresh_token"))

    def _cm(self, name):
        return self.base + "/configmaps/" + name

    def _read(self, path):
        obj = self.api.request("GET", path)
        meta = obj.get("metadata", {})
        # Cluster-scoped objects have no metadata.namespace.
        if (meta.get("deletionTimestamp") or not meta.get("uid") or not meta.get("resourceVersion")
                or meta.get("name") != path.rsplit("/", 1)[-1]
                or meta.get("namespace", self.namespace) != self.namespace):
            fail("IdentityConflict")
        return obj

    def _verify_boundary(self, observations):
        def rule(group, kind, name):
            path = f"/apis/{group}/{kind}/{name}"
            obj = observations[path] = self._read(path)
            status = obj.get("status", {})
            if (status.get("typeChecking", {}).get("expressionWarnings")
                    or any(condition.get("status") != "True" for condition in status.get("conditions", [])
                           if condition.get("type", "").lower().startswith("ready"))):
                fail("BoundaryPending")
            return obj["spec"]

        network = f"networking.k8s.io/v1/namespaces/{self.namespace}"
        policy = rule(network, "networkpolicies", "default-deny")
        if (policy.get("podSelector") != {} or set(policy.get("policyTypes", [])) != {"Ingress", "Egress"}
                or policy.get("ingress") or policy.get("egress")):
            fail("BoundaryPending")
        workload = rule(network, "networkpolicies", "openshell-sandbox-workloads")
        supervisor = rule(network, "networkpolicies", "openshell-sandbox-supervisors")
        roles = {role: {"matchLabels": {"openshell.ai/boundary-role": role}}
                 for role in ("workload", "supervisor")}
        if (workload.get("podSelector") != roles["workload"] or workload.get("egress")
                or set(workload.get("policyTypes", [])) != {"Ingress", "Egress"}
                or workload.get("ingress") != [{"from": [{"podSelector": roles["supervisor"]}],
                                                "ports": [{"port": 5500, "protocol": "TCP"}]}]
                or supervisor.get("podSelector") != roles["supervisor"]
                or supervisor.get("policyTypes") != ["Egress"] or supervisor.get("egress") != [{}]):
            fail("BoundaryPending")
        selector = {"kubernetes.io/metadata.name": self.namespace}
        runtime = f"saw-{self.namespace}-runtime"
        egress = rule("policy.networking.k8s.io/v1alpha1", "adminnetworkpolicies", runtime + "-egress")
        targets = egress.get("subject", {}).get("pods", {})
        rules = egress.get("egress", [])
        if (targets.get("namespaceSelector", {}).get("matchLabels") != selector
                or targets.get("podSelector", {}).get("matchLabels") != {
                    "openshell.ai/boundary-role": "supervisor", "openshell.ai/gateway-id": self.gateway_name}
                or not rules or rules[-1] != {"name": "deny-other-egress", "action": "Deny",
                                             "to": [{"networks": ["0.0.0.0/0", "::/0"]}]}):
            fail("BoundaryPending")
        api = rule("policy.networking.k8s.io/v1alpha1", "adminnetworkpolicies", self.gateway_name + "-api")
        api_targets = api.get("subject", {}).get("pods", {})
        if (api_targets.get("namespaceSelector", {}).get("matchLabels") != selector
                or api_targets.get("podSelector") != {
                    "matchLabels": {"saw.redhat.com/kubernetes-api": "allow"},
                    "matchExpressions": [{"key": "openshell.ai/boundary-role", "operator": "DoesNotExist"}]}
                or not api.get("egress")):
            fail("BoundaryPending")
        for suffix in ("gateway-connectivity", "reconciler-gateway"):
            path = self.gateway_name + "-" + suffix
            if not rule(network, "networkpolicies", path).get("egress"):
                fail("BoundaryPending")
        group = "admissionregistration.k8s.io/v1"
        names = [runtime, *(self.gateway_name + "-" + suffix for suffix in ADMISSION_SUFFIXES)]
        if self.config["compiler"]["mode"] == "kata":
            names.append(runtime + "-kata")
        for name in names:
            spec = rule(group, "validatingadmissionpolicies", name)
            binding = rule(group, "validatingadmissionpolicybindings", name)
            scope = (spec.get("matchConstraints", {}) if name == runtime + "-kata"
                     else binding.get("matchResources", {}))
            if (spec.get("failurePolicy") != "Fail" or not spec.get("validations")
                    or binding.get("policyName") != name or binding.get("validationActions") != ["Deny"]
                    or scope.get("namespaceSelector", {}).get("matchLabels") != selector):
                fail("BoundaryPending")

    def _read_resource(self, kind, name, namespace=None, *, observations=None):
        if kind == "namespace" and name == self.namespace:
            path = self.base
        elif kind == "persistentvolumeclaim" and namespace == self.namespace:
            path = self.base + "/persistentvolumeclaims/" + resource_name(name)
        elif kind == "runtimeclass" and name == "saw-kata" and self.config["compiler"]["mode"] == "kata":
            path = "/apis/node.k8s.io/v1/runtimeclasses/saw-kata"
        else:
            fail("InvalidInputs")
        if observations is not None and path in observations:
            return observations[path]
        return self._read(path)

    def _credential(self, secret, key):
        if key not in self.credentials.get(secret, ()):
            fail("ProviderRejected")
        obj = self._read(self.base + "/secrets/" + secret)
        try:
            value = base64.b64decode(obj["data"][key], validate=True).decode()
            if not value:
                fail("ProviderRejected")
        except (KeyError, TypeError, ValueError):
            fail("ProviderRejected")
        return value, obj["metadata"]["resourceVersion"]

    def _observe(self, state):
        paths = [self.base, self._cm(OWNER_SOURCE), self._cm(DESIRED)]
        namespace, owner, desired = [self._read(path) for path in paths]
        namespace_uid = identifier(namespace["metadata"]["uid"])
        owner_data = owner.get("data", {})
        if any(obj["metadata"].get("labels", {}).get(OWNER) != self.namespace for obj in (namespace, desired)):
            fail("IdentityConflict")
        resolution = owner["metadata"].get("annotations", {}).get("saw.redhat.com/owner-resolution")
        request = load_unique_json(desired["data"]["workspace.json"])
        # The resolver keeps the verified binding when the account is disabled or absent.
        if resolution != "resolved" and (
                resolution not in {"disabled", "unknown"} or not owner_data
                or not isinstance(request, dict) or request.get("desiredState") != "Stopped"):
            fail("OwnerPending")
        if owner_data.get("namespaceUID") != namespace_uid or owner_data.get("issuer") != self.config["ownerIssuer"]:
            fail("IdentityConflict")
        subject = owner_data.get("subject")
        if not isinstance(subject, str) or not re.fullmatch(r"[A-Za-z0-9._:@/-]{1,255}", subject):
            fail("IdentityConflict")
        identity = {"namespace": namespace_uid, "issuer": owner_data["issuer"],
                    "subject": subject, "mode": self.config["compiler"]["mode"]}
        if state and state.get("identity") != identity:
            fail("IdentityConflict")
        required = {"profile", "schemaVersion", "desiredState"}
        if (not isinstance(request, dict) or not required <= request.keys()
                or request.keys() - required - {"restartGeneration", "modelInputs"}
                or type(request["schemaVersion"]) is not int or request["schemaVersion"] != 1
                or request["desiredState"] not in ("Running", "Stopped")
                or request["profile"] not in self.config["approvedProfiles"]
                or type(request.get("restartGeneration", 0)) is not int
                or not 0 <= request.get("restartGeneration", 0) < 2**53 - 1):
            fail("InvalidInputs")
        models = request.get("modelInputs", {})
        if (not isinstance(models, dict) or models.keys() - set(self.config.get("modelInputKeys", ()))
                or any(not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,99}", value)
                       for value in models.values())):
            fail("InvalidInputs")
        return identity, request, dict(zip(paths, (namespace, owner, desired)))

    def _compile(self, gateway, profile, identity, observations, state, *, model_inputs=None, model_selections=None):
        path = self._cm(BOM)
        observations[path] = self._read(path)
        prefix = f"profiles__{resource_name(profile)}__"
        files = {key: value for key, value in observations[path]["data"].items()
                 if key.startswith((prefix, "harness__")) or key == "harness-index.yaml"}
        if not any(key.startswith(prefix) for key in files):
            fail("BOMPending")
        config = copy.deepcopy(self.config["compiler"])
        config.update(ownerID=identity["namespace"], namespaceUID=identity["namespace"],
                      ownerSubject=identity["subject"], namespace=self.namespace)
        if model_inputs:
            config["modelInputs"] = model_inputs
        retained = state.get("resourceUIDs", {})
        for slot in config["bindings"].values():
            gate = slot.get("toolGate", {})
            claims = [slot["workspace"], *slot.get("mounts", [])]
            claims.extend(gate[field] for field in ("trusted", "audit") if field in gate)
            for claim in claims:
                name = resource_name(claim["claimName"])
                path = self.base + "/persistentvolumeclaims/" + name
                observations[path] = self._read(path)
                claim["uid"] = observations[path]["metadata"]["uid"]
                if retained.get(path, claim["uid"]) != claim["uid"]:
                    fail("IdentityConflict")
        if identity["mode"] == "kata":
            path = "/apis/node.k8s.io/v1/runtimeclasses/saw-kata"
            observations[path] = self._read_resource("runtimeclass", "saw-kata")
            config["workloadRuntimeClass"] = "saw-kata"
            config["workloadRuntimeClassUID"] = observations[path]["metadata"]["uid"]
            if retained.get(path, config["workloadRuntimeClassUID"]) != config["workloadRuntimeClassUID"]:
                fail("IdentityConflict")
        profiles = {}
        page = ""
        seen = set()
        while True:
            reply = gateway.call("ListProviderProfiles", {"page_size": 100, "page_token": page})
            profiles.update({p["id"]: [e["host"] for e in p.get("endpoints", [])] for p in reply.get("profiles", [])})
            page = reply.get("next_page_token", "")
            if not page:
                break
            if page in seen or len(seen) >= 100:
                fail("ProviderProfileMismatch")
            seen.add(page)
        plan = compile_profile_files(files, config, profiles, model_selections=model_selections,
                                     allow_local_audit_model_selector=True)
        allowed = self.config.get("allowedImages", {})
        if allowed and any(sandbox["spec"]["template"]["image"] not in allowed.get(f"{workspace['name']}/{sandbox['name']}", [])
                           for workspace in plan["workspaces"] for sandbox in workspace["sandboxes"]):
            fail("ImageRejected")
        return plan

    def _publish_models(self, selection, identity, restart, *, before_write=None):
        for slot, choice in selection.items():
            binding = self.config["compiler"]["bindings"][slot]
            gate = binding["toolGate"]
            root = self.gate_directory / resource_name(gate["trusted"]["claimName"])
            target = root / "bundle"
            workspace, sandbox = slot.split("/")
            expected = shared.tool_gate_identity(gate["ownerLogin"], identity["subject"], workspace, sandbox)
            marker = target / "identity.json"
            if (target.is_symlink() or marker.is_symlink() or not marker.is_file()
                    or ("browser" in binding and not (target / "relay-proof").is_file())):
                fail("GatePending")
            if load_unique_json(marker.read_text()) != expected:
                fail("IdentityConflict")
            publish_model(root, target, choice["model"], restart + 1, choice["settings"], before_write=before_write)

    def _check_boundary(self, observations, *, for_mutation=False):
        # The cache is local to this controller and only authorizes read-only
        # passes. A changed input snapshot or expired age forces validation.
        inputs = frozenset((path, obj["metadata"]["uid"], obj["metadata"]["resourceVersion"])
                           for path, obj in observations.items())
        if not for_mutation and self.boundary_cache:
            previous, observed = self.boundary_cache
            if previous == inputs and self.monotonic() - observed < BOUNDARY_IDLE_SECONDS:
                return
        self.boundary_cache = None
        boundary = {}
        self.verify_boundary(boundary)
        if for_mutation:
            self._unchanged(boundary)
        self.boundary_cache = (inputs, self.monotonic())

    def _unchanged(self, observations):
        for path, previous in observations.items():
            latest = self._read(path)["metadata"]
            if (latest["uid"], latest["resourceVersion"]) != (previous["metadata"]["uid"], previous["metadata"]["resourceVersion"]):
                fail("InputsChanged")

    def _relay_subjects(self, state, plan, observations):
        slots = {f"{w['name']}/{s['name']}" for w in plan["workspaces"] for s in w["sandboxes"]}
        relays = state.setdefault("relays", {})
        for slot in self.config.get("relaySlots", []):
            if slot not in slots:
                fail("RelayRejected")
            path = self._cm(relay_configmap(self.namespace, slot))
            observations[path] = obj = self._read(path)
            if (obj.get("immutable") is not True or obj["metadata"].get("labels", {}).get(OWNER) != self.namespace
                    or set(obj.get("data", {})) != {"subject"}):
                fail("RelayRejected")
            subject = identifier(obj["data"]["subject"])
            if subject == plan["ownerSubject"]:
                fail("RelayRejected")
            binding = {"uid": obj["metadata"]["uid"], "subject": subject}
            if relays.setdefault(slot, binding) != binding:
                fail("IdentityConflict")
        bindings = [(slot.split("/")[0], relays[slot]["subject"]) for slot in self.config.get("relaySlots", [])]
        if len({subject for _, subject in bindings}) != len(bindings):
            fail("RelayRejected")
        return bindings

    def _pass(self):
        with self.state.locked():
            state = self.state.load()
            identity, request, observations = self._observe(state)
            desired = request["desiredState"]
            restart = request.get("restartGeneration", 0)
            applied_restart = state.get("restartGeneration", 0)
            if restart < applied_restart:
                fail("InvalidInputs")
            if not state:
                state["identity"] = identity
                self.state.save(state)
            retained_state = copy.deepcopy(state)
            previous_plan = state.get("plan")
            restarting = desired == "Running" and restart > applied_restart and previous_plan is not None
            desired_meta = observations[self._cm(DESIRED)]["metadata"]
            acknowledgement = {"namespaceUID": identity["namespace"], "ownerIssuer": identity["issuer"],
                               "ownerSubject": identity["subject"], "desiredUID": desired_meta["uid"],
                               "desiredResourceVersion": desired_meta["resourceVersion"]}
            if desired == "Stopped" and "plan" not in state:
                self._unchanged(observations)
                return {"phase": "Stopped", "stopAcknowledgement": acknowledgement}
            effective = "Stopped" if restarting else desired
            with self.connection.open() as connection:
                checked_for_write = None

                def before_write():
                    nonlocal checked_for_write
                    # The first write always gets an independent policy sweep.
                    # Measure reuse after a completed check so a slow API does
                    # not permanently prevent a consistent pass from writing.
                    if effective == "Stopped":
                        self._unchanged(observations)
                        return
                    if checked_for_write is not None:
                        self._unchanged(observations)
                        if self.monotonic() - checked_for_write < BOUNDARY_MUTATION_SECONDS:
                            return
                    self._check_boundary(observations, for_mutation=True)
                    self._unchanged(observations)
                    checked_for_write = self.monotonic()

                def read_observed(kind, name, namespace=None):
                    return self._read_resource(kind, name, namespace, observations=observations)

                gateway = GuardedGateway(connection, before_write)
                verifier = KubernetesResourceVerifier(read_observed, lambda _: self._check_boundary(observations),
                                                      owner_label=self.namespace)
                core = Reconciler(gateway, self.core_state, verifier.verify_attachments,
                                  verify_shutdown=verifier.verify_shutdown, read_credential=self._credential)
                if effective == "Stopped":
                    plan = previous_plan
                else:
                    models = {}
                    plan = self._compile(gateway, request["profile"], identity, observations, state,
                                         model_inputs=request.get("modelInputs"), model_selections=models)
                    verifier.verify_attachments(plan)
                    relays = self._relay_subjects(state, plan, observations)
                    if any(workspace["name"] == "default" for workspace in plan["workspaces"]):
                        approved_default = {identity["subject"], *(subject for ws, subject in relays if ws == "default")}
                        if core.workspace_members("default").keys() - approved_default:
                            fail("IdentityConflict")
                wanted = digest([plan["revision"], effective])
                generation = state.get("revision", 0) + (wanted != state.get("wanted"))
                if effective == "Running" and models:
                    if state.get("modelGeneration") == restart and state.get("models") != digest(models):
                        fail("RestartRequired")
                    self._publish_models(models, identity, restart, before_write=before_write)
                    state.update(modelGeneration=restart, models=digest(models))
                state.update(plan=plan, wanted=wanted, revision=generation)
                if previous_plan is None:
                    state["restartGeneration"] = restart
                state.setdefault("resourceUIDs", {}).update({path: obj["metadata"]["uid"] for path, obj in observations.items()
                                                              if "/persistentvolumeclaims/" in path or "/runtimeclasses/" in path})
                if state != retained_state:
                    self._unchanged(observations)
                    self.state.save(state)
                result = core.reconcile(plan, generation=generation, desired_state=effective)
                if result["phase"] == "GenericReady":
                    for workspace, subject in relays:
                        core.grant_relay(plan, workspace, subject)
                if effective == "Running":
                    self._check_boundary(observations)
                self._unchanged(observations)
                status = {key: result[key] for key in ("phase", "reason", "desiredRevision") if key in result}
                if status["phase"] == "Stopped":
                    state["restartGeneration"] = restart
                    self.state.save(state)
                    if restarting:
                        return {"phase": "Pending", "reason": "Restarting"}
                    status["stopAcknowledgement"] = acknowledgement
                if status["phase"] == "GenericReady":
                    status["desiredAcknowledgement"] = acknowledgement
                    if restart:
                        status["restartGeneration"] = restart
                return status

    def run_once(self):
        try:
            result = self._pass()
        except Busy:
            return {"phase": "Pending", "reason": "WriterBusy"}
        except InputError as exc:
            result = {"phase": "Pending", "reason": exc.reason}
        except ContractError as exc:
            result = {"phase": "Pending", "reason": exc.safe_reason or "InvalidInputs"}
        except (ApiError, RpcError, OSError):
            result = {"phase": "Pending", "reason": "DependencyPending"}
        except (TypeError, ValueError, KeyError, AttributeError):
            result = {"phase": "Pending", "reason": "InvalidInputs"}
        path = self._cm(STATUS)
        current = self._read(path)
        encoded = json.dumps(result, sort_keys=True)
        if current.get("data", {}).get("status.json") != encoded:
            if current["metadata"].get("labels", {}).get(OWNER) != self.namespace:
                fail("IdentityConflict")
            current["data"] = {"status.json": encoded}
            self.api.request("PUT", path, current)
        return result


def main():
    os.umask(0o077)
    config = load_unique_json(Path("/config/controller.json").read_text())
    projected = Path("/var/run/secrets/kubernetes.io/serviceaccount")
    api = KubernetesClient("https://kubernetes.default.svc", projected / "ca.crt", projected / "token")
    controller = MountedController(config, api, Path("/state"), Path("/identity"))
    done = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: done.set())
    while not done.is_set():
        delay = PENDING_SECONDS
        try:
            if controller.run_once()["phase"] in {"GenericReady", "Stopped"}:
                delay = IDLE_SECONDS
        except (ApiError, ContractError, InputError, OSError):
            print("Workspace status publication pending.", flush=True)
        done.wait(delay)


if __name__ == "__main__":
    main()
