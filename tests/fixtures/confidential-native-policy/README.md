# Native supervisor OCI fixture

The application request is from a credential-free Launchpad canary on OpenShift
4.22.24, CRI-O 1.35.12, OSC 1.13.1 and native `kata-snp`. The Pod was rendered
from the pinned OpenShell driver's actual supervisor function. It uses the
public supervisor validation image, a public fake registration bootstrap, an
empty bootstrap directory and a projected infrastructure token mount. No
provider value, certificate private key, token value or authentication bundle
is included. The container was blocked during capture, before it could run.

The generated data uses the pinned 4.4.0 rules and the declared public Pod/image.
`application-request.json` retains the captured wire fields. The pause fixture
comes from a separate public canary on the same handler; only its Pod name is
set to the fixture name, and its unused measured annotation was removed.
Variable runtime IDs are examples, not identity approvals.

The tests exercise the production compiler, native metadata normalization and
unchanged vendor process/Linux/mount/storage predicates. Negative cases change
owner, registration, resource, endpoint, image, command, environment, privilege,
mount, device and encryption metadata. These are source policy tests. They do
not prove KBS release or qualify a real registration.

`memory-pod.json` and `memory-generated-data.json` describe the same public
canary with memory-backed temporary volumes. Native hardware confirmed guest
tmpfs mounts and actual supervisor process creation under its print-free
policy. The OPA memory cases derive a request from the captured disk fixture
using that runtime format; they are not additional wire captures. They reject
host storage, different paths/groups/options and missing volumes. The canary
had no bootstrap authentication bundle and did not contact KBS.

The UUID-template cases derive new names/IDs from these public fixtures. They
exercise consistent new gateway IDs, fresh pause state, mismatched ID fields,
wrong UUID versions/variants and changes to the fixed owner/registration,
resource, endpoint and execution contract. These derived requests are not wire
captures. Fresh native hardware qualification is recorded separately.
