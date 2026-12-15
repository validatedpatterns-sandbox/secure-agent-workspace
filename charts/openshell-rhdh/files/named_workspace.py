"""Kubernetes identity and object publication for named Developer Hub workspaces."""

import json


class NamedWorkspaceError(ValueError):
    """The site's named workspace object contract could not be applied."""


CLAIM_NAME_ANNOTATION = "saw.redhat.com/workspace-claim"
CLAIM_UID_ANNOTATION = "saw.redhat.com/workspace-claim-uid"


def named_apps(user):
    base = "saw-" + user
    return [base, base + "-gateway", base + "-bom"]


def named_labels(user):
    return {"openshell.pattern/owner": user, "saw.redhat.com/workspace-backend": "upstream",
            "saw.redhat.com/workspace-intake": "portal"}


def same_named_owner(obj, user, claim_uid=None):
    meta = obj["metadata"]
    labels = meta.get("labels", {})
    annotations = meta.get("annotations", {})
    return (not meta.get("deletionTimestamp") and
            all(labels.get(key) == value for key, value in named_labels(user).items()) and
            (claim_uid is None or (annotations.get(CLAIM_UID_ANNOTATION) == claim_uid and
                                   annotations.get(CLAIM_NAME_ANNOTATION) == f"saw-claim-{user}")))


def named_desired(entry):
    return {"schemaVersion": 1, "desiredState": entry["desiredState"], "profile": entry["profiles"][0],
            "restartGeneration": entry.get("restartGeneration", 0), "modelInputs": entry.get("modelInputs", {})}


def named_put(k8s, collection, resource, user, claim_uid, check_current):
    """Read ownership and the registry version before a conditional write."""
    meta = resource["metadata"]
    meta.setdefault("labels", {}).update(named_labels(user))
    meta.setdefault("annotations", {}).update({CLAIM_NAME_ANNOTATION: f"saw-claim-{user}",
                                               CLAIM_UID_ANNOTATION: claim_uid})
    path = f"{collection}/{meta['name']}"
    current = k8s.call("GET", path, ok404=True)
    if current is None:
        if check_current():
            return k8s.call("POST", collection, resource)
        return None
    if not same_named_owner(current, user, claim_uid):
        raise NamedWorkspaceError("Workspace resource ownership is inconsistent.")
    if resource["kind"] == "Namespace":
        return current
    fields = ("data", "spec", "roleRef", "subjects")
    if all(current.get(field) == resource.get(field) for field in fields):
        return current
    if not check_current():
        return None
    current_meta = current["metadata"]
    resource["metadata"] = {**current_meta, **meta,
        "labels": {**current_meta["labels"], **meta["labels"]},
        "annotations": {**current_meta["annotations"], **meta["annotations"]}}
    if "operation" in current:
        resource["operation"] = current["operation"]
    return k8s.call("PUT", path, resource)


def provision(k8s, argo_ns, user, claim_uid, entry, resources, check_current):
    """Apply the approved Kubernetes objects while the portal marker stays current."""
    workspace = f"saw-{user}"
    collections = {
        "Namespace": "/api/v1/namespaces",
        "NetworkPolicy": f"/apis/networking.k8s.io/v1/namespaces/{workspace}/networkpolicies",
        "ConfigMap": f"/api/v1/namespaces/{workspace}/configmaps",
        "Application": f"/apis/argoproj.io/v1alpha1/namespaces/{argo_ns}/applications",
        "RoleBinding": f"/apis/rbac.authorization.k8s.io/v1/namespaces/{workspace}/rolebindings",
    }
    for resource in resources:
        kind, meta = resource["kind"], resource["metadata"]
        if kind == "ConfigMap" and meta["name"] == f"saw-claim-{user}":
            # Older portal contracts included a static claim. The live claim is bound to the registry.
            continue
        if kind == "Namespace" and meta["name"] != workspace:
            raise NamedWorkspaceError("The named workspace namespace differs from the approval.")
        if kind in ("Application", "NetworkPolicy", "ConfigMap", "RoleBinding"):
            target_ns = argo_ns if kind == "Application" else workspace
            if meta.get("namespace") != target_ns:
                raise NamedWorkspaceError("The named workspace destination differs from the approval.")
        if kind == "ConfigMap":
            if meta["name"] != "saw-workspace-desired":
                raise NamedWorkspaceError("The named workspace contract has an unexpected ConfigMap.")
            resource["data"]["workspace.json"] = json.dumps(named_desired(entry), sort_keys=True, separators=(",", ":"))
        if not named_put(k8s, collections[kind], resource, user, claim_uid, check_current):
            return
