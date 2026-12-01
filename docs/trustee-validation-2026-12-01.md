# Trustee installation validation — 2026-12-01

Scope: the optional Trustee installation and OSC readiness gate. The test
cluster was `cluster-nx6jv`, OpenShift 4.22.22, platform `BareMetal`.
The implementation branch is `codex/optional-trustee-operators`, based on
upstream `main` at `2cd2ee86`.

## Local validation

- 519 affected chart, portal, preflight, deployment-validation, projector,
  and Make-interface tests passed. The focused 64-test Trustee/operator/
  preflight set also passed during validation; the final bootstrap chart and
  complete clustergroup variants were checked again after adopting the
  operator-owned Restricted policy and network isolation. These
  are separate runs, not an additive total.
- `CI=true PYTHON=python3 make lint-static` passed.
- Catalog generation/check passed, including identical shared preflight
  sources in the three independently deployed charts.
- Deployment validation returned zero errors: 27 enabled chart variants,
  303 schema resources, and the existing BOM/dependency checks. The enabled
  TrusteeConfig passed the vendored schema and the installed vendor CRD.
- Clustergroup 0.9.61 rendered both capability states in single-source and
  multi-source mode. OSC remained present in both states. Trustee namespace,
  OperatorGroup, Subscription, and Application appeared only when enabled.
  The generated Trustee child Application preserved the selected boolean
  and shared values-file path, and its chart rendered successfully.

## Live component validation

The cluster initially had no OSC or Trustee Subscription. Only the two
operators and the Trustee test configuration were installed from the
rendered manifests; this was not a full SAW or full GitOps installation.

1. The new read-only OSC check failed with
   `SandboxedContainersUnavailable` before installation.
2. OSC installed as `sandboxed-containers-operator.v1.13.1`, phase
   `Succeeded`; the same check then passed.
3. The reviewed Trustee InstallPlan selected only
   `trustee-operator.v1.2.1`. After approval, its CSV reached `Succeeded`.
4. Separate lab-only HTTPS and token-signing certificates were uploaded as
   existing TLS Secrets. Temporary private-key files were removed. No real
   provider credential or SAW registration was provisioned.
5. The rendered Restricted TrusteeConfig passed server-side dry run. Its
   status became ready, and `trustee-deployment` became available.
6. Fresh-creation testing showed the vendor operator initializes its own
   generated resource-policy ConfigMap, including when a same-named map is
   pre-created. The final chart therefore uses the supported Restricted
   profile and a chart-owned bootstrap NetworkPolicy, rather than competing
   with generated policy ownership. The active policy's mounted filename is
   `resource-policy.rego`; its Restricted rules are not an unconditional
   denial of all attested clients.
7. The bootstrap NetworkPolicy selects the live KBS Pods (`app: kbs`) and
   permits no ingress. A temporary ordinary Pod's TCP/HTTPS connection to the
   KBS service timed out as expected. Repeat apply and restart checks preserve
   the bootstrap configuration.
8. An administrator request over certificate-verified HTTPS through a temporary localhost
   port-forward returned HTTP 401 for the demonstration resource and released
   no resource payload. No public Route was created.
9. No KataConfig or confidential workspace was created. Installing the
   operators did not qualify runtime placement, guest attestation, or inference.

## Retained test state and limits

The operator installations, `saw-trustee` configuration, bootstrap NetworkPolicy,
and lab certificate Secrets remain for continued testing. The certificates
were generated with a 30-day validity for this lab; replace them through the
site's approved certificate process before using the service for real guests.
No private material is included in this record.

The following remain outside this PR's evidence: full pattern installation
and live Argo reconciliation, a confidential runtime, guest measurement/RVPS
approval, registration-specific credential delivery, NVIDIA inference,
provider-key rotation, and revocation. The HTTPS 401 check establishes
unauthenticated denial, not successful hardware attestation. The ordinary-Pod
connection timeout is the separate workload-ingress isolation check.
