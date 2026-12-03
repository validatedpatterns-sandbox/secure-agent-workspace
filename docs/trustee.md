# Optional Red Hat build of Trustee

SAW can install Red Hat build of Trustee through the Validated Pattern. Set
`global.confidential.enabled: true` in `values-global.yaml`, commit, and push.
The default is `false`.

```yaml
global:
  confidential:
    enabled: true
```

`values-prod.yaml` selects `overrides/values-confidential.yaml` through
`clusterGroup.sharedValueFiles`. With the switch off it selects the neutral
`overrides/values-confidential-disabled.yaml` instead. Keep both files in the
repository. The selected file reaches the clustergroup and its applications;
the Trustee application also explicitly forwards the resolved boolean value.
Use actual YAML booleans, not quoted strings. Shared files must not set a
generic top-level `enabled`: that key also controls other charts, including
worker runtime installation in `saw-kata`.

## What this installs

Enabling the option adds:

- Namespace and OperatorGroup `trustee-operator-system`.
- A `trustee-operator` Subscription from `redhat-operators`, channel `stable`,
  with manual InstallPlan approval. The enabled overlay also makes OSC
  InstallPlans manual so the pair's compatibility can be reviewed together.
- The `saw-trustee` Application and its `TrusteeConfig`, using the operator's
  `Restricted` profile, HTTPS, and configured attestation-token signing trust.
- A bootstrap NetworkPolicy denying all ingress to KBS workload Pods. It is
  installed before the TrusteeConfig and remains closed until a later reviewed
  integration explicitly permits approved clients.

The configuration uses an internal ClusterIP service with no permitted workload
ingress. There is no public
Route, workload credential mapping, or automatic approval of a workspace.
No KataConfig or worker configuration change is enabled by this switch.

This is the installation foundation for confidential workspaces. Running a
confidential SAW workspace still requires a supported confidential runtime,
exact guest and init-data references in RVPS, registration-specific resource
policy, attested guest credential retrieval, and qualification of rotation and
revocation. This option alone does not turn existing local Kata, Container,
or VM workspaces into confidential workspaces.

The optional [registration credential bridge](trustee-credential-bridge.md)
adds scoped Vault KV v2 staging and operator-managed reloads. Confidential mode
also renders suspended bridge controls with no bridge permissions or egress
until that component is separately enabled. It is configured
separately in `overrides/trustee-registrations.yaml` and defaults to disabled;
it keeps bootstrap guest ingress closed and does not approve attestation.

## Prerequisites and ownership

Use an OpenShift/operator combination supported by the vendor. On the
2026-12-01 validation cluster, the catalog offered OSC 1.13.1 and Trustee
1.2.1. The vendor documents OSC 1.13 with Trustee 1.2; check compatibility
again before approving an upgrade. A `startingCSV` alone is not a permanent
version pin. See the [vendor compatibility guidance](https://docs.redhat.com/en/documentation/openshift_sandboxed_containers/1.13/html/deploying_confidential_containers_on_bare-metal_servers/confidential-workload-environment_metal-cc).

The standard SAW pattern already installs the OpenShift sandboxed containers
Operator, including when Trustee is disabled. It belongs on the cluster that
runs Kata workspaces. The Trustee service belongs in an administratively
trusted environment; this optional same-cluster installation trusts this
cluster's administrators with Trustee and its private material. A separately
operated Trustee service requires an explicit external-service integration.

Before enabling on an existing installation, inspect Subscriptions and
TrusteeConfig/KbsConfig objects. Adopt compatible ownership deliberately;
do not create a second operator or KBS instance in the same namespace.
This chart manages the bootstrap NetworkPolicy and TrusteeConfig, plus the
optional staging resources described in the credential bridge guide. The
operator manages its generated policies, configuration, and deployment.
In the tested vendor build, it initializes its own generated ConfigMaps even
when a same-named map was pre-created. Do not race that initialization with
chart-owned policy content. The Restricted profile is the starting appraisal
policy; exact workspace grants and permitted ingress belong in the later
reviewed integration. The bootstrap network policy intentionally offers no
workload access. An additional overlapping allow NetworkPolicy could open it;
the trusted platform administrator controls this namespace and its policies.

## Provide the certificates outside Git

Before the configuration can become ready, create two existing Secrets of
type `kubernetes.io/tls` in `trustee-operator-system`:

- `saw-trustee-https`: KBS HTTPS certificate and private key. Its SANs must
  match the endpoint guests will actually use.
- `saw-trustee-token`: a separate attestation-token signing certificate and
  private key, used by the Restricted profile's token verification setup.

Use your site's certificate and secret-management process. Given existing
certificate/key files outside the repository, the upload commands are:

```bash
oc create namespace trustee-operator-system --dry-run=client -o yaml | oc apply -f -
oc -n trustee-operator-system create secret tls saw-trustee-https \
  --cert=/secure/path/kbs.crt --key=/secure/path/kbs.key
oc -n trustee-operator-system create secret tls saw-trustee-token \
  --cert=/secure/path/token.crt --key=/secure/path/token.key
```

These commands create new Secrets; they deliberately do not overwrite existing
private material. The chart neither reads nor generates private keys. Publish
only the reviewed public CA/certificate material required by future guests.
For a same-cluster endpoint, account for the operator's `kbs-service` DNS name
in this namespace. Remote peer-pod guests also need network reachability to
the selected endpoint; an internal service name alone does not supply that.

The public chart values `trustee.name`, `trustee.httpsSecretName`, and
`trustee.attestationTokenSecretName` can be set in the appropriate site values
file. Their defaults are in `charts/saw-trustee/values.yaml`. All names and
references are validated; private credential values never belong in these
files. Use a dedicated namespace for this KBS installation.

## Install and verify

1. Prepare the public values and existing certificate Secrets above, then
   commit and push the enabled configuration to the branch used by the pattern.
2. Install/sync the pattern using the README's normal process. The operator
   subscription is independent of the configuration application's first sync.
   That application may retry until the CRD exists and the operator is ready.
3. Review the OSC and Trustee InstallPlans and their target CSVs, then approve
   those exact plans through the console or `oc`. Manual approval applies to
   initial install as well as later upgrades. Do not approve unrelated plans
   in bulk.
4. Check both operators and the Trustee configuration:

   ```bash
   make kata-operator-check
   oc -n trustee-operator-system get subscription trustee-operator
   oc -n trustee-operator-system get installplans
   oc -n trustee-operator-system get csv
   oc -n trustee-operator-system get trusteeconfig saw-trustee
   oc -n trustee-operator-system get pods
   oc -n trustee-operator-system get networkpolicy saw-trustee-bootstrap-deny -o yaml
   oc -n trustee-operator-system get configmap saw-trustee-resource-policy \
     -o jsonpath='{.data.resource-policy\.rego}'
   ```

5. Require the installed CSV to be `Succeeded`, the KBS deployment to be ready,
   its generated configuration to use Restricted policies and HTTPS, and the
   bootstrap NetworkPolicy to select the live KBS Pods with no ingress rules.
   A connection from an ordinary Pod must time out. A trusted administrator
   can use a temporary localhost port-forward to check certificate-verified
   HTTPS; an unauthenticated resource request must return no resource bytes.
   A port-forward bypasses the workload network boundary and is not its test.

For an explicit context without changing your current one, run
`python3 scripts/check-sandboxed-operator.py --context=<context>`.
The check reads only public Subscription/CSV metadata. Workspace registration
also requires a ready approved KataConfig, matching workers, and RuntimeClass;
see [Kata workspaces](kata-workspaces.md).

The operator may create its demonstration status resource under the Restricted
profile. No real provider credential or registration is provisioned. Workload
ingress remains blocked, including access to that demonstration resource.

## Upgrades and disabling

Review operator upgrades against token format, reference generation, policy,
TLS, and persistence requirements before approving the InstallPlan. Restart
and repeated-sync tests must retain the Restricted profile and closed bootstrap
ingress. Certificate or
credential rotation is a separate qualification: changing a source Secret
does not prove a running KBS process reloaded it.

Changing the global switch to false stops selecting the optional installation
resources; it is not an uninstall or revocation procedure. The namespace,
subscription, bootstrap NetworkPolicy, and TrusteeConfig carry pruning and Application-deletion
protection (`Prune=false,Delete=false`), and the
configuration Application disables automated resource pruning. Argo's parent
Application deletion/finalizer behavior must also be reviewed before removal.
Retire active registrations, revoke credentials, and remove the owned
Application/resources explicitly when their retention is no longer required.
Never turn a confidential workspace into an ordinary workspace as a fallback.

## Validation

Run the focused tests with:

```bash
python3 -m pytest -q tests/charts/test_saw_trustee.py \
  tests/scripts/test_sandboxed_operator.py tests/scripts/test_saw_preflight.py
make catalog-check
make test-dependencies
helm pull clustergroup --repo https://charts.validatedpatterns.io \
  --version 0.9.61 --untar --untardir /tmp/saw-pattern-check
python3 scripts/ci/check_confidential_pattern.py \
  --chart /tmp/saw-pattern-check/clustergroup
```

Deployment validation includes the enabled Trustee chart and a vendored
TrusteeConfig schema. Its public upstream schema source is
[trustee-operator at 0cde072](https://github.com/confidential-containers/trustee-operator/blob/0cde07204d23de9d64b7b214362126f41af23244/config/crd/bases/confidentialcontainers.org_trusteeconfigs.yaml).
The installed vendor CRD must also accept the rendered manifest in a live
server-side dry run. Verify the complete clustergroup render in both switch
states, not only the local chart.

See the [2026-12-01 validation record](trustee-validation-2026-12-01.md) for
the tested versions, live component results, and remaining qualification.
