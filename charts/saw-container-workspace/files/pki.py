"""Publish the stock OpenShell PKI and a separate workspace operator identity."""
import base64
import hashlib
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
from tempfile import TemporaryDirectory

from bootstrap import Failure, api_client, openssl, public_key, read_issued_ca, retain


LABEL = "saw.redhat.com/gateway-pki"
ROOT_KEYS = {"ca.crt", "ca.key"}
LEAF_KEYS = {"ca.crt", "tls.crt", "tls.key"}
JWT_KEYS = {"signing.pem", "public.pem", "kid"}
STOCK_PATHS = {
    "ca.crt": "ca.crt", "ca.key": "ca.key",
    "server.crt": "server/tls.crt", "server.key": "server/tls.key",
    "peer.crt": "client/tls.crt", "peer.key": "client/tls.key",
    "signing.pem": "jwt/signing.pem", "public.pem": "jwt/public.pem", "kid": "jwt/kid",
}


def collect_stock(certgen):
    stock = {name: (certgen / file).read_bytes() for name, file in STOCK_PATHS.items()}
    stock["ca.crt"] = read_issued_ca(certgen / "ca.crt")
    return stock


def stock_leaf(stock, role):
    return {"ca.crt": stock["ca.crt"], "tls.crt": stock[role + ".crt"], "tls.key": stock[role + ".key"]}


def issue_operator(work, root, gateway):
    key = openssl("genpkey", "-algorithm", "EC", "-pkeyopt", "ec_paramgen_curve:P-256")
    request = openssl("req", "-new", "-key", "/dev/stdin", "-subj", f"/CN={gateway}-reconciler/OU=operator", stdin=key)
    (work / "ca.key").write_bytes(root["ca.key"])
    (work / "extensions").write_text(
        "basicConstraints=critical,CA:FALSE\n"
        "keyUsage=critical,digitalSignature\n"
        "extendedKeyUsage=critical,clientAuth\n"
        "subjectKeyIdentifier=hash\n"
        "authorityKeyIdentifier=keyid:always\n"
    )
    cert = openssl(
        "x509", "-req", "-CA", str(work / "ca.crt"), "-CAkey", str(work / "ca.key"),
        "-set_serial", "0x" + secrets.token_hex(16), "-days", "90", "-sha256",
        "-extfile", str(work / "extensions"), stdin=request,
    )
    return {"ca.crt": root["ca.crt"], "tls.crt": cert, "tls.key": key}


def validate_root(work, root):
    ca = work / "ca.crt"
    ca.write_bytes(root["ca.crt"])
    read_issued_ca(ca)
    if openssl("x509", "-noout", "-pubkey", stdin=root["ca.crt"]) != public_key(root["ca.key"]):
        raise Failure("The retained signing root has a mismatched private key.")
    openssl("verify", "-x509_strict", "-check_ss_sig", "-CAfile", str(ca), str(ca))
    if b"CA:TRUE" not in openssl("x509", "-noout", "-ext", "basicConstraints", stdin=root["ca.crt"]):
        raise Failure("The retained signing root is not a CA.")


def validate_leaf(work, root, gateway, role, leaf, sans=()):
    if leaf["ca.crt"] != root["ca.crt"]:
        raise Failure("A retained TLS identity has a different workspace CA.")
    subjects = {
        "server": "CN=openshell-server",
        "peer": "OU=openshell-user,CN=openshell-client",
        "reconciler": f"OU=operator,CN={gateway}-reconciler",
    }
    subject = openssl("x509", "-noout", "-subject", "-nameopt", "RFC2253", stdin=leaf["tls.crt"])
    if subject.decode().strip() != "subject=" + subjects[role]:
        raise Failure("A retained TLS identity has an unexpected subject.")
    if openssl("x509", "-noout", "-pubkey", stdin=leaf["tls.crt"]) != public_key(leaf["tls.key"]):
        raise Failure("A retained TLS identity has a mismatched private key.")
    if role == "reconciler":
        try:
            openssl("x509", "-noout", "-checkend", "0", stdin=leaf["tls.crt"])
        except subprocess.CalledProcessError:
            raise Failure("The operator certificate expired. Renew the operator Secret and restart the reconciler.") from None
        eku = openssl("x509", "-noout", "-ext", "extendedKeyUsage", stdin=leaf["tls.crt"])
        if eku.decode().splitlines()[-1].strip() != "TLS Web Client Authentication":
            raise Failure("The operator identity requires only client authentication usage.")
    purpose = "sslserver" if role == "server" else "sslclient"
    flags = ["verify", "-x509_strict", "-purpose", purpose, "-CAfile", str(work / "ca.crt")]
    cert = work / "leaf.crt"
    cert.write_bytes(leaf["tls.crt"])
    openssl(*flags, str(cert))
    for name in sans:
        openssl(*flags, "-verify_hostname", name, str(cert))


def validate_jwt(data):
    public_der = openssl("pkey", "-pubin", "-outform", "DER", stdin=data["public.pem"])
    derived_der = openssl("pkey", "-pubout", "-outform", "DER", stdin=data["signing.pem"])
    if derived_der != public_der or hashlib.sha256(public_der).hexdigest()[:32].encode() != data["kid"]:
        raise Failure("Retained OpenShell JWT key material is inconsistent.")


def project_jwt_public_identity(call, namespace, gateway, jwt):
    name = f"{gateway}-apf-jwt-public"
    resource = f"/api/v1/namespaces/{namespace}/configmaps"
    data = {key: jwt[key].decode("ascii") for key in ("kid", "public.pem")}
    existing = call("GET", f"{resource}/{name}")
    if existing is None:
        call("POST", resource, {
            "apiVersion": "v1", "kind": "ConfigMap", "immutable": True,
            "metadata": {"name": name, "namespace": namespace, "labels": {LABEL: gateway}},
            "data": data,
        })
        existing = call("GET", f"{resource}/{name}")
    meta = (existing or {}).get("metadata", {})
    if (not existing or existing.get("immutable") is not True or existing.get("data") != data
            or existing.get("binaryData") or meta.get("deletionTimestamp") or meta.get("ownerReferences")
            or meta.get("name") != name or meta.get("namespace") != namespace
            or meta.get("labels", {}).get(LABEL) != gateway):
        raise Failure("The APF public identity differs from the workspace's retained gateway JWT identity.")


def provision(call, namespace, gateway, certgen, dns, work, *, project_public_jwt=False):
    path = f"/api/v1/namespaces/{namespace}/secrets/{gateway}-"

    def keep(suffix, keys, generate, validate, *, secret_type="Opaque"):
        return retain(call, namespace, gateway, suffix, keys, generate, validate,
                      secret_type=secret_type, label=LABEL)

    def missing_stock():
        raise Failure("A stock OpenShell PKI Secret is missing after bootstrap. Restore it from the workspace backup.")

    def new_seed():
        if any(call("GET", path + suffix) is not None for suffix in
               ("ca-signing", "public-ca", "jwt", "server-tls", "peer-tls", "reconciler-tls")):
            raise Failure("Retained workspace PKI would conflict with a new OpenShell seed.")
        return collect_stock(certgen)

    def validate_seed(data):
        validate_root(work, data)
        validate_leaf(work, data, gateway, "server", stock_leaf(data, "server"), dns)
        validate_leaf(work, data, gateway, "peer", stock_leaf(data, "peer"))
        validate_jwt(data)

    if call("GET", path + "pki-seed") is not None or call("GET", path + "ca-signing") is None:
        stock, seed_meta = keep("pki-seed", STOCK_PATHS, new_seed, validate_seed)
    else:
        stock, seed_meta = None, None

    root, _ = keep("ca-signing", ROOT_KEYS,
                   (lambda: {key: stock[key] for key in ROOT_KEYS}) if stock else missing_stock,
                   lambda data: validate_root(work, data))
    if stock and any(stock[key] != root[key] for key in ROOT_KEYS):
        raise Failure("The OpenShell seed and retained signing root differ.")
    public = call("GET", path + "public-ca")
    if public is not None and public.get("data") != {"ca.crt": base64.b64encode(root["ca.crt"]).decode()}:
        raise Failure("The retained public trust differs from the workspace signing root.")

    for role in ("server", "peer"):
        sans = dns if role == "server" else ()
        candidate = stock_leaf(stock, role) if stock else None
        leaf, _ = keep(role + "-tls", LEAF_KEYS, (lambda: candidate) if stock else missing_stock,
                       lambda leaf: validate_leaf(work, root, gateway, role, leaf, sans), secret_type="kubernetes.io/tls")
        if candidate and leaf != candidate:
            raise Failure("The retained TLS identity differs from the OpenShell seed.")
    stock_jwt = {key: stock[key] for key in JWT_KEYS} if stock else None
    jwt, _ = keep("jwt", JWT_KEYS, (lambda: stock_jwt) if stock else missing_stock, validate_jwt)
    if stock_jwt and jwt != stock_jwt:
        raise Failure("The retained JWT identity differs from the OpenShell seed.")
    if project_public_jwt:
        project_jwt_public_identity(call, namespace, gateway, jwt)
    keep("reconciler-tls", LEAF_KEYS, lambda: issue_operator(work, root, gateway),
         lambda leaf: validate_leaf(work, root, gateway, "reconciler", leaf), secret_type="kubernetes.io/tls")
    if seed_meta is not None:
        call("DELETE", path + "pki-seed", {
            "apiVersion": "v1", "kind": "DeleteOptions",
            "preconditions": {"uid": seed_meta["uid"], "resourceVersion": seed_meta["resourceVersion"]},
        })


def main():
    try:
        namespace, gateway, *dns = sys.argv[1:]
        if (not dns or any(not re.fullmatch(r"[a-z0-9](?:[-a-z0-9]*[a-z0-9])?", name)
                           for name in (namespace, gateway))
                or any(not re.fullmatch(r"[a-z0-9](?:[-a-z0-9.]*[a-z0-9])?", name) for name in dns)):
            raise Failure("Invalid workspace PKI names.")
        os.umask(0o077)
        with TemporaryDirectory(prefix="signing-", dir="/pki") as work:
            provision(api_client(), namespace, gateway, Path("/pki/certgen"), dns, Path(work),
                      project_public_jwt=os.environ.get("SAW_PROJECT_APF_PUBLIC_JWT") == "true")
        return 0
    except Failure as error:
        print(error, file=sys.stderr)
    except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError):
        print("Workspace PKI could not validate or issue a TLS identity.", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
