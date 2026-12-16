"""Check the public, offline APPENG-7247 gateway manifest contract."""

import re
import tomllib


GOVERNANCE_BINDINGS = {
    "CreateSandbox": {"modify_operation", "validate"},
    "CreateProvider": {"validate"},
    "UpdateConfig": {"validate"},
    "SubmitPolicyAnalysis": {"validate"},
    "ImportProviderProfiles": {"validate"},
    "UpdateProviderProfiles": {"validate"},
    "DeleteProviderProfile": {"validate"},
}
ATTACHMENT_LABELS = {
    "openshell.ai/sandbox-attachable": "true",
    "openshell.ai/sandbox-attachable-workspace": "${workspace}",
}
# Shared-mode projection is reviewed against the exact ODH c2775b8 build.
REVIEWED_GATEWAY_IMAGE = (
    "quay.io/opendatahub/odh-openshell-gateway@sha256:"
    "e4b89770ef55238cc45d9880614eda64b8ab9a76be5e6c81c63a350889eb0717"
)


def _table(data, *keys):
    for key in keys:
        data = data.get(key) if isinstance(data, dict) else None
    return data if isinstance(data, dict) else {}


def _pinned(image):
    return isinstance(image, str) and re.fullmatch(r"[^\s@]+@sha256:[0-9a-f]{64}", image) is not None


def _pod_spec(workload):
    return _table(workload, "spec", "template", "spec")


def _check_rbac(documents, namespace, sandbox_account, gateway_account, jwt_secret, trust_secret,
                bootstrap_account=None, pki_account=None):
    roles = {}
    for doc in documents:
        kind = doc.get("kind")
        if kind in {"Role", "ClusterRole"}:
            metadata = doc.get("metadata", {})
            scope = metadata.get("namespace", namespace) if kind == "Role" else None
            roles[kind, scope, metadata.get("name")] = doc

    hook_accounts = {
        pod.get("serviceAccountName", "default")
        for doc in documents
        if doc.get("kind") == "Job"
        for pod in [_pod_spec(doc)]
        if any(
            "generate-certs" in container.get("args", []) + container.get("command", [])
            for container in pod.get("containers", [])
        )
    }
    findings = set()
    for binding in documents:
        if binding.get("kind") not in {"RoleBinding", "ClusterRoleBinding"}:
            continue
        reference = binding.get("roleRef", {})
        scope = binding.get("metadata", {}).get("namespace", namespace)
        workspace_scope = binding.get("kind") == "RoleBinding" and scope == namespace
        role_scope = scope if reference.get("kind") == "Role" else None
        role = roles.get((reference.get("kind"), role_scope, reference.get("name")))
        if role is None or "aggregationRule" in role:
            findings.add("Chart RBAC includes a binding whose effective rules cannot be determined from the render.")
            continue
        bound_accounts = set()
        for subject in binding.get("subjects", []):
            name = subject.get("name", "")
            if subject.get("kind") == "ServiceAccount" and subject.get("namespace", scope) == namespace:
                bound_accounts.add(name)
            if subject.get("kind") == "User" and name.startswith(f"system:serviceaccount:{namespace}:"):
                bound_accounts.add(name.rsplit(":", 1)[-1])
            if subject.get("kind") == "Group" and name in {
                "system:authenticated", "system:serviceaccounts", f"system:serviceaccounts:{namespace}",
            }:
                bound_accounts.update(hook_accounts | {sandbox_account, gateway_account, bootstrap_account, pki_account})
        if role.get("rules") and sandbox_account and sandbox_account in bound_accounts:
            findings.add("Chart RBAC grants API permissions to the sandbox ServiceAccount.")
        if bootstrap_account and bootstrap_account in bound_accounts:
            if not workspace_scope or reference != {"apiGroup": "rbac.authorization.k8s.io", "kind": "Role", "name": bootstrap_account}:
                findings.add("Chart RBAC grants bootstrap permissions outside its approved namespace Role.")
        if pki_account and pki_account in bound_accounts:
            if not workspace_scope or reference != {"apiGroup": "rbac.authorization.k8s.io", "kind": "Role", "name": pki_account}:
                findings.add("Chart RBAC grants PKI permissions outside its approved namespace Role.")
        for rule in role.get("rules", []):
            if not (set(rule.get("apiGroups", [])) & {"", "*"} and set(rule.get("resources", [])) & {"secrets", "*"}):
                continue
            verbs = set(rule.get("verbs", []))
            names = set(rule.get("resourceNames", []))
            secret_data_access = verbs & {"get", "list", "watch", "update", "patch", "*"}
            if not names and secret_data_access:
                if bound_accounts & hook_accounts:
                    findings.add("The JWT bootstrap identity has namespace-wide Secret data access in the rendered RBAC.")
                else:
                    findings.add("Chart RBAC grants unscoped Secret data access.")
            if gateway_account in bound_accounts and names and secret_data_access:
                if not workspace_scope or names != {trust_secret} or secret_data_access != {"get"}:
                    findings.add("Gateway RBAC can access named Secrets outside its reviewed trust read.")
            if bound_accounts & hook_accounts:
                if (not workspace_scope or names - {jwt_secret}) and names and (secret_data_access or "delete" in verbs):
                    findings.add("The JWT bootstrap identity can access Secrets outside the expected JWT Secret.")
                if verbs & {"create", "deletecollection", "*"}:
                    findings.add("The JWT bootstrap Secret create/delete scope requires an admission constraint.")
    return sorted(findings)


def _check_companion(objects, release, namespace, *, server, peer, trust, jwt, kek, gateway):
    gaps = []
    signing = f"{release}-ca-signing"
    operator = f"{release}-reconciler-tls"
    pki_name = f"{release}-pki"
    pki_job = objects.get(("Job", pki_name), {})
    pki_pod = _pod_spec(pki_job)
    pki_volumes = {volume.get("name"): volume for volume in pki_pod.get("volumes", [])}
    pki_script_name = _table(pki_volumes, "scripts", "configMap").get("name")
    pki_scripts = objects.get(("ConfigMap", pki_script_name), {})
    certgen = next((c for c in pki_pod.get("initContainers", []) if c.get("name") == "certgen"), {})
    signer = next((c for c in pki_pod.get("containers", []) if c.get("name") == "signer"), {})
    route = _table(objects.get(("Route", release), {}), "spec")
    fqdn = f"{release}.{namespace}.svc"
    expected_args = [namespace, release, release, f"{release}.{namespace}", fqdn, f"{fqdn}.cluster.local"]
    if route:
        expected_args.append(route.get("host"))
    seed = f"{release}-pki-seed"
    public_jwt = f"{release}-apf-jwt-public"
    pki_reads = [seed, signing, f"{release}-server-tls", f"{release}-peer-tls", operator, jwt, f"{release}-public-ca"]
    certgen_args = ["generate-certs", "--output-dir=/pki/certgen", *(
        f"--server-san={name}" for name in expected_args[2:]
    )]
    if ([server, peer, trust] != [pki_reads[2], pki_reads[3], pki_reads[-1]]
            or any(kind in {"Issuer", "ClusterIssuer", "Certificate"} for kind, _ in objects)
            or (route and _table(route, "tls").get("termination") != "passthrough")
            or pki_pod.get("serviceAccountName") != pki_name or pki_pod.get("automountServiceAccountToken") is not False
            or certgen.get("image") != gateway.get("image")
            or certgen.get("command") != ["/usr/local/bin/openshell-gateway"]
            or certgen.get("args") != certgen_args
            or certgen.get("volumeMounts") != [{"name": "pki", "mountPath": "/pki"}]
            or _table(pki_volumes, "pki", "emptyDir").get("medium") != "Memory"
            or not _pinned(signer.get("image")) or signer.get("command") != ["python3", "/scripts/pki.py"]
            or signer.get("args") != expected_args or pki_scripts.get("immutable") is not True
            or {"name": "SAW_PROJECT_APF_PUBLIC_JWT", "value": "true"} not in signer.get("env", [])
            or not _table(pki_scripts, "data").get("pki.py")):
        gaps.append("Companion PKI must use isolated stock certgen and a workspace signer with the required server SANs.")
    pki_binding = objects.get(("RoleBinding", pki_name), {})
    if (objects.get(("Role", pki_name), {}).get("rules") != [
        {"apiGroups": [""], "resources": ["secrets"], "verbs": ["create"]},
        {"apiGroups": [""], "resources": ["secrets"], "verbs": ["get"], "resourceNames": pki_reads},
        {"apiGroups": [""], "resources": ["secrets"], "verbs": ["delete"], "resourceNames": [seed]},
        {"apiGroups": [""], "resources": ["configmaps"], "verbs": ["create"]},
        {"apiGroups": [""], "resources": ["configmaps"], "verbs": ["get"], "resourceNames": [public_jwt]},
    ] or pki_binding.get("subjects") != [{"kind": "ServiceAccount", "name": pki_name, "namespace": namespace}]
            or _table(pki_binding, "roleRef") != {"apiGroup": "rbac.authorization.k8s.io", "kind": "Role", "name": pki_name}):
        gaps.append("Companion PKI RBAC must use exact Secret and public identity reads, guarded creation and seed-only deletion.")
    pki_actor = f"system:serviceaccount:{namespace}:{pki_name}"
    public_policy = _table(objects.get(("ValidatingAdmissionPolicy", public_jwt), {}), "spec")
    actor_match = f"request.userInfo.username == '{pki_actor}'"
    name_match = f"object.metadata.name == '{public_jwt}'"
    if (public_policy.get("matchConditions") != [{"name": "signer-or-public-identity",
                                                  "expression": f"{actor_match} || {name_match}"}]
            or _table(public_policy, "matchConstraints").get("resourceRules") != [
                {"apiGroups": [""], "apiVersions": ["v1"], "resources": ["configmaps"], "operations": ["CREATE"]}]):
        gaps.append("Companion PKI must restrict public ConfigMap creation to the exact workspace identity.")

    bootstrap_name = f"{release}-bootstrap"
    bootstrap = objects.get(("Job", bootstrap_name), {})
    pod = _pod_spec(bootstrap)
    volumes = {v.get("name"): v for v in pod.get("volumes", [])}
    config_name = _table(volumes, "script", "configMap").get("name")
    config_map = objects.get(("ConfigMap", config_name), {})
    container = next((c for c in pod.get("containers", []) if c.get("name") == "bootstrap"), {})
    guarded_secrets = [f"{release}-{suffix}" for suffix in ("public-ca", "kek")]
    if ([trust, kek] != guarded_secrets or jwt != f"{release}-jwt" or pod.get("serviceAccountName") != bootstrap_name
            or pod.get("automountServiceAccountToken") is not False
            or not _pinned(container.get("image")) or container.get("command") != ["python3", "/bootstrap/bootstrap.py"]
            or container.get("args") != [namespace, release]
            or _table(volumes, "issued-ca", "secret") != {"secretName": server, "items": [{"key": "ca.crt", "path": "ca.crt"}]}
            or config_map.get("immutable") is not True or not _table(config_map, "data").get("bootstrap.py")
            or not any(entry.get("name") == "OPENSHELL_PEER_TLS_CA_FILE" and entry.get("value") == "/etc/openshell-tls/client-ca/ca.crt"
                       for entry in gateway.get("env", []))):
        gaps.append("Companion bootstrap must produce the referenced trust and KEK Secrets from a CA-only source projection.")
    role = objects.get(("Role", bootstrap_name), {}).get("rules", [])
    binding = objects.get(("RoleBinding", bootstrap_name), {})
    if (role != [
        {"apiGroups": [""], "resources": ["secrets"], "verbs": ["create"]},
        {"apiGroups": [""], "resources": ["secrets"], "verbs": ["get"], "resourceNames": guarded_secrets},
    ] or binding.get("subjects") != [{"kind": "ServiceAccount", "name": bootstrap_name, "namespace": namespace}]
            or _table(binding, "roleRef").get("kind") != "Role" or _table(binding, "roleRef").get("name") != bootstrap_name):
        gaps.append("Companion bootstrap RBAC must limit reads to its two exact Secret names and allow only guarded creation.")

    policies = {
        "sandbox-pods": (["pods", "pods/ephemeralcontainers"], [f"'{peer}'", "items.size() == 1", "key == 'ca.crt'", "path == 'ca.crt'", "!has(source.secret)", "!has(c.envFrom)"]),
        "sandbox-templates": (["sandboxes"], [f"'{peer}'", "items.size() == 1", "key == 'ca.crt'", "path == 'ca.crt'", "!has(source.secret)", "!has(c.envFrom)"]),
        "bootstrap-writes": (["secrets"], ["request.operation == 'CREATE'", "object.immutable", "!has(object.stringData)", *guarded_secrets]),
        "pki-writes": (["secrets"], ["request.operation == 'CREATE'", "object.immutable", "!has(object.stringData)",
                                     f"oldObject.metadata.name == '{seed}'", *pki_reads[:-1]]),
        "apf-jwt-public": (["configmaps"], [f"{actor_match} && {name_match}", "object.immutable",
                                           "!has(object.binaryData)", "object.data.size() == 2",
                                           "object.data['kid'].size() == 32", "object.data['public.pem'].size() == 113"]),
        "driver-secrets": (["secrets"], ["metadata.ownerReferences", "secretObject.immutable"]),
        "driver-pod-deletes": (["pods"], ["oldObject.spec.serviceAccountName", "== 'Sandbox'"]),
    }
    for suffix, (resources, required_fragments) in policies.items():
        name = f"{release}-{suffix}"
        spec = _table(objects.get(("ValidatingAdmissionPolicy", name), {}), "spec")
        binding_spec = _table(objects.get(("ValidatingAdmissionPolicyBinding", name), {}), "spec")
        selector = _table(binding_spec, "matchResources", "namespaceSelector", "matchLabels")
        rules = _table(spec, "matchConstraints").get("resourceRules", [])
        validations = spec.get("validations", [])
        if (spec.get("failurePolicy") != "Fail" or binding_spec.get("validationActions") != ["Deny"]
                or binding_spec.get("policyName") != name or selector != {"kubernetes.io/metadata.name": namespace}
                or len(rules) != 1 or rules[0].get("resources") != resources or not validations
                or not all(fragment in validations[0].get("expression", "") for fragment in required_fragments)):
            gaps.append(f"The combined render lacks the fail-closed {suffix} admission contract.")
    return gaps


def check_render(documents, *, release, namespace, mode, require_companion=False):
    """Return fixed diagnostics from rendered objects without printing their data."""
    objects = {
        (doc.get("kind"), doc.get("metadata", {}).get("name")): doc
        for doc in documents
        if doc.get("metadata", {}).get("namespace", namespace) == namespace
    }
    workload = objects.get(("StatefulSet", release), {})
    pod = _pod_spec(workload)
    gateway = next((entry for entry in pod.get("containers", []) if entry.get("name") == "openshell-gateway"), {})
    if not gateway or _table(workload, "spec").get("replicas", 1) != 1:
        return ["The gateway release must render one single-replica StatefulSet with a gateway container."]

    gaps = []
    mounts = {entry["mountPath"]: entry for entry in gateway.get("volumeMounts", [])}
    volumes = {entry["name"]: entry for entry in pod.get("volumes", [])}
    config_mount = mounts.get("/etc/openshell/gateway.toml", {})
    config_name = _table(volumes, config_mount.get("name"), "configMap").get("name")
    config_map = objects.get(("ConfigMap", config_name), {})
    try:
        config = tomllib.loads(_table(config_map, "data").get("gateway.toml", ""))
    except (TypeError, tomllib.TOMLDecodeError):
        return ["The mounted gateway.toml is missing or invalid."]
    if _table(config, "openshell").get("version") != 2 or config_mount.get("subPath") != "gateway.toml" or config_mount.get("readOnly") is not True:
        return ["The mounted gateway.toml is missing or invalid."]

    gateway_config = _table(config, "openshell", "gateway")
    driver = _table(config, "openshell", "drivers", "kubernetes")
    sandbox_account = driver.get("service_account_name")
    sandbox_sa = objects.get(("ServiceAccount", sandbox_account), {})
    if gateway_config.get("compute_driver") != "kubernetes" or driver.get("workspace_mode") != "shared" or driver.get("namespace") != namespace:
        gaps.append("The gateway must use shared Kubernetes workspace mode in the release namespace.")
    if not sandbox_account or sandbox_account == pod.get("serviceAccountName") or sandbox_sa.get("automountServiceAccountToken") is not False:
        gaps.append("The sandbox requires a dedicated ServiceAccount with default token automount disabled.")
    if any(not _pinned(image) for image in (
        gateway.get("image"), driver.get("default_image"), driver.get("supervisor_image"), driver.get("sandbox_runtime_image"),
    )):
        gaps.append("The gateway, workload, supervisor and sandbox runtime each require a fixed image digest.")
    if driver.get("supervisor_topology") or driver.get("shared_supervisor"):
        gaps.append("The pilot requires a dedicated supervisor for each sandbox.")
    runtime_classes = (driver.get("default_runtime_class_name"), driver.get("supervisor_runtime_class_name"))
    if mode == "kata" and runtime_classes != ("saw-kata", "saw-kata"):
        gaps.append("Kata requires the saw-kata RuntimeClass for workload and supervisor.")
    if pod.get("runtimeClassName") or (mode == "container" and any(runtime_classes)):
        gaps.append("The gateway and ordinary Container workloads must use the default container runtime.")

    service_spec = _table(objects.get(("Service", release), {}), "spec")
    selector = service_spec.get("selector", {})
    pod_labels = _table(workload, "spec", "template", "metadata", "labels")
    dns_names = [f"{release}.{namespace}.svc", f"{release}.{namespace}.svc.cluster.local"]
    endpoints = {
        f"https://{name}:{port.get('port')}" for name in dns_names for port in service_spec.get("ports", [])
    }
    if not selector or any(pod_labels.get(key) != value for key, value in selector.items()) or driver.get("grpc_endpoint") not in endpoints:
        gaps.append("The workspace gateway endpoint must resolve to the rendered TLS Service and select the gateway Pods.")
    admission = _table(driver, "resource_admission")
    if driver.get("allow_driver_config") is not True or admission.get("enabled") is not True or admission.get("required_labels") != ATTACHMENT_LABELS:
        gaps.append("Driver configuration must enforce the approved PVC attachment labels.")

    if gateway_config.get("enable_loopback_service_http") is not False or gateway_config.get("enable_websocket_tunnel") is not True:
        gaps.append("The gateway must disable loopback HTTP and enable the websocket tunnel.")
    auth = _table(gateway_config, "auth")
    operator = _table(gateway_config, "mtls_auth")
    if (not isinstance(gateway_config.get("auth", {}), dict)
            or auth.get("allow_unauthenticated_users", False) is not False
            or operator.get("operator_enabled") is not True or operator.get("enabled") is not False):
        gaps.append("The gateway must enable mTLS operator authentication and require user authentication.")
    oidc = _table(gateway_config, "oidc")
    if (not str(oidc.get("issuer", "")).startswith("https://") or oidc.get("roles_claim") != "realm_access.roles"
            or any(not oidc.get(key) for key in ("audience", "admin_role", "user_role"))
            or oidc.get("dangerously_allow_insecure_http", False) is not False):
        gaps.append("The gateway must use HTTPS Keycloak OIDC with the SAW roles claim, audience and roles.")

    interceptors = gateway_config.get("interceptors", [])
    governance = {}
    if isinstance(interceptors, list) and all(isinstance(entry, dict) for entry in interceptors):
        selected = [entry for entry in interceptors if entry.get("name") == "governance"]
        if len(selected) == 1:
            governance = selected[0]
    bindings = governance.get("bindings", [])
    binding_pairs = set()
    if isinstance(bindings, list):
        for binding in bindings:
            rpc = _table(binding).get("rpc")
            phases = _table(binding).get("phases")
            if isinstance(rpc, str) and isinstance(phases, list) and all(isinstance(phase, str) for phase in phases):
                binding_pairs.add((rpc, frozenset(phases)))
    expected = {
        (f"openshell.v1.OpenShell/{name}", frozenset(phases)) for name, phases in GOVERNANCE_BINDINGS.items()
    }
    if (gateway_config.get("policy_validation_failure_mode") != "fail_closed"
            or governance.get("failure_policy") != "fail_closed"
            or governance.get("binding_policy") != "allowlist" or not governance.get("grpc_endpoint")
            or binding_pairs != expected or len(bindings) != len(expected)
            or gateway_config.get("provider_profile_sources") != [{"type": "interceptor", "name": "governance"}]):
        gaps.append("The gateway must preserve fail-closed governance, the provider profile source and all seven RPC bindings.")
    ocsf = _table(gateway_config, "otlp", "ocsf")
    if ocsf.get("enabled") is not True or not ocsf.get("endpoint"):
        gaps.append("The gateway must render its OCSF export configuration.")

    def mounted_secret(path):
        mount = mounts.get(path, {})
        if mount.get("readOnly") is not True:
            return {}
        return _table(volumes, mount.get("name"), "secret")

    tls = _table(gateway_config, "tls")
    server = mounted_secret("/etc/openshell-tls/server").get("secretName")
    peer = mounted_secret("/etc/openshell-tls/peer-client").get("secretName")
    trust = mounted_secret("/etc/openshell-tls/client-ca")
    trust_name = trust.get("secretName")
    jwt = mounted_secret("/etc/openshell-jwt").get("secretName")
    signing_secrets = {
        _table(doc, "spec").get("secretName") for (kind, _), doc in objects.items()
        if kind == "Certificate" and _table(doc, "spec").get("isCA") is True
    } | {
        _table(doc, "spec", "ca").get("secretName") for (kind, _), doc in objects.items() if kind == "Issuer"
    } | {f"{release}-ca-signing"}
    if (signing_secrets - {None}) & {server, peer, trust_name, jwt}:
        gaps.append("The CA signing Secret must be separate from the gateway TLS, trust and JWT mounts.")
    if (gateway_config.get("disable_tls") is not False or not all((server, peer, trust_name, jwt))
            or len({server, peer, jwt}) != 3 or trust_name in {peer, jwt}
            or any(tls.get(key) != path for key, path in {
                "cert_path": "/etc/openshell-tls/server/tls.crt",
                "key_path": "/etc/openshell-tls/server/tls.key",
                "client_ca_path": "/etc/openshell-tls/client-ca/ca.crt",
            }.items())):
        gaps.append("Gateway TLS must mount distinct server and peer leaves, client trust and JWT signing material read-only.")
    if trust_name and trust.get("items") != [{"key": "ca.crt", "path": "ca.crt"}]:
        # A separate, preprovisioned Secret has no private-key data in the
        # chart render. Its contents still need the live companion check.
        if trust_name == server or "items" in trust or ("Secret", trust_name) in objects:
            gaps.append("Gateway client trust must use a CA-only projection or a dedicated external trust Secret.")
    jwt_config = _table(gateway_config, "gateway_jwt")
    if any(jwt_config.get(key) != f"/etc/openshell-jwt/{file}" for key, file in {
        "public_key_path": "public.pem", "signing_key_path": "signing.pem", "kid_path": "kid",
    }.items()):
        gaps.append("The gateway must reference the sandbox JWT key files on the signing Secret mount.")

    env_name = _table(gateway_config, "credential_storage").get("key_encryption_key_env")
    env_refs = [entry for entry in gateway.get("env", []) if entry.get("name") == env_name]
    kek = _table(env_refs[0], "valueFrom", "secretKeyRef") if len(env_refs) == 1 else {}
    kek_name = kek.get("name")
    if (not env_name or not kek_name or kek.get("key") != "key-encryption-key"
            or ("Secret", kek_name) in objects or kek_name in {server, peer, trust_name, jwt}):
        gaps.append("The gateway requires a distinct, preprovisioned KEK referenced only by Secret key.")
    if any(doc.get("kind") == "Secret" and (doc.get("data") or doc.get("stringData")) for doc in documents):
        gaps.append("The chart renders Secret data into desired manifests.")

    companion_gaps = []
    if require_companion:
        companion_gaps = _check_companion(objects, release, namespace, server=server, peer=peer, trust=trust_name,
                                          jwt=jwt, kek=kek_name, gateway=gateway)
        gaps.extend(companion_gaps)
    driver_trust = driver.get("client_tls_secret_name")
    # This specific driver never GETs the source Secret in shared mode. Its emitted Pod's
    # exact ca.crt projection is enforced by both companion admission policies.
    proven_peer_projection = (require_companion and not companion_gaps and driver_trust == peer
                              and gateway.get("image") == REVIEWED_GATEWAY_IMAGE and driver.get("workspace_mode") == "shared")
    if not trust_name or (driver_trust != trust_name and not proven_peer_projection):
        gaps.append("The driver trust source must use an enforced CA-only projection from an approved source.")
    allowed_read = None if require_companion else trust_name
    bootstrap_account = f"{release}-bootstrap" if require_companion else None
    pki_account = f"{release}-pki" if require_companion else None
    gaps.extend(_check_rbac(documents, namespace, sandbox_account, pod.get("serviceAccountName"), jwt, allowed_read,
                            bootstrap_account, pki_account))
    return gaps
