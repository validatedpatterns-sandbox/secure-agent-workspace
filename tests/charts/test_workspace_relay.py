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
from helm_cache import run_helm

CHART = Path(__file__).resolve().parents[2] / "charts/saw-workspace-relay"
pytestmark = [pytest.mark.ci_external, pytest.mark.skipif(not shutil.which("helm"), reason="Helm required")]


def test_public_identity_binding_is_scoped_to_the_registration_and_owner():
    check = run_path(str(CHART / "files/identity.py"))["valid_publication"]
    registration = "0123456789abcdef"
    legacy = "saw-ctl-" + registration
    stable = "saw-ctl-" + sha256(b"alice").hexdigest()[:20]
    client = "saw-portal-" + registration
    name = "saw-portal-relay-subject"
    assert check(legacy, name, client, "saw-alice")
    assert check(stable, name, client, "saw-alice", registration)
    assert not check(stable, name, client, "saw-alice")
    assert not check(stable, name, client, "saw-bob", registration)
    assert not check(stable, name, client, "saw-alice", "fedcba9876543210")


def test_legacy_registration_cleanup_uses_its_own_keycloak_token(monkeypatch, tmp_path):
    main = run_path(str(CHART / "files/identity.py"))["main"]
    registration = "0123456789abcdef"
    client = f"saw-portal-{registration}"
    issuer = "https://kc.example.test/realms/openshell"
    for key, value in {
        "ISSUER": issuer, "CLIENT_ID": client, "REGISTRATION": registration,
        "INSTALLATION": "saw-ctl-legacy", "WORKSPACE": "default",
        "UI_NAMESPACE": "saw-ui", "RELAY_CREDENTIALS_SECRET": "relay-secret",
        "PROVISIONER_NAMESPACE": "keycloak", "REGISTRATION_STATE": "relay-registration-state",
        "DELETE_BOUND_CLIENT": "true", "NAMED_WORKSPACE": "false",
    }.items():
        monkeypatch.setenv(key, value)
    (tmp_path / "token").write_text("synthetic-kubernetes-token")
    calls = []

    def api(url, *, method="GET", token, **_):
        calls.append((method, url, token))
        if method == "GET":
            return {"metadata": {"labels": {"saw.redhat.com/runtime-owner": "saw-ctl-legacy"}},
                    "data": {key: b64encode(value.encode()).decode() for key, value in {
                        "registration-token": "synthetic-client-token", "issuer": issuer, "attempt": client,
                    }.items()}}

    monkeypatch.setitem(main.__globals__, "Path", lambda _: tmp_path)
    monkeypatch.setitem(main.__globals__, "api", api)
    main()
    assert calls == [
        ("GET", "https://kubernetes.default.svc/api/v1/namespaces/keycloak/secrets/relay-registration-state",
         "synthetic-kubernetes-token"),
        ("DELETE", f"{issuer}/clients-registrations/default/{client}", "synthetic-client-token"),
    ]
    calls.clear()
    monkeypatch.setenv("REGISTRATION", "fedcba9876543210")
    with pytest.raises(RuntimeError, match="refusing foreign client deletion"):
        main()
    assert calls == []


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
        "ISSUER": issuer, "CLIENT_ID": client, "INSTALLATION": workspace,
        "WORKSPACE": "default", "SANDBOX": "openclaw", "RUNTIME_NAMESPACE": workspace,
        "UI_NAMESPACE": workspace, "RELAY_CREDENTIALS_SECRET": "relay-secret",
        "PROVISIONER_NAMESPACE": "keycloak", "REGISTRATION_STATE": "relay-registration-state",
        "DELETE_BOUND_CLIENT": "true", "NAMED_WORKSPACE": "true",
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


@pytest.mark.parametrize("ca_bundle", ["", "public-issuer-ca-pem"])
@pytest.mark.parametrize("namespace", ["ui", "trusted"])
def test_secret_and_membership_boundaries(tmp_path, namespace, ca_bundle):
    values = dict(enabled=True, clientID="site-agent", keycloakNamespace="kc", keycloakProvisionerSecret="kc-admin",
                  issuer="https://kc.example/realms/openshell", trustedNamespace="trusted", gatewayNamespace="runtime",
                  installationID="installation", gateway="gateway", workspace="agent", workspaceID="old-id",
                  sandbox="assistant", ownerLogin="alice", ownerSubject="owner", subject="relay",
                  imageBuildNamespace="build", sdkImage="example/sdk@sha256:"+"f"*64,
                  host="alice.apps.example", egress=[{"ports":[{"port":443}]}])
    values["caBundle"] = ca_bundle
    path = tmp_path / "values.yaml"
    path.write_text(yaml.safe_dump(values))
    output = run_helm(["helm","template","relay",str(CHART),"-n",namespace,"-f",str(path)],
                      capture_output=True,text=True)
    assert output.returncode == 0, output.stderr
    resources = list(yaml.safe_load_all(output.stdout))
    deployment = next(d for d in resources if d["kind"] == "Deployment")
    pod = deployment["spec"]["template"]["spec"]
    assert pod["automountServiceAccountToken"] is False
    secret_name = "relay-credentials"
    assert {v["secret"]["secretName"] for v in pod["volumes"] if "secret" in v} == {secret_name}
    containers = {c["name"]:c for c in pod["containers"]}
    assert "credential" not in {v["name"] for v in containers["forward"]["volumeMounts"]}
    assert "--local 127.0.0.1:28789" in containers["forward"]["args"][0]
    assert containers["transport"]["command"] == ["python3", "-I", "/config/saw_ui_limit.py", "18789", "28789", "16", "--connect-only"]
    assert {m["name"] for m in containers["transport"]["volumeMounts"]} == {"config", "proof"}
    assert "--oidc-email-claim=sub" in containers["browser-login"]["args"]
    assert containers["transport"]["securityContext"] == containers["forward"]["securityContext"]
    canonical = CHART.parent / "openshell-saw/files/installer/saw_ui_limit.py"
    assert (CHART / "files/saw_ui_limit.py").read_bytes() == canonical.read_bytes()
    config = next(d for d in resources if d["kind"] == "ConfigMap" and d["metadata"]["name"] == "relay")
    assert config["data"]["saw_ui_limit.py"] == canonical.read_text()
    token_containers = [pod["initContainers"][0], containers["token-refresh"]]
    identity_job = next(d for d in resources if d["kind"] == "Job"
                        and d["metadata"].get("namespace") == "kc")
    identity_pod = identity_job["spec"]["template"]["spec"]
    identity_config = next(d for d in resources if d["kind"] == "ConfigMap"
                           and d["metadata"]["name"] == identity_pod["volumes"][0]["configMap"]["name"])
    if ca_bundle:
        assert config["data"]["issuer-ca.crt"] == ca_bundle + "\n"
        assert identity_config["data"]["issuer-ca.crt"] == ca_bundle + "\n"
        for c in token_containers:
            assert {e["name"]: e.get("value") for e in c["env"]}["SSL_CERT_FILE"] == "/config/issuer-ca.crt"
        assert {e["name"]: e.get("value") for e in identity_pod["containers"][0]["env"]}["SSL_CERT_FILE"] == "/scripts/issuer-ca.crt"
        assert "--provider-ca-file=/config/issuer-ca.crt" in containers["browser-login"]["args"]
        assert "--use-system-trust-store=true" in containers["browser-login"]["args"]
    else:
        assert "issuer-ca.crt" not in config["data"]
        assert "issuer-ca.crt" not in identity_config["data"]
        assert all("SSL_CERT_FILE" not in {e["name"] for e in c.get("env", [])} for c in token_containers)
        assert not any(a.startswith("--provider-ca-file=") for a in containers["browser-login"]["args"])
    assert "--authenticated-emails-file=/config/users" in containers["browser-login"]["args"]
    jobs = {d["metadata"]["namespace"]:d["spec"]["template"]["spec"] for d in resources if d["kind"]=="Job"}
    assert jobs["trusted"]["automountServiceAccountToken"] is False
    assert not any("secret" in v for v in jobs["trusted"]["volumes"])
    volumes = {v["name"]: v for v in jobs["trusted"]["volumes"]}
    assert volumes["identity"]["configMap"]["name"] == "gateway-gateway-ca"
    assert volumes["admin-session"]["emptyDir"] == {"medium": "Memory", "sizeLimit": "4Mi"}
    runtime_role = next(d for d in resources if d["kind"] == "Role" and d["metadata"]["name"] == "relay-admin-session")
    assert runtime_role["rules"] == [{"apiGroups": [""], "resources": ["secrets"],
                                     "resourceNames": ["gateway-client-ca"], "verbs": ["get", "update"]}]
    binding = next(d for d in resources if d["kind"] == "RoleBinding" and d["metadata"]["name"] == "relay-admin-session")
    bind_account = "relay-bind" if namespace == "trusted" else "relay"
    assert binding["subjects"] == [{"kind": "ServiceAccount", "name": bind_account, "namespace": "trusted"}]
    assert jobs["trusted"]["serviceAccountName"] == bind_account
    assert pod["serviceAccountName"] == "relay"
    assert [v["secret"]["secretName"] for v in jobs["kc"]["volumes"] if "secret" in v] == ["kc-admin"]
    role = next(d for d in resources if d["kind"] == "Role" and d["metadata"]["name"] == "relay-identity")
    assert role["rules"] == [{"apiGroups":[""],"resources":["secrets"],"resourceNames":[secret_name],"verbs":["get","patch"]}]
    identity_env = {v["name"]: v["value"] for v in jobs["kc"]["containers"][0]["env"]}
    assert identity_env["RELAY_CREDENTIALS_SECRET"] == secret_name
    pull = next(d for d in resources if d["kind"] == "RoleBinding" and d["metadata"]["name"] == "relay-pull")
    assert {(s["namespace"], s["name"]) for s in pull["subjects"]} == {(namespace, "relay"), ("trusted", bind_account)}
    if namespace == "trusted":
        peer = run_helm(["helm", "template", "peer", str(CHART), "-n", namespace, "-f", str(path)],
                        capture_output=True, text=True)
        assert peer.returncode == 0, peer.stderr
        resources += list(yaml.safe_load_all(peer.stdout))
        keys = [(d["kind"], d["metadata"].get("namespace", namespace), d["metadata"]["name"]) for d in resources]
        assert len(keys) == len(set(keys))
        assert {d["spec"]["podSelector"]["matchLabels"]["role"] for d in resources
                if d["kind"] == "NetworkPolicy" and d["metadata"]["name"].startswith("relay-")
                and "Egress" in d["spec"]["policyTypes"]} == {"bind", "relay"}


def test_rendered_transport_starts_beside_projected_token_module(tmp_path):
    values = dict(enabled=True, clientID="site-agent", keycloakNamespace="kc", keycloakProvisionerSecret="kc-admin",
                  issuer="https://kc.example/realms/openshell", trustedNamespace="trusted", gatewayNamespace="runtime",
                  installationID="installation", gateway="gateway", workspace="agent", workspaceID="workspace-id",
                  sandbox="assistant", ownerLogin="alice", ownerSubject="owner", subject="relay",
                  imageBuildNamespace="build", sdkImage="example/sdk@sha256:"+"f"*64,
                  host="alice.apps.example", egress=[{"ports":[{"port":443}]}])
    rendered = subprocess.run(["helm", "template", "relay", str(CHART), "-n", "ui", "-f", "-"],
                              input=yaml.safe_dump(values), capture_output=True, text=True, check=True)
    docs = list(yaml.safe_load_all(rendered.stdout))
    config = next(d for d in docs if d["kind"] == "ConfigMap" and d["metadata"]["name"] == "relay")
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
    values = dict(enabled=True, clientID="site-agent", keycloakNamespace="kc", keycloakProvisionerSecret="kc-admin",
                  issuer="https://kc.example/realms/openshell", trustedNamespace="trusted", gatewayNamespace="runtime",
                  installationID="installation", gateway="gateway", workspace="agent", workspaceID="workspace-id",
                  sandbox="assistant", ownerLogin="alice", ownerSubject="owner", subject="relay",
                  imageBuildNamespace="build", sdkImage="example/sdk@sha256:"+"f"*64,
                  host="alice.apps.example", egress=[{"ports":[{"port":443}]}])
    def jobs(v):
        result = subprocess.run(["helm", "template", "relay", str(CHART), "-n", "ui", "-f", "-"],
                          input=yaml.safe_dump(v), capture_output=True, text=True, check=True)
        docs = list(yaml.safe_load_all(result.stdout))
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
    changed = jobs({**values, "sdkImage": "example/sdk@sha256:"+"a"*64,
                    "pythonImage": "example/python@sha256:"+"a"*64})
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


def test_identity_creation_waits_for_its_registrar_secret():
    """A failed Job is never recreated by Argo; creation must outlast a
    Keycloak chart that is still bringing up the registrar credential."""
    import re
    from pathlib import Path
    source = (Path(__file__).resolve().parents[2] / "charts/saw-workspace-relay/templates/identity.yaml").read_text()
    assert re.search(r'activeDeadlineSeconds: \{\{ if eq \$action "delete" \}\}300\{\{ else \}\}1800\{\{ end \}\}', source)


def test_named_relay_uses_owner_uid_fenced_subject_and_no_admin_binding():
    namespace = "saw-alice"
    suffix = sha256(b"saw-alice/default/openclaw").hexdigest()[:16]
    values = {
        "enabled": True, "namedWorkspace": True, "clientID": f"saw-relay-{suffix}",
        "keycloakNamespace": "kc", "keycloakProvisionerSecret": "kc-admin",
        "issuer": "https://kc.example.test/realms/openshell", "trustedNamespace": namespace,
        "gatewayNamespace": namespace, "installationID": namespace, "gateway": f"{namespace}-gateway",
        "gatewayEndpoint": f"https://{namespace}-gateway.{namespace}.svc.cluster.local:8080",
        "workspace": "default", "sandbox": "openclaw", "host": "alice.apps.example.test",
        "egress": [{"to": [{"namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "kc"}}}],
                    "ports": [{"port": 443}]}],
    }

    def render():
        result = subprocess.run(["helm", "template", f"ui-{suffix}", str(CHART), "-n", namespace, "-f", "-"],
                                input=yaml.safe_dump(values), capture_output=True, text=True, check=True)
        return {(doc["kind"], doc["metadata"]["name"]): doc for doc in yaml.safe_load_all(result.stdout) if doc}

    docs = render()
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
