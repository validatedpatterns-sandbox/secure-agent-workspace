# CI Tests

The requirements.txt file is just a placeholder to show the installed packages in the utility container:
[utility-container requirements.txt](https://github.com/validatedpatterns/utility-container/blob/main/requirements.txt)

## The ci will run pytest based on file pattern

pytest -lv test\_\<TARGET_CLUSTERGROUP>.py --junit-xml .results/test\_\<TARGET_CLUSTERGROUP>.xml

## To run upstream tests locally

Set the env variables pointing to the clusters needed to run the tests on:\
`VP_HUBCONFIG` (`VP_SPOKECONFIG` if applicable) pointing to the kubeconfig of hub (and spoke) clusters\
(all VP\_\* env var will be available inside the container)\
`TARGET_CLUSTERGROUP` if its different from the default (values-global.yaml main.variant)\
Test logs and junit-xml will be saved in tests/ci/.results/\
Run from root repository:

```bash
export KUBECONFIG="/path/to/kube/config"
export VP_HUBCONFIG="$(echo $KUBECONFIG)"
./pattern.sh make run-ci-tests
```

## Live CI workspace checks

Install with `values-ci.yaml` selected so that `ciowner` and `cisecond` exist
(`EXTRA_HELM_OPTS='--set global.extraValueFiles[0]=/values-ci.yaml'`, as
`scripts/ci/pattern_e2e.py` does). The fixture fails at once, naming the file,
when the `saw-users` Application was installed without it.
and supply their generated passwords through the `keycloak-users` secret input.
`test_ci_workspace_works` runs the existing `scripts/e2e-workspace.sh` for both
users. It authenticates through Keycloak, lists the user's openclaw sandbox, executes
inside it, and requires a successful OpenClaw inference turn returning a random
marker. Each case makes one real model request using the deployed provider key.

The fixture bootstraps its clients inside the utility container. It uses `oc
image extract` to download OpenShell from the digest-pinned CLI image in the
deployed installer BOM, and downloads virtctl from the cluster's HTTPS console
download link. It checks the OpenShell version before use. There is no host CLI,
sudo, package installation, or preconfigured OpenShell session requirement.
The container needs access to the CLI image registry and cluster application
routes, in addition to its existing `oc`, Python/PyYAML, SSH, curl, and jq tools.

`VP_HUBCONFIG` is used for all cluster operations. The cluster credentials need
permission to read the CI namespace resources, password Secret, ingress trust,
and console downloads; patch each VM's SSH access Secret; and access the
KubeVirt SSH subresource. The fixture adds a unique temporary SSH public key,
waits for both guest installer phases to finish, and reads the gateway's public
CA. It removes its own public-key entries at teardown. Clients, private keys,
and OIDC sessions live in a private temporary directory removed after the run.
Credentials are excluded from pytest's local-variable failure output.

Missing CI workspaces or failed setup fail the checks. A failed guest installer
attempt is allowed to recover through its configured systemd retry (for example,
while owner resolution completes). A service that stops retrying fails the test;
an installer that never becomes ready still fails at the readiness deadline. Increase
`VP_SAW_READY_TIMEOUT` (seconds, default `1800`) if guest installation needs more
time. To run just the two functional cases inside the utility container:

```bash
./pattern.sh python3 -m pytest tests/ci/test_prod.py -v -k ci_workspace_works
```

## Writing additional tests

The openshift_dyn_client fixture will return a DynamicClient which can be used inside test functions.\
It requires only an env variable param to use it as a kubeconfig.

```python
@pytest.mark.parametrize(
    "openshift_dyn_client",
    ["VP_HUBCONFIG"],
    indirect=True,
)
```

If your tests requires additional python packages, you might want to either run them fully locally in a venv or similar.\
Or if you want to use the pattern framework (make/Ansible wrappers) you need to use your own util container

```bash
PATTERN_UTILITY_CONTAINER="your_utility container" ./pattern.sh make run-ci-tests
```
