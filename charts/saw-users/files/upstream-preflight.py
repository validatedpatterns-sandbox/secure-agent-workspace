"""Block an Argo sync before a legacy workspace can leave projection."""

import json
import os
from pathlib import Path
import ssl
import urllib.error
import urllib.parse
import urllib.request


def verify(read, owner, mode, argo, portal):
    ns = "saw-" + owner
    apps = f"/apis/argoproj.io/v1alpha1/namespaces/{argo}/applications"
    claim = read(f"/api/v1/namespaces/{argo}/configmaps/saw-claim-{owner}")
    expected = {"owner": owner, "mode": mode, "intake": "git", "backend": "upstream"}
    retirement = read(f"/api/v1/namespaces/{argo}/configmaps/saw-retirement-{owner}")
    if (retirement or {}).get("data", {}).get("phase", "Active") != "Active":
        return False
    existing = read("/api/v1/namespaces/" + ns)
    registry = read(f"/api/v1/namespaces/{portal}/configmaps/saw-ws-{owner}")
    if registry or (claim and (claim.get("data") != expected or not claim.get("immutable"))):
        return False

    def compatible(obj):
        meta = obj["metadata"]
        labels = meta.get("labels", {})
        return (claim and not meta.get("deletionTimestamp") and labels.get("openshell.pattern/owner") == owner
                and labels.get("saw.redhat.com/workspace-backend") == "upstream"
                and labels.get("saw.redhat.com/workspace-intake") == "git")

    if existing and not compatible(existing):
        return False
    names = {ns, ns + "-gateway", ns + "-bom"}
    if any(obj and not compatible(obj) for obj in (read(apps + "/" + name) for name in names)):
        return False
    labelled = read(apps + "?" + urllib.parse.urlencode({"labelSelector": f"openshell.pattern/owner={owner}"}))
    return all(obj["metadata"]["name"] in names and compatible(obj) for obj in labelled["items"])


def main():
    directory = Path("/var/run/secrets/kubernetes.io/serviceaccount")
    token = (directory / "token").read_text().strip()
    tls = ssl.create_default_context(cafile=directory / "ca.crt")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), urllib.request.HTTPSHandler(context=tls))

    def read(path):
        request = urllib.request.Request("https://kubernetes.default.svc" + path,
                                         headers={"Authorization": f"Bearer {token}"})
        try:
            with opener.open(request, timeout=10) as response:
                return json.load(response)
        except urllib.error.HTTPError as error:
            if error.code == 404:
                return None
            raise

    owners = json.loads(os.environ["OWNERS"])
    for owner, mode in owners.items():
        try:
            ready = verify(read, owner, mode, os.environ["ARGO_NAMESPACE"], os.environ["PORTAL_NAMESPACE"])
        except (OSError, KeyError, ValueError, TypeError):
            raise SystemExit("Could not verify the current workspace owners.") from None
        if not ready:
            raise SystemExit(f"Workspace saw-{owner} is already owned or terminating. Keep its existing backend.")


if __name__ == "__main__":
    main()
