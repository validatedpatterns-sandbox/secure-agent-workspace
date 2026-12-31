"""Publish the shared OpenShell chart manifests for one authenticated portal workspace."""

from hashlib import sha256
import json
from pathlib import Path
import re


OWNER_TEMPLATE = "sawprototypeowner"
REGISTRY_UID = "saw.redhat.com/workspace-registry-uid"
TEMPLATES = Path("/etc/saw-workspace-templates")


class WorkspaceError(ValueError):
    pass


def apf_template_name(mode, profile, owner):
    return f"{mode}.{profile}.{owner}.apf.json"


def template(mode, profile, files=None, *, apf_owner=None):
    if mode not in ("container", "kata") or not isinstance(profile, str) or not re.fullmatch(r"[a-z0-9][a-z0-9-]*", profile):
        raise WorkspaceError("Select a configured OpenShell workspace profile.")
    name = apf_template_name(mode, profile, apf_owner) if apf_owner else f"{mode}-{profile}.json"
    try:
        blueprint = json.loads(files[name] if files is not None else (TEMPLATES / name).read_text())
    except (KeyError, FileNotFoundError):
        raise WorkspaceError("Select a configured OpenShell workspace profile.") from None
    if blueprint.get("owner") != apf_owner:
        raise WorkspaceError("The workspace template does not match the approved APF owner.")
    return blueprint


def confidential_template(user, files=None):
    if not re.fullmatch(r"[a-z0-9]([-a-z0-9]{0,17}[a-z0-9])?", user):
        raise WorkspaceError("Invalid confidential workspace owner.")
    name = f"confidential-{user}.json"
    try:
        blueprint = json.loads(files[name] if files is not None else (TEMPLATES / name).read_text())
    except (KeyError, FileNotFoundError):
        raise WorkspaceError("This owner has no site-authorized confidential enrollment.") from None
    if blueprint.get("confidential") is not True or blueprint.get("owner") != user:
        raise WorkspaceError("Confidential enrollment belongs to a different owner.")
    return blueprint


def names(user):
    workspace = f"saw-{user}"
    return (workspace, workspace + "-gateway", workspace + "-bom")


def companion_values(blueprint):
    return next(source["helm"]["valuesObject"]
                for doc in blueprint["resources"] if doc["kind"] == "Application"
                for source in doc["spec"].get("sources", ())
                if source["path"] == "charts/saw-container-workspace")


def desired(entry):
    return {"schemaVersion": 1, "desiredState": entry["desiredState"], "profile": entry["profiles"][0],
            "restartGeneration": entry.get("restartGeneration", 0), "modelInputs": entry.get("modelInputs", {})}


def owned(obj, user, uid, allow_deleting=False):
    meta = obj["metadata"]
    labels = meta.get("labels", {})
    return ((allow_deleting or not meta.get("deletionTimestamp")) and
            labels.get("saw.redhat.com/workspace-intake") == "portal" and
            labels.get("saw.redhat.com/workspace-backend") == "upstream" and
            labels.get("openshell.pattern/owner") == user and
            meta.get("annotations", {}).get(REGISTRY_UID) == uid)


def resources(blueprint, user, uid, subject, desired):
    if blueprint.get("confidential"):
        reserved = not any(blueprint.get(field) for field in ("namespaceUID", "registryUID", "ownerSubject"))
        if reserved and {obj["kind"] for obj in blueprint["resources"]} != {"Namespace", "NetworkPolicy"}:
            raise WorkspaceError("Pending enrollment can only reserve a namespace and deny network access.")
        if blueprint["owner"] != user or (not reserved and (not blueprint.get("namespaceUID")
                or blueprint.get("registryUID") != uid or blueprint.get("ownerSubject") != subject)):
            raise WorkspaceError("Confidential approval does not match the registry incarnation.")
        docs = json.loads(json.dumps(blueprint["resources"]))
        for obj in docs:
            obj["metadata"].setdefault("annotations", {})[REGISTRY_UID] = uid
            if obj["kind"] == "ConfigMap":
                obj["data"]["workspace.json"] = json.dumps(desired, separators=(",", ":"), sort_keys=True)
        return docs

    substitutions = {} if blueprint.get("owner") else {OWNER_TEMPLATE: user}
    for slot in blueprint["slots"] if substitutions else ():
        def relay_id(owner):
            return sha256(f"saw-{owner}/{slot}".encode()).hexdigest()[:16]
        substitutions[relay_id(OWNER_TEMPLATE)] = relay_id(user)
    rendered = json.dumps(blueprint["resources"])
    if substitutions:
        tokens = re.compile("|".join(map(re.escape, substitutions)))
        rendered = tokens.sub(lambda match: substitutions[match.group()], rendered)
    docs = json.loads(rendered)
    for obj in docs:
        obj["metadata"].setdefault("annotations", {})[REGISTRY_UID] = uid
        if obj["kind"] == "ConfigMap":
            obj["data"]["workspace.json"] = json.dumps(desired, separators=(",", ":"), sort_keys=True)
        if obj["kind"] == "Application":
            for source in obj["spec"].get("sources", ()):
                if source["path"] == "charts/saw-container-workspace":
                    source["helm"]["valuesObject"]["ownerResolver"]["expectedSubject"] = subject
    return docs


def stop_confidential(k8s, user, uid, still_current):
    path = f"/api/v1/namespaces/saw-{user}/configmaps/saw-workspace-desired"
    current = k8s.call("GET", path, ok404=True)
    if not current:
        return
    if not owned(current, user, uid) or current["metadata"]["labels"].get("saw.redhat.com/workspace-confidential") != "true":
        raise WorkspaceError("Cannot stop another workspace incarnation.")
    request = json.loads(current["data"]["workspace.json"])
    if request.get("desiredState") != "Stopped" and still_current():
        request["desiredState"] = "Stopped"
        current["data"]["workspace.json"] = json.dumps(request, sort_keys=True)
        k8s.call("PUT", path, current)


def publish(k8s, argo, user, uid, docs, still_current):
    workspace = f"saw-{user}"
    collections = {
        "Namespace": "/api/v1/namespaces",
        "NetworkPolicy": f"/apis/networking.k8s.io/v1/namespaces/{workspace}/networkpolicies",
        "ConfigMap": f"/api/v1/namespaces/{workspace}/configmaps",
        "Application": f"/apis/argoproj.io/v1alpha1/namespaces/{argo}/applications",
    }
    for doc in docs:
        kind = doc["kind"]
        collection = collections[kind]
        path = f"{collection}/{doc['metadata']['name']}"
        current = k8s.call("GET", path, ok404=True)
        confidential_label = "saw.redhat.com/workspace-confidential"
        if current and (not owned(current, user, uid) or
                current["metadata"].get("labels", {}).get(confidential_label) !=
                doc["metadata"].get("labels", {}).get(confidential_label)):
            raise WorkspaceError("A workspace resource already belongs to another workspace.")
        if not still_current():
            raise WorkspaceError("The portal registry changed before publishing the workspace.")
        if current is None:
            k8s.call("POST", collection, doc)
        elif kind == "ConfigMap" and current["data"] != doc["data"]:
            current["data"] = doc["data"]
            k8s.call("PUT", path, current)


def delete(k8s, path, obj, user, uid):
    if not owned(obj, user, uid, allow_deleting=True):
        raise WorkspaceError("A workspace resource belongs to another workspace and was left in place.")
    if not obj["metadata"].get("deletionTimestamp"):
        k8s.call("DELETE", path, {"apiVersion": "v1", "kind": "DeleteOptions",
                                 "preconditions": {"uid": obj["metadata"]["uid"]}}, ok404=True)
