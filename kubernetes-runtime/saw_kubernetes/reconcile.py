"""Serialized, restart-safe reconciliation over the stock OpenShell RPC surface.

The adapter implements ``call(method, request) -> response`` using protobuf-field
names. It must not retry unsafe writes itself or log request/response bodies.
"""

from __future__ import annotations

import base64
import contextlib
from contextlib import contextmanager
import copy
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import tempfile
import threading
import time
from types import SimpleNamespace
import uuid

from .adapters import (ApiError, DNS_SUBDOMAIN, GrpcGateway, InputError, KubernetesClient,
                       KubernetesResourceVerifier, RpcError, load_unique_json)
from .core import shared

from .compiler import ContractError, MANAGED, OWNER, REVISION, SOURCE_REVISION, compile_profile_files, digest, request_id


class MissingSandboxReceipt(ContractError):
    """Stopping an ambiguous create requires a verified receipt from a Running pass."""


class Busy(Exception):
    pass


class StateStore:
    """Single local/shared-filesystem writer; not a distributed Kubernetes lease."""

    def __init__(self, directory):
        self.directory = Path(directory)
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        if self.directory.is_symlink():
            raise ContractError("state directory must not be a symlink", safe_reason="ReconcilerStateRejected")
        self.path = self.directory / "state.json"

    @contextlib.contextmanager
    def locked(self):
        fd = os.open(self.directory / "reconcile.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise Busy() from None
            yield
        finally:
            os.close(fd)

    def load(self):
        if not self.path.exists():
            return {}
        if self.path.is_symlink():
            raise ContractError("state must not be a symlink", safe_reason="ReconcilerStateRejected")
        try:
            value = json.loads(self.path.read_text())
        except (ValueError, OSError):
            raise ContractError("cannot read retained reconciler state",
                                safe_reason="ReconcilerStateRejected") from None
        if not isinstance(value, dict):
            raise ContractError("retained reconciler state must be an object",
                                safe_reason="ReconcilerStateRejected")
        return value

    def save(self, value):
        fd, tmp = tempfile.mkstemp(prefix="state-", dir=self.directory)
        try:
            with os.fdopen(fd, "w") as stream:
                json.dump(value, stream, sort_keys=True)
                stream.flush(); os.fsync(stream.fileno())
            os.replace(tmp, self.path)
            dirfd = os.open(self.directory, os.O_RDONLY)
            try:
                os.fsync(dirfd)
            finally:
                os.close(dirfd)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)


class Reconciler:
    """One bounded observation/apply pass; callers schedule the next pass.

    `verify_resources(plan)` must independently read/validate current cluster
    resource identity and integration security prerequisites. It is mandatory,
    called before every pass, and must fail closed. Tests use fake resources;
    providing a no-op in a deployment is not qualification.
    """

    def __init__(self, rpc, state_directory, verify_resources, *, verify_shutdown=None, read_credential=None):
        self.rpc = rpc
        # read_credential(secret, key) -> (value, revision) from the trusted
        # namespace; called only when a value is handed to OpenShell.
        self.read_credential = read_credential
        self.credential_env = {}
        self.store = StateStore(state_directory)
        if not callable(verify_resources):
            raise ContractError("resource verifier is required", safe_reason="InvalidPlan")
        self.verify_resources = verify_resources
        self.verify_shutdown = (verify_shutdown if verify_shutdown is not None else
                                getattr(verify_resources, "verify_shutdown", verify_resources))
        if not callable(self.verify_shutdown):
            raise ContractError("shutdown identity verifier must be callable", safe_reason="InvalidPlan")

    def _get(self, method, request, field):
        try:
            response = self.rpc.call(method, request)
        except RpcError as exc:
            if exc.code == "NOT_FOUND":
                return None
            raise
        if not isinstance(response.get(field), dict):
            raise ContractError("gateway returned an invalid object", safe_reason="GatewayMismatch")
        return response[field]

    def _mutate(self, method, request, plan, generation, identity=None):
        body = copy.deepcopy(request)
        # `identity` replaces a request that carries a credential value, so the
        # idempotency key never depends on the secret itself.
        body["request_id"] = request_id(plan["ownerID"], method,
                                        {"request": request if identity is None else identity,
                                         "generation": generation})
        try:
            return self.rpc.call(method, body)
        except RpcError as exc:
            if exc.code != "ALREADY_EXISTS":
                raise
        # Observe on the next pass, including ALREADY_EXISTS and ambiguous
        # timeouts. Never assume the mutation response proves convergence.

    def _identity(self, kind, workspace, name, obj, plan, state, default=False, *, persist=True):
        meta = obj.get("metadata", {})
        labels = meta.get("labels", {})
        if meta.get("deletion_time"):
            raise ContractError("managed object is being deleted", safe_reason="IdentityConflict")
        if meta.get("name") != name or not meta.get("id"):
            raise ContractError("gateway object identity is missing or changed", safe_reason="IdentityConflict")
        if kind != "workspace" and meta.get("workspace", "default") != workspace:
            raise ContractError("gateway object is in the wrong workspace", safe_reason="IdentityConflict")
        if not default and (labels.get(OWNER) != plan["ownerID"] or labels.get(MANAGED) != "kubernetes-runtime"):
            raise ContractError("refusing to adopt an object owned by another installation",
                                safe_reason="IdentityConflict")
        key = f"{kind}/{workspace}/{name}"
        previous = state.get("objectIDs", {}).get(key)
        if previous is not None and previous != meta["id"]:
            raise ContractError("same-name replacement detected; explicit recovery is required",
                                safe_reason="IdentityConflict")
        if persist:
            state.setdefault("objectIDs", {})[key] = meta["id"]
            self.store.save(state)

    @staticmethod
    def _sandbox_spec_matches(actual, desired):
        # The pinned gateway adds provider_attachment_epoch and normalizes an
        # unspecified restart policy to Never during create (grpc/sandbox.rs).
        # Policy is governed by the platform, not compiled by this adapter;
        # do not confuse that policy with permission to add other spec fields.
        allowed = {"template", "providers", "command", "tty", "policy",
                   "provider_attachment_epoch", "restart_policy", "environment",
                   "resource_requirements", "log_level"}
        if not isinstance(actual, dict) or set(actual) - allowed:
            return False
        if any(actual.get(field) for field in ["environment", "resource_requirements", "log_level"]):
            return False
        if actual.get("restart_policy", "SANDBOX_RESTART_POLICY_NEVER") != "SANDBOX_RESTART_POLICY_NEVER":
            return False
        for field in ["template", "providers", "command", "tty"]:
            default = False if field == "tty" else ([] if field == "providers" else None)
            if actual.get(field, default) != desired[field]:
                return False
        return True

    def reconcile(self, plan, *, generation, desired_state="Running"):
        if type(generation) is not int or generation < 1 or desired_state not in {"Running", "Stopped"}:
            raise ContractError("a positive intent generation and Running/Stopped state are required",
                                safe_reason="InvalidIntent")
        body = {k: v for k, v in plan.items() if k != "revision"}
        if plan.get("sourceRevision") != SOURCE_REVISION or plan.get("schemaVersion") != 1 or digest(body) != plan.get("revision"):
            raise ContractError("invalid or modified compiled plan", safe_reason="InvalidPlan")
        if plan.get("mode") not in ("container", "kata") or plan.get("requestedPlacement") != {
                "supervisor": "confidential" if plan.get("confidential") else "container", "workload": plan["mode"]}:
            raise ContractError("compiled supervisor placement differs from its approval",
                                safe_reason="PlacementRejected")
        with self.store.locked():
            state = self.store.load()
            identity = {key: plan[key] for key in ["ownerID", "namespaceUID", "ownerSubject", "mode"]}
            if state and state.get("identity") != identity:
                raise ContractError("workspace identity, owner and deployment mode are immutable",
                                    safe_reason="IdentityConflict")
            if state.get("pendingProxyProviders") or state.get("proxyProviderRevisions"):
                # Providers created through the removed credential proxy cannot
                # be adopted: their revisions and credentials are not ours.
                raise ContractError("workspace was enrolled with the SAW credential proxy; "
                                    "start a new generation to re-enroll it", safe_reason="ReenrollRequired")
            previous = state.get("intent", {})
            intent = {"generation": generation, "revision": plan["revision"], "desiredState": desired_state}
            if previous.get("generation", 0) > generation or (previous.get("generation") == generation and previous != intent):
                raise ContractError("stale generation or conflicting intent at the same generation",
                                    safe_reason="StaleIntent")
            (self.verify_shutdown if desired_state == "Stopped" else self.verify_resources)(plan)
            state.update(identity=identity, intent=intent)
            self.store.save(state)
            try:
                return self._pass(plan, state, generation, desired_state)
            except RpcError as exc:
                attempts = min(state.get("transientAttempts", 0) + 1, 8)
                state["transientAttempts"] = attempts
                self.store.save(state)
                if exc.code in {"UNAVAILABLE", "DEADLINE_EXCEEDED", "ABORTED", "RESOURCE_EXHAUSTED"}:
                    return self._status(plan, generation, "Retry", reason=exc.code,
                                        retry_after_seconds=min(2 ** attempts, 60))
                raise

    @staticmethod
    def _status(plan, generation, phase, **extra):
        return {"observedGeneration": generation, "desiredRevision": plan["revision"],
                "phase": phase, "requestedPlacement": plan["requestedPlacement"], **extra}

    def _pass(self, plan, state, generation, desired_state):
        info = self.rpc.call("GetGatewayInfo", {})
        if info.get("gateway_version") != plan["gatewayVersion"] or [d.get("name") for d in info.get("compute_drivers", [])] != ["kubernetes"]:
            raise ContractError("gateway version or active compute driver differs from approved inputs",
                                safe_reason="GatewayMismatch")
        if desired_state == "Stopped":
            return self._stop_pass(plan, state, generation)
        retired = plan.get("retiredSandboxes", {})
        if retired:
            refs = {"sandbox/" + name for name in retired}
            if any(state.get("objectIDs", {}).get("sandbox/" + k) != v for k, v in retired.items()):
                raise ContractError("refusing to stop a sandbox without its recorded identity",
                                    safe_reason="SandboxStateMismatch")
            pending = self._stop_references(refs, plan, state, generation)
            if pending:
                return self._status(plan, generation, "Pending", pending=pending, retry_after_seconds=5)
        for provider_type in sorted({p["type"] for w in plan["workspaces"] for p in w["providers"]}):
            # Resolve platform scope explicitly (workspace_scope omitted). A
            # workspace administrator's same-name custom profile is not enough.
            profile = self.rpc.call("GetProviderProfile", {"id": provider_type}).get("profile", {})
            credentialed = any((p.get("credentialRef") or p.get("confidentialCredentialRef")) for w in plan["workspaces"] for p in w["providers"]
                               if p["type"] == provider_type)
            if credentialed:
                # Trust the governance interceptor, as VM workspaces do: every
                # gateway takes its provider profiles from it (vended from Git)
                # and it refuses providers that do not use one; the supervisor
                # sends the key only to that profile's endpoints.
                slots = profile.get("credentials", [])
                if (profile.get("id") != provider_type or len(slots) != 1
                        or not slots[0].get("env_vars")):
                    raise ContractError("provider profile must declare exactly one credential",
                                        safe_reason="ProviderProfileMismatch")
                self.credential_env[provider_type] = slots[0]["env_vars"][0]
                continue
            # Keyless: the interceptor's profile, used as served (as on VMs);
            # it must not expect a key the provider will never be given.
            if profile.get("id") != provider_type or profile.get("credentials"):
                raise ContractError("provider profile is not a credential-free profile",
                                    safe_reason="ProviderProfileMismatch")
        pending = []
        adapter = SimpleNamespace(
            prepare_workspace=lambda ws: self._prepare_workspace(ws, plan, state, generation, pending),
            apply_provider=lambda ws, provider: self._apply_provider(ws, provider, plan, state, generation, pending),
            apply_sandbox=lambda ws, sandbox: self._apply_sandbox(
                ws, sandbox, plan, state, generation, desired_state, pending))
        for ws in plan["workspaces"]:
            shared.apply_workspace_sequence(ws, ws["providers"], ws["sandboxes"], adapter)
        state["transientAttempts"] = 0
        self.store.save(state)
        return self._status(plan, generation, "Pending" if pending else
                            ("GenericReady" if desired_state == "Running" else "Stopped"),
                            pending=pending, retry_after_seconds=5 if pending else 0)

    def _stop_pass(self, plan, state, generation):
        """Only stop previously observed IDs; never create or repair dependencies.

        Include retained sandboxes removed from current desired membership.
        Revoked PVC approval or a failed policy prerequisite must not require
        restarting a workload merely to regain the ability to stop it.
        """
        ids = state.get("objectIDs", {})
        references = {f"sandbox/{ws['name']}/{sb['name']}"
                      for ws in plan["workspaces"] for sb in ws["sandboxes"]}
        references.update(key for key in ids if key.startswith("sandbox/"))
        pending = self._stop_references(references, plan, state, generation)
        state["transientAttempts"] = 0
        self.store.save(state)
        return self._status(plan, generation, "Pending" if pending else "Stopped",
                            pending=pending, retry_after_seconds=5 if pending else 0)

    def _stop_references(self, references, plan, state, generation):
        ids = state.get("objectIDs", {})
        pending = []
        for ref in sorted(references):
            _, workspace, name = ref.split("/")
            scope = {"workspace_scope": {"workspace": workspace}}
            sandbox = self._get("GetSandbox", {**scope, "name": name}, "sandbox")
            if sandbox is None:
                continue  # No resource is created to satisfy Stopped intent.
            workspace_obj = self._get("GetWorkspace", {"name": workspace}, "workspace")
            workspace_ref = f"workspace//{workspace}"
            if ref not in ids and ref in state.get("pendingSandboxCreates", {}):
                raise MissingSandboxReceipt("start to recover the sandbox creation receipt before stopping",
                                            safe_reason="SandboxStateMismatch")
            if (ref not in ids or workspace_ref not in ids or workspace_obj is None
                    or sandbox.get("metadata", {}).get("id") != ids[ref]
                    or workspace_obj.get("metadata", {}).get("id") != ids[workspace_ref]):
                raise ContractError("shutdown refuses unrecorded or replaced workspace/sandbox identity",
                                    safe_reason="IdentityConflict")
            self._identity("workspace", "", workspace, workspace_obj, plan, state, default=workspace == "default")
            self._identity("sandbox", workspace, name, sandbox, plan, state)
            phase = sandbox.get("status", {}).get("phase")
            if phase == "SANDBOX_PHASE_STOPPED":
                continue
            if phase not in {"SANDBOX_PHASE_READY", "SANDBOX_PHASE_ERROR"}:
                pending.append(ref)
                continue
            self._mutate("StopSandbox", {**scope, "name": name}, plan, generation)
            pending.append(ref)
        return pending

    def _prepare_workspace(self, ws, plan, state, generation, pending):
        scope = {"workspace_scope": {"workspace": ws["name"]}}
        obj = self._get("GetWorkspace", {"name": ws["name"]}, "workspace")
        if obj is None:
            if ws["name"] == "default":
                raise ContractError("gateway default workspace is missing", safe_reason="WorkspaceRejected")
            self._mutate("CreateWorkspace", {"name": ws["name"], "labels": {
                MANAGED: "kubernetes-runtime", OWNER: plan["ownerID"]}}, plan, generation)
            pending.append(f"workspace/{ws['name']}")
            return False
        self._identity("workspace", "", ws["name"], obj, plan, state, default=ws["name"] == "default")
        if obj.get("status", {}).get("phase") != "WORKSPACE_PHASE_ACTIVE":
            pending.append(f"workspace/{ws['name']}")
            return False
        members = self.workspace_members(ws["name"])
        member = members.get(plan["ownerSubject"])
        if member is None:
            self._mutate("AddWorkspaceMember", {**scope, "principal_subject": plan["ownerSubject"],
                "role": "WORKSPACE_ROLE_ADMIN"}, plan, generation)
            pending.append(f"membership/{ws['name']}")
            return False
        if member != "WORKSPACE_ROLE_ADMIN":
            raise ContractError("existing owner membership has unexpected role",
                                safe_reason="WorkspaceRejected")
        return True

    def workspace_members(self, workspace):
        scope = {"workspace_scope": {"workspace": workspace}}
        members, token, tokens = {}, "", set()
        while True:
            response = self.rpc.call("ListWorkspaceMembers", {**scope, "page_size": 100, "page_token": token})
            for member in response.get("members", []):
                subject, role = member["principal_subject"], member["role"]
                if members.setdefault(subject, role) != role:
                    raise ContractError("conflicting workspace roles", safe_reason="WorkspaceRejected")
            token = response.get("next_page_token", "")
            if not token:
                return members
            if token in tokens or len(tokens) >= 100:
                raise ContractError("invalid membership pagination", safe_reason="WorkspaceRejected")
            tokens.add(token)

    def grant_relay(self, plan, workspace, subject):
        """Bind a verified relay only to a retained workspace with its verified owner."""
        with self.store.locked():
            state = self.store.load()
            identifier = state.get("objectIDs", {}).get(f"workspace//{workspace}")
            active = self._get("GetWorkspace", {"name": workspace}, "workspace")
            if not identifier or not active or active.get("metadata", {}).get("id") != identifier:
                raise ContractError("relay requires the retained workspace identity", safe_reason="IdentityConflict")
            self._identity("workspace", "", workspace, active, plan, state,
                           default=workspace == "default", persist=False)
            members = self.workspace_members(workspace)
            if (subject == plan["ownerSubject"] or members.get(plan["ownerSubject"]) != "WORKSPACE_ROLE_ADMIN"
                    or members.get(subject) not in (None, "WORKSPACE_ROLE_USER")):
                raise ContractError("relay or owner membership conflicts", safe_reason="IdentityConflict")
            if subject not in members:
                self.rpc.call("AddWorkspaceMember", {"workspace_scope": {"workspace": workspace},
                    "principal_subject": subject, "role": "WORKSPACE_ROLE_USER",
                    "request_id": request_id(identifier, "relay-user", subject)})
            if self.workspace_members(workspace).get(subject) != "WORKSPACE_ROLE_USER":
                raise ContractError("relay membership is pending", safe_reason="RelayPending")

    def _apply_provider(self, ws, provider, plan, state, generation, pending):
        scope = {"workspace_scope": {"workspace": ws["name"]}}
        pname = provider["metadata"]["name"]
        reference = f"{ws['name']}/{pname}"
        confidential = provider.get("confidentialCredentialRef")
        if confidential and (provider.get("credentialRef") or provider.get("refresh")):
            raise ContractError("confidential credentials cannot use a Secret or refresh fallback")
        ref = confidential or provider.get("credentialRef")
        refresh = provider.get("refresh")
        # Only OpenShell Provider fields go to the gateway; it rejects unknown ones.
        request = {k: v for k, v in provider.items() if k not in ("credentialRef", "confidentialCredentialRef", "refresh")}
        source = None
        if confidential:
            request["credentials"] = {self.credential_env[provider["type"]]: confidential["uri"]}
            source = confidential["revision"]
        elif ref:
            if not callable(self.read_credential):
                raise ContractError("no credential source configured", safe_reason="ProviderRejected")
            if refresh:
                # The Secret holds only refresh material; OpenShell mints the
                # access token, so the provider starts without a value and the
                # material's Secret revision is the source.
                _, source = self.read_credential(ref["secret"], refresh["material"][0])
            else:
                value, source = self.read_credential(ref["secret"], ref["key"])
                request["credentials"] = {self.credential_env[provider["type"]]: value}
        # What we record and key requests on: the plan entry (a reference, never
        # the value) plus the Secret revision the value came from.
        identity = {"provider": provider, "source": source}
        existing = self._get("GetProvider", {**scope, "name": pname}, "provider")
        # Persist intent before the RPC: a committed create can outlive the
        # connection (or this process). The pinned gateway durably replays the
        # same caller/request ID/payload and checks the recorded object revision.
        # A subsequent GetProvider, even with our labels, is not a create receipt.
        creations = state.setdefault("pendingProviders", {})
        intent = creations.get(reference)
        if intent is not None and (not isinstance(intent, dict)
                or intent.get("request") != digest(identity)
                or type(intent.get("generation")) is not int or intent["generation"] < 1):
            raise ContractError("pending provider creation changed; explicit recovery is required",
                                safe_reason="ProviderRejected")
        revisions = state.setdefault("providerRevisions", {})
        if existing is None or intent is not None:
            if ref and intent is None:
                intent = {"request": digest(identity), "generation": generation}
                creations[reference] = intent
                self.store.save(state)
            reply = self._mutate("CreateProvider", {**scope, "provider": request}, plan,
                                 intent["generation"] if intent else generation,
                                 identity=identity if ref else None)
            if ref and reply:
                self._record_provider(ws, pname, reply, plan, state, identity)
                creations.pop(reference, None)
                self.store.save(state)
            elif existing is not None:
                raise ContractError("provider creation receipt unavailable; explicit recovery is required",
                                    safe_reason="ProviderRejected")
            if existing is None:
                pending.append(f"provider/{reference}")
                return False
        self._identity("provider", ws["name"], pname, existing, plan, state)
        expected_credentials = {}
        updates = state.setdefault("pendingProviderUpdates", {})
        update = updates.get(reference)
        if ref and update is not None:
            # A credential update was sent but its reply was lost. If the
            # provider moved on from the version we updated, that update (or
            # its replay) applied: record it, as long as the provider still has
            # exactly our credential slot. Otherwise it is resent below.
            current = existing["metadata"].get("resource_version")
            if current != update.get("from"):
                if (existing.get("type") != provider["type"] or existing.get("config")
                        or existing.get("credentials", {}) != dict.fromkeys(request.get("credentials", {}), "REDACTED")
                        or update.get("provider") != digest(provider)):
                    raise ContractError("provider changed during a credential update; explicit recovery is required",
                                        safe_reason="ProviderRejected")
                revisions[reference] = {"version": current, "provider": digest(provider),
                                        "source": update.get("source")}
                updates.pop(reference)
                self.store.save(state)
        if ref:
            recorded = revisions.get(reference, {})
            # OpenShell rewrites a refreshed provider (each minted token bumps
            # its version), so only a static credential pins the version.
            if (recorded.get("provider") != digest(provider)
                    or (not refresh and recorded.get("version") != existing["metadata"].get("resource_version"))):
                raise ContractError("provider ownership or credential revision requires explicit recovery",
                                    safe_reason="ProviderRejected")
            if recorded.get("source") != source and not refresh:
                # The Secret rotated: hand OpenShell the new value. Persist the
                # intent first, as for creates; a lost reply is resolved above.
                updates[reference] = {"provider": digest(provider), "source": source,
                                      "from": existing["metadata"].get("resource_version")}
                self.store.save(state)
                reply = self._mutate("UpdateProvider", {**scope, "provider": request}, plan, generation,
                                     identity=identity)
                if reply:
                    self._record_provider(ws, pname, reply, plan, state, identity)
                    updates.pop(reference, None)
                    self.store.save(state)
                pending.append(f"provider/{reference}")
                return False
            if refresh:
                if not self._apply_refresh(ws, provider, plan, state, generation, source, pending):
                    return False
                # Either nothing yet or the one token OpenShell minted.
                minted = {self.credential_env[provider["type"]]: "REDACTED"}
                expected_credentials = minted if existing.get("credentials") else {}
            else:
                expected_credentials = dict.fromkeys(request["credentials"], "REDACTED")
        if (existing.get("type") != provider["type"] or existing.get("config") or existing.get("profile_workspace")
                or existing.get("credentials", {}) != expected_credentials):
            raise ContractError("provider drift or unexpected credential state requires explicit recovery",
                                safe_reason="ProviderRejected")
        return True

    def _apply_refresh(self, ws, provider, plan, state, generation, source, pending):
        """Hand OpenShell the refresh material once per Secret revision.

        OpenShell then refreshes the access token itself and keeps any rotated
        refresh token; re-sending the Secret's original one would undo that.
        A revision counts as configured only once the gateway's refresh status
        shows the credential without an error. Until then a missing status
        entry is pending, and a configure whose reply was lost is sent again
        (same request ID, so the gateway replays rather than repeats it).
        """
        scope = {"workspace_scope": {"workspace": ws["name"]}}
        pname = provider["metadata"]["name"]
        reference = f"{ws['name']}/{pname}"
        key = self.credential_env[provider["type"]]
        configured = state.setdefault("refreshConfigured", {})
        sent = state.setdefault("refreshSent", {})
        if configured.get(reference) != source:
            attempt = sent.get(reference) or {}
            if attempt.get("source") != source or not attempt.get("acknowledged"):
                ref, refresh = provider["credentialRef"], provider["refresh"]
                material = {}
                for name in refresh["material"]:
                    value, revision = self.read_credential(ref["secret"], name)
                    if revision != source:
                        pending.append(f"provider/{reference}")
                        return False  # the Secret changed while reading; next pass
                    material[name] = value
                request = {**scope, "provider": pname, "credential_key": key,
                           "strategy": "PROVIDER_CREDENTIAL_REFRESH_STRATEGY_" + refresh["strategy"].upper(),
                           "material": material, "secret_material_keys": sorted(material)}
                identity = {"refresh": provider, "source": source}
                configure = self._mutate("ConfigureProviderRefresh", request, plan, generation, identity=identity)
                rotate = self._mutate("RotateProviderCredential",
                                      {**scope, "provider": pname, "credential_key": key},
                                      plan, generation, identity=identity)
                # Both returned: a reply, or ALREADY_EXISTS (_mutate returns None
                # for that only; every other failure raises before this line,
                # so a lost reply is resent with the same request ID). Observe
                # the refresh status from here on; never resend into ALREADY_EXISTS.
                sent[reference] = {"source": source, "acknowledged": True}
                self.store.save(state)
                pending.append(f"provider/{reference}")
                return False
        status = self.rpc.call("GetProviderRefreshStatus", {**scope, "provider": pname, "credential_key": key})
        entries = [c for c in status.get("credentials", []) if c.get("credential_key") == key]
        if any(c.get("last_error") or c.get("failure_code") for c in entries):
            raise ContractError("provider credential refresh is failing; see the gateway's refresh status",
                                safe_reason="ProviderRefreshFailed")
        if not entries:
            if configured.get(reference) == source:
                # It was working and the gateway no longer has it: refreshing stopped.
                raise ContractError("provider credential refresh is no longer configured at the gateway",
                                    safe_reason="ProviderRefreshFailed")
            pending.append(f"provider/{reference}")   # status not populated yet
            return False
        if configured.get(reference) != source:
            configured[reference] = source
            sent.pop(reference, None)
            self.store.save(state)
        return True

    def _record_provider(self, ws, pname, reply, plan, state, identity):
        created = reply.get("provider", {})
        self._identity("provider", ws["name"], pname, created, plan, state)
        version = created.get("metadata", {}).get("resource_version")
        if not version:
            raise ContractError("missing provider revision", safe_reason="ProviderRejected")
        state.setdefault("providerRevisions", {})[f"{ws['name']}/{pname}"] = {
            "version": version, "provider": digest(identity["provider"]), "source": identity["source"]}

    def _apply_sandbox(self, ws, sandbox, plan, state, generation, desired_state, pending):
        scope = {"workspace_scope": {"workspace": ws["name"]}}
        sname = sandbox["name"]
        ref = f"sandbox/{ws['name']}/{sname}"
        existing = self._get("GetSandbox", {**scope, "name": sname}, "sandbox")
        creates = state.setdefault("pendingSandboxCreates", {})
        pending_create = creates.get(ref)
        if existing is None or pending_create is not None:
            if existing is None and ref in state.get("objectIDs", {}):
                raise ContractError("managed sandbox disappeared; refuse implicit recreation",
                                    safe_reason="SandboxStateMismatch")
            if desired_state == "Stopped":
                pending.append(ref)
                return False
            body = {**scope, **sandbox}
            signature = digest(body)
            if pending_create is None:
                pending_create = {"generation": generation, "digest": signature}
                creates[ref] = pending_create
                self.store.save(state)
            if (not isinstance(pending_create, dict) or pending_create.get("digest") != signature
                    or type(pending_create.get("generation")) is not int or pending_create["generation"] < 1):
                raise ContractError("unacknowledged sandbox create changed; explicit recovery required",
                                    safe_reason="SandboxStateMismatch")
            reply = self._mutate("CreateSandbox", body, plan, pending_create["generation"])
            created = (reply or {}).get("sandbox")
            if not isinstance(created, dict):
                raise ContractError("sandbox creation receipt unavailable; explicit recovery required",
                                    safe_reason="SandboxStateMismatch")
            if existing and existing["metadata"]["id"] != created.get("metadata", {}).get("id"):
                raise ContractError("same-name replacement detected during create replay",
                                    safe_reason="IdentityConflict")
            self._verify_sandbox(created, sandbox)
            self._identity("sandbox", ws["name"], sname, created, plan, state)
            del creates[ref]
            self.store.save(state)
            pending.append(ref)
            return False
        self._verify_sandbox(existing, sandbox)
        status = existing.get("status", {})
        phase = status.get("phase")
        provisioning = status.get("provisioning", {})
        timeout = provisioning.get("timeout_time")
        recover = (desired_state == "Running" and plan["mode"] == "kata"
                   and phase == "SANDBOX_PHASE_ERROR" and timeout)
        if recover and ref not in state.get("objectIDs", {}):
            raise ContractError("timed-out sandbox has no recorded identity",
                                safe_reason="SandboxStateMismatch")
        self._identity("sandbox", ws["name"], sname, existing, plan, state)
        if recover:
            # StartSandbox can recreate missing compute under the retained ID
            # once the gateway has reclaimed the timed-out attempt.
            if provisioning.get("cleanup_completed_time") and not provisioning.get("driver_operation_pending"):
                body = {**scope, "name": sname}
                self._mutate("StartSandbox", body, plan, generation,
                             identity={**body, "timeout": timeout})
            pending.append(ref)
            return False
        if phase == "SANDBOX_PHASE_ERROR":
            raise ContractError("sandbox reports an error; inspect through authorized diagnostics",
                                safe_reason="SandboxRejected")
        target = "SANDBOX_PHASE_READY" if desired_state == "Running" else "SANDBOX_PHASE_STOPPED"
        if phase == target:
            return True
        if desired_state == "Running" and phase == "SANDBOX_PHASE_STOPPED":
            self._mutate("StartSandbox", {**scope, "name": sname}, plan, generation)
        elif desired_state == "Stopped" and phase == "SANDBOX_PHASE_READY":
            self._mutate("StopSandbox", {**scope, "name": sname}, plan, generation)
        pending.append(ref)
        return False

    def _verify_sandbox(self, observed, desired):
        if not self._sandbox_spec_matches(observed.get("spec", {}), desired["spec"]):
            raise ContractError("sandbox configuration drift; migration is not implemented",
                                safe_reason="SandboxDrift")
        if observed.get("metadata", {}).get("annotations", {}).get(REVISION) != desired["annotations"][REVISION]:
            raise ContractError("sandbox desired revision mismatch", safe_reason="SandboxDrift")
DESIRED = "saw-workspace-desired"
OWNER_SOURCE = "saw-owner-subject"
BOM = "saw-bom-profiles"
STATUS = "saw-runtime-status"
IDLE_SECONDS = 30
PENDING_SECONDS = 5
BOUNDARY_IDLE_SECONDS = 60
BOUNDARY_MUTATION_SECONDS = 10
ADMISSION_SUFFIXES = ("sandbox-pods", "sandbox-templates", "driver-secrets", "bootstrap-writes",
                      "driver-pod-deletes", "driver-services", "driver-network-policies")


def fail(reason):
    raise InputError(reason)


def identifier(value):
    if not isinstance(value, str) or str(uuid.UUID(value)) != value or not uuid.UUID(value).int:
        fail("IdentityConflict")
    return value


def resource_name(value):
    if not isinstance(value, str) or not DNS_SUBDOMAIN.fullmatch(value):
        fail("InvalidInputs")
    return value


def relay_configmap(namespace, slot):
    return "saw-relay-subject-" + hashlib.sha256(f"{namespace}/{slot}".encode()).hexdigest()[:16]


class MountedGateway:
    def __init__(self, endpoint, directory, factory=GrpcGateway):
        self.endpoint, self.directory, self.factory = endpoint, Path(directory), factory

    @contextmanager
    def open(self):
        # Use one kubelet AtomicWriter generation even if ..data changes while
        # reading. A concurrent cleanup is retried on the next pass.
        try:
            root = self.directory.resolve(strict=True)
            generation = (root / "..data").resolve(strict=True)
            if generation.parent != root or not generation.is_dir():
                fail("ClientCertificatePending")
            gateway = self.factory(self.endpoint, *(generation / k for k in ("ca.crt", "tls.crt", "tls.key")))
        except (OSError, ContractError):
            fail("ClientCertificatePending")
        try:
            yield gateway
        finally:
            gateway.close()


class GuardedGateway:
    def __init__(self, gateway, check):
        self.gateway, self.check = gateway, check

    def call(self, method, request):
        if not method.startswith(("Get", "List")):
            self.check()
        return self.gateway.call(method, request)


class MountedController:
    def __init__(self, config, api, state_directory, identity_directory, *,
                 gateway_factory=GrpcGateway, verify_boundary=None, gate_directory="/gates"):
        self.config, self.api = config, api
        self.namespace = resource_name(config["namespace"])
        self.gateway_name = resource_name(config["gateway"])
        if not self.namespace.startswith("saw-") or self.gateway_name != self.namespace + "-gateway":
            fail("InvalidInputs")
        self.base = "/api/v1/namespaces/" + self.namespace
        self.state = StateStore(Path(state_directory) / "frontend")
        self.core_state = Path(state_directory) / "core"
        self.gate_directory = Path(gate_directory)
        self.connection = MountedGateway(f"https://{self.gateway_name}.{self.namespace}.svc:8080",
                                         identity_directory, gateway_factory)
        self.verify_boundary = verify_boundary or self._verify_boundary
        self.boundary_cache = None
        self.monotonic = time.monotonic
        self.credentials = {}
        compiler = config["compiler"]
        secret_bindings = [] if "confidential" in compiler else compiler.get("credentialBindings", [])
        for binding in secret_bindings:
            secret = resource_name(binding["secret"])
            if secret.startswith((self.gateway_name + "-", "ui-", "os-", "openshell-")):
                fail("ProviderRejected")
            keys = self.credentials.setdefault(secret, set())
            keys.add(binding["key"])
            if binding.get("refresh") == "oauth2_refresh_token":
                keys.update(("client_id", "client_secret", "refresh_token"))

    def _cm(self, name):
        return self.base + "/configmaps/" + name

    def _read(self, path):
        obj = self.api.request("GET", path)
        meta = obj.get("metadata", {})
        scope = re.search(r"/namespaces/([^/]+)/", path)
        namespace = scope[1] if scope else self.namespace
        # Cluster-scoped objects have no metadata.namespace.
        if (meta.get("deletionTimestamp") or not meta.get("uid") or not meta.get("resourceVersion")
                or meta.get("name") != path.rsplit("/", 1)[-1]
                or meta.get("namespace", namespace) != namespace):
            fail("IdentityConflict")
        return obj

    def _verify_boundary(self, observations):
        def rule(group, kind, name):
            path = f"/apis/{group}/{kind}/{name}"
            obj = observations[path] = self._read(path)
            status = obj.get("status", {})
            if (status.get("typeChecking", {}).get("expressionWarnings")
                    or any(condition.get("status") != "True" for condition in status.get("conditions", [])
                           if condition.get("type", "").lower().startswith("ready"))):
                fail("BoundaryPending")
            return obj["spec"]

        network = f"networking.k8s.io/v1/namespaces/{self.namespace}"
        policy = rule(network, "networkpolicies", "default-deny")
        if (policy.get("podSelector") != {} or set(policy.get("policyTypes", [])) != {"Ingress", "Egress"}
                or policy.get("ingress") or policy.get("egress")):
            fail("BoundaryPending")
        workload = rule(network, "networkpolicies", "openshell-sandbox-workloads")
        supervisor = rule(network, "networkpolicies", "openshell-sandbox-supervisors")
        roles = {role: {"matchLabels": {"openshell.ai/boundary-role": role}}
                 for role in ("workload", "supervisor")}
        if (workload.get("podSelector") != roles["workload"] or workload.get("egress")
                or set(workload.get("policyTypes", [])) != {"Ingress", "Egress"}
                or workload.get("ingress") != [{"from": [{"podSelector": roles["supervisor"]}],
                                                "ports": [{"port": 5500, "protocol": "TCP"}]}]
                or supervisor.get("podSelector") != roles["supervisor"]
                or supervisor.get("policyTypes") != ["Egress"] or supervisor.get("egress") != [{}]):
            fail("BoundaryPending")
        selector = {"kubernetes.io/metadata.name": self.namespace}
        runtime = f"saw-{self.namespace}-runtime"
        egress = rule("policy.networking.k8s.io/v1alpha1", "adminnetworkpolicies", runtime + "-egress")
        targets = egress.get("subject", {}).get("pods", {})
        rules = egress.get("egress", [])
        if (targets.get("namespaceSelector", {}).get("matchLabels") != selector
                or targets.get("podSelector", {}).get("matchLabels") != {
                    "openshell.ai/boundary-role": "supervisor", "openshell.ai/gateway-id": self.gateway_name}
                or not rules or rules[-1] != {"name": "deny-other-egress", "action": "Deny",
                                             "to": [{"networks": ["0.0.0.0/0", "::/0"]}]}):
            fail("BoundaryPending")
        if "confidential" in self.config["compiler"]:
            trustee = resource_name(self.config["confidentialEnrollment"]["trusteeNamespace"])
            expected = {"name": "trustee-kbs", "action": "Pass", "to": [{"pods": {
                "namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": trustee}},
                "podSelector": {"matchLabels": {"app": "kbs"}},
            }}], "ports": [{"portNumber": {"protocol": "TCP", "port": 8080}}]}
            if [rule for rule in rules if rule.get("name") == "trustee-kbs"] != [expected]:
                fail("BoundaryPending")
        api = rule("policy.networking.k8s.io/v1alpha1", "adminnetworkpolicies", self.gateway_name + "-api")
        api_targets = api.get("subject", {}).get("pods", {})
        if (api_targets.get("namespaceSelector", {}).get("matchLabels") != selector
                or api_targets.get("podSelector") != {
                    "matchLabels": {"saw.redhat.com/kubernetes-api": "allow"},
                    "matchExpressions": [{"key": "openshell.ai/boundary-role", "operator": "DoesNotExist"}]}
                or not api.get("egress")):
            fail("BoundaryPending")
        for suffix in ("gateway-connectivity", "reconciler-gateway"):
            path = self.gateway_name + "-" + suffix
            if not rule(network, "networkpolicies", path).get("egress"):
                fail("BoundaryPending")
        group = "admissionregistration.k8s.io/v1"
        names = [runtime, *(self.gateway_name + "-" + suffix for suffix in ADMISSION_SUFFIXES)]
        if self.config["compiler"]["mode"] == "kata":
            names.append(runtime + "-kata")
        for name in names:
            spec = rule(group, "validatingadmissionpolicies", name)
            binding = rule(group, "validatingadmissionpolicybindings", name)
            scope = (spec.get("matchConstraints", {}) if name == runtime + "-kata"
                     else binding.get("matchResources", {}))
            if (spec.get("failurePolicy") != "Fail" or not spec.get("validations")
                    or binding.get("policyName") != name or binding.get("validationActions") != ["Deny"]
                    or scope.get("namespaceSelector", {}).get("matchLabels") != selector):
                fail("BoundaryPending")

    def _read_resource(self, kind, name, namespace=None, *, observations=None):
        if kind == "namespace" and name == self.namespace:
            path = self.base
        elif kind == "persistentvolumeclaim" and namespace == self.namespace:
            path = self.base + "/persistentvolumeclaims/" + resource_name(name)
        elif kind == "runtimeclass" and name == "saw-kata" and self.config["compiler"]["mode"] == "kata":
            path = "/apis/node.k8s.io/v1/runtimeclasses/saw-kata"
        else:
            fail("InvalidInputs")
        if observations is not None and path in observations:
            return observations[path]
        return self._read(path)

    def _credential(self, secret, key):
        if key not in self.credentials.get(secret, ()):
            fail("ProviderRejected")
        obj = self._read(self.base + "/secrets/" + secret)
        try:
            value = base64.b64decode(obj["data"][key], validate=True).decode()
            if not value:
                fail("ProviderRejected")
        except (KeyError, TypeError, ValueError):
            fail("ProviderRejected")
        return value, obj["metadata"]["resourceVersion"]

    def _verify_confidential(self, config, identity, observations):
        from .confidential import ConfidentialError, credential_bindings, verify_launches, verify_runtime

        approval = self.config["confidentialEnrollment"]
        confidential = config["confidential"]
        namespace = observations[self.base]["metadata"]
        labels = namespace.get("labels", {})
        intake = labels.get("saw.redhat.com/workspace-intake")
        if (namespace.get("deletionTimestamp") or namespace["uid"] != identity["namespace"]
                or approval["namespaceUID"] != identity["namespace"]
                or approval["ownerSubject"] != identity["subject"]
                or confidential["ownerIssuer"] != identity["issuer"]
                or confidential["hardware"] != "azure-peerpods"
                or not confidential.get("installationID")
                or confidential["installationID"] == identity["namespace"]
                or labels.get("saw.redhat.com/workspace-confidential") != "true"
                or intake not in ("git", "portal")):
            fail("IdentityConflict")
        if intake == "git" and ("registry" in approval or "saw.redhat.com/workspace-registry-uid" in namespace.get("annotations", {})):
            fail("IdentityConflict")
        if intake == "portal":
            registry = approval.get("registry")
            if not isinstance(registry, dict) or not registry.get("namespace") or not registry.get("uid"):
                fail("IdentityConflict")
            owner = self.namespace.removeprefix("saw-")
            registry_path = f"/api/v1/namespaces/{resource_name(registry['namespace'])}/configmaps/saw-ws-{owner}"
            entry = self._read(registry_path)
            metadata = entry["metadata"]
            public = load_unique_json(entry["data"]["user.json"])
            source_uid = namespace.get("annotations", {}).get("saw.redhat.com/workspace-registry-uid")
            if (metadata.get("deletionTimestamp") or metadata["uid"] != registry["uid"] or source_uid != registry["uid"]
                    or metadata.get("labels", {}).get("saw.redhat.com/deleting") == "true"
                    or public.get("name") != owner or public.get("workspaceSource") != "portal"
                    or public.get("confidential") is not True or public.get("ownerSubject") != identity["subject"]
                    or public.get("ownerIssuer") != identity["issuer"] or public.get("profiles") != ["custom-inference"]):
                fail("IdentityConflict")
            observations[registry_path] = entry
        runtime_path = "/apis/node.k8s.io/v1/runtimeclasses/kata-remote"
        runtime = self._read(runtime_path)
        try:
            bindings = credential_bindings(dict(config, ownerID=identity["namespace"], ownerSubject=identity["subject"]))
            if set(bindings) != {("inference", "api_key", "custom-inference")} or not config.get("customInferenceURL"):
                fail("ConfidentialApprovalRejected")
            verify_runtime(confidential["runtimeClass"], runtime, confidential["hardware"])
            verify_launches(confidential, approval["launches"], config["bindings"], self.namespace.removeprefix("saw-"),
                            endpoint=config["customInferenceURL"])
        except ConfidentialError:
            fail("ConfidentialApprovalRejected")
        observations[runtime_path] = runtime

    def _running_approval(self, profile, identity, observations, state):
        compiler = self.config["compiler"]
        labels = observations[self.base]["metadata"].get("labels", {})
        marker = "saw.redhat.com/workspace-confidential"
        retained = state.get("plan")
        if (marker not in labels and "confidential" not in compiler and "confidentialEnrollment" not in self.config
                and "confidential" not in (retained or {}) and "approvalDigest" not in state):
            return None
        approval = self.config.get("confidentialEnrollment")
        confidential = compiler.get("confidential")
        if (labels.get(marker) != "true" or not isinstance(approval, dict) or not isinstance(confidential, dict)
                or not approval or not confidential or profile != "custom-inference" or compiler.get("mode") != "kata"
                or len(compiler["bindings"]) != 1 or compiler.get("credentialBindings") != [
                    {"secret": "inference", "key": "api_key", "type": "custom-inference"}]):
            fail("ConfidentialApprovalRejected")
        approved = digest([compiler, approval, self.config.get("allowedImages")])
        if retained is not None and (retained.get("confidential") != confidential or state.get("approvalDigest") != approved):
            fail("ConfidentialApprovalRejected")
        self._verify_confidential(compiler, identity, observations)
        return approved

    def _observe(self, state):
        paths = [self.base, self._cm(OWNER_SOURCE), self._cm(DESIRED)]
        namespace, owner, desired = [self._read(path) for path in paths]
        namespace_uid = identifier(namespace["metadata"]["uid"])
        owner_data = owner.get("data", {})
        if any(obj["metadata"].get("labels", {}).get(OWNER) != self.namespace for obj in (namespace, desired)):
            fail("IdentityConflict")
        resolution = owner["metadata"].get("annotations", {}).get("saw.redhat.com/owner-resolution")
        request = load_unique_json(desired["data"]["workspace.json"])
        # The resolver keeps the verified binding when the account is disabled or absent.
        if resolution != "resolved" and (
                resolution not in {"disabled", "unknown"} or not owner_data
                or not isinstance(request, dict) or request.get("desiredState") != "Stopped"):
            fail("OwnerPending")
        if owner_data.get("namespaceUID") != namespace_uid or owner_data.get("issuer") != self.config["ownerIssuer"]:
            fail("IdentityConflict")
        subject = owner_data.get("subject")
        if not isinstance(subject, str) or not re.fullmatch(r"[A-Za-z0-9._:@/-]{1,255}", subject):
            fail("IdentityConflict")
        identity = {"namespace": namespace_uid, "issuer": owner_data["issuer"],
                    "subject": subject, "mode": self.config["compiler"]["mode"]}
        if state and state.get("identity") != identity:
            fail("IdentityConflict")
        required = {"profile", "schemaVersion", "desiredState"}
        if (not isinstance(request, dict) or not required <= request.keys()
                or request.keys() - required - {"restartGeneration", "modelInputs"}
                or type(request["schemaVersion"]) is not int or request["schemaVersion"] != 1
                or request["desiredState"] not in ("Running", "Stopped")
                or request["profile"] not in self.config["approvedProfiles"]
                or type(request.get("restartGeneration", 0)) is not int
                or not 0 <= request.get("restartGeneration", 0) < 2**53 - 1):
            fail("InvalidInputs")
        models = request.get("modelInputs", {})
        if (not isinstance(models, dict) or models.keys() - set(self.config.get("modelInputKeys", ()))
                or any(not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,99}", value)
                       for value in models.values())):
            fail("InvalidInputs")
        return identity, request, dict(zip(paths, (namespace, owner, desired)))

    def _compile(self, gateway, profile, identity, observations, state, *, model_inputs=None, model_selections=None):
        path = self._cm(BOM)
        observations[path] = self._read(path)
        prefix = f"profiles__{resource_name(profile)}__"
        files = {key: value for key, value in observations[path]["data"].items()
                 if key.startswith((prefix, "harness__")) or key == "harness-index.yaml"}
        if not any(key.startswith(prefix) for key in files):
            fail("BOMPending")
        config = copy.deepcopy(self.config["compiler"])
        config.update(ownerID=identity["namespace"], namespaceUID=identity["namespace"],
                      ownerSubject=identity["subject"], namespace=self.namespace)
        if model_inputs:
            config["modelInputs"] = model_inputs
        retained = state.get("resourceUIDs", {})
        for slot in config["bindings"].values():
            gate = slot.get("toolGate", {})
            claims = [slot["workspace"], *slot.get("mounts", [])]
            claims.extend(gate[field] for field in ("trusted", "audit") if field in gate)
            for claim in claims:
                name = resource_name(claim["claimName"])
                path = self.base + "/persistentvolumeclaims/" + name
                observations[path] = self._read(path)
                claim["uid"] = observations[path]["metadata"]["uid"]
                if retained.get(path, claim["uid"]) != claim["uid"]:
                    fail("IdentityConflict")
        if identity["mode"] == "kata":
            path = "/apis/node.k8s.io/v1/runtimeclasses/saw-kata"
            observations[path] = self._read_resource("runtimeclass", "saw-kata")
            config["workloadRuntimeClass"] = "saw-kata"
            config["workloadRuntimeClassUID"] = observations[path]["metadata"]["uid"]
            if retained.get(path, config["workloadRuntimeClassUID"]) != config["workloadRuntimeClassUID"]:
                fail("IdentityConflict")
        profiles = {}
        page = ""
        seen = set()
        while True:
            reply = gateway.call("ListProviderProfiles", {"page_size": 100, "page_token": page})
            profiles.update({p["id"]: [e["host"] for e in p.get("endpoints", [])] for p in reply.get("profiles", [])})
            page = reply.get("next_page_token", "")
            if not page:
                break
            if page in seen or len(seen) >= 100:
                fail("ProviderProfileMismatch")
            seen.add(page)
        plan = compile_profile_files(files, config, profiles, model_selections=model_selections,
                                     allow_local_audit_model_selector=True)
        allowed = self.config.get("allowedImages", {})
        if allowed and any(sandbox["spec"]["template"]["image"] not in allowed.get(f"{workspace['name']}/{sandbox['name']}", [])
                           for workspace in plan["workspaces"] for sandbox in workspace["sandboxes"]):
            fail("ImageRejected")
        return plan

    def _publish_models(self, selection, identity, restart, *, before_write=None):
        # Avoid importing prepare_gate before the Job runs it with python -m.
        from .prepare_gate import publish_model

        for slot, choice in selection.items():
            binding = self.config["compiler"]["bindings"][slot]
            gate = binding["toolGate"]
            root = self.gate_directory / resource_name(gate["trusted"]["claimName"])
            target = root / "bundle"
            workspace, sandbox = slot.split("/")
            expected = shared.tool_gate_identity(gate["ownerLogin"], identity["subject"], workspace, sandbox)
            marker = target / "identity.json"
            if (target.is_symlink() or marker.is_symlink() or not marker.is_file()
                    or ("browser" in binding and not (target / "relay-proof").is_file())):
                fail("GatePending")
            if load_unique_json(marker.read_text()) != expected:
                fail("IdentityConflict")
            publish_model(root, target, choice["model"], restart + 1, choice["settings"], before_write=before_write)

    def _check_boundary(self, observations, *, for_mutation=False):
        # The cache is local to this controller and only authorizes read-only
        # passes. A changed input snapshot or expired age forces validation.
        inputs = frozenset((path, obj["metadata"]["uid"], obj["metadata"]["resourceVersion"])
                           for path, obj in observations.items())
        if not for_mutation and self.boundary_cache:
            previous, observed = self.boundary_cache
            if previous == inputs and self.monotonic() - observed < BOUNDARY_IDLE_SECONDS:
                return
        self.boundary_cache = None
        boundary = {}
        self.verify_boundary(boundary)
        if for_mutation:
            self._unchanged(boundary)
        self.boundary_cache = (inputs, self.monotonic())

    def _unchanged(self, observations):
        for path, previous in observations.items():
            latest = self._read(path)["metadata"]
            if (latest["uid"], latest["resourceVersion"]) != (previous["metadata"]["uid"], previous["metadata"]["resourceVersion"]):
                fail("InputsChanged")

    def _relay_subjects(self, state, plan, observations):
        slots = {f"{w['name']}/{s['name']}" for w in plan["workspaces"] for s in w["sandboxes"]}
        relays = state.setdefault("relays", {})
        for slot in self.config.get("relaySlots", []):
            if slot not in slots:
                fail("RelayRejected")
            path = self._cm(relay_configmap(self.namespace, slot))
            observations[path] = obj = self._read(path)
            if (obj.get("immutable") is not True or obj["metadata"].get("labels", {}).get(OWNER) != self.namespace
                    or set(obj.get("data", {})) != {"subject"}):
                fail("RelayRejected")
            subject = identifier(obj["data"]["subject"])
            if subject == plan["ownerSubject"]:
                fail("RelayRejected")
            binding = {"uid": obj["metadata"]["uid"], "subject": subject}
            if relays.setdefault(slot, binding) != binding:
                fail("IdentityConflict")
        bindings = [(slot.split("/")[0], relays[slot]["subject"]) for slot in self.config.get("relaySlots", [])]
        if len({subject for _, subject in bindings}) != len(bindings):
            fail("RelayRejected")
        return bindings

    def _pass(self):
        with self.state.locked():
            state = self.state.load()
            identity, request, observations = self._observe(state)
            desired = request["desiredState"]
            previous_plan = state.get("plan")
            approval = self._running_approval(request["profile"], identity, observations, state) if desired == "Running" else None
            restart = request.get("restartGeneration", 0)
            applied_restart = state.get("restartGeneration", 0)
            if restart < applied_restart:
                fail("InvalidInputs")
            if not state:
                state["identity"] = identity
                self.state.save(state)
            retained_state = copy.deepcopy(state)
            restarting = desired == "Running" and restart > applied_restart and previous_plan is not None
            desired_meta = observations[self._cm(DESIRED)]["metadata"]
            acknowledgement = {"namespaceUID": identity["namespace"], "ownerIssuer": identity["issuer"],
                               "ownerSubject": identity["subject"], "desiredUID": desired_meta["uid"],
                               "desiredResourceVersion": desired_meta["resourceVersion"]}
            if desired == "Stopped" and "plan" not in state:
                self._unchanged(observations)
                return {"phase": "Stopped", "stopAcknowledgement": acknowledgement}
            effective = "Stopped" if restarting else desired
            with self.connection.open() as connection:
                checked_for_write = None

                def before_write():
                    nonlocal checked_for_write
                    # The first write always gets an independent policy sweep.
                    # Measure reuse after a completed check so a slow API does
                    # not permanently prevent a consistent pass from writing.
                    if effective == "Stopped":
                        self._unchanged(observations)
                        return
                    if checked_for_write is not None:
                        self._unchanged(observations)
                        if self.monotonic() - checked_for_write < BOUNDARY_MUTATION_SECONDS:
                            return
                    self._check_boundary(observations, for_mutation=True)
                    self._unchanged(observations)
                    checked_for_write = self.monotonic()

                def read_observed(kind, name, namespace=None):
                    return self._read_resource(kind, name, namespace, observations=observations)

                gateway = GuardedGateway(connection, before_write)
                verifier = KubernetesResourceVerifier(read_observed, lambda _: self._check_boundary(observations),
                                                      owner_label=self.namespace)
                core = Reconciler(gateway, self.core_state, verifier.verify_attachments,
                                  verify_shutdown=verifier.verify_shutdown, read_credential=self._credential)
                if effective == "Stopped":
                    plan = previous_plan
                else:
                    models = {}
                    plan = self._compile(gateway, request["profile"], identity, observations, state,
                                         model_inputs=request.get("modelInputs"), model_selections=models)
                    verifier.verify_attachments(plan)
                    relays = self._relay_subjects(state, plan, observations)
                    if any(workspace["name"] == "default" for workspace in plan["workspaces"]):
                        approved_default = {identity["subject"], *(subject for ws, subject in relays if ws == "default")}
                        if core.workspace_members("default").keys() - approved_default:
                            fail("IdentityConflict")
                wanted = digest([plan["revision"], effective])
                generation = state.get("revision", 0) + (wanted != state.get("wanted"))
                if effective == "Running" and models:
                    if state.get("modelGeneration") == restart and state.get("models") != digest(models):
                        fail("RestartRequired")
                    self._publish_models(models, identity, restart, before_write=before_write)
                    state.update(modelGeneration=restart, models=digest(models))
                state.update(plan=plan, wanted=wanted, revision=generation)
                if effective == "Running" and approval:
                    state["approvalDigest"] = approval
                if previous_plan is None:
                    state["restartGeneration"] = restart
                state.setdefault("resourceUIDs", {}).update({path: obj["metadata"]["uid"] for path, obj in observations.items()
                                                              if "/persistentvolumeclaims/" in path or "/runtimeclasses/" in path})
                if state != retained_state:
                    self._unchanged(observations)
                    self.state.save(state)
                result = core.reconcile(plan, generation=generation, desired_state=effective)
                if result["phase"] == "GenericReady":
                    for workspace, subject in relays:
                        core.grant_relay(plan, workspace, subject)
                if effective == "Running":
                    self._check_boundary(observations)
                self._unchanged(observations)
                status = {key: result[key] for key in ("phase", "reason", "desiredRevision") if key in result}
                if status["phase"] == "Stopped":
                    state["restartGeneration"] = restart
                    self.state.save(state)
                    if restarting:
                        return {"phase": "Pending", "reason": "Restarting"}
                    status["stopAcknowledgement"] = acknowledgement
                if status["phase"] == "GenericReady":
                    status["desiredAcknowledgement"] = acknowledgement
                    if restart:
                        status["restartGeneration"] = restart
                return status

    def run_once(self):
        try:
            result = self._pass()
        except Busy:
            return {"phase": "Pending", "reason": "WriterBusy"}
        except InputError as exc:
            result = {"phase": "Pending", "reason": exc.reason}
        except ContractError as exc:
            result = {"phase": "Pending", "reason": exc.safe_reason or "InvalidInputs"}
        except (ApiError, RpcError, OSError):
            result = {"phase": "Pending", "reason": "DependencyPending"}
        except (TypeError, ValueError, KeyError, AttributeError):
            result = {"phase": "Pending", "reason": "InvalidInputs"}
        path = self._cm(STATUS)
        current = self._read(path)
        encoded = json.dumps(result, sort_keys=True)
        if current.get("data", {}).get("status.json") != encoded:
            if current["metadata"].get("labels", {}).get(OWNER) != self.namespace:
                fail("IdentityConflict")
            current["data"] = {"status.json": encoded}
            self.api.request("PUT", path, current)
        return result


def main():
    os.umask(0o077)
    config = load_unique_json(Path("/config/controller.json").read_text())
    projected = Path("/var/run/secrets/kubernetes.io/serviceaccount")
    api = KubernetesClient("https://kubernetes.default.svc", projected / "ca.crt", projected / "token")
    controller = MountedController(config, api, Path("/state"), Path("/identity"))
    done = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: done.set())
    while not done.is_set():
        delay = PENDING_SECONDS
        try:
            if controller.run_once()["phase"] in {"GenericReady", "Stopped"}:
                delay = IDLE_SECONDS
        except (ApiError, ContractError, InputError, OSError):
            print("Workspace status publication pending.", flush=True)
        done.wait(delay)
