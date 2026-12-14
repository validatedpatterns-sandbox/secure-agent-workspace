from copy import deepcopy
from datetime import datetime, timedelta, timezone
import importlib.util
import json
from pathlib import Path
import sys

import pytest

FILES = Path(__file__).resolve().parents[2] / "charts/saw-trustee/files"
spec = importlib.util.spec_from_file_location("bridge", FILES / "bridge.py")
bridge = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bridge)
sys.modules.setdefault("bridge", bridge)
spec = importlib.util.spec_from_file_location("trustee_configure", FILES / "configure.py")
configure = importlib.util.module_from_spec(spec)
spec.loader.exec_module(configure)


def approved(hardware="amd-snp"):
    now = datetime(2026, 12, 8, tzinfo=timezone.utc)
    owner = {"issuer": "https://issuer.example", "subject": "owner-subject"}
    resource = {"name": "saw-cc-" + "a" * 56, "registrationID": "1" * 16,
                "owner": owner, "guestRole": "supervisor", "purpose": "inference"}
    config = {"hardware": hardware, "resources": [resource]}
    bundle = {"schemaVersion": 1, "hardware": hardware, "releaseImage": "example.test/release@sha256:" + "b" * 64,
              "sourceRevision": "c" * 40, "expires": (now + timedelta(days=7)).isoformat(),
              "referenceValues": {key: ["d" * 96] for key in configure.REQUIRED[hardware]},
              "registrations": [{"resource": resource["name"], "registrationID": resource["registrationID"],
                                 "owner": owner, "initdataSHA256": "e" * 64, "initData": "e" * 64}]}
    if hardware == "azure-peerpods":
        import hashlib
        bundle["registrations"][0]["initData"] = hashlib.sha256(bytes(32) + bytes.fromhex("e" * 64)).hexdigest()
    elif hardware == "intel-tdx":
        bundle["registrations"][0]["initData"] += "0" * 32
    if hardware == "amd-snp":
        bundle["referenceValues"].update({key: [12] for key in configure.SNP_TCB_REFERENCES})
    return bundle, config, now


@pytest.mark.parametrize("value", ["12", True, -1, 256, 12.0, None, {}, []])
def test_snp_tcb_references_require_numeric_unsigned_bytes(value):
    bundle, config, now = approved()
    bundle["referenceValues"]["snp_bootloader"] = [value]
    with pytest.raises(bridge.BridgeError, match="type"):
        configure.validate_bundle(bundle, config, now)


def test_snp_rvps_preserves_numeric_tcb_references():
    import base64
    bundle, config, now = approved()
    values, bindings = configure.validate_bundle(bundle, config, now)
    rvps = json.loads(configure.rvps(values, bindings, bundle["expires"], "amd-snp"))
    entry = json.loads(base64.urlsafe_b64decode(rvps["snp_bootloader"] + "=="))
    assert entry["value"] == [12]
    assert type(entry["value"][0]) is int


@pytest.mark.parametrize("hardware", ["amd-snp", "intel-tdx", "azure-peerpods"])
@pytest.mark.parametrize("suffix", ["", "0" * 32, "0" * 64])
def test_reference_initdata_matches_only_the_platform_verifier_claim(hardware, suffix):
    bundle, config, now = approved(hardware)
    candidate = "e" * 64 + suffix
    binding = bundle["registrations"][0]
    expected = binding["initData"]
    binding["initData"] = candidate
    if candidate == expected:
        configure.validate_bundle(bundle, config, now)
    else:
        with pytest.raises(bridge.BridgeError, match="not derived"):
            configure.validate_bundle(bundle, config, now)


@pytest.mark.parametrize("hardware", ["amd-snp", "intel-tdx", "azure-peerpods"])
def test_complete_profile_specific_reference_set_is_required(hardware):
    bundle, config, now = approved(hardware)
    configure.validate_bundle(bundle, config, now)
    for field in configure.REQUIRED[hardware]:
        invalid = deepcopy(bundle)
        del invalid["referenceValues"][field]
        with pytest.raises(bridge.BridgeError, match="missing"):
            configure.validate_bundle(invalid, config, now)


@pytest.mark.parametrize("change", ["owner", "registration", "resource", "initdata", "expired", "profile", "source"])
def test_reference_approval_is_registration_scoped_and_expiring(change):
    bundle, config, now = approved()
    binding = bundle["registrations"][0]
    if change == "owner": binding["owner"] = {"issuer": "https://issuer.example", "subject": "other"}
    elif change == "registration": binding["registrationID"] = "2" * 16
    elif change == "resource": binding["resource"] = "saw-cc-" + "2" * 56
    elif change == "initdata": binding["initData"] = ""
    elif change == "expired": bundle["expires"] = now.isoformat()
    elif change == "profile": bundle["hardware"] = "intel-tdx"
    else: bundle["releaseImage"] = "example.test/release:latest"
    with pytest.raises(bridge.BridgeError):
        configure.validate_bundle(bundle, config, now)


def test_resource_policy_requires_present_affirmative_claims_and_exact_path():
    bundle, config, now = approved()
    policy = configure.resource_policy("amd-snp", bundle["registrations"], bundle["expires"])
    for condition in ('count(input.submods) == 1', 'vector.executables == 3', 'vector.hardware == 2',
                      'vector.configuration == 2', 'evidence["snp"]', 'evidence.init_data == binding.initData',
                      'data["resource-path"] == ["default", binding.resource, "value"]', 'time.now_ns() <'):
        assert condition in policy
    assert "default allow := false" in policy


@pytest.mark.parametrize("hardware", ["amd-snp", "intel-tdx", "azure-peerpods"])
def test_three_registration_policy_fits_trustee_parser_line_limit(hardware):
    import hashlib
    bundle, config, now = approved(hardware)
    original = bundle["registrations"][0]
    resource = config["resources"][0]
    bundle["registrations"], config["resources"] = [], []
    for digit in "123":
        digest = digit * 64
        init_data = (digest + "0" * 32 if hardware == "intel-tdx" else
                     hashlib.sha256(bytes(32) + bytes.fromhex(digest)).hexdigest()
                     if hardware == "azure-peerpods" else digest)
        owner = {"issuer": "https://identity.apps.cluster.example/realms/confidential-workspaces",
                 "subject": f"{digit * 8}-{digit * 4}-{digit * 4}-{digit * 4}-{digit * 12}"}
        current = dict(resource, name="saw-cc-" + digit * 56, registrationID=digit * 16, owner=owner)
        config["resources"].append(current)
        bundle["registrations"].append(dict(original, resource=current["name"],
            registrationID=current["registrationID"], owner=owner,
            initdataSHA256=digest, initData=init_data))
    _, bindings = configure.validate_bundle(bundle, config, now)
    policy = configure.resource_policy(hardware, bindings, bundle["expires"])
    # The deployed Trustee parser rejects lines wider than 1024 columns.
    # OPA accepts these lines, so its policy tests alone do not catch this.
    assert max(len(line) for line in policy.splitlines()) <= 1024


def test_two_registrations_cannot_share_the_same_measured_identity():
    bundle, config, now = approved()
    other = deepcopy(config["resources"][0])
    other.update(name="saw-cc-" + "b" * 56, registrationID="2" * 16,
                 owner={"issuer": "https://issuer.example", "subject": "another-owner"})
    config["resources"].append(other)
    binding = dict(bundle["registrations"][0], resource=other["name"], registrationID=other["registrationID"], owner=other["owner"])
    bundle["registrations"].append(binding)
    with pytest.raises(bridge.BridgeError, match="must not share"):
        configure.validate_bundle(bundle, config, now)


def test_rvps_contains_only_the_approved_initdata_values():
    import base64
    bundle, config, now = approved()
    values = json.loads(configure.rvps(bundle["referenceValues"], bundle["registrations"], bundle["expires"], "amd-snp"))
    entry = json.loads(base64.urlsafe_b64decode(values["init_data"]))
    assert entry["value"] == [bundle["registrations"][0]["initData"]]
    assert entry["expiration"] == "2026-12-15T00:00:00Z"
    assert not any("pcr" in key for key in values)


@pytest.mark.parametrize("expires", [
    "2026-12-15T13:01:48+00:00",
    "2026-12-15T18:31:48.999999+05:30",
    "2026-12-15T08:01:48-05:00",
    "2026-12-15T13:01:48Z",
])
@pytest.mark.parametrize("hardware", ["amd-snp", "intel-tdx", "azure-peerpods"])
def test_rvps_expiration_matches_trustee_deserializer_without_extending_approval(expires, hardware):
    import base64
    bundle, _, _ = approved(hardware)
    entries = json.loads(configure.rvps(bundle["referenceValues"], bundle["registrations"], expires, hardware))
    for encoded in entries.values():
        entry = json.loads(base64.urlsafe_b64decode(encoded))
        assert entry["expiration"] == "2026-12-15T13:01:48Z"
        # Mirrors the pinned RVPS protocol's strptime format, not Python's
        # more permissive RFC3339 parser which hid this integration failure.
        actual = datetime.strptime(entry["expiration"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        approved_expiry = datetime.fromisoformat(expires.replace("Z", "+00:00"))
        assert actual <= approved_expiry < actual + timedelta(seconds=1)


def test_rvps_rejects_a_timezone_free_expiration():
    bundle, _, _ = approved()
    with pytest.raises(bridge.BridgeError, match="timezone"):
        configure.rvps(bundle["referenceValues"], bundle["registrations"], "2026-12-15T13:01:48", "amd-snp")


class OperatorAPI:
    """Operator-owned layout and CAS semantics observed with Trustee 1.2.1."""
    def __init__(self, hardware="amd-snp", airgap=False):
        import base64
        import hashlib
        bundle, config, _ = approved(hardware)
        # Keep approvals relative to execution time; tests also run after 2026.
        bundle["expires"] = (datetime.now(timezone.utc) + timedelta(days=7)).isoformat()
        config.update(namespace="trustee", trusteeName="saw-trustee", airgap=airgap,
                      referenceSecret="public-references", snpVcekSecrets=[],
                      tdxCollateralSecret="tdx-collateral",
                      referenceSHA256=hashlib.sha256(configure.canonical(bundle).encode()).hexdigest())
        self.config, self.objects, self.writes = config, {}, []
        self.core = "/api/v1/namespaces/trustee"
        self.coco = "/apis/confidentialcontainers.org/v1alpha1/namespaces/trustee"
        self.add(self.coco + "/trusteeconfigs/saw-trustee", spec={"profileType": "Restricted"},
                 status={"kbsConfigRef": {"apiVersion": "confidentialcontainers.org/v1alpha1", "kind": "KbsConfig",
                                         "name": "saw-trustee-kbs-config", "namespace": "trustee"}})
        self.add(self.coco + "/kbsconfigs/saw-trustee-kbs-config", owner=("TrusteeConfig", "trustee-uid"),
                 spec={"kbsConfigMapName": "saw-trustee-kbs-config", "kbsSecretResources": ["provider-staging"],
                       "kbsAttestationPolicyConfigMapName": "saw-trustee-attestation-policy-cpu",
                       "kbsResourcePolicyConfigMapName": "saw-trustee-resource-policy",
                       "kbsRvpsRefValuesConfigMapName": "saw-trustee-rvps-reference-values"}, status={"isReady": True})
        self.add(self.core + "/secrets/public-references", data={"bundle.json": base64.b64encode(
            configure.canonical(bundle).encode()).decode()})
        for suffix in ("kbs-config", "attestation-policy-cpu", "resource-policy", "rvps-reference-values"):
            data = {"kbs-config.toml": '[http_server]\ninsecure_http=false\nprivate_key="/etc/https-key/privateKey"\n'
                    'certificate="/etc/https-cert/certificate"\n[admin]\nauthorization_mode="DenyAll"\n'
                    '[attestation_token]\ninsecure_header_jwk=false\nattestation_token_type="CoCo"\n'
                    'trusted_certs_paths=["/etc/attestation-cert/token.crt"]\n[attestation_service]\ntype="coco_as_builtin"\n'
                    '[attestation_service.verifier_config.snp_verifier]\n'
                    'vcek_sources=[{type="OfflineStore"},{type="KDS"}]\n'} if suffix == "kbs-config" else {}
            self.add(self.core + "/configmaps/saw-trustee-" + suffix,
                     owner=("TrusteeConfig", "trustee-uid"), data=data)

    def add(self, path, owner=None, **fields):
        meta = {"name": path.rsplit("/", 1)[1], "resourceVersion": "1", "uid": "object-uid", "generation": 1}
        if "/trusteeconfigs/" in path:
            meta["uid"] = "trustee-uid"
        if owner:
            meta["ownerReferences"] = [{"kind": owner[0], "uid": owner[1], "controller": True}]
        self.objects[path] = dict(metadata=meta, **fields)

    def request(self, method, path, body=None):
        obj = self.objects[path]
        if method == "GET":
            return deepcopy(obj)
        assert method == "PATCH"
        assert body[0] == {"op": "test", "path": "/metadata/resourceVersion",
                           "value": obj["metadata"]["resourceVersion"]}
        self.writes.append((path, deepcopy(body)))
        obj[body[1]["path"].removeprefix("/")] = deepcopy(body[1]["value"])
        obj["metadata"]["resourceVersion"] = str(int(obj["metadata"]["resourceVersion"]) + 1)
        return deepcopy(obj)

    def deployed(self):
        versions = ",".join(obj["metadata"]["name"] + ":" + obj["metadata"]["resourceVersion"]
                            for path, obj in self.objects.items() if "/configmaps/" in path)
        self.add("/apis/apps/v1/namespaces/trustee/deployments/trustee-deployment", owner=("KbsConfig", "object-uid"),
                 spec={"replicas": 1, "template": {"metadata": {"annotations": {
                     "kbs.confidentialcontainers.org/configmap-versions": versions}}}},
                 status={"observedGeneration": 1, "updatedReplicas": 1, "availableReplicas": 1,
                         "readyReplicas": 1, "replicas": 1})


@pytest.mark.parametrize("hardware,airgap", [("amd-snp", False), ("amd-snp", True),
                                           ("intel-tdx", False), ("intel-tdx", True), ("azure-peerpods", False)])
def test_reconcile_is_idempotent_and_preserves_bridge_membership(hardware, airgap):
    api = OperatorAPI(hardware, airgap)
    if hardware == "amd-snp" and airgap:
        api.config["snpVcekSecrets"] = [{"secretName": "vcek-one", "hwid": "a" * 128}]
    assert configure.reconcile(api.config, api)["status"] == "configured"
    before = len(api.writes)
    assert configure.reconcile(api.config, api)["status"] == "unchanged"
    assert len(api.writes) == before
    spec = api.objects[api.coco + "/kbsconfigs/saw-trustee-kbs-config"]["spec"]
    assert spec["kbsSecretResources"] == ["provider-staging"]
    assert spec["kbsResourcePolicyConfigMapName"] == "saw-trustee-resource-policy"
    api.deployed()
    assert configure.rollout_ready(api.config, api)["status"] == "ready"
    assert len(api.writes) == before  # readiness is read only


@pytest.mark.parametrize("failure", ["digest", "owner", "map-ref", "restricted", "token-trust", "offline-cache"])
def test_invalid_configuration_never_partially_publishes_policy(failure):
    api = OperatorAPI()
    if failure == "digest": api.config["referenceSHA256"] = "0" * 64
    elif failure == "owner":
        api.objects[api.core + "/configmaps/saw-trustee-rvps-reference-values"]["metadata"]["ownerReferences"] = []
    elif failure == "map-ref":
        api.objects[api.coco + "/kbsconfigs/saw-trustee-kbs-config"]["spec"]["kbsResourcePolicyConfigMapName"] = "foreign"
    elif failure in {"restricted", "token-trust"}:
        cm = api.objects[api.core + "/configmaps/saw-trustee-kbs-config"]["data"]
        before, after = ('"DenyAll"', '"AllowAll"') if failure == "restricted" else ('"CoCo"', '"JWT"')
        cm["kbs-config.toml"] = cm["kbs-config.toml"].replace(before, after)
    else: api.config["airgap"] = True
    with pytest.raises(bridge.BridgeError):
        configure.reconcile(api.config, api)
    assert api.writes == []


@pytest.mark.parametrize("failure", ["not-configured", "old-cm-version", "old-generation", "old-replica", "foreign-owner"])
def test_access_gate_rejects_incomplete_or_unapproved_rollout(failure):
    api = OperatorAPI()
    if failure != "not-configured": configure.reconcile(api.config, api)
    api.deployed()
    deployment = api.objects["/apis/apps/v1/namespaces/trustee/deployments/trustee-deployment"]
    if failure == "old-cm-version":
        deployment["spec"]["template"]["metadata"]["annotations"]["kbs.confidentialcontainers.org/configmap-versions"] = ""
    elif failure == "old-generation": deployment["status"]["observedGeneration"] = 0
    elif failure == "old-replica": deployment["status"]["replicas"] = 2
    elif failure == "foreign-owner": deployment["metadata"]["ownerReferences"] = []
    before = len(api.writes)
    with pytest.raises(bridge.BridgeError): configure.rollout_ready(api.config, api)
    assert len(api.writes) == before


@pytest.mark.parametrize("cidr", ["0.0.0.0/0", "10.0.0.0/24", "::/0", "127.0.0.1/32", "bad-address"])
def test_workload_allowance_rejects_broad_or_invalid_sources(cidr):
    script = FILES.parents[2] / "scripts/trustee-workload-access.py"
    spec = importlib.util.spec_from_file_location("trustee_access", script)
    access = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(access)
    with pytest.raises((bridge.BridgeError, ValueError)):
        access.allowance({}, None, [cidr])


def test_retiring_a_registration_cannot_reassign_its_old_measured_identity():
    import base64
    import hashlib
    api = OperatorAPI()
    configure.reconcile(api.config, api)
    api.writes.clear()
    reference = api.objects[api.core + "/secrets/public-references"]["data"]
    bundle = json.loads(base64.b64decode(reference["bundle.json"]))
    resource = api.config["resources"][0]
    resource.update(name="saw-cc-" + "b" * 56, registrationID="2" * 16,
                    owner={"issuer": "https://issuer.example", "subject": "another-owner"})
    bundle["registrations"][0].update(resource=resource["name"], registrationID=resource["registrationID"], owner=resource["owner"])
    raw = configure.canonical(bundle).encode()
    reference["bundle.json"] = base64.b64encode(raw).decode()
    api.config["referenceSHA256"] = hashlib.sha256(raw).hexdigest()
    with pytest.raises(bridge.BridgeError, match="belonged to a different"):
        configure.reconcile(api.config, api)
    assert api.writes == []


def test_workload_allowance_requires_rollout_and_only_opens_the_selected_sources(monkeypatch):
    script = FILES.parents[2] / "scripts/trustee-workload-access.py"
    spec = importlib.util.spec_from_file_location("trustee_access", script)
    access = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(access)
    monkeypatch.setattr(access, "rollout_ready", configure.rollout_ready)
    api = OperatorAPI()
    configure.reconcile(api.config, api)
    api.deployed()
    policy = access.allowance(api.config, api, ["10.1.2.3/32", "2001:db8::1/128"])
    assert policy["metadata"]["name"] == "saw-trustee-attested-guests"
    assert policy["spec"]["ingress"] == [{"from": [
        {"ipBlock": {"cidr": "10.1.2.3/32"}}, {"ipBlock": {"cidr": "2001:db8::1/128"}}],
        "ports": [{"protocol": "TCP", "port": 8080}]}]


def native_access_fixture(monkeypatch):
    import hashlib
    script = FILES.parents[2] / "scripts/trustee-workload-access.py"
    spec = importlib.util.spec_from_file_location("trustee_native_access", script)
    access = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(access)
    namespace_uid = "12345678-1234-4234-8234-123456789abc"
    owner_id = "87654321-1234-4234-8234-123456789abc"
    runtime = {"metadata": {"name": "kata-cc", "uid": "native-runtime"}, "handler": "kata-snp"}
    from saw_kubernetes.confidential import placement_digest
    approval = {"name": "kata-cc", "uid": "native-runtime", "sha256": placement_digest(runtime)}
    registration = {"namespace": "saw-alice", "namespaceUID": namespace_uid, "installationID": owner_id,
                    "registrationID": "1" * 16, "gatewayID": "alice", "runtimeClass": approval,
                    "owner": {"issuer": "https://issuer.example", "subject": "alice-subject"},
                    "initdataSHA256": "e" * 64}
    identity = [owner_id, registration["owner"]["issuer"], "alice-subject", "1" * 16, "supervisor", "inference"]
    resource = "saw-cc-" + hashlib.sha256(json.dumps(identity, separators=(",", ":")).encode()).hexdigest()[:56]
    namespace = {"metadata": {"uid": namespace_uid, "labels": {
        "kubernetes.io/metadata.name": "saw-alice", "saw.redhat.com/runtime-owner": owner_id,
        "saw.redhat.com/registration": "1" * 16}}}
    bindings = {"namespace": "saw-alice", "namespaceUID": namespace_uid, "ownerID": owner_id,
                "ownerSubject": "alice-subject", "confidential": {
                    "hardware": "amd-snp", "runtimeClass": approval, "ownerIssuer": "https://issuer.example",
                    "registrationID": "1" * 16, "initdataSHA256": "e" * 64}}
    enrollment = {"immutable": True, "metadata": {"labels": {"saw.redhat.com/runtime-owner": owner_id}},
                  "data": {"binding.json": json.dumps({"registration": "1" * 16, "intent": {"bindings": bindings}})}}
    bundle = {"registrations": [{"resource": resource, "registrationID": "1" * 16,
                                "owner": registration["owner"], "initdataSHA256": "e" * 64}]}
    objects = {"/api/v1/namespaces/saw-alice": namespace,
               "/apis/node.k8s.io/v1/runtimeclasses/kata-cc": runtime,
               "/api/v1/namespaces/saw-ctl-" + "1" * 16: {"metadata": {"labels": {
                   "kubernetes.io/metadata.name": "saw-ctl-" + "1" * 16,
                   "saw.redhat.com/runtime-owner": owner_id, "saw.redhat.com/registration": "1" * 16}}},
               "/api/v1/namespaces/saw-ctl-" + "1" * 16 + "/configmaps/saw-portal-enrollment": enrollment}

    class ReadOnlyAPI:
        def __init__(self):
            self.objects = objects
            self.requests = []

        def request(self, method, path, body=None):
            assert method == "GET" and body is None
            self.requests.append(path)
            return self.objects[path]

    objects["/apis/policy.networking.k8s.io/v1alpha1/adminnetworkpolicies/saw-saw-alice-runtime-egress"] = {
        "spec": {"subject": {"pods": {
            "namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "saw-alice"}},
            "podSelector": {"matchLabels": {"openshell.ai/boundary-role": "supervisor", "openshell.ai/gateway-id": "alice"}}}},
            "egress": [{"name": "trustee-kbs", "action": "Pass", "to": [{"pods": {
                "namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "trustee-system"}},
                "podSelector": {"matchLabels": {"app": "kbs"}}}}],
                "ports": [{"portNumber": {"protocol": "TCP", "port": 8080}}]},
                {"name": "deny-other-egress", "action": "Deny", "to": [{"networks": ["0.0.0.0/0", "::/0"]}]}]}}

    monkeypatch.setattr(access, "configuration_plan", lambda config, api: ([], {}, bundle))
    monkeypatch.setattr(access, "rollout_ready", lambda config, api: {"approvalDigest": "f" * 64})
    config = {"hardware": "amd-snp", "trusteeName": "saw-trustee", "namespace": "trustee-system"}
    return access, config, ReadOnlyAPI(), registration, namespace, runtime, enrollment, bundle


@pytest.mark.parametrize("legacy_rule", [False, True])
def test_native_allowance_survives_pod_replacement_without_allowing_the_agent(monkeypatch, legacy_rule):
    access, config, api, registration, *_ = native_access_fixture(monkeypatch)
    if legacy_rule:
        rule = api.objects["/apis/policy.networking.k8s.io/v1alpha1/adminnetworkpolicies/saw-saw-alice-runtime-egress"]["spec"]["egress"][0]
        rule["name"] = "trustee"
        rule["ports"].insert(0, {"portNumber": {"protocol": "TCP", "port": 443}})
    policy = access.native_allowance(config, api, registration)
    peer, = policy["spec"]["ingress"][0]["from"]
    assert peer["namespaceSelector"]["matchLabels"]["kubernetes.io/metadata.name"] == "saw-alice"
    assert peer["podSelector"]["matchLabels"] == {
        "openshell.ai/boundary-role": "supervisor", "openshell.ai/gateway-id": "alice",
        "openshell.ai/managed-by": "openshell"}
    assert "ipBlock" not in peer
    assert policy["spec"]["ingress"][0]["ports"] == [{"protocol": "TCP", "port": 8080}]
    assert policy["metadata"]["annotations"]["saw.redhat.com/reviewed-source-namespace-uid"] == registration["namespaceUID"]


def test_native_allowance_follows_the_verified_owner_control_namespace(monkeypatch):
    import hashlib
    access, config, api, registration, namespace, *_ = native_access_fixture(monkeypatch)
    legacy = "saw-ctl-" + registration["registrationID"]
    control = "saw-ctl-" + hashlib.sha256(registration["gatewayID"].encode()).hexdigest()[:20]
    namespace["metadata"]["labels"]["saw.redhat.com/control-namespace"] = control
    old_path, new_path = "/api/v1/namespaces/" + legacy, "/api/v1/namespaces/" + control
    api.objects[new_path] = api.objects.pop(old_path)
    api.objects[new_path]["metadata"]["labels"]["kubernetes.io/metadata.name"] = control
    api.objects[new_path + "/configmaps/saw-portal-enrollment"] = api.objects.pop(
        old_path + "/configmaps/saw-portal-enrollment")
    policy = access.native_allowance(config, api, registration)
    assert policy["metadata"]["name"].endswith(registration["registrationID"])
    assert new_path + "/configmaps/saw-portal-enrollment" in api.requests
    assert not any(path.startswith(old_path) for path in api.requests)


@pytest.mark.parametrize("control", ["trustee-system", "saw-ctl-" + "a" * 20, "", "../../secrets"])
def test_native_allowance_cannot_redirect_enrollment_reads_with_a_namespace_label(monkeypatch, control):
    access, config, api, registration, namespace, *_ = native_access_fixture(monkeypatch)
    namespace["metadata"]["labels"]["saw.redhat.com/control-namespace"] = control
    with pytest.raises(bridge.BridgeError, match="control namespace"):
        access.native_allowance(config, api, registration)
    assert not any("saw-portal-enrollment" in path for path in api.requests)


@pytest.mark.parametrize("failure", ["foreign-owner", "foreign-registration", "wrong-name", "retiring"])
def test_native_allowance_requires_owned_control_namespace_before_reading_enrollment(monkeypatch, failure):
    access, config, api, registration, *_ = native_access_fixture(monkeypatch)
    control = api.objects["/api/v1/namespaces/saw-ctl-" + registration["registrationID"]]["metadata"]
    if failure == "retiring":
        control["deletionTimestamp"] = "now"
    else:
        label = {"foreign-owner": "saw.redhat.com/runtime-owner", "foreign-registration": "saw.redhat.com/registration",
                 "wrong-name": "kubernetes.io/metadata.name"}[failure]
        control["labels"][label] = "foreign"
    with pytest.raises(bridge.BridgeError, match="control namespace ownership"):
        access.native_allowance(config, api, registration)
    assert not any("saw-portal-enrollment" in path for path in api.requests)


@pytest.mark.parametrize("failure", ["missing-rule", "wrong-namespace", "wrong-port", "wrong-pods", "after-deny", "agent-source"])
def test_native_allowance_requires_the_live_supervisor_kbs_egress(monkeypatch, failure):
    access, config, api, registration, *_ = native_access_fixture(monkeypatch)
    policy = api.objects["/apis/policy.networking.k8s.io/v1alpha1/adminnetworkpolicies/saw-saw-alice-runtime-egress"]["spec"]
    rule = policy["egress"][0]
    if failure == "missing-rule": policy["egress"].pop(0)
    elif failure == "wrong-namespace": rule["to"][0]["pods"]["namespaceSelector"]["matchLabels"]["kubernetes.io/metadata.name"] = "other-trustee"
    elif failure == "wrong-port": rule["ports"][0]["portNumber"]["port"] = 443
    elif failure == "wrong-pods": rule["to"][0]["pods"]["podSelector"]["matchLabels"] = {"app": "other"}
    elif failure == "after-deny": policy["egress"].reverse()
    elif failure == "agent-source": policy["subject"]["pods"]["podSelector"]["matchLabels"].pop("openshell.ai/boundary-role")
    with pytest.raises(bridge.BridgeError, match="supervisor.*egress"):
        access.native_allowance(config, api, registration)


@pytest.mark.parametrize("failure", ["azure", "namespace-replaced", "namespace-retiring", "foreign-label",
    "runtime-replaced", "runtime-placement", "wrong-runtime-name", "mutable-enrollment", "foreign-enrollment",
    "changed-enrollment", "missing-approval", "wrong-measurement", "rollout-pending"])
def test_native_allowance_refuses_unapproved_or_changed_registrations(monkeypatch, failure):
    access, config, api, registration, namespace, runtime, enrollment, bundle = native_access_fixture(monkeypatch)
    if failure == "azure": config["hardware"] = "azure-peerpods"
    elif failure == "namespace-replaced": namespace["metadata"]["uid"] = "replacement"
    elif failure == "namespace-retiring": namespace["metadata"]["deletionTimestamp"] = "now"
    elif failure == "foreign-label": namespace["metadata"]["labels"]["saw.redhat.com/registration"] = "2" * 16
    elif failure == "runtime-replaced": runtime["metadata"]["uid"] = "replacement"
    elif failure == "runtime-placement": runtime["scheduling"] = {"nodeSelector": {"foreign": "true"}}
    elif failure == "wrong-runtime-name": registration["runtimeClass"]["name"] = "../../secrets"
    elif failure == "mutable-enrollment": enrollment["immutable"] = False
    elif failure == "foreign-enrollment": enrollment["metadata"]["labels"]["saw.redhat.com/runtime-owner"] = "foreign"
    elif failure == "changed-enrollment":
        binding = json.loads(enrollment["data"]["binding.json"])
        binding["intent"]["bindings"]["confidential"]["initdataSHA256"] = "a" * 64
        enrollment["data"]["binding.json"] = json.dumps(binding)
    elif failure == "missing-approval": bundle["registrations"] = []
    elif failure == "wrong-measurement": bundle["registrations"][0]["initdataSHA256"] = "b" * 64
    elif failure == "rollout-pending":
        def pending(config, api): raise bridge.BridgeError("rollout not ready")
        monkeypatch.setattr(access, "rollout_ready", pending)
    with pytest.raises((bridge.BridgeError, ValueError)):
        access.native_allowance(config, api, registration)
