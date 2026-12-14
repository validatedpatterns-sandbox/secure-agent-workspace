# AMD qualification record — 14 December 2026

**Status: the production credential flow passed; full AMD qualification remains
open.**

This record covers the native AMD follow-up to PR #207 on the existing NVIDIA
Launchpad cluster. It records observed results, not qualification of every
confidential hardware profile. Follow the
[reproduction runbook](confidential-amd-qualification.md) for the procedure.

## Environment and artifacts

- One OpenShift node with two AMD EPYC 9124 sockets; OpenShift 4.22.24,
  OpenShift sandboxed containers 1.13.1 and Trustee 1.2.1.
- Confidential supervisor: `kata-cc`, handler `kata-snp`. Ordinary agent:
  `saw-kata`. No GPU attestation or confidential inference was tested.
- Image build source: `d2776a396fe16b9379c4bf633894a9ae029417ae`.
  [Publication workflow](https://github.com/validatedpatterns-sandbox/secure-agent-workspace/actions/runs/49268680883)
  passed all four architecture builds and both manifest/public-pull checks.
- Supervisor image:
  `ghcr.io/validatedpatterns-sandbox/saw-openshell-supervisor@sha256:57dac3d2413a96c7ee75801016cfa78121f69a74d1d93d6789ff8bfb1b803a46`.
- Confidential Kubernetes gateway image:
  `ghcr.io/validatedpatterns-sandbox/saw-openshell-gateway-confidential@sha256:0fc2fa28f651fe2c8400e6c3efa5673f6ac704126dd586091dfc07daa897a67e`.
- Both carries use downstream OpenShell source
  `c2775b8df05619cdd57cb354ea8cd829ec79ee40`.
- Installed chart/access-helper source:
  `015e7c3d431aab2136ca01ca524a8e22957e67d7`. Effective driver resolver and
  reproducible emitter source: `49b8b76003c3d07c1f2bc36899648661da139f79`.

No cluster upgrade, operator-channel change, MachineConfig change or node reboot
was performed during this qualification. Future changes on this managed cluster
still require the relevant NVIDIA approval and maintenance window.

## Confirmed production flow

A fresh synthetic registration was installed through the normal SAW CLI and
GitOps path, using published project artifacts. Its immutable enrollment bound
the reviewed images, provider profile, guest policy and boundary objects.

The supervisor ran Ready on `kata-cc`; its ordinary agent ran Ready on
`saw-kata`, both without restarts. The supervisor's actual initdata digest
matched the reviewed bytes. Trustee logs correlated to that supervisor's
source IP showed successful authentication, SNP attestation and its own KBS
resource release. The runtime reached `GenericReady`, and an authenticated
gateway query reported `SANDBOX_PHASE_READY` with
`CONFIGURATION_ADMISSION_STATE_ACCEPTED`.

The approved production initdata SHA-256 was
`a4df20aa5fd4d0823fe4b888cc8ee250a17cde99d566fe7e05b3c9bd1316c463`.
The provider fixture was synthetic; its value and raw credential-bearing
responses were not printed or committed. No unrelated real provider value was
read. A subsequent normal Stop completed and retained enrollment and workspace
data.

## Endorsement inventory and cache preparation

Read-only firmware inventory returned one system endorsement identity on the
two-socket server. Socket count and firmware-enumerated endorsement count are
recorded separately; this result does not claim independent per-socket guest
placement or endorsements the firmware did not expose.

The collected VCEK was checked against independently pinned AMD trust anchors,
its hardware identity and TCB. Its DER SHA-256 was
`f0e3cf0381821db347b125dc1496c8cdc1ca738caa6b6dba4af8bde790b07011`.
Vault/ESO delivery and the public certificate hash were verified. Cache
preparation alone does not establish offline attestation.

## Checks still pending

The following results must be added before claiming full AMD qualification:

- Live own-resource success and foreign synthetic-resource refusal from the
  same approved diagnostic identity.
- Independent incorrect firmware-reference and incorrect initdata refusals,
  each with a fresh successful recovery.
- Fresh offline verifier/guest success with endorsement-service egress blocked,
  plus missing-cache refusal and recovery using the matching verified cache.

## Cleanup and recovery

The original reviewed production Trustee configuration was restored and passed
the canonical rollout check. All three resource mappings and the previous
measurement history were preserved. The normal configure schedule was restored.
Owned diagnostic Pods, both temporary probe NetworkPolicies and the empty
qualification namespace were removed. No endorsement-service egress block was
applied. Retained registration data and immutable enrollments were preserved.

The final normal resume reached `GenericReady` at generation 4. Fresh supervisor
and agent Pods were Ready without restarts; the supervisor retained the approved
production initdata and completed fresh authentication, SNP attestation and
own-resource release. The retained synthetic workspace stayed Ready at its
original generation, and the real-key workspace stayed Stopped.

Diagnostic guest launch failures occurred before attestation. They are harness
failures and are not counted as successful denial tests. Earlier rotation,
revocation and provider-request evidence is retained where the implementation
is unchanged; those scenarios were not rerun here. Intel TDX and fresh-cluster
ARO qualification remain separate work.
