"""Provider profiles are the governance interceptor's, as for VM workspaces.

Every gateway takes its provider profiles from the one governance interceptor,
which vends them from Git (the governance-policy chart: the pattern's profiles
and the deployment's own deploymentProfiles) and refuses providers that do not use one; the
supervisor sends a key only to its profile's endpoints. The reconciler keeps no
copy of the profiles and does not second-guess them, so a new or changed
provider needs no new runtime image.
"""
import pytest

from saw_kubernetes import ContractError, Reconciler, compile_profile_files
from .profile_fixtures import fixture_inputs
from .test_runtime import FakeGateway

ENFORCE = "NETWORK_ENFORCEMENT_MODE_ENFORCE"


def endpoint(host, port=443, **extra):
    return {"host": host, "port": port, "protocol": "rest", "enforcement": ENFORCE, **extra}


class ProfileGateway(FakeGateway):
    def __init__(self, profile):
        super().__init__()
        self.profile = profile

    def call(self, method, request):
        if method == "GetProviderProfile" and request["id"] == "custom-inference":
            self.calls.append((method, request))
            return {"profile": self.profile}
        return super().call(method, request)


def reconcile_until_create(gateway, tmp_path):
    files, config = fixture_inputs()
    plan = compile_profile_files(files, config)
    reconciler = Reconciler(gateway, tmp_path / "state", lambda _: None,
                            read_credential=lambda secret, key: ("value", "1"))
    created = lambda: [m for m, _ in gateway.calls if m == "CreateProvider"]
    for _ in range(4):   # workspace and membership come first
        try:
            reconciler.reconcile(plan, generation=1)
        except ContractError as error:
            if error.safe_reason == "ProviderProfileMismatch":
                raise
            # the bare fake returns no provider revision; the create is what counts
        if created():
            break
    return created()


@pytest.mark.parametrize("endpoints", [
    [endpoint("models.fixture.test")],
    # Whatever the interceptor serves is used as is: no copy to compare with.
    [endpoint("other.example", rules=[{"allow": {"method": "POST", "path": "/v1/**"}}]),
     endpoint("models.fixture.test")],
])
def test_the_served_profile_is_trusted_as_is(tmp_path, endpoints):
    gateway = ProfileGateway({"id": "custom-inference", "source": "interceptor/governance",
                              "endpoints": endpoints,
                              "credentials": [{"env_vars": ["CUSTOM_INFERENCE_API_KEY"]}]})
    assert reconcile_until_create(gateway, tmp_path)


@pytest.mark.parametrize("profile", [
    {"id": "something-else", "credentials": [{"env_vars": ["CUSTOM_INFERENCE_API_KEY"]}]},
    {"id": "custom-inference", "credentials": []},
    {"id": "custom-inference", "credentials": [{"env_vars": ["A"]}, {"env_vars": ["B"]}]},
    {"id": "custom-inference", "credentials": [{"name": "key"}]},
])
def test_a_credentialed_profile_still_declares_one_credential_env_var(tmp_path, profile):
    """The agent reads its key from that env var's placeholder."""
    with pytest.raises(ContractError) as error:
        reconcile_until_create(ProfileGateway(profile), tmp_path)
    assert error.value.safe_reason == "ProviderProfileMismatch"
