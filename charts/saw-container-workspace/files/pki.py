"""Issue only the workspace operator identity. Stock certgen owns peer, server and JWT keys."""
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


def operator_root(gateway):
    key = openssl("genpkey", "-algorithm", "EC", "-pkeyopt", "ec_paramgen_curve:P-256")
    cert = openssl(
        "req", "-new", "-x509", "-sha256", "-days", "3650", "-key", "/dev/stdin",
        "-subj", f"/CN={gateway}-operator-ca",
        "-addext", "basicConstraints=critical,CA:TRUE,pathlen:0",
        "-addext", "keyUsage=critical,keyCertSign,cRLSign",
        "-addext", "extendedKeyUsage=critical,clientAuth",
        "-addext", "subjectKeyIdentifier=hash", stdin=key,
    )
    return {"ca.crt": cert, "ca.key": key}


def issue_operator(work, root, gateway, server_ca):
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
        "x509", "-req", "-CA", str(work / "operator-ca.crt"), "-CAkey", str(work / "ca.key"),
        "-set_serial", "0x" + secrets.token_hex(16), "-days", "90", "-sha256",
        "-extfile", str(work / "extensions"), stdin=request,
    )
    # The reconciler verifies the server against stock trust, never the operator issuer.
    return {"ca.crt": server_ca, "tls.crt": cert, "tls.key": key}


def validate_root(work, root, gateway):
    ca = work / "operator-ca.crt"
    ca.write_bytes(root["ca.crt"])
    read_issued_ca(ca)
    subject = openssl("x509", "-noout", "-subject", "-nameopt", "RFC2253", stdin=root["ca.crt"])
    if subject.decode().strip() != f"subject=CN={gateway}-operator-ca":
        raise Failure("Unexpected operator signing root.")
    if openssl("x509", "-noout", "-pubkey", stdin=root["ca.crt"]) != public_key(root["ca.key"]):
        raise Failure("The retained signing root has a mismatched private key.")
    openssl("verify", "-x509_strict", "-check_ss_sig", "-CAfile", str(ca), str(ca))
    if b"CA:TRUE" not in openssl("x509", "-noout", "-ext", "basicConstraints", stdin=root["ca.crt"]):
        raise Failure("The retained signing root is not a CA.")


def validate_leaf(work, server_ca, gateway, role, leaf, sans=()):
    if leaf["ca.crt"] != server_ca:
        raise Failure("A retained TLS identity has a different workspace CA.")
    subjects = {
        "server": "CN=openshell-server",
        "peer": "OU=openshell-user,CN=openshell-client",
        "reconciler": f"OU=operator,CN={gateway}-reconciler",
    }
    subject = openssl("x509", "-noout", "-subject", "-nameopt", "RFC2253", stdin=leaf["tls.crt"])
    if subject.decode().strip() != "subject=" + subjects[role]:
        raise Failure("A retained TLS identity has an unexpected subject.")
    if role == "reconciler":
        if openssl("x509", "-noout", "-pubkey", stdin=leaf["tls.crt"]) != public_key(leaf["tls.key"]):
            raise Failure("A retained TLS identity has a mismatched private key.")
        try:
            openssl("x509", "-noout", "-checkend", "0", stdin=leaf["tls.crt"])
        except subprocess.CalledProcessError:
            raise Failure("The operator certificate expired. Renew the operator Secret and restart the reconciler.") from None
        eku = openssl("x509", "-noout", "-ext", "extendedKeyUsage", stdin=leaf["tls.crt"])
        if eku.decode().splitlines()[-1].strip() != "TLS Web Client Authentication":
            raise Failure("The operator identity requires only client authentication usage.")
    purpose = "sslserver" if role == "server" else "sslclient"
    issuer = work / ("operator-ca.crt" if role == "reconciler" else "ca.crt")
    flags = ["verify", "-x509_strict", "-purpose", purpose, "-CAfile", str(issuer)]
    cert = work / "leaf.crt"
    cert.write_bytes(leaf["tls.crt"])
    openssl(*flags, str(cert))
    for name in sans:
        openssl(*flags, "-verify_hostname", name, str(cert))


def validate_jwt(data):
    public_der = openssl("pkey", "-pubin", "-outform", "DER", stdin=data["public.pem"])
    if hashlib.sha256(public_der).hexdigest()[:32].encode() != data["kid"]:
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


def provision(call, namespace, gateway, stock, dns, work, *, project_public_jwt=False):
    path = f"/api/v1/namespaces/{namespace}/secrets/{gateway}-"
    server_ca = read_issued_ca(stock / "ca.crt")
    (work / "ca.crt").write_bytes(server_ca)
    for role, ca, sans in (("server", server_ca, dns), ("peer", read_issued_ca(stock / "peer-ca.crt"), ())):
        validate_leaf(work, server_ca, gateway, role,
                      {"ca.crt": ca, "tls.crt": (stock / f"{role}.crt").read_bytes()}, sans)
    jwt = {key: (stock / key).read_bytes() for key in ("kid", "public.pem")}
    validate_jwt(jwt)
    public = call("GET", path + "public-ca")
    if public is not None and public.get("data") != {"ca.crt": base64.b64encode(server_ca).decode()}:
        raise Failure("The retained public trust differs from the stock server CA.")

    def new_root():
        if any(call("GET", path + suffix) is not None for suffix in ("client-trust", "reconciler-tls", "public-ca")):
            raise Failure("Missing operator signing root. Restore the workspace backup.")
        return operator_root(gateway)

    root, _ = retain(call, namespace, gateway, "ca-signing", ROOT_KEYS, new_root,
                     lambda data: validate_root(work, data, gateway), label=LABEL)
    expected = {"ca.crt": server_ca + root["ca.crt"]}

    def validate_trust(data):
        if data != expected:
            raise Failure("The retained gateway client trust has changed.")

    if project_public_jwt:
        project_jwt_public_identity(call, namespace, gateway, jwt)
    retain(call, namespace, gateway, "reconciler-tls", LEAF_KEYS,
           lambda: issue_operator(work, root, gateway, server_ca),
           lambda leaf: validate_leaf(work, server_ca, gateway, "reconciler", leaf),
           secret_type="kubernetes.io/tls", label=LABEL)
    # Publish last. The gateway cannot mount its listener trust until validation succeeds.
    retain(call, namespace, gateway, "client-trust", {"ca.crt"}, lambda: expected,
           validate_trust, label=LABEL)


def main():
    try:
        namespace, gateway, *dns = sys.argv[1:]
        if (not dns or any(not re.fullmatch(r"[a-z0-9](?:[-a-z0-9]*[a-z0-9])?", name)
                           for name in (namespace, gateway))
                or any(not re.fullmatch(r"[a-z0-9](?:[-a-z0-9.]*[a-z0-9])?", name) for name in dns)):
            raise Failure("Invalid workspace PKI names.")
        os.umask(0o077)
        with TemporaryDirectory(prefix="signing-", dir="/pki") as work:
            provision(api_client(), namespace, gateway, Path("/stock"), dns, Path(work),
                      project_public_jwt=os.environ.get("SAW_PROJECT_APF_PUBLIC_JWT") == "true")
        return 0
    except Failure as error:
        print(error, file=sys.stderr)
    except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError):
        print("Workspace PKI could not validate or issue a TLS identity.", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
