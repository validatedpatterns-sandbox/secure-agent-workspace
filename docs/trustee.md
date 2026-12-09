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
- An optional Service CA-backed ClusterIP Service. It is off by default. When
  KBS uses its certificate, a scoped CronJob checks for certificate changes
  and requests an operator-managed KBS rollout.

The default configuration does not create the optional Service or CronJob.
There is no public Route, workload credential mapping, or automatic approval of a workspace.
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

### Use an OpenShift certificate for the internal KBS Service

On a test cluster with the Service CA operator, add these values to the
`saw-trustee` Application. In the pattern, add the site values file to
`clusterGroup.applications.saw-trustee.extraValueFiles` and keep the existing
registration values file on that list.

```yaml
trustee:
  internalTLS:
    enabled: true
    useForKBS: false
    schedule: '* * * * *'
    apiServerEndpoints:
      # EXAMPLES ONLY: replace with this cluster's Service and backend IPs.
      - {cidr: 192.0.2.10/32, port: 443}
      - {cidr: 198.51.100.20/32, port: 6443}
```

1. Sync the Application. The chart creates `saw-trustee-internal` as a
   ClusterIP Service with HTTPS on port 443 and KBS as the target on port
   8080. OpenShift issues a certificate for the Service DNS name and stores
   it in `saw-trustee-internal-service-tls`. KBS keeps its current certificate
   during this step. [OpenShift Service CA documentation](https://docs.redhat.com/en/documentation/openshift_container_platform/4.22/html/security_and_compliance/configuring-certificates#add-service-certificate_configuring-certificates)
2. Check that the Service has the `serving-cert-signed-by` annotation and
   that the generated Secret belongs to that Service. Keep the original TLS
   Secret for rollback. Use distinct names for the generated TLS Secret
   and both existing certificate Secrets. Review client DNS and trust
   settings before switching the listener certificate. The certificate
   covers the internal Service name. Clients that use a public route
   hostname need a certificate for that hostname.
3. Set `useForKBS: true` and sync again. A non-empty API endpoint allowlist is
   required. Add both the Kubernetes API Service address on port 443 and each
   API backend address on its EndpointSlice target port. Use single-host `/32`
   or `/128` CIDRs. The Service address alone timed out on the tested
   OpenShift OVN cluster because NetworkPolicy can apply before or after
   Service translation. Check the cluster's EndpointSlices and keep the list
   current. This rule gives the checker access to the Kubernetes API. It does
   not open KBS ingress. The checker has a separate ServiceAccount. It can
   read the named TrusteeConfig, KbsConfig, and generated KBS ConfigMap. It
   cannot read Secrets through the API. Its Secret volume contains only
   `tls.crt`; it does not mount `tls.key`.

   To find the backend addresses and target port, inspect the `kubernetes`
   Service's EndpointSlices in the `default` namespace. See the API egress
   steps in [the credential bridge guide](trustee-credential-bridge.md#restrict-bridge-egress-to-this-clusters-api).

   The checker runs at the configured schedule. It verifies that the live
   Restricted TrusteeConfig selects the expected Secret and that the generated
   KbsConfig and ConfigMap have the expected owner. It parses and hashes the
   public certificate. When the hash changes, it adds one revision annotation
   to the operator-owned KBS ConfigMap with a resource-version check. The
   Trustee operator watches that ConfigMap and uses its resource version in the
   KBS Pod template, which triggers a normal rollout. If the certificate or
   ownership checks fail, the checker makes no change and the CronJob reports
   failure. An unchanged certificate causes no write.

   Wait for Trustee to become Ready. Confirm that the internal endpoint
   presents the new certificate. Use an administrator API port-forward on the
   test cluster and verify the internal hostname with the approved OpenShift
   Service CA bundle.
   For the default Service and namespace, the handshake check is:

   ```sh
   oc -n trustee-operator-system port-forward service/saw-trustee-internal 8443:443
   # In a second terminal, use the public Service CA bundle.
   openssl s_client -brief -connect 127.0.0.1:8443 \
     -servername saw-trustee-internal.trustee-operator-system.svc \
     -verify_hostname saw-trustee-internal.trustee-operator-system.svc \
     -CAfile /path/to/service-ca.crt -verify_return_error </dev/null
   ```

   Confirm that the KBS bootstrap network policy still has empty ingress.
   Guest reachability and measured resource release need separate live
   qualification. Port-forwarding does not test the peer-pod guest network.
   In a disposable test installation, verify that Service CA renewal changes
   the public leaf certificate, the checker updates the KBS ConfigMap marker
   once, the KBS Pod rolls, and the endpoint serves the new certificate. Do not
   delete a live serving Secret to force renewal. Use the supported Service CA
   rotation procedure or a separate test Service.

   The generated Service CA Secret is owned by the Service. The chart sets
   `Prune=false,Delete=false` on the Service so a normal Argo sync does not
   remove the owner of that Secret. For deliberate removal, switch back to
   `useForKBS: false`, wait for the original certificate to serve, then remove
   the Service with an explicit, reviewed administrator action. Argo will not
   prune or delete this protected Service. The Service CA can then remove its
   generated Secret.

   This does not prove that Azure peer-pod guests can resolve or reach the
   internal Service. It also does not add the Service CA to measured guest
   trust data. Keep this endpoint disabled for peer-pod use until guest DNS,
   routing, certificate trust, and CA rotation pass from an actual guest. A
   route endpoint needs a certificate for its route hostname and a separately
   reviewed guest trust design.
4. To roll back, set `useForKBS: false`, sync, and verify the original
   certificate is served. Remove the opt-in Service after the rollout if
   the installation no longer needs it.

Run the local chart and bridge tests from the repository root:

```sh
uv run pytest -q tests/charts/test_saw_trustee.py tests/scripts/test_trustee_bridge.py
```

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
`uv run scripts/check-sandboxed-operator.py --context=<context>`.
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
ingress. `saw-trustee-https` remains required for initial configuration and
rollback. The optional Service does not reduce certificate setup. The TLS
rollout checker covers a changed serving certificate only; credential
rotation and measured guest CA rotation need separate qualification.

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
uv run pytest -q tests/charts/test_saw_trustee.py \
  tests/scripts/test_sandboxed_operator.py tests/scripts/test_saw_preflight.py
make catalog-check
make test-dependencies
helm pull clustergroup --repo https://charts.validatedpatterns.io \
  --version 0.9.61 --untar --untardir /tmp/saw-pattern-check
uv run scripts/ci/check_confidential_pattern.py \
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
