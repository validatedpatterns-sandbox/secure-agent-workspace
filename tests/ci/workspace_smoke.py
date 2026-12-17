"""Temporary clients and user sessions for the VP live workspace checks."""

import base64
import io
import json
import os
from pathlib import Path
import platform
import re
import signal
import ssl
import subprocess
import tarfile
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

import yaml


ROOT = Path(__file__).resolve().parents[2]
ARGO_NS = os.environ.get("ARGOCD_NS", "vp-gitops")
CI_USERS = ("ciowner", "cisecond")


class SetupFailed(RuntimeError):
    """A state that waiting longer will not fix."""


def archive_binary(payload, name):
    """Read one regular file without extracting archive paths or symlinks."""
    with tarfile.open(fileobj=io.BytesIO(payload), mode="r:gz") as archive:
        members = [m for m in archive.getmembers()
                   if m.isfile() and Path(m.name).name == name]
        if len(members) != 1 or members[0].size > 100_000_000:
            raise RuntimeError(f"download must contain one {name} binary under 100 MB")
        return archive.extractfile(members[0]).read()


class WorkspaceSmoke:
    def __init__(self, directory, kubeconfig):
        self.directory = Path(directory)
        self.bin = self.directory / "bin"
        self.bin.mkdir()
        self.config = self.directory / "config"
        self.env = dict(os.environ, KUBECONFIG=str(kubeconfig),
                        PATH=str(self.bin) + os.pathsep + os.environ["PATH"],
                        XDG_CONFIG_HOME=str(self.config),
                        XDG_DATA_HOME=str(self.directory / "data"),
                        XDG_STATE_HOME=str(self.directory / "state"))
        self.key_name = "vp-ci-" + uuid.uuid4().hex
        self.key = self.directory / "ssh-key"
        self.keys = []
        self.sensitive = []
        self.timeout = int(os.environ.get("VP_SAW_READY_TIMEOUT", "1800"))

    def run(self, args, *, timeout=60, check=True):
        with subprocess.Popen(list(map(str, args)), cwd=ROOT, env=self.env,
                              stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, text=True,
                              start_new_session=True) as process:
            try:
                stdout, stderr = process.communicate(timeout=timeout)
            except subprocess.TimeoutExpired:
                os.killpg(process.pid, signal.SIGTERM)
                try:
                    process.communicate(timeout=5)
                except subprocess.TimeoutExpired:
                    os.killpg(process.pid, signal.SIGKILL)
                    process.communicate()
                raise RuntimeError(f"{args[0]} timed out after {timeout}s") from None
        result = subprocess.CompletedProcess(args, process.returncode, stdout, stderr)
        if check and result.returncode:
            detail = (stdout + "\n" + stderr)[-3000:]
            for value in self.sensitive:
                detail = detail.replace(value, "<redacted>")
            raise RuntimeError(f"{args[0]} failed ({result.returncode}): {detail}")
        return result

    def get(self, kind, name=None, namespace=None):
        args = ["oc", "get", kind]
        if name:
            args.append(name)
        if namespace:
            args += ["-n", namespace]
        return json.loads(self.run(args + ["-o", "json", "--request-timeout=15s"]).stdout)

    def wait(self, label, probe):
        # Objects may not exist yet while Argo syncs, and the API or guest SSH
        # can fail briefly; keep probing until the deadline.
        deadline = time.monotonic() + self.timeout
        while True:
            try:
                if probe():
                    return
            except SetupFailed:
                raise
            except (RuntimeError, ValueError, KeyError):
                pass
            if time.monotonic() >= deadline:
                raise RuntimeError(f"timed out waiting for {label}")
            time.sleep(10)

    def ci_users_configured(self):
        app = self.get("applications.argoproj.io", "saw-users", ARGO_NS)
        if "saw-users-ci.yaml" not in json.dumps(app.get("spec", {})):
            raise SetupFailed("saw-users was not installed with values-ci.yaml, so the CI users "
                              "ciowner and cisecond do not exist")
        return True

    def setup(self):
        self.wait("the saw-users Application", self.ci_users_configured)
        self.wait("CI VMs", lambda: all(
            self.get("vmi", user, f"saw-{user}").get("status", {}).get("phase") == "Running"
            for user in CI_USERS))
        installer = self.get("configmap", "ciowner-installer", "saw-ciowner")
        self.cli = yaml.safe_load(installer["data"]["installer-bom.yaml"])["spec"]["openshell"]["cli"]
        image = self.cli["image"]
        if not re.fullmatch(r"[^\s]+@sha256:[0-9a-f]{64}", image):
            raise RuntimeError("deployed OpenShell CLI image must be pinned by digest")
        architecture = {"x86_64": "amd64", "aarch64": "arm64"}.get(platform.machine())
        if platform.system() != "Linux" or not architecture:
            raise RuntimeError("VP workspace tests require Linux amd64 or arm64")
        # oc verifies the pinned OCI digest; no container daemon or root install.
        self.run(["oc", "image", "extract", image,
                  "--path", f"{self.cli.get('path', '/usr/local/bin/openshell')}:{self.bin}",
                  "--filter-by-os", f"linux/{architecture}"], timeout=300)
        (self.bin / "openshell").chmod(0o700)
        version = self.run(["openshell", "--version"]).stdout.strip()
        if version != "openshell " + self.cli["version"]:
            raise RuntimeError(f"extracted OpenShell version differs from deployed BOM: {version}")

        host = self.run(["scripts/keycloak-host.sh", "saw-keycloak"]).stdout.strip()
        self.issuer = f"https://{host}/realms/openshell"
        self.ca = self.directory / "ingress-ca.pem"
        ca = self.run(["python3", "cli/src/openshell_saw/tls.py",
                       self.issuer, str(self.ca)]).stdout.strip()
        self.context = ssl.create_default_context(cafile=ca or None)
        if ca:
            self.env["SSL_CERT_FILE"] = ca
            self.env["OIDC_CA_BUNDLE"] = ca
        downloads = self.get("consoleclidownloads.console.openshift.io")
        architecture_label = "x86_64" if architecture == "amd64" else "arm 64"
        links = [link for item in downloads["items"]
                 for link in item.get("spec", {}).get("links", [])
                 if all(word in link.get("text", "").lower()
                        for word in ("virtctl", "linux", architecture_label))]
        if len(links) != 1:
            raise RuntimeError("expected one matching cluster virtctl download")
        url = links[0]["href"]
        if urllib.parse.urlsplit(url).scheme != "https":
            raise RuntimeError("virtctl download requires HTTPS")
        with urllib.request.urlopen(url, context=self.context, timeout=60) as response:
            payload = response.read(100_000_001)
        if len(payload) > 100_000_000:
            raise RuntimeError("virtctl download exceeds 100 MB")
        client = self.bin / "virtctl"
        client.write_bytes(archive_binary(payload, "virtctl"))
        client.chmod(0o700)
        self.run(["virtctl", "version", "--client"])
        self.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", self.key])

    def ssh(self, user, command):
        return self.run([
            "virtctl", "-n", f"saw-{user}", "ssh", f"cloud-user@vm/{user}",
            f"--identity-file={self.key}", "--local-ssh-opts=-oBatchMode=yes",
            "--local-ssh-opts=-oConnectTimeout=10",
            "--local-ssh-opts=-oStrictHostKeyChecking=no",
            "--local-ssh-opts=-oUserKnownHostsFile=/dev/null", f"--command={command}",
        ], check=False)

    def guest_ready(self, user):
        result = self.ssh(user, "sudo cat /var/lib/saw/status.json")
        if result.returncode:
            return False
        status = json.loads(result.stdout)
        phases = [status.get(step, {}).get("phase") for step in ("install", "apply")]
        for step, phase in zip(("install", "apply"), phases):
            if phase != "Failed":
                continue
            # A failed attempt remains in status.json while systemd waits to
            # retry (e.g. the owner resolver has not populated its input yet).
            service = self.ssh(user, f"sudo systemctl show saw-{step}.service "
                               "--property=ActiveState --property=SubState --property=Result --no-pager")
            if service.returncode:
                return False
            properties = dict(line.split("=", 1) for line in service.stdout.splitlines() if "=" in line)
            if properties.get("ActiveState") == "failed":
                result = properties.get("Result", "unknown")
                raise SetupFailed(f"{user} {step} failed and its service stopped retrying "
                                  f"(Result={result}); inspect saw-logs")
        return phases == ["Done", "Done"]

    def login(self, user):
        # VP invokes pytest with --showlocals; keep this frame's password and
        # tokens out of failure reports.
        __tracebackhide__ = True
        namespace = f"saw-{user}"
        installer = self.get("configmap", f"{user}-installer", namespace)
        cli = yaml.safe_load(installer["data"]["installer-bom.yaml"])["spec"]["openshell"]["cli"]
        if cli != self.cli:
            raise RuntimeError("CI users must use the same OpenShell CLI BOM entry")
        vm = self.get("vm", user, namespace)
        secret = vm["spec"]["template"]["spec"]["accessCredentials"][0]["sshPublicKey"]["source"]["secret"]["secretName"]
        self.keys.append((namespace, secret))
        self.env.update(SAW_NS=namespace, VM_NAME=user, SSH_KEY_PATH=str(self.key),
                        KEY_NAME=self.key_name)
        self.run(["scripts/openshell-saw-vm-ssh.sh", "--add-key-only"], timeout=240)

        self.wait(f"{user} guest install/apply", lambda: self.guest_ready(user))
        gateway = self.config / "openshell" / "gateways" / user
        ca = gateway / "mtls" / "ca.crt"
        self.env.update(NS=namespace, OUT_FILE=str(ca))
        self.run(["scripts/extract-gateway-ca.sh"], timeout=240)
        certificate = ca.read_text()
        if "BEGIN CERTIFICATE" not in certificate or "PRIVATE KEY" in certificate:
            raise RuntimeError("gateway CA extraction did not return a public certificate")
        host = self.get("route", f"{user}-gateway", namespace)["spec"]["host"]
        metadata = {"name": user, "gateway_endpoint": f"https://{host}",
                    "is_remote": False, "gateway_port": 0, "auth_mode": "oidc",
                    "oidc_issuer": self.issuer, "oidc_client_id": "openshell-cli",
                    "oidc_audience": "openshell-cli", "oidc_scopes": "openid email profile"}
        (gateway / "metadata.json").write_text(json.dumps(metadata))
        passwords = self.get("secret", "openshell-keycloak-user-passwords", "saw-keycloak")
        password = base64.b64decode(passwords["data"][user]).decode()
        if not password:
            raise RuntimeError(f"{user} has an empty Keycloak password Secret field")
        self.sensitive.append(password)
        request = urllib.request.Request(
            self.issuer + "/protocol/openid-connect/token",
            data=urllib.parse.urlencode({"grant_type": "password", "client_id": "openshell-cli",
                                         "username": user, "password": password,
                                         "scope": "openid email profile"}).encode())
        try:
            with urllib.request.urlopen(request, context=self.context, timeout=30) as response:
                token = json.load(response)
        except urllib.error.HTTPError as exc:
            raise RuntimeError(f"{user} OIDC login failed (HTTP {exc.code})") from None
        except (urllib.error.URLError, TimeoutError):
            raise RuntimeError(f"{user} OIDC endpoint could not be reached") from None
        for key in ("access_token", "refresh_token"):
            if token.get(key):
                self.sensitive.append(token[key])
        if not token.get("access_token") or not token.get("expires_in"):
            raise RuntimeError(f"{user} OIDC login returned no usable token")
        bundle = {"access_token": token["access_token"], "refresh_token": token.get("refresh_token"),
                  "expires_at": int(time.time()) + int(token["expires_in"]),
                  "issuer": self.issuer, "client_id": "openshell-cli"}
        cache = gateway / "oidc_token.json"
        cache.write_text(json.dumps(bundle))
        cache.chmod(0o600)

    def check_workspace(self, user):
        self.login(user)
        # VP/Jenkins uses WORKSPACE for its checkout path, not an OpenShell name.
        self.run(["scripts/e2e-workspace.sh", "--mode", "vm", "--user", user,
                  "--workspace", "default", "--sandbox", "openclaw"], timeout=300)

    def cleanup(self):
        failures = []
        for namespace, secret in self.keys:
            result = self.run(["oc", "patch", "secret", secret, "-n", namespace,
                               "--type=merge", "-p", json.dumps({"data": {self.key_name: None}}),
                               "--request-timeout=15s"], check=False)
            if result.returncode:
                failures.append(f"{namespace}/{secret}")
        if failures:
            raise RuntimeError("could not remove temporary SSH key from " + ", ".join(failures))
