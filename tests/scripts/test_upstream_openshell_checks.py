import importlib.util
from pathlib import Path

import pytest


RELEASE = 'saw-pilot-gateway'
NAMESPACE = 'saw-pilot'
IMAGE = 'example.test/pinned@sha256:' + '1' * 64
CHECKER = Path(__file__).resolve().parents[2] / 'scripts/ci/upstream_openshell_checks.py'


def check(documents, mode='container'):
    spec = importlib.util.spec_from_file_location('upstream_openshell_checks', CHECKER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.check_render(documents, release=RELEASE, namespace=NAMESPACE, mode=mode)


def object_(kind, name, **fields):
    return {'kind': kind, 'metadata': {'name': name, 'namespace': NAMESPACE}, **fields}


@pytest.fixture
def render():
    bindings = {
        'CreateSandbox': ['modify_operation', 'validate'],
        'CreateProvider': ['validate'],
        'UpdateConfig': ['validate'],
        'SubmitPolicyAnalysis': ['validate'],
        'ImportProviderProfiles': ['validate'],
        'UpdateProviderProfiles': ['validate'],
        'DeleteProviderProfile': ['validate'],
    }
    config = f'''
[openshell]
version = 2
[openshell.gateway]
compute_driver = "kubernetes"
policy_validation_failure_mode = "fail_closed"
disable_tls = false
enable_loopback_service_http = false
enable_websocket_tunnel = true
provider_profile_sources = [{{type = "interceptor", name = "governance"}}]
[openshell.gateway.mtls_auth]
enabled = false
operator_enabled = true
[openshell.gateway.auth]
allow_unauthenticated_users = false
[openshell.gateway.tls]
cert_path = "/etc/openshell-tls/server/tls.crt"
key_path = "/etc/openshell-tls/server/tls.key"
client_ca_path = "/etc/openshell-tls/client-ca/ca.crt"
[openshell.gateway.gateway_jwt]
signing_key_path = "/etc/openshell-jwt/signing.pem"
public_key_path = "/etc/openshell-jwt/public.pem"
kid_path = "/etc/openshell-jwt/kid"
[openshell.gateway.oidc]
issuer = "https://issuer.example.test/realms/saw"
audience = "openshell"
admin_role = "saw-admin"
user_role = "saw-user"
roles_claim = "realm_access.roles"
dangerously_allow_insecure_http = false
[openshell.gateway.credential_storage]
key_encryption_key_env = "OPENSHELL_GATEWAY_CREDENTIAL_KEY_ENCRYPTION_KEY"
[openshell.gateway.otlp.ocsf]
enabled = true
endpoint = "http://collector.example.test:4317"
[[openshell.gateway.interceptors]]
name = "governance"
grpc_endpoint = "http://governance.example.test:18081"
failure_policy = "fail_closed"
binding_policy = "allowlist"
[openshell.drivers.kubernetes]
namespace = "{NAMESPACE}"
workspace_mode = "shared"
service_account_name = "saw-sandbox"
client_tls_secret_name = "server-tls"
grpc_endpoint = "https://{RELEASE}.{NAMESPACE}.svc.cluster.local:8080"
allow_driver_config = true
default_image = "{IMAGE}"
supervisor_image = "{IMAGE}"
sandbox_runtime_image = "{IMAGE}"
[openshell.drivers.kubernetes.resource_admission]
enabled = true
[openshell.drivers.kubernetes.resource_admission.required_labels]
"openshell.ai/sandbox-attachable" = "true"
"openshell.ai/sandbox-attachable-workspace" = "${{workspace}}"
'''
    for rpc, phases in bindings.items():
        config += f'\n[[openshell.gateway.interceptors.bindings]]\nrpc = "openshell.v1.OpenShell/{rpc}"\nphases = {phases!r}\n'
    volumes = [{'name': 'gateway-config', 'configMap': {'name': 'gateway-config'}}]
    mounts = [{'name': 'gateway-config', 'mountPath': '/etc/openshell/gateway.toml', 'subPath': 'gateway.toml', 'readOnly': True}]
    for name, secret, path in (
        ('tls-cert', 'server-tls', '/etc/openshell-tls/server'),
        ('tls-client-ca', 'server-tls', '/etc/openshell-tls/client-ca'),
        ('peer-client-tls', 'peer-tls', '/etc/openshell-tls/peer-client'),
        ('sandbox-jwt', 'jwt', '/etc/openshell-jwt'),
    ):
        volumes.append({'name': name, 'secret': {'secretName': secret}})
        mounts.append({'name': name, 'mountPath': path, 'readOnly': True})
    volumes[2]['secret']['items'] = [{'key': 'ca.crt', 'path': 'ca.crt'}]
    gateway = {
        'name': 'openshell-gateway', 'image': IMAGE, 'volumeMounts': mounts,
        'env': [{
            'name': 'OPENSHELL_GATEWAY_CREDENTIAL_KEY_ENCRYPTION_KEY',
            'valueFrom': {'secretKeyRef': {'name': 'existing-kek', 'key': 'key-encryption-key'}},
        }],
    }
    labels = {'app.kubernetes.io/instance': RELEASE}
    sts = object_('StatefulSet', RELEASE, spec={
        'replicas': 1,
        'template': {'metadata': {'labels': labels}, 'spec': {
            'serviceAccountName': 'saw-gateway', 'containers': [gateway], 'volumes': volumes,
        }},
    })
    return [
        sts, object_('ConfigMap', 'gateway-config', data={'gateway.toml': config}),
        object_('Service', RELEASE, spec={'selector': labels, 'ports': [{'port': 8080}]}),
        object_('ServiceAccount', 'saw-sandbox', automountServiceAccountToken=False),
    ]


def test_accepts_the_rendered_container_contract(render):
    assert check(render) == []


def test_requires_both_kata_runtime_classes(render):
    config = render[1]['data']['gateway.toml']
    render[1]['data']['gateway.toml'] = config.replace(
        'workspace_mode = "shared"', 'workspace_mode = "shared"\ndefault_runtime_class_name = "saw-kata"'
    )
    assert any('Kata' in gap for gap in check(render, 'kata'))
    render[1]['data']['gateway.toml'] = config.replace(
        'workspace_mode = "shared"',
        'workspace_mode = "shared"\ndefault_runtime_class_name = "saw-kata"\nsupervisor_runtime_class_name = "saw-kata"',
    )
    assert check(render, 'kata') == []


def test_rejects_the_broad_hook_role_through_a_cluster_role_reference(render):
    role = object_('ClusterRole', 'bootstrap', rules=[{
        'apiGroups': [''], 'resources': ['secrets'], 'verbs': ['get', 'create'],
    }])
    binding = object_('RoleBinding', 'bootstrap', roleRef={'kind': 'ClusterRole', 'name': 'bootstrap'},
                      subjects=[{'kind': 'ServiceAccount', 'name': 'certgen', 'namespace': NAMESPACE}])
    job = object_('Job', 'certgen', spec={'template': {'spec': {'serviceAccountName': 'certgen', 'containers': [
        {'name': 'certgen', 'image': IMAGE, 'args': ['generate-certs', '--jwt-only', '--jwt-secret-name=jwt']},
    ]}}})
    render.extend([role, binding, job])
    gaps = check(render)
    assert any('JWT bootstrap' in gap and 'namespace-wide Secret' in gap for gap in gaps)
    role['rules'] = [{'apiGroups': [''], 'resources': ['secrets'], 'verbs': ['get'], 'resourceNames': ['jwt']}]
    assert check(render) == []


def test_rejects_indirect_workload_permissions_bound_to_sandbox(render):
    render.extend([
        object_('Role', 'writer', rules=[{'apiGroups': ['apps'], 'resources': ['deployments'], 'verbs': ['create']}]),
        object_('RoleBinding', 'writer', roleRef={'kind': 'Role', 'name': 'writer'},
                subjects=[{'kind': 'Group', 'name': f'system:serviceaccounts:{NAMESPACE}'}]),
    ])
    assert any('sandbox' in gap and 'RBAC' in gap for gap in check(render))


def test_gateway_cannot_read_an_exact_named_operator_leaf(render):
    rule = {'apiGroups': [''], 'resources': ['secrets'], 'verbs': ['get'], 'resourceNames': ['saw-reconciler-tls']}
    render.extend([
        object_('Role', 'tls-reader', rules=[rule]),
        object_('RoleBinding', 'tls-reader', roleRef={'kind': 'Role', 'name': 'tls-reader'},
                subjects=[{'kind': 'ServiceAccount', 'name': 'saw-gateway', 'namespace': NAMESPACE}]),
    ])
    assert any('outside its reviewed trust' in gap for gap in check(render))
    rule['resourceNames'] = ['server-tls']
    assert check(render) == []


def test_allows_omission_of_default_unauthenticated_false(render):
    config = render[1]['data']['gateway.toml']
    render[1]['data']['gateway.toml'] = config.replace(
        '[openshell.gateway.auth]\nallow_unauthenticated_users = false\n', ''
    )
    assert check(render) == []


def test_rejects_the_issuer_signing_key_as_the_trust_volume(render):
    render.extend([
        object_('Certificate', 'ca', spec={'isCA': True, 'secretName': 'server-tls'}),
        object_('Issuer', 'signer', spec={'ca': {'secretName': 'server-tls'}}),
    ])
    assert any('CA signing' in gap for gap in check(render))


def test_rejects_unprojected_trust_and_rendered_secret_data_without_echoing_values(render):
    render[0]['spec']['template']['spec']['volumes'][2]['secret'].pop('items')
    render.append(object_('Secret', 'existing-kek', stringData={'key-encryption-key': 'sensitive-sentinel'}))
    gaps = check(render)
    assert any('CA-only' in gap for gap in gaps)
    assert any('KEK' in gap for gap in gaps)
    assert any('Secret data' in gap for gap in gaps)
    assert 'sensitive-sentinel' not in '\n'.join(gaps)


@pytest.mark.parametrize(('old', 'new', 'message'), [
    ('operator_enabled = true', 'operator_enabled = false', 'operator'),
    ('failure_policy = "fail_closed"', 'failure_policy = "fail_open"', 'governance'),
    ('/CreateSandbox"', '/ListSandboxes"', 'governance'),
    ('client_tls_secret_name = "server-tls"', 'client_tls_secret_name = "peer-tls"', 'driver trust'),
    (f'default_image = "{IMAGE}"', 'default_image = "example.test/latest"', 'image digest'),
    ('workspace_mode = "shared"', 'workspace_mode = "managed"', 'shared'),
])
def test_rejects_mismatches_in_emitted_toml(render, old, new, message):
    render[1]['data']['gateway.toml'] = render[1]['data']['gateway.toml'].replace(old, new)
    assert any(message in gap for gap in check(render))


def test_never_reports_bad_toml_values(render):
    render[1]['data']['gateway.toml'] = 'unexpected private fixture value'
    assert check(render) == ['The mounted gateway.toml is missing or invalid.']


def test_reports_invalid_interceptor_structure_without_echoing_it(render):
    config = render[1]['data']['gateway.toml']
    render[1]['data']['gateway.toml'] = config.split('[[openshell.gateway.interceptors]]')[0].replace(
        '[openshell.gateway]\n', '[openshell.gateway]\ninterceptors = "sensitive-sentinel"\n'
    )
    gaps = check(render)
    assert any('governance' in gap for gap in gaps)
    assert 'sensitive-sentinel' not in '\n'.join(gaps)
