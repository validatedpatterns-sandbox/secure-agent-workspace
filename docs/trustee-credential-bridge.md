# Registration-specific Vault credential staging

The optional bridge stages one selected Vault KV v2 field into one Trustee
resource for a declared installation, owner, registration, guest role, and
purpose. It also requests an operator-managed KBS rollout when that staged
Secret changes. It does not approve guests or release credentials to them.
Keep the bootstrap KBS NetworkPolicy closed throughout this stage.

## Configuration and identity

First install the [optional Trustee foundation](trustee.md), Vault, and
External Secrets using the normal pattern. Vault must be initialized,
unsealed, and reachable over verified HTTPS. Its Kubernetes authentication
mount must already be configured; Vault's server identity needs TokenReview
permission. The bridge does not change that shared authentication mount.

The enabled Trustee Application loads `overrides/trustee-registrations.yaml`
after the shared confidential values. This dedicated file defaults to disabled
and is the source of truth for the bridge's public settings. To stage a canary,
edit it using actual reserved IDs and the identity provider's immutable issuer
and subject. For example, the following IDs are illustrative:

```yaml
trustee:
  credentialBridge:
    enabled: true
    installationID: 802fe583-9329-54b6-b5b4-7be58ec171f3
    egress:
      apiServerEndpoints:
        # EXAMPLES ONLY: replace with your cluster's Service and endpoint IPs.
        - {cidr: 172.30.0.1/32, port: 443}
        - {cidr: 192.0.2.10/32, port: 6443}
    registrations:
      a8cb6cbd0eb62f31:
        owner:
          issuer: https://identity.example.test/realms/saw
          subject: alice-immutable-subject
        resources:
          inference:
            guestRole: supervisor
            property: api_key
          browser-proof:
            guestRole: notebook
            property: proof
```

`global.confidential.enabled` must also be true. An enabled bridge with that
capability off fails Helm validation. Registrations accept the existing SAW
hex identifier format or a lowercase UUID. Owner names and Kubernetes labels
are not identity proofs. These are administrator-owned staging records;
enrollment reservation and attested identity binding are subsequent integration
work. Never accept this configuration directly from an untrusted workspace.
The reserved `inference` purpose requires the supervisor role; `browser-proof`
requires the notebook role. Other purposes require an explicit supported role.

This staging milestone supports **at most three resources in total per
installation**, across at most three registrations. Helm and the runtime both
reject larger inventories. The reconciler uses named GETs, with a three-second
socket timeout, rather than broad Secret listing permissions. At the maximum,
a normal run makes five foundation GETs, nine resource GETs, and at most two
patches, within the 90-second Job deadline under bounded API response times.
Socket timeouts do not guarantee a wall-clock completion time; sustained API
slowness or failures still require operator attention. Larger inventories need
separate scalability qualification before raising the limit.

Each resource name is `saw-cc-` plus 56 hexadecimal characters of SHA-256 over
the JSON array `[installationID, issuer, subject, registrationID, guestRole,
purpose]`. The 224-bit suffix fits the operator's 63-character volume-name
limit. Names do not depend on credential values or versions. Changing an owner
also changes the Vault path, preventing a new owner from aliasing an old entry.

With defaults, each mapping has:

```text
Vault mount:         secret (KV v2)
ESO relative path:   hub/saw-confidential/<installation>/<registration>/<role>/<purpose>/<name>
Vault HTTP ACL path: secret/data/<ESO relative path>
Selected field:      the configured property, for example api_key
Trustee Secret:      trustee-operator-system/<name>, data key value
KBS resource:        default/<name>/value
CDH resource URI:    kbs:///<KBS resource>
```

The exported mapping includes `vaultPath` and `kbsResource`; use those exact
strings rather than reconstructing or truncating names. The ESO key is relative
to the configured mount and deliberately omits its `/data/` API segment.
No provider keys, Vault tokens, or certificate private keys belong in values.

## Restrict bridge egress to this cluster's API

Before enabling the bridge, discover the Kubernetes API Service and actual
backend addresses using an administrator account:

```bash
oc -n default get service kubernetes -o jsonpath='{.spec.clusterIPs}{"\n"}{.spec.ports}{"\n"}'
oc -n default get endpointslices -l kubernetes.io/service-name=kubernetes -o yaml
```

Put each Service IP and its port, and each EndpointSlice address and its target
port, in `egress.apiServerEndpoints`. Use individual `/32` IPv4 or `/128` IPv6
addresses. Do not copy the example addresses or permit whole networks. Both
Service and backend entries account for network plugins that enforce policy
before or after service translation. API endpoint changes require updating the
allowlist; a stale list fails closed. Confirm which addresses and ports the
site's supported network plugin actually uses.

The bridge NetworkPolicy denies ingress and all egress except those explicit
TCP address/port pairs. Its API client uses the numeric
`KUBERNETES_SERVICE_HOST`, so it needs no DNS rule. DNS, Vault, arbitrary HTTPS,
and other in-cluster destinations remain blocked. This policy was qualified on
OpenShift OVN-Kubernetes; requalify reachability and denied destinations for a
different network plugin. NetworkPolicies are additive: administrators must
also check for overlapping allow policies selecting these Pods. See OpenShift's
[network security documentation](https://docs.redhat.com/en/documentation/openshift_container_platform/4.22/html-single/network_security/index).

## Bootstrap Vault access and stage a value

Commit the public configuration and sync the Trustee Application. It creates
one ServiceAccount, namespaced SecretStore, and ExternalSecret per resource,
plus a scheduled reconciler. The SecretStores will remain unready until the
Vault policies and roles exist.

Export the public configuration:

```bash
oc -n trustee-operator-system get configmap saw-trustee-bridge \
  -o jsonpath='{.data.config\.json}' > /tmp/trustee-bridge-config.json
```

Run the administrator bootstrap helper with an authorized Vault token file
and the CA for the chosen endpoint. The example uses Vault's externally
reachable Route; the SecretStores continue using the configured internal
Vault service. Use the site's actual hostname and trusted CA:

```bash
python3 charts/saw-trustee/files/bridge.py bootstrap \
  --config /tmp/trustee-bridge-config.json \
  --token-file /secure/path/vault-admin-token \
  --ca-file /secure/path/vault-route-ca.crt \
  --vault-server https://vault-vault.apps.cluster.example.test
```

The helper creates an exact-path read policy per resource and a Kubernetes
auth role bound to that resource's ServiceAccount and the Trustee namespace.
It does not grant wildcard reads, KV listing/writes, or the default Vault
policy. ESO also receives the exact `auth/token/lookup-self` read and
`auth/token/renew-self` update permissions to inspect and renew its own token.
Tokens use the configured audience (`vault` by default), five-minute
TTL and ten-minute maximum TTL. The existing ESO controller must be allowed
to request tokens for the named ServiceAccounts, as with other Kubernetes-auth
SecretStores. The helper is idempotent and leaves unrelated policies alone.
Its token remains in the administrator's local file and memory; no bridge
workload receives that token.

Red Hat ESO 1.3 installs default-deny egress policies. The bridge adds a policy
in `external-secrets` allowing only the ESO controller to reach Pods labeled
`app.kubernetes.io/name=vault,component=server` in namespace `vault`, TCP 8200.
Existing operator DNS and API rules remain in place. Configure
`trustee.credentialBridge.vaultEgress` for a different in-cluster deployment.
The normal hub ClusterSecretStore instead uses Vault's Route on TCP 443. The
bridge keeps a separately configured, verified service-CA connection so it does
not assume the Route hostname or ingress CA. The Trustee Application owns this
additional policy; it does not edit the ESO operator's shared configuration.
For an external Vault or a site using the existing Route/CA, configure `vault`
accordingly, set `vaultEgress.enabled` to false, and supply or verify the site's
reviewed provider egress policy. This replaces the bridge-owned policy's allow
rules with an empty egress list, including when Argo pruning is disabled. It
does not remove rules owned by ESO. No KBS ingress is added by this rule.

If changing the ESO namespace, controller selector, or Trustee name, first
disable and sync using the old values, then explicitly retire the old policy
under the site's change process. Renaming retained resources cannot revoke the
old allow rule automatically.

Using the normal Vault secret-management process, put a generated synthetic
value under the mapping's exact path and configured field. The bridge does
not copy the existing shared/user credential paths or create source credentials.
Initially use synthetic values for every mapping. Only the selected field
reaches the target Secret; an empty value makes ESO template evaluation fail.

Check progress without reading payloads:

```bash
oc -n trustee-operator-system get secretstore,externalsecret
oc -n trustee-operator-system get cronjob saw-trustee-bridge
oc -n trustee-operator-system get jobs
oc -n trustee-operator-system logs \
  -l saw.redhat.com/trustee-bridge=saw-trustee --tail=10 --prefix
oc -n trustee-operator-system get kbsconfig saw-trustee-kbs-config \
  -o jsonpath='{.spec.kbsSecretResources}'
```

## Reconciliation and automatic updates

The reconciler runs every minute by default, with concurrent runs forbidden.
It requires the Restricted profile, the correct operator-owned KbsConfig and
configuration ConfigMap, and the closed bootstrap ingress policy. It checks
the named SecretStore's complete Vault provider configuration (server, KV
mount/version, CA reference, Kubernetes auth mount, role, ServiceAccount, and
audience), the ExternalSecret's declared source field/path and target, and the
target Secret's ExternalSecret controller ownership. Unexpected provider or
authentication fields are rejected. It reads each SecretStore directly before
accepting the target; the static source annotation alone is not source proof.
Secret requests use the Kubernetes PartialObjectMetadata API: credential
payloads are not downloaded.
ESO also stamps a public source marker into the Secret metadata. The reconciler
requires it to match the configured Vault endpoint, mount, path, and field,
preventing a previously ready Secret from being accepted while ESO is still
applying a changed source mapping. This marker hashes public references, not
credential values.

It updates only its tracked entries in `KbsConfig.spec.kbsSecretResources`.
Unrelated resources, including the operator's demonstration resource, remain
unchanged. Deleting or missing attached inputs, or source, mapping and ownership
mismatches, cause detachment and a failed Job. A new mapping that has not synced
yet reports `status: waiting` and exits successfully without attachment.

A transient ESO refresh failure retains an already attached credential only
when all source, mapping, deletion, and ownership checks still pass **and its
Secret UID and resourceVersion exactly match the last verified version**. The
Job fails with a degraded diagnostic, but no membership or revision changes
occur. A changed Secret that is not Ready is never accepted or retained as a
new version. Watch ESO readiness alongside Job failures during outages.

The installed Trustee 1.2.1 converter copies resource Secrets into KBS storage
only at Pod startup. Updating a Secret alone does not roll KBS. Changing
`kbsSecretResources` changes the operator's Pod volumes and already rolls KBS;
the bridge does not additionally bump the ConfigMap for that change.

For value-only changes, the bridge writes a digest of the active Secret UIDs
and resourceVersions to the **metadata annotation**
`saw.redhat.com/trustee-resource-revision` on the generated KBS configuration
ConfigMap. The operator's ConfigMap resourceVersion tracking rolls KBS. This is
a public change marker, not a credential hash. KbsConfig metadata records the
same revision and `saw.redhat.com/trustee-verified-versions` checkpoints. A native
membership rollout can leave the ConfigMap's marker older than the checkpoint;
this is intentional and does not request another rollout.

The bridge never patches the Deployment or configuration/policy data. Optimistic
resourceVersion tests reject concurrent edits. Value-only reconciliation updates
the ConfigMap before checkpointing KbsConfig, so a checkpoint conflict retries
without repeating the ConfigMap write. A membership patch checkpoints the
revision atomically and requires no ConfigMap patch. With unchanged inputs,
subsequent runs make no writes. Requalify these operator behaviors on upgrades.

Allow for the ESO refresh interval, the reconciler schedule, and the actual
operator rollout time. A requested rollout or updated Secret alone is not proof
that the running KBS has the new bytes. For synthetic canaries, compare the
expected value with the converted file in the running KBS after rollout, without
printing the payload. This privileged storage check is not attested release.
For real keys, use provider-issued version identifiers and a separately approved
verification procedure; do not collect credential hashes or values as evidence.

## Failure, removal, and trust boundaries

Monitor ExternalSecret readiness, failed bridge Jobs, KBS rollout progress,
and the operator's readiness. Vault outages surface through ESO and degraded
Jobs for attached resources; new unsynced mappings remain in the waiting state.
Detachment takes effect through an operator rollout;
old Pods can retain earlier bytes until termination. This is not an immediate
revocation guarantee or end-to-end guest rotation qualification.

To retire mappings, remove them from `registrations` while leaving the bridge
enabled, sync its configuration, and wait for a successful reconciliation and
completed KBS rollout. An empty registration map is supported and does not
grant access to all Secrets. The KbsConfig annotation
`saw.redhat.com/trustee-managed-resources` tracks only this bridge's names.
Retire all tracked mappings before disabling or removing the bridge.

To stop reconciliation, set `credentialBridge.enabled: false` **while
`global.confidential.enabled` is still true**, and sync the Application. The
chart keeps the same control resource names: the CronJob is suspended, the
bridge Role has no rules, both bridge-owned egress allowances are closed, and
the mounted configuration says `enabled: false`. The runtime exits without API
calls when disabled. Verify the CronJob's `spec.suspend`, the empty Role, empty
egress rules, and that no bridge Jobs are active. Suspension alone does not
terminate a running Job; delete active bridge Jobs when immediate shutdown is
required. RBAC revocation and network isolation also stop subsequent API calls
from an older running Job, subject to normal cluster policy propagation.

Stopping the bridge does not detach credentials already staged in KBS. Use the
retirement sequence above for normal removal, or the site's separate incident
revocation process. Never switch the top-level confidential flag off first:
that removes the child Application from desired state before it can apply the
suspended controls. Complete and verify this shutdown sync before disabling
the overall capability or removing the Application.

The Trustee Application retains resources and has automatic pruning off. Removing values does not delete retained ExternalSecrets,
Secrets, Vault roles/policies, or source data. After detachment, explicitly
remove retired ExternalSecrets/SecretStores/ServiceAccounts, retained Secrets,
and their exact Vault auth roles/policies using the site's retirement process.
KBS policy and active guest-session revocation remain separate qualification.

Trustee namespace administrators, Vault administrators, the ESO controller,
and the KBS supervisor boundary remain trusted. The reconciler has only named,
namespace-scoped get/patch permissions; it cannot create Secrets, administer
workspaces, patch Deployments, or modify resource/attestation policy ConfigMaps.
Kubernetes RBAC's named Secret `get` permission technically permits a payload
read, although this implementation requests metadata only. There is no Secret
mount or credential fallback for a confidential workspace. Kubernetes RBAC also
grants patch access to the complete named KbsConfig and configuration ConfigMap;
the code limits its patches to the resource list and metadata. Treat the bridge
code and its ServiceAccount as trusted configuration administrators.

The bootstrap NetworkPolicy remains closed. An overlapping administrator-created
allow policy could open ingress, because Kubernetes NetworkPolicies are additive;
the reconciler checks the bootstrap policy, not the absence of every overlapping
policy. The later attestation integration must establish exact measurements and
registration-specific authorization before adding any workload ingress.

## GitOps acceptance

For the staging milestone, a component deployment can use synthetic Vault
values and keep all confidential guests off. It must still reconcile the
Trustee Application through Argo CD: a Helm render alone cannot prove cluster
permissions, resource ownership, or coexistence with the vendor controllers.

On a disposable qualification cluster, use the generated Trustee Application
with a reviewed Git revision and public canary registration values. Restrict
the project and controller permissions to the required namespaces and resource
types. When provisioning a restricted Argo controller, account for its RBAC
sync helper (`kubectl auth reconcile`): updating a namespaced Role also needs
`get` on that exact Namespace. A RoleBinding alone cannot grant cluster-scoped
Namespace reads; provision any such named, read-only permission through the
site's approved GitOps administration process. This is an Argo controller
prerequisite, not permission for the bridge ServiceAccount. Test actual Role
updates, including disabled-after-enabled sync, rather than only an already
matching Role. Keep `prune: false`, `selfHeal: true`, and bootstrap guest ingress
closed.
Vault and ESO must already be healthy and their scoped roles bootstrapped.

Require the following before accepting that milestone:

1. The Application is `Synced` and `Healthy` at the reviewed revision. Its
   generated resources include the bridge and the ESO egress rule in the
   separate controller namespace. Existing certificate Secrets remain outside
   chart ownership; ESO owns target Secrets and Trustee owns generated KBS
   resources.
2. Change one synthetic Vault value and observe natural ESO refresh, scheduled
   bridge reconciliation, and a vendor-managed KBS rollout. Check the actual
   repository bytes without printing values, and verify other resources remain
   unchanged. Argo must accept the bridge's changes to vendor-owned resources.
3. Introduce harmless drift in an explicitly chart-owned setting, such as
   temporarily moving the bridge CronJob schedule to a future annual run, and
   verify Argo restores its configured minute schedule. Restore the schedule
   even if the check fails. Server-defaulted fields omitted from the chart
   are not suitable ownership probes. This chart explicitly owns `suspend`.
4. Hard-refresh the Application and replace the Argo controller Pod. Require
   successful reconciliation, preserved resource identities and reload marker,
   no unnecessary KBS rollout, and continued closed guest ingress.

These checks qualify GitOps credential staging. A full SAW deployment, exact
guest measurements, attested resource authorization, guest credential retrieval,
and provider inference remain later acceptance stages.

## Validation and sources

```bash
python3 -m pytest -q tests/charts/test_saw_trustee.py tests/scripts/test_trustee_bridge.py
python3 scripts/ci/check_confidential_pattern.py --chart /path/to/clustergroup
make test-dependencies
```

Deployment validation includes the enabled bridge graph. The pattern check
resolves the generated child Application's actual values files and exercises
disabled, foundation with suspended bridge controls, and staging configurations
in both source shapes.

Red Hat documents adding resource Secrets through the generated KbsConfig in
[Customize TrusteeConfig autogenerated resources](https://docs.redhat.com/en/documentation/openshift_sandboxed_containers/1.13/html/deploying_red_hat_build_of_trustee_for_workloads_running_on_microsoft_azure/configure-trustee-overview_azure-trustee#customize-trusteeconfig-generated-resources_azure-trustee).
The [ESO Vault provider documentation](https://external-secrets.io/latest/provider/hashicorp-vault/)
defines namespaced Kubernetes authentication and CA configuration. The broader
[Trustee/ESO integration example](https://confidentialcontainers.org/blog/2026/03/31/integrate-trustee-with-the-external-secrets-operator/)
describes the bridge architecture; its broad sample ACL and HTTP development
Vault settings are not used here. Verify reload behavior against the installed
vendor versions rather than assuming the example proves compatibility.
