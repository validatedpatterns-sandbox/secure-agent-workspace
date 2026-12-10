#!/usr/bin/env python3
"""Generate OPA tests for the exact native supervisor policy compiler."""
import argparse
import copy
import importlib.util
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
FIXTURES = ROOT / 'tests/fixtures/confidential-native-policy'


def generate(output):
    spec = importlib.util.spec_from_file_location('native_policy', ROOT / 'tools/confidential/native-policy.py')
    native = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(native)
    def read(name):
        return json.loads((FIXTURES / (name + '.json')).read_text())
    rules = (ROOT / 'tools/confidential/policy-assets/rules.rego').read_text().rstrip('\n')
    policy = native.compile_policy(read('pod'), rules + '\n\npolicy_data := ' + json.dumps(read('generated-data')), read('runtime-profile'))
    app, sandbox, state = read('application-request'), read('sandbox-request'), read('state')['pstate']
    cases = {'approved_application': {'request': app, 'state': state, 'allow': True},
             'approved_sandbox': {'request': sandbox, 'state': {}, 'allow': True}}
    def changed(name, change):
        request = copy.deepcopy(app)
        change(request)
        cases[name] = {'request': request, 'state': state, 'allow': False}
    def env_change(request, transform):
        request['OCI']['Process']['Env'] = transform(request['OCI']['Process']['Env'])
    def bootstrap_change(request, change):
        def transform(env):
            result = []
            for entry in env:
                if entry.startswith('SAW_CONFIDENTIAL_BOOTSTRAP_JSON='):
                    value = json.loads(entry.split('=', 1)[1]); change(value)
                    entry = 'SAW_CONFIDENTIAL_BOOTSTRAP_JSON=' + json.dumps(value, separators=(',', ':'))
                result.append(entry)
            return result
        env_change(request, transform)
    changed('missing_bootstrap', lambda r: env_change(r, lambda env: [e for e in env if not e.startswith('SAW_CONFIDENTIAL_BOOTSTRAP_JSON=')]))
    changed('duplicated_bootstrap', lambda r: env_change(r, lambda env: env + [e for e in env if e.startswith('SAW_CONFIDENTIAL_BOOTSTRAP_JSON=')]))
    changed('another_owner', lambda r: bootstrap_change(r, lambda b: b['nativeCredentials'].update(owner='other')))
    changed('another_registration', lambda r: bootstrap_change(r, lambda b: b['nativeCredentials'].update(registration='f' * 16)))
    changed('another_resource', lambda r: bootstrap_change(r, lambda b: b['nativeCredentials']['bindings']['NVIDIA_API_KEY'].update(resource='default/foreign/key')))
    changed('another_endpoint', lambda r: bootstrap_change(r, lambda b: b['nativeCredentials']['bindings']['NVIDIA_API_KEY']['endpoints'][0].update(host='foreign.example')))
    changed('raw_provider_value', lambda r: env_change(r, lambda env: env + ['NVIDIA_API_KEY=synthetic-forbidden']))
    changed('loader_injection', lambda r: env_change(r, lambda env: env + ['LD_PRELOAD=/run/evil.so']))
    changed('proxy_injection', lambda r: env_change(r, lambda env: env + ['HTTPS_PROXY=https://foreign.example']))
    changed('another_api_service', lambda r: env_change(r, lambda env: [e.replace('KUBERNETES_SERVICE_HOST=172.30.0.1', 'KUBERNETES_SERVICE_HOST=192.0.2.1') for e in env]))
    changed('another_command', lambda r: r['OCI']['Process'].update(Args=['/bin/sh']))
    changed('root_process', lambda r: r['OCI']['Process']['User'].update(UID=0))
    changed('privilege_escalation', lambda r: r['OCI']['Process'].update(NoNewPrivileges=False))
    changed('additional_capability', lambda r: r['OCI']['Process']['Capabilities']['Effective'].append('CAP_SYS_ADMIN'))
    changed('wrong_oci_version', lambda r: r['OCI'].update(Version='1.2.1'))
    changed('different_pod', lambda r: r['OCI']['Annotations'].update({'io.kubernetes.pod.name': 'other-pod'}))
    changed('different_namespace', lambda r: r['OCI']['Annotations'].update({'io.kubernetes.pod.namespace': 'other-namespace'}))
    changed('different_image_annotation', lambda r: r['OCI']['Annotations'].update({'io.kubernetes.cri-o.ImageName': 'example.test/foreign@sha256:' + 'b' * 64}))
    changed('different_image_source', lambda r: r['storages'][0].update(source='example.test/foreign@sha256:' + 'b' * 64))
    changed('different_guest_pull_metadata', lambda r: r['storages'][0].update(driver_options=['image_guest_pull={"metadata":{}}']))
    changed('different_bundle', lambda r: r['OCI']['Annotations'].update({'io.katacontainers.pkg.oci.bundle_path': '/run/foreign'}))
    changed('different_root', lambda r: r['OCI']['Root'].update(Path='/run/foreign'))
    changed('conflicting_identity_vocabulary', lambda r: r['OCI']['Annotations'].update({'io.kubernetes.cri.container-type': 'sandbox'}))
    changed('unapproved_mount', lambda r: r['OCI']['Mounts'].append({'destination': '/run/extra', 'type_': 'bind', 'source': '/run/extra', 'options': ['rw', 'bind']}))
    changed('duplicate_destination_mount', lambda r: r['OCI']['Mounts'].append(copy.deepcopy(r['OCI']['Mounts'][0])))
    changed('changed_mount_source', lambda r: r['OCI']['Mounts'][0].update(source='/run/foreign'))
    changed('unexpected_device', lambda r: r['OCI']['Linux']['Resources']['Devices'].append({'allow': True, 'type': 'c', 'major': 10, 'minor': 1, 'access': 'rwm'}))
    changed('plaintext_emptydir', lambda r: r['storages'][1].update(driver_options=[]))
    changed('changed_emptydir_options', lambda r: r['storages'][1].update(driver_options=['encryption_key=ephemeral', 'unapproved']))
    changed('changed_emptydir_group', lambda r: r['storages'][1]['fs_group'].update(group_id=0))
    changed('changed_emptydir_filesystem', lambda r: r['storages'][1].update(fstype='xfs'))
    output.mkdir(parents=True, exist_ok=False)
    (output / 'policy.rego').write_text(policy)
    (output / 'cases.json').write_text(json.dumps({'native_cases': cases}))
    tests = ['package agent_policy', 'import rego.v1', '''request_allowed(request, state) if {
        result := CreateContainerRequest with input as request with data.pstate as state
        is_object(result)
        result.allowed == true
    }''']
    for name in cases:
        op = '' if cases[name]['allow'] else 'not '
        tests.append(f'test_{name} if {{ c := data.native_cases.{name}; {op}request_allowed(c.request, c.state) }}')
    for request in ('ExecProcessRequest', 'SetPolicyRequest', 'ReadStreamRequest', 'WriteStreamRequest'):
        tests.append(f'test_{request}_denied if {{ not {request} with input as {{}} }}')
    tests.append('test_copy_file_outside_runtime_storage_denied if { not CopyFileRequest with input as {"path": "/etc/passwd", "dir_mode": 0, "file_mode": 420, "uid": 0, "gid": 0} }')
    (output / 'policy_test.rego').write_text('\n'.join(tests) + '\n')

    # This request is derived from the captured disk-volume request, using the
    # guest tmpfs format confirmed by the native Kata source and hardware run.
    # It is a source authorization test, not another captured wire request.
    memory_data = read('memory-generated-data')
    memory_policy = native.compile_policy(read('memory-pod'), rules + '\n\npolicy_data := ' + json.dumps(memory_data), read('runtime-profile'))
    memory_app = copy.deepcopy(app)
    memory_app['storages'] = memory_app['storages'][:1]
    for storage in memory_data['containers'][1]['storages']:
        actual = copy.deepcopy(storage)
        actual['mount_point'] = actual['mount_point'].removeprefix('^').removesuffix('$')
        memory_app['storages'].append(actual)
    destinations = {'/.openshell/supervisor': 'bootstrap', '/run/openshell': 'run', '/var/log': 'logs'}
    for mount in memory_app['OCI']['Mounts']:
        if mount['destination'] in destinations:
            mount['source'] = '/run/kata-containers/sandbox/ephemeral/' + destinations[mount['destination']]
    memory_cases = {'approved_guest_tmpfs': {'request': memory_app, 'allow': True},
                    'old_disk_request': {'request': app, 'allow': False}}
    def memory_changed(name, change):
        request = copy.deepcopy(memory_app)
        change(request)
        memory_cases[name] = {'request': request, 'allow': False}
    memory_changed('host_storage', lambda r: r['storages'][1].update(driver='local', source='local', fstype='local'))
    memory_changed('different_tmpfs_path', lambda r: r['storages'][1].update(mount_point='/run/kata-containers/sandbox/ephemeral/foreign'))
    memory_changed('changed_tmpfs_group', lambda r: r['storages'][1].update(options=['fsgid=0']))
    memory_changed('additional_tmpfs_option', lambda r: r['storages'][1]['options'].append('mode=0777'))
    memory_changed('missing_tmpfs', lambda r: r['storages'].pop())
    memory_changed('host_bind_mount', lambda r: next(m for m in r['OCI']['Mounts'] if m['destination'] == '/run/openshell').update(source='/run/kata-containers/shared/containers/run'))
    (output / 'memory-policy.rego').write_text(memory_policy.replace('package agent_policy\n', 'package agent_policy_memory\n', 1))
    (output / 'memory-cases.json').write_text(json.dumps({'memory_cases': memory_cases, 'memory_state': state}))
    tests = ['package agent_policy_memory', 'import rego.v1', '''request_allowed(request) if {
        result := CreateContainerRequest with input as request with data.pstate as data.memory_state
        is_object(result)
        result.allowed == true
    }''']
    for name, case in memory_cases.items():
        op = '' if case['allow'] else 'not '
        tests.append(f'test_{name} if {{ c := data.memory_cases.{name}; {op}request_allowed(c.request) }}')
    (output / 'memory-policy_test.rego').write_text('\n'.join(tests) + '\n')

    # OpenShell allocates a random UUID after enrollment. Only this public ID
    # may vary, and it must agree across supervisor name, annotation and env.
    first_id = '01234567-89ab-4cde-8fab-0123456789ab'
    second_id = 'fedcba98-7654-4321-9abc-fedcba987654'
    old_name = read('memory-pod')['metadata']['name']
    def uuid_request(request, sandbox_id):
        name = 'os-supervisor-' + sandbox_id
        request = json.loads(json.dumps(request).replace(old_name, name))
        request['OCI']['Annotations']['openshell.ai/sandbox-id'] = sandbox_id
        env_change(request, lambda env: ['OPENSHELL_SANDBOX_ID=' + sandbox_id
            if e.startswith('OPENSHELL_SANDBOX_ID=') else e for e in env])
        return request
    blueprint = read('memory-pod')
    blueprint['metadata']['name'] = 'os-supervisor-' + first_id
    blueprint['metadata']['annotations'] = {'openshell.ai/sandbox-id': first_id}
    for entry in blueprint['spec']['containers'][0]['env']:
        if entry['name'] == 'OPENSHELL_SANDBOX_ID': entry['value'] = first_id
    blueprint_data = copy.deepcopy(memory_data)
    for c in blueprint_data['containers']:
        c['OCI']['Annotations']['io.kubernetes.cri.sandbox-name'] = '^os-supervisor-' + first_id + '$'
        c['OCI']['Annotations']['openshell.ai/sandbox-id'] = first_id
    blueprint_data['containers'][1]['OCI']['Process']['Env'] = [
        'OPENSHELL_SANDBOX_ID=' + first_id if e.startswith('OPENSHELL_SANDBOX_ID=') else e
        for e in blueprint_data['containers'][1]['OCI']['Process']['Env']]
    uuid_policy = native.compile_policy(blueprint, rules + '\n\npolicy_data := ' + json.dumps(blueprint_data),
        read('runtime-profile'), launch_identity='openshell-sandbox-v4')
    assert first_id not in uuid_policy
    uuid_cases = {}
    def uuid_case(name, request, sandbox_id, allow):
        uuid_cases[name] = {'request': request, 'allow': allow,
            'state': {**state, 'sandbox_name': 'os-supervisor-' + sandbox_id}}
    uuid_app = uuid_request(memory_app, second_id)
    uuid_case('new_gateway_uuid', uuid_app, second_id, True)
    uuid_case('new_gateway_pause', uuid_request(sandbox, second_id), second_id, True)
    uuid_cases['new_gateway_pause']['state'] = {}  # a fresh VM before its pause container
    def uuid_changed(name, change):
        request = copy.deepcopy(uuid_app); change(request)
        uuid_case(name, request, second_id, False)
    uuid_changed('mismatched_id_env', lambda r: env_change(r, lambda env: [
        'OPENSHELL_SANDBOX_ID=' + first_id if e.startswith('OPENSHELL_SANDBOX_ID=') else e for e in env]))
    uuid_changed('mismatched_id_annotation', lambda r: r['OCI']['Annotations'].update({'openshell.ai/sandbox-id': first_id}))
    uuid_changed('missing_id_env', lambda r: env_change(r, lambda env: [e for e in env if not e.startswith('OPENSHELL_SANDBOX_ID=')]))
    uuid_changed('duplicate_id_env', lambda r: env_change(r, lambda env: env + ['OPENSHELL_SANDBOX_ID=' + second_id]))
    uuid_changed('changed_owner', lambda r: bootstrap_change(r, lambda b: b['nativeCredentials'].update(owner='foreign')))
    uuid_changed('changed_registration', lambda r: bootstrap_change(r, lambda b: b['nativeCredentials'].update(registration='f' * 16)))
    uuid_changed('changed_resource', lambda r: bootstrap_change(r, lambda b: b['nativeCredentials']['bindings']['NVIDIA_API_KEY'].update(resource='default/foreign/key')))
    uuid_changed('changed_endpoint', lambda r: bootstrap_change(r, lambda b: b['nativeCredentials']['bindings']['NVIDIA_API_KEY']['endpoints'][0].update(host='foreign.example')))
    uuid_changed('different_command', lambda r: r['OCI']['Process'].update(Args=['/bin/sh']))
    uuid_changed('different_namespace', lambda r: r['OCI']['Annotations'].update({'io.kubernetes.pod.namespace': 'foreign'}))
    for label, invalid in [('wrong_uuid_version', second_id.replace('-4321-', '-1321-')),
                           ('wrong_uuid_variant', second_id.replace('-9abc-', '-7abc-'))]:
        uuid_case(label, uuid_request(memory_app, invalid), invalid, False)
    (output / 'uuid-policy.rego').write_text(uuid_policy.replace('package agent_policy\n', 'package agent_policy_uuid\n', 1))
    (output / 'uuid-cases.json').write_text(json.dumps({'uuid_cases': uuid_cases}))
    tests = ['package agent_policy_uuid', 'import rego.v1', '''request_allowed(request, state) if {
        result := CreateContainerRequest with input as request with data.pstate as state
        is_object(result)
        result.allowed == true
    }''']
    for name, case in uuid_cases.items():
        op = '' if case['allow'] else 'not '
        tests.append(f'test_{name} if {{ c := data.uuid_cases.{name}; {op}request_allowed(c.request, c.state) }}')
    (output / 'uuid-policy_test.rego').write_text('\n'.join(tests) + '\n')
    return len(cases) + 5 + len(memory_cases) + len(uuid_cases)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    print(f'Generated {generate(args.output)} native guest-policy allow/deny tests')
