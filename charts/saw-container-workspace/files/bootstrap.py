"""Publish the CA-only trust bundle and initialize the workspace KEK."""
import base64
import json
from pathlib import Path
import re
import secrets
import ssl
import subprocess
import sys
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, HTTPSHandler, Request, build_opener


API = Path("/var/run/secrets/kubernetes.io/serviceaccount")
MAX_RESPONSE = 1024 * 1024
LABEL = "saw.redhat.com/gateway-bootstrap"


class Failure(Exception):
    pass


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, message, headers, url):
        return None


def api_client():
    context = ssl.create_default_context(cafile=str(API / "ca.crt"))
    opener = build_opener(NoRedirect(), HTTPSHandler(context=context))

    def call(method, path, body=None):
        token = (API / "token").read_text().strip()
        request = Request(
            "https://kubernetes.default.svc" + path,
            data=json.dumps(body).encode() if body is not None else None,
            headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"},
            method=method,
        )
        try:
            with opener.open(request, timeout=15) as response:
                raw = response.read(MAX_RESPONSE + 1)
        except HTTPError as error:
            error.close()
            if (method, error.code) in {("GET", 404), ("POST", 409), ("DELETE", 404)}:
                return None
            raise Failure("Kubernetes rejected a bootstrap request.") from None
        if len(raw) > MAX_RESPONSE:
            raise Failure("Bootstrap API response exceeds the size bound.")
        return json.loads(raw)

    return call


def openssl(*args, stdin=None):
    return subprocess.run(["openssl", *args], input=stdin, capture_output=True, check=True, timeout=15).stdout


def public_key(signing):
    return openssl("pkey", "-pubout", stdin=signing)


def read_issued_ca(path):
    pem = path.read_text().strip() + "\n"
    if not re.fullmatch(r"-----BEGIN CERTIFICATE-----\n[A-Za-z0-9+/=\n]+-----END CERTIFICATE-----\n", pem):
        raise Failure("The issued CA projection must contain a single public certificate.")
    ssl.create_default_context(cadata=pem)
    return pem.encode()


def retain(call, namespace, gateway, suffix, keys, generate, validate, *, secret_type="Opaque", label=LABEL):
    path = f"/api/v1/namespaces/{namespace}/secrets"
    name = f"{gateway}-{suffix}"
    existing = call("GET", f"{path}/{name}")
    if existing is None:
        generated = generate()
        validate(generated)
        call("POST", path, {
            "apiVersion": "v1", "kind": "Secret", "type": secret_type, "immutable": True,
            "metadata": {"name": name, "namespace": namespace, "labels": {label: gateway}},
            "data": {key: base64.b64encode(value).decode() for key, value in generated.items()},
        })
        existing = call("GET", f"{path}/{name}")
    meta = (existing or {}).get("metadata", {})
    if (not existing or existing.get("type") != secret_type or existing.get("immutable") is not True
            or meta.get("deletionTimestamp") or meta.get("ownerReferences")
            or meta.get("labels", {}).get(label) != gateway
            or meta.get("name") != name or meta.get("namespace") != namespace):
        raise Failure("The existing workspace bootstrap Secret is unmanaged, mutable or absent.")
    data = existing.get("data", {})
    if set(data) != set(keys):
        raise Failure("The retained workspace bootstrap Secret has unexpected keys.")
    decoded = {key: base64.b64decode(value, validate=True) for key, value in data.items()}
    validate(decoded)
    return decoded, meta


def bootstrap(call, namespace, gateway, ca):
    def validate_ca(data):
        if data["ca.crt"] != ca:
            raise Failure("Workspace CA changed. Use the approved CA rollover procedure.")

    def validate_kek(data):
        if len(base64.b64decode(data["key-encryption-key"], validate=True)) != 32:
            raise Failure("Retained credential-storage key has the wrong length.")

    retain(call, namespace, gateway, "public-ca", {"ca.crt"}, lambda: {"ca.crt": ca}, validate_ca)
    retain(call, namespace, gateway, "kek", {"key-encryption-key"},
           lambda: {"key-encryption-key": base64.b64encode(secrets.token_bytes(32))}, validate_kek)


def main():
    try:
        namespace, gateway = sys.argv[1:]
        if any(not re.fullmatch(r"[a-z0-9](?:[-a-z0-9]*[a-z0-9])?", name) for name in (namespace, gateway)):
            raise Failure("Invalid workspace bootstrap identity.")
        bootstrap(api_client(), namespace, gateway, read_issued_ca(Path("/ca/ca.crt")))
        return 0
    except Failure as error:
        print(error, file=sys.stderr)
    except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError):
        print("Workspace bootstrap could not validate its inputs.", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
