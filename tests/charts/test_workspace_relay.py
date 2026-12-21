import shutil
from base64 import b64encode
from hashlib import sha256
from runpy import run_path
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest
import yaml

CHART = Path(__file__).resolve().parents[2] / "charts/saw-workspace-relay"
pytestmark = [pytest.mark.ci_external, pytest.mark.skipif(not shutil.which("helm"), reason="Helm required")]


def workspace_relay(ca_bundle=""):
    namespace = "saw-alice"
    suffix = sha256(f"{namespace}/default/openclaw".encode()).hexdigest()[:16]
    values = {
        "enabled": True, "clientID": f"saw-relay-{suffix}",
        "keycloakNamespace": "kc", "keycloakProvisionerSecret": "kc-admin",
        "issuer": "https://kc.example.test/realms/openshell", "gateway": f"{namespace}-gateway",
        "gatewayEndpoint": f"https://{namespace}-gateway.{namespace}.svc.cluster.local:8080",
        "workspace": "default", "sandbox": "openclaw", "host": "alice.apps.example.test",
        "caBundle": ca_bundle,
        "egress": [{"to": [{"namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "kc"}}}],
                    "ports": [{"port": 443}]}],
    }
    return namespace, "ui-" + suffix, values


def render_relay(name, namespace, values):
    output = subprocess.run(["helm", "template", name, str(CHART), "-n", namespace, "-f", "-"],
                            input=yaml.safe_dump(values), capture_output=True, text=True, check=True).stdout
    return list(yaml.safe_load_all(output))


@pytest.mark.parametrize("foreign", [False, True])
def test_workspace_removal_verifies_and_retires_the_exact_relay_receipt(monkeypatch, tmp_path, foreign):
    main = run_path(str(CHART / "files/identity.py"))["main"]
    workspace = "saw-alice"
    slot = "default/openclaw"
    namespace_uid = "12345678-abcd-abcd-abcd-0123456789ab"
    suffix = sha256(f"{workspace}/{slot}".encode()).hexdigest()[:16]
    client = f"saw-relay-{suffix}"
    issuer = "https://kc.example.test/realms/openshell"
    for key, value in {
        "ISSUER": issuer, "CLIENT_ID": client,
        "WORKSPACE": "default", "SANDBOX": "openclaw", "RUNTIME_NAMESPACE": workspace,
        "UI_NAMESPACE": workspace, "RELAY_CREDENTIALS_SECRET": "relay-secret",
        "PROVISIONER_NAMESPACE": "keycloak", "REGISTRATION_STATE": "relay-registration-state",
        "DELETE_BOUND_CLIENT": "true",
    }.items():
        monkeypatch.setenv(key, value)
    (tmp_path / "token").write_text("synthetic-kubernetes-token")
    calls = []
    receipt = {"metadata": {"labels": {"saw.redhat.com/runtime-owner": workspace},
                            "resourceVersion": "1", "uid": "receipt-uid"},
               "data": {name: b64encode(value.encode()).decode() for name, value in {
                   "registration-token": "synthetic-client-token", "issuer": issuer,
                   "attempt": client, "namespace-uid": namespace_uid,
               }.items()}}
    keycloak = f"{issuer}/clients-registrations/default/{client}"

    def api(url, *, method="GET", token, body=None, **_):
        calls.append((method, url, token, body))
        if url == keycloak:
            return {"clientId": client, "attributes": {"saw.scope": "foreign" if foreign else f"{namespace_uid}/{slot}"}}
        if method == "PATCH":
            assert body["metadata"]["resourceVersion"] == "1"
            assert body["stringData"] == {"deleting": "true"}
            receipt["metadata"]["resourceVersion"] = "2"
        return receipt

    monkeypatch.setitem(main.__globals__, "Path", lambda _: tmp_path)
    monkeypatch.setitem(main.__globals__, "api", api)
    if foreign:
        with pytest.raises(RuntimeError, match="no longer matches"):
            main()
        assert all(method != "DELETE" for method, *_ in calls)
    else:
        main()
        assert calls[-2] == ("DELETE", keycloak, "synthetic-client-token", None)
        assert calls[-1][0] == "DELETE"
        assert calls[-1][3]["preconditions"] == {"uid": "receipt-uid", "resourceVersion": "2"}


@pytest.mark.parametrize("status, message", [
    ("unknown", "owner pilot has no Keycloak account; run make keycloak-add-users, then sync the workspace"),
    ("subject-mismatch", "owner pilot's account subject does not match ownerSubject or the workspace's bound owner"),
    ("binding-mismatch", "relay owner binding is unresolved or foreign"),
    ("disabled", "relay owner binding is unresolved or foreign"),
])
def test_relay_names_a_missing_owner_account(monkeypatch, status, message):
    validate_owner = run_path(str(CHART / "files/identity.py"))["validate_owner"]
    uid = "11111111-2222-3333-4444-555555555555"

    def api(url, **_):
        if url.endswith("/saw-owner-subject"):
            return {"metadata": {"annotations": {"saw.redhat.com/owner-resolution": status}}, "data": {}}
        return {"metadata": {"uid": uid}}

    monkeypatch.setitem(validate_owner.__globals__, "api", api)
    monkeypatch.setitem(validate_owner.__globals__, "relay_slot", lambda *_: "abc")
    with pytest.raises(RuntimeError, match=message):
        validate_owner({}, "https://issuer/realms/openshell", "saw-pilot", "default", "openclaw",
                       "saw-relay-subject-abc", "client")


@pytest.mark.parametrize("ca_bundle", ["", "public-issuer-ca-pem"])
def test_relay_projects_only_workspace_bound_credentials(ca_bundle):
    namespace, release, values = workspace_relay(ca_bundle)
    resources = render_relay(release, namespace, values)
    deployment = next(doc for doc in resources if doc["kind"] == "Deployment")
    pod = deployment["spec"]["template"]["spec"]
    assert pod["automountServiceAccountToken"] is False
    secret_name = f"{release}-credentials"
    assert {v["secret"]["secretName"] for v in pod["volumes"] if "secret" in v} == {secret_name, f"{namespace}-gateway-public-ca"}
    containers = {c["name"]: c for c in pod["containers"]}
    assert "credential" not in {v["name"] for v in containers["forward"]["volumeMounts"]}
    assert "--local 127.0.0.1:28789" in containers["forward"]["args"][0]
    assert "--oidc-email-claim=sub" in containers["browser-login"]["args"]
    assert "--authenticated-emails-file=/owner/subject" in containers["browser-login"]["args"]
    config = next(doc for doc in resources if doc["kind"] == "ConfigMap" and doc["metadata"]["name"] == release)
    canonical = CHART.parent / "openshell-saw/files/installer/saw_ui_limit.py"
    assert config["data"]["saw_ui_limit.py"] == canonical.read_text()
    assert config["data"].get("issuer-ca.crt", "").strip() == ca_bundle
    create = next(doc for doc in resources if doc["kind"] == "Job" and "-create-" in doc["metadata"]["name"])
    create_pod = create["spec"]["template"]["spec"]
    assert {v["secret"]["secretName"] for v in create_pod["volumes"] if "secret" in v} == {"kc-admin"}
    assert create["metadata"]["namespace"] == "kc"


def test_rendered_transport_starts_beside_projected_token_module(tmp_path):
    namespace, release, values = workspace_relay()
    docs = render_relay(release, namespace, values)
    config = next(d for d in docs if d["kind"] == "ConfigMap" and d["metadata"]["name"] == release)
    pod = next(d for d in docs if d["kind"] == "Deployment")["spec"]["template"]["spec"]
    command = list(next(c for c in pod["containers"] if c["name"] == "transport")["command"])
    script = tmp_path / "saw_ui_limit.py"
    script.write_text(config["data"]["saw_ui_limit.py"])
    # Projected token.py is an OIDC helper, not Python's stdlib token module.
    # asyncio -> logging -> tokenize must not import it from the script directory.
    (tmp_path / "token.py").write_text("raise RuntimeError('projected-token-shadow')\n")
    with socket.socket() as reservation:
        reservation.bind(("127.0.0.1", 0))
        port = reservation.getsockname()[1]
    command[0] = sys.executable
    command[command.index("/config/saw_ui_limit.py")] = str(script)
    command[command.index("18789")] = str(port)
    with subprocess.Popen(command, cwd=tmp_path, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) as process:
        try:
            deadline = time.monotonic() + 5
            while True:
                if process.poll() is not None:
                    _, error = process.communicate()
                    pytest.fail("rendered transport exited before listening: " + error)
                try:
                    with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                        break
                except OSError:
                    assert time.monotonic() < deadline, "transport did not start listening"
                    time.sleep(0.02)
        finally:
            process.terminate()
            process.communicate(timeout=3)
    # The regression fixture must reproduce the original failure without -I.
    unsafe = subprocess.run([arg for arg in command if arg != "-I"], cwd=tmp_path,
                            capture_output=True, text=True, timeout=5)
    assert unsafe.returncode != 0 and "projected-token-shadow" in unsafe.stderr


def test_relay_jobs_change_with_images_and_mount_their_exact_scripts():
    namespace, release, values = workspace_relay()

    def jobs(v):
        docs = render_relay(release, namespace, v)
        configs = {(o["metadata"].get("namespace", "ui"), o["metadata"]["name"]): o
                   for o in docs if o["kind"] == "ConfigMap"}
        names = set()
        for job in [o for o in docs if o["kind"] == "Job"]:
            script, = [v for v in job["spec"]["template"]["spec"]["volumes"] if v["name"] == "script"]
            assert configs[(job["metadata"]["namespace"], script["configMap"]["name"])]["immutable"] is True
            names.add(job["metadata"]["name"])
        return names
    initial = jobs(values)
    assert jobs(values) == initial
    changed = jobs({**values, "pythonImage": "example/python@sha256:"+"a"*64})
    assert initial.isdisjoint(changed)


def test_relay_replaces_spoofed_headers_and_requires_authenticated_subject(tmp_path):
    import asyncio
    import importlib.util
    spec = importlib.util.spec_from_file_location("review_transport", CHART/"files"/"saw_ui_limit.py")
    transport = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(transport)
    proof = tmp_path/"proof"
    proof.write_bytes(b"a"*64)
    async def request(headers):
        reader = asyncio.StreamReader()
        reader.feed_data(b"GET /ws HTTP/1.1\r\n"+headers+b"\r\n\r\n")
        reader.feed_eof()
        return await transport.relay_request(reader, proof, "owner-sub")
    raw = asyncio.run(request(b"X-Forwarded-Email: owner-sub\r\nX-Saw-Relay-Identity: forged"))
    assert b"Connection: close\r\n" in raw
    upgraded = asyncio.run(request(b"X-Forwarded-Email: owner-sub\r\nUpgrade: websocket"))
    assert b"Connection: Upgrade\r\n" in upgraded
    assert raw.count(b"X-Saw-Relay-Identity: ") == 1
    assert b"forged" not in raw and b"owner-sub."+b"a"*64 in raw
    for headers in [b"X-Forwarded-Email: reused-login", b"X-Forwarded-Email: owner-sub\r\nX-Forwarded-Email: foreign"]:
        with pytest.raises(ValueError):
            asyncio.run(request(headers))


def test_identity_creation_can_be_repeated_and_retried():
    namespace, release, values = workspace_relay()
    create, = [doc for doc in render_relay(release, namespace, values)
               if doc["kind"] == "Job" and "-create-identity-" in doc["metadata"]["name"]]
    assert create["spec"]["activeDeadlineSeconds"] == 1800
    assert create["metadata"]["annotations"] == {
        "argocd.argoproj.io/sync-wave": "1",
        "argocd.argoproj.io/hook": "Sync",
        "argocd.argoproj.io/hook-delete-policy": "BeforeHookCreation,HookFailed",
    }


def test_relay_uses_owner_uid_fenced_subject_and_no_admin_binding():
    namespace, release, values = workspace_relay()
    suffix = release.removeprefix("ui-")
    docs = {(doc["kind"], doc["metadata"]["name"]): doc for doc in render_relay(release, namespace, values)}
    slot_map = f"saw-relay-subject-{suffix}"
    assert ("ConfigMap", slot_map) in docs
    role = docs["Role", f"ui-{suffix}-public-subject"]
    assert role["rules"] == [
        {"apiGroups": [""], "resources": ["configmaps"], "resourceNames": [slot_map], "verbs": ["get", "patch"]},
        {"apiGroups": [""], "resources": ["configmaps"], "resourceNames": ["saw-owner-subject"], "verbs": ["get"]},
    ]
    assert all("-admin-session" not in name and "-bind" not in name for _, name in docs)
    receipt = docs["Secret", f"ui-{suffix}-registration-state"]
    assert receipt["metadata"]["annotations"]["argocd.argoproj.io/sync-options"] == "Prune=false,Delete=false"
    delete = next(doc for (kind, name), doc in docs.items() if kind == "Job" and "-delete-identity-" in name)
    assert delete["metadata"]["annotations"]["argocd.argoproj.io/hook"] == "PostDelete"
    assert delete["metadata"]["namespace"] == "kc"
    volumes = delete["spec"]["template"]["spec"]["volumes"]
    assert all("secret" not in volume for volume in volumes)
    pod = docs["Deployment", f"ui-{suffix}"]["spec"]["template"]["spec"]
    assert pod["automountServiceAccountToken"] is False
    assert {"name": "gateway-ca", "secret": {
        "secretName": f"{namespace}-gateway-public-ca", "items": [{"key": "ca.crt", "path": "ca.crt"}],
    }} in pod["volumes"]
