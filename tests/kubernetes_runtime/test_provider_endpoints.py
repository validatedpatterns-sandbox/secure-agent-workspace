"""A credentialed provider's live profile must be the governed platform profile.

OpenShell attaches a provider's credential to the endpoints in its profile, and
the gateway takes its profiles from the governance interceptor: the pattern's
governed profiles and the ones a deployment publishes in
overrides/governance-profiles, as for VM workspaces. The reconciler checks that
the live profile is that platform profile and is enforced; it keeps no copy to
compare, so a new provider needs no new runtime image. custom-inference, one
profile for every workspace, may name only this workspace's model server.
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


def check(kind, endpoints, url=SITE_URL, source=PLATFORM):
    Reconciler._verify_governed_profile({"customInferenceURL": url}, kind,
                                        {"source": source, "endpoints": endpoints})


def test_custom_inference_host_must_be_the_site_url_host():
    check("custom-inference", [endpoint("models.fixture.test")])
    with pytest.raises(ContractError, match="endpoints differ") as error:
        check("custom-inference", [endpoint("api.inference.example.com")])
    assert error.value.safe_reason == "ProviderProfileMismatch"
    # One shared profile cannot list several tenants' hosts either.
    with pytest.raises(ContractError, match="endpoints differ"):
        check("custom-inference", [endpoint("models.fixture.test"), endpoint("api.inference.example.com")])


@pytest.mark.parametrize("kind", ["nvidia", "slack", "devx-github"])
def test_a_governed_profile_is_accepted_as_the_interceptor_serves_it(kind):
    """Shipped or published by the deployment: the runtime image holds no copy."""
    check(kind, [endpoint("api.github.com", rules=[{"allow": {"method": "GET", "path": "/repos/o/r/**"}}]),
                 endpoint("github.com", path="/o/r.git")])


@pytest.mark.parametrize("source", ["workspace/custom", "", "file/local"])
def test_a_profile_not_served_by_the_interceptor_is_refused(source):
    """A workspace administrator's same-name profile is not the platform's."""
    with pytest.raises(ContractError, match="not an enforced governed platform profile") as error:
        check("slack", [endpoint("slack.com")], source=source)
    assert error.value.safe_reason == "ProviderProfileMismatch"


@pytest.mark.parametrize("bad", [
    endpoint("models.fixture.test", enforcement="NETWORK_ENFORCEMENT_MODE_AUDIT"),
    {"host": "models.fixture.test", "port": 443},                      # unspecified = audit
    endpoint("models.fixture.test", allowed_ips=["203.0.113.7"]),
    endpoint(""),
])
@pytest.mark.parametrize("kind", ["custom-inference", "devx-github"])
def test_every_endpoint_is_enforced_by_host(kind, bad):
    with pytest.raises(ContractError, match="not an enforced governed platform profile"):
        check(kind, [bad])


def test_a_profile_without_endpoints_is_refused():
    with pytest.raises(ContractError):
        check("devx-github", [])


def test_custom_inference_keeps_its_port():
    with pytest.raises(ContractError, match="endpoints differ"):
        check("custom-inference", [endpoint("models.fixture.test", ports=[443, 8443])])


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


@pytest.mark.parametrize("gateway", [
    lambda: ProfileGateway([endpoint("api.inference.example.com")]),
    lambda: ProfileGateway([endpoint("models.fixture.test")], source="workspace/custom"),
])
def test_mismatched_profile_stops_the_reconciler_before_create_provider(tmp_path, gateway):
    files, config = fixture_inputs()
    plan = compile_profile_files(files, config)
    gateway = gateway()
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
