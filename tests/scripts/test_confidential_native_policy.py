"""Exercise the native policy compiler and its runtime authorization boundary."""
import copy
import hashlib
import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
FIXTURES = ROOT / 'tests/fixtures/confidential-native-policy'
ASSETS = ROOT / 'tools/confidential/policy-assets'
spec = importlib.util.spec_from_file_location('native_policy', ROOT / 'tools/confidential/native-policy.py')
native = importlib.util.module_from_spec(spec)
spec.loader.exec_module(native)


def inputs():
    pod = json.loads((FIXTURES / 'pod.json').read_text())
    data = json.loads((FIXTURES / 'generated-data.json').read_text())
    profile = json.loads((FIXTURES / 'runtime-profile.json').read_text())
    return pod, data, profile


def compile_inputs(pod, data, profile):
    rules = (ASSETS / 'rules.rego').read_text().rstrip('\n')
    return native.compile_policy(pod, rules + '\n\npolicy_data := ' + json.dumps(data), profile)


def test_pinned_inputs_and_required_bootstrap():
    pod, data, profile = inputs()
    result = compile_inputs(pod, data, profile)
    prefix, raw = result.split('\n\npolicy_data := ', 1)
    generated = json.loads(raw)
    assert 'print(' not in prefix
    assert generated['saw_required_environment'] == [
        entry['name'] + '=' + entry.get('value', '') for entry in pod['spec']['containers'][0]['env']]
    assert generated['saw_crio']['runtimeHandler'] == 'kata-snp'
    assert hashlib.sha256((ASSETS / 'rules.rego').read_bytes()).hexdigest() == '0dd95a1d9d194e8e2ce71ba5befb40c813475457b100c35d9f26a1dc77894d10'
    assert hashlib.sha256((ASSETS / 'vendor-settings.json').read_bytes()).hexdigest() == '04bf91a0ec5154fd4aa16c20b23dc985bfeba4d90f041b01b2d70993bc4272d6'


@pytest.mark.parametrize('change', ['version', 'handler', 'pause-tag', 'image-tag', 'root', 'privileged',
    'host-network', 'env-from', 'duplicate-env', 'raw-key', 'loader', 'wrong-owner', 'wrong-registration',
    'legacy-resource', 'missing-bootstrap', 'wrong-generated-pod', 'wrong-generated-image',
    'wrong-generated-command', 'exec-command', 'file-wildcard'])
def test_incompatible_or_weakened_input_is_rejected(change):
    pod, data, profile = inputs()
    c = pod['spec']['containers'][0]
    if change == 'version': profile['name'] = 'crio-1.34-oci-1.2.1-v1'
    elif change == 'handler': profile['handler'] = 'kata'
    elif change == 'pause-tag': profile['pauseImage'] = 'example.test/pause:latest'
    elif change == 'image-tag': c['image'] = 'example.test/supervisor:latest'
    elif change == 'root': c['securityContext']['runAsUser'] = 0
    elif change == 'privileged': c['securityContext']['privileged'] = True
    elif change == 'host-network': pod['spec']['hostNetwork'] = True
    elif change == 'env-from': c['envFrom'] = [{'secretRef': {'name': 'legacy'}}]
    elif change == 'duplicate-env': c['env'].append(copy.deepcopy(c['env'][0]))
    elif change == 'raw-key': c['env'].append({'name': 'NVIDIA_API_KEY', 'value': 'synthetic-forbidden'})
    elif change == 'loader': c['env'].append({'name': 'LD_PRELOAD', 'value': '/run/injected.so'})
    elif change in {'wrong-owner', 'wrong-registration', 'legacy-resource'}:
        entry = next(e for e in c['env'] if e['name'] == 'SAW_CONFIDENTIAL_BOOTSTRAP_JSON')
        bootstrap = json.loads(entry['value'])
        n = bootstrap['nativeCredentials']
        if change == 'wrong-owner': n['owner'] = ''
        elif change == 'wrong-registration': n['registration'] = 'unscoped'
        else: n['bindings']['NVIDIA_API_KEY']['resource'] = 'default/shared/key'
        entry['value'] = json.dumps(bootstrap)
    elif change == 'missing-bootstrap': c['env'] = []
    elif change == 'wrong-generated-pod': data['containers'][0]['OCI']['Annotations']['io.kubernetes.cri.sandbox-name'] = '^other$'
    elif change == 'wrong-generated-image': data['containers'][1]['OCI']['Annotations']['io.kubernetes.cri.image-name'] = 'example.test/foreign@sha256:' + 'b' * 64
    elif change == 'wrong-generated-command': data['containers'][1]['OCI']['Process']['Args'] = ['/bin/sh']
    elif change == 'exec-command': data['request_defaults']['ExecProcessRequest']['allowed_commands'] = [['/bin/sh']]
    else: data['request_defaults']['CopyFileRequest'] = ['.*']
    with pytest.raises((ValueError, KeyError)):
        compile_inputs(pod, data, profile)


def test_another_rules_revision_is_rejected():
    pod, data, profile = inputs()
    with pytest.raises(ValueError, match='unapproved'):
        native.compile_policy(pod, (ASSETS / 'rules.rego').read_text() + '\n\npolicy_data := ' + json.dumps(data), profile)


def test_duplicate_bootstrap_json_properties_are_rejected():
    pod, data, profile = inputs()
    c = pod['spec']['containers'][0]
    entry = next(e for e in c['env'] if e['name'] == 'SAW_CONFIDENTIAL_BOOTSTRAP_JSON')
    entry['value'] = entry['value'].replace('"owner":', '"owner":"foreign","owner":')
    with pytest.raises(ValueError, match='duplicate'):
        compile_inputs(pod, data, profile)


def launch_template_inputs():
    pod, data, profile = inputs()
    sandbox_id = '01234567-89ab-4cde-8fab-0123456789ab'
    pod['metadata'].update(name='os-supervisor-' + sandbox_id,
        annotations={'openshell.ai/sandbox-id': sandbox_id})
    for entry in pod['spec']['containers'][0]['env']:
        if entry['name'] == 'OPENSHELL_SANDBOX_ID': entry['value'] = sandbox_id
    for item in data['containers']:
        item['OCI']['Annotations']['io.kubernetes.cri.sandbox-name'] = '^os-supervisor-' + sandbox_id + '$'
    data['containers'][1]['OCI']['Process']['Env'] = [
        'OPENSHELL_SANDBOX_ID=' + sandbox_id if entry.startswith('OPENSHELL_SANDBOX_ID=') else entry
        for entry in data['containers'][1]['OCI']['Process']['Env']]
    return pod, data, profile


def test_launch_template_keeps_the_full_bootstrap_and_only_varies_the_linked_uuid():
    pod, data, profile = launch_template_inputs()
    result = native.compile_policy(pod, (ASSETS / 'rules.rego').read_text().rstrip('\n') +
        '\n\npolicy_data := ' + json.dumps(data), profile, launch_identity='openshell-sandbox-v4')
    generated = json.loads(result.split('\n\npolicy_data := ', 1)[1])
    required = generated['saw_required_environment']
    assert required == [entry['name'] + '=' + entry.get('value', '')
        for entry in pod['spec']['containers'][0]['env'] if entry['name'] != 'OPENSHELL_SANDBOX_ID']
    assert any(e.startswith('SAW_CONFIDENTIAL_BOOTSTRAP_JSON=') for e in required)
    assert generated['saw_crio']['namePattern'] == '^os-supervisor-' + native.UUID4 + '$'


@pytest.mark.parametrize('change', ['pod-name', 'annotation', 'missing-annotation', 'version', 'variant', 'unknown-mode'])
def test_launch_template_rejects_unlinked_or_unbounded_identity(change):
    pod, data, profile = launch_template_inputs()
    mode = 'openshell-sandbox-v4'
    if change == 'pod-name': pod['metadata']['name'] = 'foreign'
    elif change == 'annotation': pod['metadata']['annotations']['openshell.ai/sandbox-id'] = 'foreign'
    elif change == 'missing-annotation': pod['metadata'].pop('annotations')
    elif change in {'version', 'variant'}:
        entry = next(e for e in pod['spec']['containers'][0]['env'] if e['name'] == 'OPENSHELL_SANDBOX_ID')
        entry['value'] = entry['value'].replace('-4cde-', '-1cde-') if change == 'version' else entry['value'].replace('-8fab-', '-7fab-')
    else: mode = 'arbitrary'
    with pytest.raises(ValueError):
        native.compile_policy(pod, (ASSETS / 'rules.rego').read_text().rstrip('\n') +
            '\n\npolicy_data := ' + json.dumps(data), profile, launch_identity=mode)
