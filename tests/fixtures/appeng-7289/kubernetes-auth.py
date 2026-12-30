"""Send a real dry-run request with a short-lived, unprivileged test identity.

The Keycloak peer and Kubernetes ServiceAccount are separate identities.
This fixture tests only the Kubernetes API and records the authenticated
ServiceAccount principal. It never exports the bearer token.
"""

import argparse
import base64
import http.client
import json
from pathlib import Path
import re
import socket
import ssl
import subprocess
from urllib.parse import urlsplit


NAMESPACE = "saw-a7289-fixtures"
ACCOUNT = "a7289-peer"


def operation(backend, name, uid):
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,62}", name) or not re.fullmatch(
            r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}", uid):
        raise ValueError("Use the observed disposable resource name and UID")
    if backend == "container":
        return "DELETE", f"/api/v1/namespaces/saw-a7289-c/pods/{name}?dryRun=All", {
            "apiVersion": "v1", "kind": "DeleteOptions", "preconditions": {"uid": uid}, "dryRun": ["All"],
        }
    if backend == "vm" and name == "a7289-v":
        return "PUT", "/apis/subresources.kubevirt.io/v1/namespaces/saw-a7289-v/virtualmachines/a7289-v/restart?dryRun=All", {
            "dryRun": ["All"],
        }
    raise ValueError("Use only the named disposable VM")


class VerifiedApi(http.client.HTTPSConnection):
    def __init__(self, address, hostname, port, context):
        super().__init__(hostname, port, timeout=8, context=context)
        self.test_address = address

    def connect(self):
        transport = socket.create_connection((self.test_address, self.port), self.timeout)
        try:
            self.sock = self._context.wrap_socket(transport, server_hostname=self.host)
        except BaseException:
            transport.close()
            raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--context", required=True)
    parser.add_argument("--target", type=Path, required=True)
    args = parser.parse_args()

    def oc(arguments, body=None):
        result = subprocess.run(["oc", "--context", args.context, "--request-timeout=15s", *arguments],
                                input=json.dumps(body) if body is not None else None,
                                text=True, capture_output=True, timeout=30)
        if result.returncode:
            raise RuntimeError(f"oc {arguments[0]} failed with exit {result.returncode}")
        return json.loads(result.stdout) if result.stdout.strip() else None

    target = json.loads(args.target.read_text())
    case_id = target["case_id"]
    match = re.fullmatch(r"A7289-[a-f0-9]{12}-(container|vm)-P2-AUTH", case_id)
    if not match:
        raise ValueError("Use the authorization case ID")
    method, path, body = operation(match[1], target["target_name"], target["target_uid"])
    namespace = oc(["get", "namespace", NAMESPACE, "-o", "json"])
    labels = namespace["metadata"]["labels"]
    if labels.get("saw.redhat.com/test-suite") != "appeng-7289" or labels.get("saw.redhat.com/test-run") != case_id.split("-")[1]:
        raise ValueError("Disposable namespace ownership differs")
    target_namespace = "saw-a7289-v" if match[1] == "vm" else "saw-a7289-c"
    target_kind = "virtualmachine" if match[1] == "vm" else "pod"
    current = oc(["get", target_kind, target["target_name"], "-n", target_namespace, "-o", "json"])
    if current["metadata"]["uid"] != target["target_uid"] or current["metadata"].get("deletionTimestamp"):
        raise ValueError("The disposable restart target changed")
    account = oc(["get", "serviceaccount", ACCOUNT, "-n", NAMESPACE, "--ignore-not-found", "-o", "json"])
    if account is None:
        account = oc(["create", "-f", "-", "-o", "json"], {
            "apiVersion": "v1", "kind": "ServiceAccount", "automountServiceAccountToken": False,
            "metadata": {"name": ACCOUNT, "namespace": NAMESPACE, "labels": {
                "saw.redhat.com/test-suite": "appeng-7289",
            }},
        })
    if account["metadata"].get("labels", {}).get("saw.redhat.com/test-suite") != "appeng-7289":
        raise ValueError("The test ServiceAccount ownership differs")
    token = oc(["create", "--raw", f"/api/v1/namespaces/{NAMESPACE}/serviceaccounts/{ACCOUNT}/token", "-f", "-"], {
        "apiVersion": "authentication.k8s.io/v1", "kind": "TokenRequest", "spec": {"expirationSeconds": 600},
    })["status"]["token"]
    cluster = oc(["config", "view", "--minify", "-o", "json"])["clusters"][0]["cluster"]
    if cluster.get("insecure-skip-tls-verify", False) is not False:
        raise ValueError("Use a certificate-verified API configuration")
    endpoint = urlsplit(cluster["server"])
    if endpoint.scheme != "https":
        raise ValueError("The API endpoint must use HTTPS")
    if cluster.get("certificate-authority-data"):
        # The normal config view redacts embedded CA data. Select only this
        # public field from the raw view. Do not read raw user credentials.
        result = subprocess.run(["oc", "--context", args.context, "config", "view", "--minify", "--raw",
                                 "-o", "jsonpath={.clusters[0].cluster.certificate-authority-data}"],
                                text=True, capture_output=True, check=True, timeout=15)
        ca = base64.b64decode(result.stdout, validate=True).decode()
        if "PRIVATE KEY" in ca:
            raise ValueError("Use public API trust anchors only")
        context = ssl.create_default_context(cadata=ca)
    else:
        context = ssl.create_default_context(cafile=cluster.get("certificate-authority"))
    hostname = cluster.get("tls-server-name") or endpoint.hostname

    def send(verb, request_path, value):
        connection = VerifiedApi(endpoint.hostname, hostname, endpoint.port or 443, context)
        try:
            connection.request(verb, request_path, json.dumps(value).encode(), {
                "Authorization": "Bearer " + token, "Content-Type": "application/json",
            })
            response = connection.getresponse()
            raw = response.read(32769)
            if len(raw) > 32768:
                raise RuntimeError("The API reply exceeded the evidence budget")
            return response.status, json.loads(raw) if raw else {}
        finally:
            connection.close()

    identity_status, identity = send("POST", "/apis/authentication.k8s.io/v1/selfsubjectreviews", {
        "apiVersion": "authentication.k8s.io/v1", "kind": "SelfSubjectReview",
    })
    principal = identity.get("status", {}).get("userInfo", {}).get("username")
    expected = f"system:serviceaccount:{NAMESPACE}:{ACCOUNT}"
    if identity_status not in (200, 201) or principal != expected:
        raise RuntimeError("The test principal was not authenticated")
    status, result = send(method, path, body)
    reason = result.get("reason")
    if reason is not None and not re.fullmatch(r"[A-Za-z]{1,64}", reason):
        raise RuntimeError("Unexpected API status reason")
    print(json.dumps({"case_id": case_id, "principal": principal, "identity_source": "Kubernetes TokenRequest",
                      "identity_verified": True, "keycloak_identity": False, "tls_verified": True,
                      "method": method, "path": path, "dry_run": True, "target_uid": target["target_uid"],
                      "status": status, "reason": reason, "expected": "Forbidden"}))
    return 0 if status == 403 and reason == "Forbidden" else 2


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, ValueError, KeyError, RuntimeError, subprocess.SubprocessError, http.client.HTTPException) as error:
        # HTTP bodies and subprocess input can contain credentials.
        raise SystemExit(f"Authorization probe failed ({type(error).__name__})") from None
