# Trustee credential bridge validation — 2026-12-02

The implementation branch is `codex/trustee-credential-bridge`, created from
`main` at `8a9f9e21`, after PR #178 merged. Validation used synthetic credentials
only on `cluster-nx6jv`, OpenShift 4.22.22, platform BareMetal.

## Installed components and scope

- Existing OSC 1.13.1 and Red Hat build of Trustee 1.2.1 were healthy.
- The lab HTTPS certificate remains valid through 2026-12-31 and includes the
  KBS service DNS names and localhost IP used for the administrator check.
- The cluster initially had no Vault, ESO operand, or pattern/GitOps installation.
  External Secrets Operator 1.3.0 was installed from `redhat-operators`, with
  its exact InstallPlan reviewed and approved. Its operand reports 2.12.0.
- Vault was rendered from the pattern's `hashicorp-vault` chart 0.1.12 and
  deployed with its HTTPS configuration, serving certificate, Route, and
  persistent file storage on the cluster's default Ceph RBD StorageClass.
  It was initialized for this synthetic lab, unsealed, and configured with
  KV v2 and Kubernetes authentication at `auth/hub`.
- The enabled bridge fixture declares two illustrative registrations and
  three independent resources: supervisor inference for each registration
  and a separate notebook browser proof. They are not real SAW enrollments.

Initial validation used a live component deployment from rendered manifests.
The subsequent scoped GitOps qualification below adopted the Trustee and
bridge resources into Argo CD. Neither stage installed the full SAW pattern.

## Live results

1. A temporary synthetic resource probe reproduced the vendor reload gap:
   changing a referenced Secret did not change the KBS Pod template within
   40 seconds. A metadata-only change to the watched configuration ConfigMap
   changed the template and triggered an operator-managed rollout. The
   temporary probe Secret and its KbsConfig resource reference were removed.
2. The administrator bootstrap helper created three exact-path read policies
   and three dedicated Kubernetes auth roles. No default Vault policy was
   granted. ESO's own-token lookup and renewal permissions were tested.
3. Each identity authenticated and read its own entry. Each attempt to read
   a different resource's path returned HTTP 403. A correct ServiceAccount
   name in another namespace and a ServiceAccount requesting another role
   also received HTTP 403 on login.
4. Red Hat ESO's default-deny provider egress initially prevented Vault
   connections. The final chart's scoped rule allowed only the ESO controller
   to reach the Vault server Pods over TCP 8200. DNS/API rules remained under
   the ESO operator's ownership.
5. The vendor ESO template function set does not include Sprig `fail`, and its
   Sprig `slice` cannot slice strings. The final template uses builtin `index`
   to reject zero-length strings; positive, empty, and Unicode cases were
   checked, including a live empty-source failure.
6. All three ExternalSecrets synchronized and produced only the selected
   `value` key. An extra source field was not copied. All three synthetic
   values matched the converted files in the running KBS repository.
   Comparisons did not print credential values or payload hashes.
7. Natural rotation passed without force-sync annotations, manually starting
   a bridge Job, or manually rolling KBS. In one observed run, the updated
   Vault value reached the target Secret in 25.5 seconds and the running KBS
   repository in 91.5 seconds. The KBS Pod UID changed; the other two resources
   retained their expected bytes. These are observations, not an SLA.
8. An empty Vault value caused ESO readiness to fail. The scheduled bridge
   reported a failed Job, detached that resource, and the replacement KBS
   repository no longer contained its file. The retained Secret was not
   replaced by an empty credential. The other resources remained available
   in KBS storage. Restoring the source automatically synchronized and
   restaged the resource.
9. Deleting the KBS Pod produced a replacement with all three expected
   resources. A subsequent unchanged scheduled reconciliation retained the
   same source revision marker and KBS Pod UID, with no new rollout.
10. The final code's public source markers were checked on all target Secrets.
    A second natural rotation with that guard enabled reached the running KBS
    repository in 67.8 seconds, again without force-sync or a manual rollout.
11. Five named RBAC checks passed: a workload identity could not read a
    Trustee credential; the bridge could not read the TLS Secret, patch the
    KBS Deployment, or read the resource-policy ConfigMap; it could get its
    explicitly named staging Secret. The code requests metadata only.
12. An ordinary Pod resolved the KBS service DNS name, then timed out when
    connecting. A separate certificate-verified HTTPS request through an
    administrator localhost port-forward returned HTTP 401 without
    attestation. The temporary port-forward was terminated. These are two
    different checks: network isolation and unauthenticated resource denial.

## Scoped GitOps qualification

The follow-up installed OpenShift GitOps Operator 1.22.5 from channel
`gitops-1.22`, after reviewing and approving only InstallPlan `install-rxx8q`.
The `vp-gitops` instance runs Argo CD 3.5.9, uses annotation tracking, and has
no external server Route. The default Argo CD instance is disabled.

The actual clustergroup 0.9.61 chart generated the `saw-trustee` Application
using the shared confidential overlay, the forwarded global boolean, and
`tests/fixtures/trustee-bridge-values.yaml` as its per-application values file.
That generated Application was bootstrapped directly into Argo and pinned to
Git commit `c573e3d1e2da594864717d7ffe4126f97e162f96` in the implementation
fork. Argo fetched and rendered the chart and values from Git; chart resources
were not applied manually during this qualification. Production values keep
the bridge disabled.

This test deliberately used a restricted AppProject and namespace RoleBindings
for `trustee-operator-system` and `external-secrets`. Custom controller/server
roles replace the operator's default managed-namespace roles. No ClusterRoleBinding
targets the `vp-gitops` ServiceAccounts. The controller can manage the chart's
named resources and the ESO egress NetworkPolicy, but cannot read the Trustee
TLS Secret, patch the KBS Deployment, read Vault Secrets, or create cluster role
bindings. Its own control-plane state is readable only in `vp-gitops`.
Resource inclusions cover only the chart and relevant generated resource types;
`resource.respectRBAC: strict` prevents discovery from requiring unrelated CRD
or Secret permissions. The filter applies to both the API service DNS name and
its service-IP alias.
This follows the vendor's
[managed-namespace role configuration](https://docs.redhat.com/en/documentation/red_hat_openshift_gitops/1.22/html/argo_cd_instance/setting-up-argocd-instance)
and Argo CD's documented
[RBAC-aware discovery](https://argo-cd.readthedocs.io/en/release-3.5/operator-manual/declarative-setup/#auto-respect-rbac-for-controller).
The old Trustee namespace management label was adopted after confirming that
its previously named `openshift-gitops` instance did not exist.

The full clustergroup parent was not installed: its standard plumbing grants
cluster-admin, which was unnecessary for this component test. Automatic
approval review rejected that proposed binding. The initial operator settings
also generated broader default cluster roles; those roles and bindings were
removed, cluster-scoped role creation was disabled, and final effective
permissions were checked before the qualification. The parent/child values
handoff remains covered by actual chart rendering, while the generated child's
reconciliation is now tested live. Full Patterns Operator bootstrap and initial
operator/CRD installation ordering are still outside this test; Trustee, OSC,
Vault, and ESO were already installed.

The final run, with those restricted permissions and cache settings, passed:

1. Argo synchronized all 18 chart resources and reported `Synced` / `Healthy`.
   Chart-owned configuration had the expected tracking annotation. ESO
   retained controller ownership of the three generated credential Secrets.
2. One synthetic Vault rotation reached the target Secret in 52.0 seconds and
   the running KBS repository in 81.4 seconds. ESO refresh and bridge scheduling
   were natural; no force-sync, manual Job, or manual KBS rollout was used.
   The KBS Pod changed, both other resources retained their expected bytes,
   and the Application remained `Synced` / `Healthy` after the rollout.
3. Changing the chart-owned CronJob schedule to `0 0 1 1 *` produced drift.
   Argo restored `* * * * *` in 8.4 seconds. An earlier probe using the
   server-defaulted `suspend` field did not establish self-heal because the
   chart omits that field; it was manually restored to `false` before this
   final run. The final check deliberately used an explicitly managed field.
4. A hard refresh reconciled successfully without changing the bridge's
   reload marker or the running KBS Pod UID.
5. The Argo application-controller Pod was deleted and replaced. Its
   replacement became Ready in 19.4 seconds and reconciled the Application.
   TrusteeConfig, KbsConfig, and generated configuration ConfigMap UIDs stayed
   unchanged. KBS retained its Pod UID, expected resource bytes, and reload
   marker. Bootstrap guest ingress remained closed.
6. Final effective-permission checks again confirmed no cluster role binding
   creation, Trustee TLS Secret read, KBS Deployment patch, or Vault Secret
   read. The scoped ESO egress-policy patch remained allowed. The CronJob was
   unsuspended on its configured minute schedule.

These timings are observations from the synthetic lab, not an SLA. The
follow-up required no chart or bridge-code changes. The additional repository
changes document acceptance criteria and these results.

## Local and schema validation

- 171 affected chart, bridge, deployment-validation, Make-interface, and
  catalog automation tests passed on Python 3.14. The focused 48 bridge/chart
  tests also passed on Python 3.12; these counts describe separate runs.
- Static lint and the generated catalog check passed.
- Clustergroup 0.9.61 rendered disabled, foundation-only, and staging
  configurations. The check resolved the generated child's actual values
  files, including the per-application registration file. It exercised real
  single-source and multi-source Application shapes, rather than relying on
  the global multi-source flag alone.
- Deployment validation reported zero errors for 27 enabled chart variants
  and 319 schema resources, plus the existing dependency checks.
- Enabled manifests passed server-side dry run against the installed CRDs.
  No new Secret payloads, KbsConfig, Deployment, Route, KataConfig, or runtime
  resources are rendered by the bridge chart. ESO creates staging Secrets;
  the vendor operator continues to own its generated KBS resources.

## Retained state and remaining qualification

Vault, ESO, Trustee, the bridge, and the synthetic source/target resources
remain for continued qualification, together with the scoped `vp-gitops`
instance and its Application. Production defaults in Git keep the
bridge disabled. Vault initialization/recovery material is outside Git in
protected local files under `/tmp/saw-pr2-private`; it has not been persisted
to a cluster Secret. Back up that lab recovery material through the site's
approved secure process before local temporary files are cleared. Vault
unseal automation and disaster recovery were not qualified by this test.

There was no confidential runtime launch, real guest attestation, RVPS
measurement approval, registration-specific KBS authorization, guest credential
refresh, NVIDIA inference, or immediate revocation qualification. Reading
synthetic files as an administrator proves staging, not attestation-gated
release. Bootstrap guest ingress remains closed. End-to-end rotation after
release and policy/session revocation still require the later SAW integration.
