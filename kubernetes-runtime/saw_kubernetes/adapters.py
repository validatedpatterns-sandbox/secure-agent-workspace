"""Opt-in live adapters. Importing this module makes no connection or mutation."""

from __future__ import annotations

import json
from pathlib import Path
import re
import ssl
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, HTTPSHandler, Request, build_opener

from .compiler import ContractError, OWNER, canonical, digest

MAX_BODY = 2 * 1024 * 1024
# Kubernetes DNS subdomains require every dot-separated label, not only the
# entire name, to start and end with an alphanumeric character.
DNS_SUBDOMAIN = re.compile(r"[a-z0-9](?:[-a-z0-9]*[a-z0-9])?(?:\.[a-z0-9](?:[-a-z0-9]*[a-z0-9])?)*\Z")
RPC_METHODS = {
    "GetGatewayInfo", "GetWorkspace", "CreateWorkspace", "ListWorkspaceMembers",
    "AddWorkspaceMember", "GetProviderProfile", "ListProviderProfiles", "GetProvider",
    "CreateProvider", "UpdateProvider", "ConfigureProviderRefresh", "RotateProviderCredential",
    "GetProviderRefreshStatus", "GetSandbox", "CreateSandbox", "StartSandbox", "StopSandbox",
}


class RpcError(Exception):
    def __init__(self, code):
        # Do not persist arbitrary gateway errors that could contain credentials.
        self.code = code if code in {
            "NOT_FOUND", "ALREADY_EXISTS", "UNAVAILABLE", "DEADLINE_EXCEEDED",
            "ABORTED", "RESOURCE_EXHAUSTED", "PERMISSION_DENIED", "UNAUTHENTICATED",
            "INVALID_ARGUMENT", "FAILED_PRECONDITION", "UNKNOWN"} else "UNKNOWN"
        super().__init__(self.code)


class GrpcGateway:
    """Use generated Python stubs from the pinned OpenShell source, over mTLS.

    No shell commands, insecure transport, server-name overrides or automatic
    mutation retry. The caller owns lifecycle and credential rotation.
    """

    def __init__(self, endpoint, ca_file, certificate_file, key_file, *, timeout=20):
        if not isinstance(endpoint, str) or any(c.isspace() for c in endpoint):
            raise ContractError("gateway endpoint must be an HTTPS authority")
        try:
            parsed = urlsplit(endpoint)
            port = parsed.port
        except ValueError:
            raise ContractError("gateway endpoint must have a valid host and port") from None
        if (parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password
                or parsed.path not in {"", "/"} or parsed.query or parsed.fragment or port == 0):
            raise ContractError("gateway endpoint must be an HTTPS authority without credentials or path")
        if not isinstance(timeout, (float, int)) or isinstance(timeout, bool) or not 0 < timeout <= 60:
            raise ContractError("RPC timeout must be between zero and 60 seconds")
        try:
            import grpc
            from google.protobuf.json_format import MessageToDict, ParseDict, ParseError
            from openshell._proto import openshell_pb2, openshell_pb2_grpc
        except ImportError:
            raise ContractError("install the generated Python SDK from the pinned OpenShell source") from None
        try:
            roots = Path(ca_file).read_bytes()
            cert = Path(certificate_file).read_bytes()
            key = Path(key_file).read_bytes()
            if not roots or not cert or not key:
                raise ValueError()
        except (OSError, ValueError):
            raise ContractError("gateway CA and private client identity files are required") from None
        self.grpc, self.pb2 = grpc, openshell_pb2
        self.parse, self.serialize = ParseDict, MessageToDict
        self.parse_error = ParseError
        self.timeout = timeout
        target = parsed.netloc
        self.channel = grpc.secure_channel(target, grpc.ssl_channel_credentials(roots, key, cert))
        self.stub = openshell_pb2_grpc.OpenShellStub(self.channel)

    def call(self, method, request):
        if method not in RPC_METHODS:
            raise ContractError("RPC is outside the reconciler allowlist")
        try:
            message = self.parse(request, getattr(self.pb2, method + "Request")(), ignore_unknown_fields=False)
        except (self.parse_error, ValueError, TypeError, AttributeError):
            raise ContractError("request does not match the pinned OpenShell protobuf API") from None
        try:
            response = getattr(self.stub, method)(message, timeout=self.timeout)
        except self.grpc.RpcError as exc:
            raise RpcError(exc.code().name) from None
        return self.serialize(response, preserving_proto_field_name=True)

    def close(self):
        self.channel.close()


class ApiError(Exception):
    """Only the numeric HTTP code crosses the client boundary."""

    def __init__(self, code=0):
        self.code = code if type(code) is int and 0 <= code <= 599 else 0
        super().__init__(f"Kubernetes API failure ({self.code})")


class InputError(Exception):
    def __init__(self, reason):
        self.reason = reason
        super().__init__(reason)


def load_unique_json(raw):
    """Decode JSON without accepting repeated object keys."""

    def unique(pairs):
        value = {}
        for key, item in pairs:
            if key in value:
                raise ValueError()
            value[key] = item
        return value
    return json.loads(raw, object_pairs_hook=unique)


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None  # Never forward the projected bearer token to another URL.


class KubernetesClient:
    """Verified HTTPS with a rotating projected token and no redirects.

    Callers constrain resource paths; Kubernetes RBAC constrains authorization.
    API responses/error bodies and bearer tokens are never included in errors.
    """

    def __init__(self, server, ca_file, token_file, *, timeout=20, opener=None):
        try:
            url = urlsplit(server)
            port = url.port
        except (TypeError, ValueError):
            raise ContractError("Kubernetes API server must be an HTTPS authority") from None
        if (url.scheme != "https" or not url.hostname or url.username or url.password
                or url.path not in {"", "/"} or url.query or url.fragment or port == 0
                or any(c.isspace() for c in server)):
            raise ContractError("Kubernetes API server must be an HTTPS authority")
        if type(timeout) not in {int, float} or not 0 < timeout <= 45:
            raise ContractError("API timeout must be between zero and 45 seconds")
        try:
            self.context = ssl.create_default_context(cafile=str(ca_file))
        except (OSError, ssl.SSLError):
            raise ContractError("a valid Kubernetes CA file is required") from None
        self.server = server.rstrip("/")
        self.token_file, self.timeout = Path(token_file), timeout
        if opener is None:
            verified = build_opener(HTTPSHandler(context=self.context), _NoRedirect())
            opener = lambda request, **kwargs: verified.open(request, timeout=kwargs["timeout"])
        self.opener = opener

    def _open(self, method, path, body=None, *, timeout=None):
        try:
            token = self.token_file.read_text().strip()
            if not token or any(c.isspace() for c in token):
                raise ValueError()
        except (OSError, ValueError):
            raise ApiError() from None
        headers = {"Authorization": "Bearer " + token, "Accept": "application/json"}
        raw = None if body is None else canonical(body).encode()
        if raw is not None:
            if len(raw) > MAX_BODY:
                raise ApiError()
            headers["Content-Type"] = "application/json"
        request = Request(self.server + path, data=raw, headers=headers, method=method)
        try:
            return self.opener(request, context=self.context, timeout=timeout or self.timeout)
        except HTTPError as exc:
            code = exc.code
            exc.close()
            raise ApiError(code) from None
        except (OSError, URLError, ValueError):
            raise ApiError() from None

    @staticmethod
    def _json(response):
        try:
            raw = response.read(MAX_BODY + 1)
            if len(raw) > MAX_BODY:
                raise ValueError()
            value = json.loads(raw)
            if not isinstance(value, dict):
                raise ValueError()
            return value
        except (OSError, ValueError, UnicodeError, RecursionError):
            raise ApiError() from None

    def request(self, method, path, body=None):
        with self._open(method, path, body) as response:
            return self._json(response)


class KubernetesResourceVerifier:
    """Verify identities and default stock driver attachment approval labels.

    `verify_boundary` is mandatory: integration must separately prove its native
    CNI/admission enforcement prerequisite. Checking a label is not such proof.
    The OpenShell driver still performs its own admission at create/restart.
    """

    def __init__(self, read_json, verify_boundary, *, owner_label=None):
        if not callable(read_json) or not callable(verify_boundary):
            raise ContractError("resource reader and boundary verifier are required")
        self.read, self.verify_boundary = read_json, verify_boundary
        self.owner_label = owner_label

    @staticmethod
    def _identity(obj, uid):
        metadata = obj.get("metadata", {})
        if metadata.get("uid") != uid or metadata.get("deletionTimestamp"):
            raise ContractError("Kubernetes resource replaced or deleting")
        return metadata

    def verify_shutdown(self, plan):
        """Shutdown checks namespace identity, not renewed attachment permission.

        The reconciler still checks authenticated gateway identity and retained
        workspace/sandbox IDs. This method grants no create/start capability.
        """
        namespace = self.read("namespace", plan["namespace"])
        meta = self._identity(namespace, plan["namespaceUID"])
        if meta.get("labels", {}).get(OWNER) != (self.owner_label or plan["ownerID"]):
            raise ContractError("runtime namespace belongs to another installation")

    def __call__(self, plan):
        self.verify_boundary(plan)
        self.verify_attachments(plan)

    def verify_attachments(self, plan):
        """Frontend-owned Running passes already verified the boundary before opening the gateway."""
        self.verify_shutdown(plan)
        for reference in plan["claims"]:
            obj = self.read("persistentvolumeclaim", reference["name"], plan["namespace"])
            meta = self._identity(obj, reference["uid"])
            labels = meta.get("labels", {})
            if (labels.get("openshell.ai/sandbox-attachable") != "true"
                    or labels.get("openshell.ai/sandbox-attachable-workspace") != reference["workspace"]
                    or labels.get(OWNER) != (self.owner_label or plan["ownerID"])):
                raise ContractError("PVC is not approved for this workspace and installation")
            if meta.get("ownerReferences"):
                raise ContractError("retained PVC must not have garbage-collecting owner references")
            sync = meta.get("annotations", {}).get("argocd.argoproj.io/sync-options", "")
            options = {s.strip() for s in sync.split(",")}
            required = {"Prune=false", "Delete=false"}
            conflicting = {s for s in options if s.startswith(("Prune=", "Delete="))} - required
            if not required <= options or conflicting:
                raise ContractError("retained PVC requires explicit Argo prune and application-deletion protection")
            if obj.get("spec", {}).get("volumeMode", "Filesystem") != "Filesystem":
                raise ContractError("workspace adapter requires filesystem PVCs")
            if obj.get("status", {}).get("phase") not in {"Pending", "Bound"}:
                raise ContractError("PVC is not available for binding")
        runtime = plan["runtimeClass"]
        if runtime["name"]:
            obj = self.read("runtimeclass", runtime["name"])
            meta = self._identity(obj, runtime["uid"])
            if meta.get("labels", {}).get("openshell.ai/sandbox-attachable") != "true":
                raise ContractError("RuntimeClass has not been approved")
            placement = {k: obj.get(k) for k in ("handler", "overhead", "scheduling")}
            if obj.get("handler") != "kata" or digest(placement) != runtime.get("sha256"):
                raise ContractError("RuntimeClass handler, scheduling or overhead differs from approval")
