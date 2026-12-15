"""Reconcile one UID-fenced retirement step for each approved upstream workspace."""
import base64
from hashlib import sha256
import json
from pathlib import Path
import re
import ssl
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, HTTPSHandler, Request, build_opener


BACKEND = "saw.redhat.com/workspace-backend"
INTAKE = "saw.redhat.com/workspace-intake"
OWNER = "openshell.pattern/owner"
CLAIM = "saw.redhat.com/workspace-claim"
CLAIM_UID = CLAIM + "-uid"
RUNTIME_OWNER = "saw.redhat.com/runtime-owner"
PRUNE = "saw.redhat.com/prune-on-remove"
RETIRING = "saw.redhat.com/workspace-retiring"
FOREGROUND = "resources-finalizer.argocd.argoproj.io"
API = Path("/var/run/secrets/kubernetes.io/serviceaccount")
STEPS = ("Draining", "Applications", "RelayCleanup", "Namespace", "Complete")
SANDBOX_VERSIONS = ("v1beta1", "v1alpha1")


class Conflict(Exception):
    pass


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def request(base, method, path, token, body=None, cafile=None):
    client = build_opener(NoRedirect(), HTTPSHandler(context=ssl.create_default_context(cafile=cafile)))
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
    if body is not None:
        headers["Content-Type"] = "application/merge-patch+json" if method == "PATCH" else "application/json"
    try:
        with client.open(Request(base + path, data=json.dumps(body).encode() if body is not None else None,
                                 headers=headers, method=method), timeout=10) as response:
            data = response.read(1024 * 1024 + 1)
    except HTTPError as error:
        error.close()
        if error.code == 404 and method in {"GET", "DELETE"}:
            return None
        raise Conflict(f"An API rejected the retirement step with HTTP {error.code}.") from None
    if len(data) > 1024 * 1024:
        raise Conflict("Retirement API response exceeds its size bound.")
    return json.loads(data) if data else {}


def retirement_request(claim, desired, registry):
    if claim["intake"] == "git":
        return ("git", "") if desired is not None and claim["owner"] not in desired else None
    metadata = meta(registry)
    if not claim.get("registryUID") or metadata.get("uid") != claim["registryUID"]:
        return None
    labels = metadata.get("labels", {})
    entry = json.loads(registry.get("data", {}).get("user.json", "{}"))
    if (labels.get(OWNER) != claim["owner"] or entry.get("name") != claim["owner"]
            or entry.get("backend") != "upstream"
            or any(entry.get(key) != claim.get(key) for key in ("ownerIssuer", "ownerSubject"))):
        raise Conflict("The portal registry owner binding differs from the upstream claim.")
    run = metadata.get("annotations", {}).get("saw.redhat.com/deletion")
    if labels.get("saw.redhat.com/deleting") == "true" and run:
        return run, metadata["uid"]
    return None


def advance(phase, actions):
    if phase in STEPS[:-1] and actions[phase]():
        return STEPS[STEPS.index(phase) + 1]
    return phase


def meta(obj):
    return (obj or {}).get("metadata", {})


def ownership(obj, owner, intake, *, uid=None, claim_name=None, claim_uid=None):
    labels = meta(obj).get("labels", {})
    annotations = meta(obj).get("annotations", {})
    if (not obj or not meta(obj).get("uid") or (uid and meta(obj)["uid"] != uid)
            or labels.get(OWNER) != owner or labels.get(BACKEND) != "upstream" or labels.get(INTAKE) != intake
            or (claim_name and annotations.get(CLAIM) != claim_name)
            or (claim_uid and annotations.get(CLAIM_UID) != claim_uid)):
        raise Conflict("The named resource no longer belongs to the captured upstream workspace.")


def delete(api, path, obj):
    api("DELETE", path, {"apiVersion": "v1", "kind": "DeleteOptions", "propagationPolicy": "Foreground",
                         "preconditions": {key: meta(obj)[key] for key in ("uid", "resourceVersion")}})


def merge(api, path, obj, *, metadata=None, **patch):
    api("PATCH", path, {"metadata": {"resourceVersion": meta(obj)["resourceVersion"],
                                    "uid": meta(obj)["uid"], **(metadata or {})}, **patch})


def retire_relay(api, keycloak, issuer, owner, namespace_uid, slot, ca_file):
    ns = f"saw-{owner}"
    suffix = sha256(f"{ns}/{slot}".encode()).hexdigest()[:16]
    path = f"/api/v1/namespaces/{keycloak}/secrets/ui-{suffix}-registration-state"
    receipt = api("GET", path)
    if not receipt:
        return "NoReceipt"
    if meta(receipt).get("labels", {}).get(RUNTIME_OWNER) != ns:
        raise Conflict("The retained relay cleanup receipt belongs to another workspace.")
    stored = receipt.get("data", {})

    def decoded(name):
        return base64.b64decode(stored[name], validate=True).decode()

    if "attempt" not in stored:
        if "registration-token" in stored:
            raise Conflict("The relay cleanup receipt has no matching creation attempt.")
        return "NeverRegistered"
    cid = f"saw-relay-{suffix}"
    if (decoded("attempt") != cid or decoded("issuer") != issuer or decoded("namespace-uid") != namespace_uid
            or "registration-token" not in stored):
        raise Conflict("The relay cleanup receipt is incomplete or foreign.")
    endpoint = f"/clients-registrations/default/{cid}"
    token = decoded("registration-token")
    record = request(issuer, "GET", endpoint, token, cafile=ca_file)
    if record is None:
        return "Removed"
    if record.get("clientId") != cid or record.get("attributes", {}).get("saw.scope") != f"{namespace_uid}/{slot}":
        raise Conflict("The relay client no longer matches the retained cleanup receipt.")
    request(issuer, "DELETE", endpoint, token, cafile=ca_file)
    return "Removed"


class Workspace:
    def __init__(self, api, config, owner):
        if not re.fullmatch(r"[a-z0-9](?:[-a-z0-9]{0,17}[a-z0-9])?", owner):
            raise Conflict("Invalid upstream inventory owner.")
        self.api = api
        self.owner = owner
        self.namespace = f"saw-{owner}"
        self.scope = config["owners"][owner]
        self.config = config
        self.claim_name = f"saw-claim-{owner}"
        self.argo_cm = f"/api/v1/namespaces/{config['argoNamespace']}/configmaps"
        self.argo_apps = f"/apis/argoproj.io/v1alpha1/namespaces/{config['argoNamespace']}/applications"
        self.ns_path = f"/api/v1/namespaces/{self.namespace}"
        self.status_path = f"{self.argo_cm}/saw-retirement-{owner}"
        self.apps = [self.namespace, self.namespace + "-gateway", self.namespace + "-bom"]

    def namespaced_app(self, kind, name):
        return f"/apis/apps/v1/namespaces/{self.namespace}/{kind}/{name}"

    def workloads(self, slots):
        return [
            self.namespaced_app("deployments", self.namespace + "-gateway-reconciler"),
            *(self.namespaced_app("deployments", "ui-" + sha256(f"{self.namespace}/{slot}".encode()).hexdigest()[:16])
              for slot in slots),
            self.namespaced_app("statefulsets", self.namespace + "-gateway"),
        ]

    def save(self, status, data):
        merge(self.api, self.status_path, status, data=data)

    def note_blocked(self, reason):
        status = self.api("GET", self.status_path)
        if not status:
            return
        ownership(status, self.owner, self.scope["intake"])
        prior = status.get("data", {})
        if prior.get("lastCondition") != reason and prior.get("phase") not in {"Retained", "Complete"}:
            self.save(status, {**prior, "lastCondition": reason})

    def run(self, desired):
        intake = self.scope["intake"]
        claim_path = f"{self.argo_cm}/{self.claim_name}"
        claim = self.api("GET", claim_path)
        status = self.api("GET", self.status_path)
        if not claim or not status:
            return
        ownership(status, self.owner, intake)
        source = claim.get("data", {})
        ownership(claim, self.owner, intake)
        if claim.get("immutable") is not True or any(source.get(key) != value for key, value in (
                ("owner", self.owner), ("intake", intake), ("backend", "upstream"))):
            raise Conflict("The authoritative upstream claim is malformed.")

        claim_uid = meta(claim)["uid"]
        registry_uid = source.get("registryUID", "")
        state = status.get("data", {})
        if state.get("claimUID", claim_uid) != claim_uid or state.get("registryUID", registry_uid) != registry_uid:
            raise Conflict("The workspace claim or portal registry identity changed.")
        phase = state.get("phase", "Active")
        if phase in {"Retained", "Complete"}:
            return

        registry = None
        if intake == "portal":
            registry = self.api("GET", f"/api/v1/namespaces/{self.config['portalNamespace']}/configmaps/saw-ws-{self.owner}")
        wanted = retirement_request(source, desired, registry)
        if not wanted and phase != "Active":
            return
        if wanted and state.get("deletionRun", wanted[0]) != wanted[0]:
            raise Conflict("The deletion request was replaced.")

        claim_prune = meta(claim).get("annotations", {}).get(PRUNE)
        if intake == "git" and wanted:
            observed_prune = state.get("prune", claim_prune)
            if claim_prune not in {"true", "false"} or observed_prune not in {"true", "false"}:
                raise Conflict("The workspace has no verified prune-on-remove setting.")
            # The claim and the last active Git selection can sync separately.
            if claim_prune != observed_prune or (phase != "Active" and claim_prune != "true"):
                raise Conflict("The claim and retirement state do not authorize the same prune-on-remove action.")

        scope = {"intake": intake, "claim_uid": claim_uid if intake == "portal" else None}
        namespace = self.api("GET", self.ns_path)
        namespace_uid = state.get("namespaceUID", "")
        if namespace:
            self.owned(namespace, scope, namespace_uid)
            namespace_uid = meta(namespace)["uid"]
            if meta(namespace).get("deletionTimestamp") and phase != "Namespace":
                raise Conflict("The namespace began deleting before ordered retirement.")
        elif namespace_uid and phase != "Namespace":
            raise Conflict("The workspace disappeared before ordered retirement.")

        old_apps = json.loads(state.get("apps", "{}"))
        apps = {name: self.application(name, scope, old_apps.get(name)) for name in self.apps}
        found_apps = {name: meta(obj)["uid"] for name, obj in apps.items() if obj}
        workloads = json.loads(state.get("workloads", "{}"))
        slots = json.loads(state.get("relaySlots", "[]"))
        slots = sorted(set(slots) | set(self.scope["relaySlots"]))
        runtime = {}
        if namespace and (found_apps or workloads) and phase in {"Active", "Draining"}:
            runtime = self.observe_workloads(slots, workloads, apps)
            workloads.update({path: meta(obj)["uid"] for path, obj in runtime.items() if obj})

        # Bind each object as soon as it exists, including an aborted initial sync.
        new = {**state, "phase": phase, "claimUID": claim_uid, "namespaceUID": namespace_uid,
               "registryUID": registry_uid, "vaultDisposition": "PortalFinalizer" if intake == "portal" else "Retained",
               "apps": json.dumps({**old_apps, **found_apps}, sort_keys=True),
               "workloads": json.dumps(workloads, sort_keys=True), "relaySlots": json.dumps(slots)}
        if phase == "Active":
            if intake == "portal":
                prune = "true"
            elif desired is not None and self.owner in desired:
                prune = "true" if desired[self.owner] else "false"
            else:
                prune = state.get("prune", claim_prune)
            if prune not in {"true", "false"}:
                raise Conflict("The workspace has no verified prune-on-remove setting.")
            new["prune"] = prune
            if wanted:
                new.update(deletionRun=wanted[0], phase="Draining" if prune == "true" else "Retained")
        elif set(found_apps) - set(old_apps):
            if phase == "Namespace" and (not namespace or meta(namespace).get("deletionTimestamp")):
                raise Conflict("An Application appeared after namespace deletion began.")
            # A late provisioner write must be stopped and drained before any cascades.
            new["phase"] = "Draining"

        if new != state:
            self.save(status, new)
            return

        if intake == "git" and wanted:
            latest_claim = meta(self.api("GET", claim_path))
            if (latest_claim.get("uid"), latest_claim.get("resourceVersion")) != (
                    claim_uid, meta(claim)["resourceVersion"]):
                raise Conflict("The upstream claim changed during retirement.")

        actions = {
            "Draining": lambda: self.drain(namespace, scope, source, apps, runtime, old_apps, workloads),
            "Applications": lambda: self.delete_apps(apps),
            "RelayCleanup": lambda: self.cleanup_relay(status, state),
            "Namespace": lambda: self.delete_namespace(namespace),
        }
        following = advance(phase, actions)
        if following != phase:
            self.save(status, {**state, "phase": following, "lastCondition": ""})

    def owned(self, obj, scope, uid=None):
        ownership(obj, self.owner, scope["intake"], uid=uid, claim_name=self.claim_name,
                  claim_uid=scope["claim_uid"])

    def application(self, name, scope, uid):
        obj = self.api("GET", f"{self.argo_apps}/{name}")
        if obj:
            self.owned(obj, scope, uid)
            if obj.get("spec", {}).get("destination", {}).get("namespace") != self.namespace:
                raise Conflict("The Application destination changed.")
        return obj

    def observe_workloads(self, slots, retained, apps):
        observed = {}
        for path in self.workloads(slots):
            name = path.rsplit("/", 1)[1]
            app_name = self.namespace + "-gateway" if "/statefulsets/" in path else self.namespace
            if not apps[app_name] and path not in retained:
                continue
            obj = self.api("GET", path)
            if obj:
                service_account = obj.get("spec", {}).get("template", {}).get("spec", {}).get("serviceAccountName")
                if not meta(obj).get("uid") or meta(obj)["uid"] != retained.get(path, meta(obj)["uid"]) or service_account != name:
                    raise Conflict("A workload changed before retirement drain.")
            observed[path] = obj
        return observed

    def scale_down(self, path, workload):
        if not workload:
            return True
        if workload.get("spec", {}).get("replicas", 1) != 0:
            scale = self.api("GET", f"{path}/scale")
            if meta(scale).get("uid") != meta(workload)["uid"]:
                raise Conflict("A workload scale target changed.")
            merge(self.api, f"{path}/scale", scale, spec={"replicas": 0})
            return False
        return not workload.get("status", {}).get("replicas", 0)

    def runtime_inventory(self):
        # Served versions expose the same stored objects. Use beta when available.
        for version in SANDBOX_VERSIONS:
            api_path = f"/apis/agents.x-k8s.io/{version}"
            discovery = self.api("GET", api_path)
            if discovery is None:
                continue
            resources = discovery.get("resources")
            if not isinstance(resources, list):
                raise Conflict("Sandbox API discovery could not be read.")
            if not any(item.get("name") == "sandboxes" for item in resources):
                continue
            for item in self.items(f"{api_path}/namespaces/{self.namespace}/sandboxes"):
                spec = item.get("spec", {})
                template = spec.get("podTemplate", {})
                if (template.get("spec", {}).get("serviceAccountName") != self.namespace + "-gateway-sandbox"
                        or template.get("metadata", {}).get("labels", {}).get("openshell.ai/boundary-role") != "workload"):
                    raise Conflict("The workspace contains a Sandbox with foreign runtime ownership.")
                if version == "v1alpha1":
                    replicas = spec.get("replicas", 1)
                    if type(replicas) is not int or replicas != 0:
                        return False
                elif spec.get("operatingMode") != "Suspended":
                    return False
            break
        else:
            raise Conflict("The workspace has no served Sandbox API to verify drain.")
        return not any(self.items(f"{self.ns_path}/pods",
                                  {"labelSelector": "openshell.ai/boundary-role in (workload,supervisor)"}))

    def items(self, path, query=None):
        selector = dict(query or {})
        tokens = set()
        while True:
            suffix = "?" + urlencode(selector) if selector else ""
            page = self.api("GET", path + suffix)
            if not page or not isinstance(page.get("items"), list):
                raise Conflict("The workspace runtime inventory could not be read.")
            yield from page["items"]
            token = page.get("metadata", {}).get("continue")
            if not token:
                return
            if token in tokens or len(tokens) >= 100:
                raise Conflict("The workspace runtime inventory pagination is invalid.")
            tokens.add(token)
            selector["continue"] = token

    def stopped(self, namespace, scope, source, never_started):
        ns_cm = self.ns_path + "/configmaps/"
        path = ns_cm + "saw-workspace-desired"
        desired = self.api("GET", path)
        if not desired and never_started:
            return True
        self.owned(desired, scope)
        wanted = json.loads(desired["data"]["workspace.json"])
        if wanted["desiredState"] != "Stopped":
            wanted["desiredState"] = "Stopped"
            merge(self.api, path, desired, data={"workspace.json": json.dumps(wanted, sort_keys=True)})
            return False
        if never_started:
            return True
        status = self.api("GET", ns_cm + "saw-runtime-status")
        binding = self.api("GET", ns_cm + "saw-owner-subject")
        bound = (binding or {}).get("data") or {}
        namespace_uid = meta(namespace)["uid"]
        resolution = meta(binding).get("annotations", {}).get("saw.redhat.com/owner-resolution")
        subject = bound.get("subject")
        if (bound.get("namespaceUID") != namespace_uid or bound.get("issuer") != self.config["issuer"]
                or resolution not in {"resolved", "disabled", "unknown"}
                or not isinstance(subject, str) or not re.fullmatch(r"[A-Za-z0-9._:@/-]{1,255}", subject)):
            return False
        if scope["intake"] == "portal" and (subject, bound["issuer"]) != (
                source["ownerSubject"], source["ownerIssuer"]):
            raise Conflict("The runtime owner differs from the authoritative claim.")
        result = json.loads((status or {}).get("data", {}).get("status.json", "{}"))
        return (meta(status).get("labels", {}).get(RUNTIME_OWNER) == self.namespace
                and result.get("phase") == "Stopped" and result.get("stopAcknowledgement") == {
                    "namespaceUID": namespace_uid, "ownerSubject": subject, "ownerIssuer": bound["issuer"],
                    "desiredUID": meta(desired)["uid"], "desiredResourceVersion": meta(desired)["resourceVersion"],
                })

    def drain(self, namespace, scope, source, apps, runtime, captured_apps, captured_workloads):
        if namespace and meta(namespace).get("labels", {}).get(RETIRING) != "true":
            merge(self.api, self.ns_path, namespace, metadata={"labels": {RETIRING: "true"}})
            return False
        for name, app in apps.items():
            if not app:
                if name in captured_apps:
                    raise Conflict("An Application disappeared before drain.")
                continue
            if meta(app).get("deletionTimestamp"):
                raise Conflict("An Application began deleting before drain.")
            path = f"{self.argo_apps}/{name}"
            automated = app["spec"].get("syncPolicy", {}).get("automated")
            if automated is not None and automated.get("enabled", True):
                merge(self.api, path, app, spec={"syncPolicy": {"automated": {"enabled": False}}})
                return False
            operation_phase = app.get("status", {}).get("operationState", {}).get("phase")
            if app.get("operation") and operation_phase == "Running":
                merge(self.api, path, app, status={"operationState": {"phase": "Terminating"}})
                return False
            if app.get("operation") or operation_phase in {"Running", "Terminating"}:
                return False

        if not namespace or not (captured_apps or captured_workloads):
            return True
        if any(runtime.get(path) is None for path in captured_workloads):
            raise Conflict("A previously bound workload disappeared before drain.")
        reconciler, gateway = self.workloads([])
        never_started = reconciler not in captured_workloads or gateway not in captured_workloads
        if not self.stopped(namespace, scope, source, never_started) or not self.runtime_inventory():
            return False
        # The gateway must remain available until it has stopped its own workloads.
        return all(self.scale_down(path, obj) for path, obj in runtime.items())

    def cleanup_relay(self, status, state):
        dispositions = json.loads(state.get("relayDisposition", "{}"))
        for slot in json.loads(state["relaySlots"]):
            if slot not in dispositions:
                dispositions[slot] = (retire_relay(
                    self.api, self.config["keycloakNamespace"], self.config["issuer"],
                    self.owner, state["namespaceUID"], slot, self.config.get("keycloakCA") or None)
                    if state["namespaceUID"] else "NeverProvisioned")
                self.save(status, {**state, "relayDisposition": json.dumps(dispositions, sort_keys=True)})
                return False
        return True

    def delete_apps(self, apps):
        for name, app in apps.items():
            if app:
                if FOREGROUND not in meta(app).get("finalizers", []):
                    raise Conflict("An Application lost its foreground cascading finalizer.")
                if not meta(app).get("deletionTimestamp"):
                    delete(self.api, f"{self.argo_apps}/{name}", app)
                return False
        return True

    def delete_namespace(self, namespace):
        if not namespace:
            return True
        if not meta(namespace).get("deletionTimestamp"):
            delete(self.api, self.ns_path, namespace)
        return False


def main():
    try:
        config = json.loads(Path("/config/settings.json").read_text())
        owners = config["owners"]
        argo = config["argoNamespace"]
        token = (API / "token").read_text().strip()
        if not isinstance(owners, dict) or not isinstance(argo, str) or not argo or not token:
            raise ValueError
    except (OSError, TypeError, ValueError, KeyError):
        print("Retirement configuration unavailable; retrying on the next run.")
        return

    def api(method, path, body=None):
        return request("https://kubernetes.default.svc", method, path, token, body, str(API / "ca.crt"))

    try:
        desired_map = api("GET", f"/api/v1/namespaces/{argo}/configmaps/saw-upstream-git-desired")
        desired = json.loads(desired_map["data"]["owners.json"])
        if not isinstance(desired, dict) or any(type(value) is not bool for value in desired.values()):
            raise ValueError
    except (Conflict, OSError, TypeError, ValueError, KeyError):
        print("Git workspace inventory unavailable; Git retirement will retry on the next run.")
        desired = None

    for owner, scope in owners.items():
        try:
            if desired is None and scope["intake"] != "portal":
                continue
            workspace = Workspace(api, config, owner)
            workspace.run(desired)
        except Conflict as error:
            print(f"Workspace {owner}: {error}")
            try:
                Workspace(api, config, owner).note_blocked(str(error))
            except (Conflict, OSError, TypeError, ValueError, KeyError, AttributeError):
                pass
        except (OSError, TypeError, ValueError, KeyError, AttributeError):
            print(f"Workspace {owner}: retirement input or API is unavailable.")


if __name__ == "__main__":
    main()
