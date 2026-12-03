"""custom-inference: one profile for every workspace, each key to its own server.

The gateway takes provider profiles from the governance interceptor, which
vends them from Git (the pattern's and the deployment's own in
overrides/governance-profiles) and refuses providers that do not use one; the
supervisor enforces them. The runtime keeps no copy, so a new provider needs no
new runtime image. Only custom-inference is checked here: its shared profile may
name only this workspace's customInferenceURL host on 443.
"""
import pytest

from saw_kubernetes import ContractError, Reconciler, compile_profile_files
from .profile_fixtures import fixture_inputs
from .test_runtime import FakeGateway

ENFORCE = "NETWORK_ENFORCEMENT_MODE_ENFORCE"
SITE_URL = "https://models.fixture.test/v1"
PLATFORM = "interceptor/governance"


def endpoint(host, port=443, **extra):
    return {"host": host, "port": port, "protocol": "rest", "enforcement": ENFORCE, **extra}


def check(endpoints, url=SITE_URL):
    Reconciler._verify_custom_inference({"customInferenceURL": url}, {"endpoints": endpoints})


def test_custom_inference_host_must_be_the_site_url_host():
    check([endpoint("models.fixture.test")])
    with pytest.raises(ContractError, match="endpoints differ") as error:
        check([endpoint("api.inference.example.com")])
    assert error.value.safe_reason == "ProviderProfileMismatch"
    # One shared profile cannot list several tenants' hosts either.
    with pytest.raises(ContractError, match="endpoints differ"):
        check([endpoint("models.fixture.test"), endpoint("api.inference.example.com")])


def test_custom_inference_keeps_its_port():
    with pytest.raises(ContractError, match="endpoints differ"):
        check([endpoint("models.fixture.test", ports=[443, 8443])])


class ProfileGateway(FakeGateway):
    def __init__(self, endpoints, source=PLATFORM):
        super().__init__()
        self.endpoints, self.source = endpoints, source

    def call(self, method, request):
        if method == "GetProviderProfile" and request["id"] == "custom-inference":
            self.calls.append((method, request))
            return {"profile": {"id": "custom-inference", "source": self.source, "endpoints": self.endpoints,
                                "credentials": [{"env_vars": ["CUSTOM_INFERENCE_API_KEY"]}]}}
        return super().call(method, request)


def test_mismatched_profile_stops_the_reconciler_before_create_provider(tmp_path):
    files, config = fixture_inputs()
    plan = compile_profile_files(files, config)
    gateway = ProfileGateway([endpoint("api.inference.example.com")])
    reconciler = Reconciler(gateway, tmp_path / "state", lambda _: None,
                            read_credential=lambda secret, key: ("value", "1"))
    with pytest.raises(ContractError) as error:
        reconciler.reconcile(plan, generation=1)
    assert error.value.safe_reason == "ProviderProfileMismatch"
    assert not [m for m, _ in gateway.calls if m == "CreateProvider"]


def test_matching_profile_lets_the_reconciler_create_the_provider(tmp_path):
    files, config = fixture_inputs()
    plan = compile_profile_files(files, config)
    gateway = ProfileGateway([endpoint("models.fixture.test")])
    reconciler = Reconciler(gateway, tmp_path / "state", lambda _: None,
                            read_credential=lambda secret, key: ("value", "1"))
    created = lambda: [m for m, _ in gateway.calls if m == "CreateProvider"]
    for _ in range(4):   # workspace and membership come first
        try:
            reconciler.reconcile(plan, generation=1)
        except ContractError:
            pass   # the bare fake returns no provider revision; the create is what counts
        if created():
            break
    assert created()
