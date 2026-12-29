{{/*
Fullname: release name, truncated to 63 chars (K8s label limit).
*/}}
{{- define "openshell-sandbox.fullname" -}}
{{- .Release.Name | trunc 63 | trimSuffix "-" }}
{{- end }}

{{/*
Chart label value.
*/}}
{{- define "openshell-sandbox.chart" -}}
{{ .Chart.Name }}-{{ .Chart.Version | replace "+" "_" }}
{{- end }}

{{/*
Common labels applied to every resource.
*/}}
{{- define "openshell-sandbox.labels" -}}
app.kubernetes.io/name: {{ include "openshell-sandbox.fullname" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
helm.sh/chart: {{ include "openshell-sandbox.chart" . }}
app.kubernetes.io/part-of: openshell-cnv-fedora
{{- end }}

{{/*
Selector labels for Service → VMI matching.
*/}}
{{- define "openshell-sandbox.selectorLabels" -}}
app.kubernetes.io/name: {{ include "openshell-sandbox.fullname" . }}
vm.kubevirt.io/name: {{ include "openshell-sandbox.fullname" . }}
{{- end }}

{{/*
Resolve the OIDC issuer URL.
Priority: explicit oidc.issuerUrl > computed from global.clusterDomain.
*/}}
{{- define "openshell-sandbox.oidcIssuerUrl" -}}
{{- if not .Values.oidc.enabled -}}
{{- else if .Values.oidc.issuerUrl -}}
  {{- .Values.oidc.issuerUrl -}}
{{- else if .Values.global -}}
  {{- if .Values.global.clusterDomain -}}
    {{- printf "https://%s-ingress-%s.apps.%s/realms/%s" .Values.oidc.keycloakName (.Values.oidc.keycloakNamespace | default .Release.Namespace) .Values.global.clusterDomain .Values.oidc.realm -}}
  {{- end -}}
{{- end -}}
{{- end }}

{{/*
Hostname of the Keycloak route, taken from the issuer URL, without a port.
The egress firewall allows this host so the VM can fetch OIDC keys. Empty
when the issuer URL is not known yet.
*/}}
{{- define "openshell-sandbox.keycloakRouteHost" -}}
{{- $issuer := include "openshell-sandbox.oidcIssuerUrl" . | trim -}}
{{- if $issuer -}}
{{- $authority := regexReplaceAll "/.*$" (regexReplaceAll "^https?://" $issuer "") "" -}}
{{- regexReplaceAll ":[0-9]+$" $authority "" -}}
{{- end -}}
{{- end }}

{{/*
TCP port of the Keycloak issuer URL. 443 when the URL has no port.
*/}}
{{- define "openshell-sandbox.keycloakRoutePort" -}}
{{- $issuer := include "openshell-sandbox.oidcIssuerUrl" . | trim -}}
{{- if $issuer -}}
{{- $authority := regexReplaceAll "/.*$" (regexReplaceAll "^https?://" $issuer "") "" -}}
{{- if regexMatch ":[0-9]+$" $authority -}}
{{- regexReplaceAll "^.*:" $authority "" -}}
{{- else -}}443{{- end -}}
{{- else -}}443{{- end -}}
{{- end }}

{{/*
"host port" for a disk URL the CDI importer in this namespace must reach:
an http(s) URL (http defaults to port 80, https to 443, unless the URL names
a port), or a docker:// image on a registry outside the cluster (its
registry host, port 443 unless named). Empty for an in-cluster host (*.svc,
the internal registry), a docker:// image without a registry host (a Docker
Hub short name), or anything else. A registry that serves blobs from another
host (a CDN) needs that host under egress.extraAllow too.
*/}}
{{- define "openshell-sandbox.httpHostPort" -}}
{{- $url := . | trim -}}
{{- if hasPrefix "docker://" $url -}}
{{- $authority := regexReplaceAll "/.*$" (trimPrefix "docker://" $url) "" -}}
{{- $host := regexReplaceAll ":[0-9]+$" $authority "" -}}
{{- $port := "443" -}}
{{- if regexMatch ":[0-9]+$" $authority -}}
{{- $port = regexReplaceAll "^.*:" $authority "" -}}
{{- end -}}
{{- if and (contains "." $host) (contains "/" (trimPrefix "docker://" $url)) (not (hasSuffix ".svc" $host)) (not (contains ".svc." $host)) -}}
{{- printf "%s %s" $host $port -}}
{{- end -}}
{{- else if regexMatch "^https?://" $url -}}
{{- $authority := regexReplaceAll "/.*$" (regexReplaceAll "^https?://" $url "") "" -}}
{{- $host := regexReplaceAll ":[0-9]+$" $authority "" -}}
{{- $port := "443" -}}
{{- if hasPrefix "http://" $url -}}{{- $port = "80" -}}{{- end -}}
{{- if regexMatch ":[0-9]+$" $authority -}}
{{- $port = regexReplaceAll "^.*:" $authority "" -}}
{{- end -}}
{{- if and $host (not (hasSuffix ".svc" $host)) (not (contains ".svc." $host)) -}}
{{- printf "%s %s" $host $port -}}
{{- end -}}
{{- end -}}
{{- end }}

{{/*
Validate a Kubernetes secret name (RFC 1123 subdomain).
*/}}
{{- define "openshell-sandbox.validateSecretName" -}}
{{- if and . (not (regexMatch "^[a-z0-9]([a-z0-9.-]*[a-z0-9])?$" .)) -}}
  {{- fail (printf "invalid secret name %q — must match ^[a-z0-9]([a-z0-9.-]*[a-z0-9])?$" .) -}}
{{- end -}}
{{- end }}

{{/*
Validate sandbox name does not exceed OpenShell's 19-character limit.
OpenShell rejects names longer than 19 chars with "name exceeds maximum length".
*/}}
{{- define "openshell-sandbox.validateSandboxName" -}}
{{- if gt (len .) 19 -}}
  {{- fail (printf "sandbox name %q is %d characters — OpenShell enforces a 19-character maximum" . (len .)) -}}
{{- end -}}
{{- end }}

{{/*
Resolve the external Route hostname for the gateway.
Priority: explicit route.host > computed from global.clusterDomain.
Used to add the route FQDN to the gateway TLS certificate SANs.
*/}}
{{- define "openshell-sandbox.routeHost" -}}
{{- if .Values.route.host -}}
  {{- .Values.route.host -}}
{{- else if .Values.global -}}
  {{- if .Values.global.clusterDomain -}}
    {{- printf "%s-gateway-%s.apps.%s" (include "openshell-sandbox.fullname" .) .Release.Namespace .Values.global.clusterDomain -}}
  {{- end -}}
{{- end -}}
{{- end }}

{{/*
Where the VM's root disk comes from, made once when the disk does not exist:
"registry" (source.registryURL, or by default the golden image in the
internal registry), "http" (source.httpURL), or "dataSource" (a clone of
source.dataSource, which must exist). No Job: KubeVirt and CDI do it all.
*/}}
{{- define "openshell-sandbox.diskSource" -}}
{{- if .Values.source.registryURL -}}registry
{{- else if .Values.source.httpURL -}}http
{{- else if .Values.source.dataSource -}}dataSource
{{- else -}}registry
{{- end -}}
{{- end }}

{{/*
The registry image the root disk is imported from: source.registryURL, else
source.goldenImageURL, else the weekly release pin (source.releaseGatewayImage,
only when the VM does not use the GPU Podman disk), else the golden image in
the internal registry, <source.dataSourceNamespace>/<golden name>:latest
(built by openshell-gateway-image, or mirrored by make images-mirror).
*/}}
{{- define "openshell-sandbox.diskImageURL" -}}
{{- $release := "" -}}
{{- if and .Values.source.releaseGatewayImage (not .Values.vm.gpu.enabled) -}}
{{- $release = .Values.source.releaseGatewayImage -}}
{{- end -}}
{{- .Values.source.registryURL | default .Values.source.goldenImageURL | default $release | default (printf "docker://%s/%s/%s:latest" .Values.source.internalRegistry (include "openshell-sandbox.goldenNamespace" .) (include "openshell-sandbox.dataSourceName" .)) -}}
{{- end }}

{{/*
The golden image name: the DataSource to clone, and the internal registry
image. An explicit source.dataSource takes precedence over the standard or GPU Podman disk.
*/}}
{{- define "openshell-sandbox.dataSourceName" -}}
{{- if .Values.source.dataSource -}}
{{- .Values.source.dataSource -}}
{{- else if .Values.vm.gpu.enabled -}}
openshell-gateway-gpu
{{- else -}}
openshell-gateway
{{- end -}}
{{- end }}

{{/*
Secret with the operator SSH public key(s) for KubeVirt accessCredentials:
sshPublicKeySecret if set, else the chart-created <name>-ssh-pubkey (empty
until `make saw-vm-ssh` adds a key).
*/}}
{{- define "openshell-sandbox.sshKeySecretName" -}}
{{- .Values.sshPublicKeySecret | default (printf "%s-ssh-pubkey" (include "openshell-sandbox.fullname" .)) -}}
{{- end }}

{{/*
Resolve the SSH public key.
Priority: explicit sshPublicKey > global.sshPublicKey.
*/}}
{{- define "openshell-sandbox.sshPublicKey" -}}
{{- if .Values.sshPublicKey -}}
  {{- .Values.sshPublicKey -}}
{{- else if .Values.global -}}
  {{- if .Values.global.sshPublicKey -}}
    {{- .Values.global.sshPublicKey -}}
  {{- end -}}
{{- end -}}
{{- end }}

{{/*
Hostname of an auxiliary route (webui/dashboard). Priority: explicit value >
computed from global.clusterDomain (OpenShift's default <name>-<ns>.apps.<domain>).
Call with (list $ "webui" .Values.route.webuiHost).
*/}}
{{- define "openshell-sandbox.auxRouteHost" -}}
{{- $root := index . 0 -}}
{{- $suffix := index . 1 -}}
{{- $explicit := index . 2 -}}
{{- if $explicit -}}
  {{- $explicit -}}
{{- else if $root.Values.global -}}
  {{- if $root.Values.global.clusterDomain -}}
    {{- printf "%s-%s-%s.apps.%s" (include "openshell-sandbox.fullname" $root) $suffix $root.Release.Namespace $root.Values.global.clusterDomain -}}
  {{- end -}}
{{- end -}}
{{- end }}

{{/*
Governance interceptor gRPC endpoint reachable from the VM.
*/}}
{{/* APF selection is local to a VM workspace. */}}
{{- define "openshell-sandbox.governanceEngine" -}}
{{- $engine := .Values.governance.engine | toString -}}
{{- if not (has $engine (list "interceptor" "apf")) -}}
{{- fail (printf "governance.engine must be one of the keys of governance.bindings, not %q" $engine) -}}
{{- end -}}
{{- $engine -}}
{{- end -}}

{{- define "openshell-sandbox.apfHost" -}}
{{- if ne .Release.Namespace (printf "saw-%s" .Release.Name) -}}
{{- fail "VM APF requires namespace saw-<workspace>" -}}
{{- end -}}
{{- printf "saw-apf.%s.svc.cluster.local" .Release.Namespace -}}
{{- end -}}

{{- define "openshell-sandbox.apfCA" -}}
{{- $ca := required "governance.apf.caBundle must contain the APF serving CA" .Values.governance.apf.caBundle -}}
{{- if or (contains "PRIVATE KEY-----" $ca) (not (contains "-----BEGIN CERTIFICATE-----" $ca)) -}}
{{- fail "governance.apf.caBundle must contain only public CA certificates" -}}
{{- end -}}
{{- $ca | trim -}}
{{- end -}}

{{- define "openshell-sandbox.governanceEndpoint" -}}
{{- .Values.governance.endpoint | default (printf "http://governance-interceptor.%s.svc.cluster.local:%v" (.Values.governance.namespace | default .Release.Namespace) (.Values.governance.port | default 18081)) -}}
{{- end }}

{{/*
Namespace of the golden image DataSource.
*/}}
{{- define "openshell-sandbox.goldenNamespace" -}}
{{- .Values.source.dataSourceNamespace | default .Release.Namespace -}}
{{- end }}

{{/*
Provider credential Secrets attached to the VM, de-duplicated, as JSON list.
*/}}
{{- define "openshell-sandbox.providerSecrets" -}}
{{- $names := list -}}
{{- if .Values.inference.secretName -}}{{- $names = append $names .Values.inference.secretName -}}{{- end -}}
{{- range .Values.additionalProviderSecrets -}}
  {{- if and . (not (has . $names)) -}}{{- $names = append $names . -}}{{- end -}}
{{- end -}}
{{- with include "openshell-sandbox.caBundleSecret" . -}}
  {{- if not (has . $names) -}}{{- $names = append $names . -}}{{- end -}}
{{- end -}}
{{- with .Values.registry.authSecret -}}
  {{- if not (has . $names) -}}{{- $names = append $names . -}}{{- end -}}
{{- end -}}
{{- toJson $names -}}
{{- end }}

{{/* Exact DNS hosts shared by the EgressFirewall and credential proxy. */}}
{{- define "openshell-sandbox.egressHosts" -}}
{{- $hosts := concat (.Values.egress.allow | default list) (.Values.egress.extraAllow | default list) | uniq -}}
{{- if .Values.allowDriverConfig -}}
  {{- range (.Values.egress.harnessAllow | default list) -}}
    {{- if not (has . $hosts) -}}{{- $hosts = append $hosts . -}}{{- end -}}
  {{- end -}}
{{- end -}}
{{- if eq (.Values.signing.mode | default "warn") "enforce" -}}
  {{- range (.Values.egress.signingAllow | default list) -}}
    {{- if not (has . $hosts) -}}{{- $hosts = append $hosts . -}}{{- end -}}
  {{- end -}}
{{- end -}}
{{- toJson $hosts -}}
{{- end -}}

{{/*
The Secret holding the cluster's ingress CA (key ca-bundle.crt) the VM trusts
for the issuer, or "". Only for the in-cluster Keycloak (oidc.issuerUrl
empty) and only when no explicit oidc.caBundle is set: an external issuer has
nothing to do with the cluster's ingress CA. Attached like the provider
Secrets (secret disk, mounted under /run/saw/secrets/<name>).
*/}}
{{- define "openshell-sandbox.caBundleSecret" -}}
{{- if and .Values.oidc.enabled .Values.oidc.clusterCaSecret (not .Values.oidc.issuerUrl) (not .Values.oidc.caBundle) -}}
{{- .Values.oidc.clusterCaSecret -}}
{{- end -}}
{{- end }}

{{/*
Gateway environment file. Written by cloud-init on first boot (the golden
image's first-boot setup copies it) and re-synced by the installer on every
boot, so later chart changes reach existing VMs after a restart.
*/}}
{{- define "openshell-sandbox.gatewayEnv" -}}
{{- $routeHost := include "openshell-sandbox.routeHost" . -}}
OPENSHELL_BIND_ADDRESS={{ .Values.openshell.bindAddress | quote }}
OPENSHELL_SERVER_PORT=17670
OPENSHELL_COMPUTE_DRIVER=podman
OPENSHELL_TLS_CERT=/home/cloud-user/.local/state/openshell/tls/server/tls.crt
OPENSHELL_TLS_KEY=/home/cloud-user/.local/state/openshell/tls/server/tls.key
OPENSHELL_TLS_CLIENT_CA=/home/cloud-user/.local/state/openshell/tls/client-ca.pem
# The copy the installer keeps in the runtime user's config dir (also the
# gateway's XDG default); /etc/openshell holds the chart's copy.
OPENSHELL_GATEWAY_CONFIG=/home/cloud-user/.config/openshell/gateway.toml
# The in-VM installer authenticates with the local mTLS client
# certificate. End users authenticate with OIDC bearer tokens.
OPENSHELL_ENABLE_MTLS_AUTH=true
{{- if .Values.registry.authSecret }}
REGISTRY_AUTH_FILE=/home/cloud-user/.config/openshell/registry-auth.json
{{- end }}
{{- if $routeHost }}
OPENSHELL_ROUTE_FQDN={{ $routeHost }}
{{- end }}
{{- end }}

{{/*
Gateway TOML, schema version 2 (OpenShell 0.1.x): OIDC for users (roles from
the token), the podman compute driver with the supervisor and sandbox runtime
images from the BOM, and the governance interceptor as the only provider
profile source. 0.1.x rejects a file without `[openshell] version = 2`, and a
v2 file on a 0.0.x gateway, so this must match the BOM's gateway version.
TOML allows each table once: everything for [openshell.gateway] stays in the
one table below, before its sub-tables.
*/}}
{{- define "openshell-sandbox.gatewayToml" -}}
{{- $oidcIssuer := include "openshell-sandbox.oidcIssuerUrl" . -}}
{{- $engine := include "openshell-sandbox.governanceEngine" . -}}
[openshell]
version = 2

[openshell.gateway]
compute_driver = "podman"
# Only the governance interceptor vends provider profiles; imported
# profiles are not used.
provider_profile_sources = [
  { type = "interceptor", name = {{ ternary "apf-policy-adapter" "governance" (eq $engine "apf") | quote }} },
]
{{- if $oidcIssuer }}

[openshell.gateway.oidc]
issuer = {{ $oidcIssuer | quote }}
audience = {{ .Values.oidc.clientId | quote }}
roles_claim = {{ .Values.oidc.rolesClaim | quote }}
admin_role = {{ .Values.oidc.adminRole | quote }}
user_role = {{ .Values.oidc.userRole | quote }}

[openshell.gateway.auth]
allow_unauthenticated_users = false
{{- end }}

[openshell.gateway.gateway_jwt]
signing_key_path = "/home/cloud-user/.local/state/openshell/tls/jwt/signing.pem"
public_key_path = "/home/cloud-user/.local/state/openshell/tls/jwt/public.pem"
kid_path = "/home/cloud-user/.local/state/openshell/tls/jwt/kid"
{{- if eq $engine "apf" }}
gateway_id = {{ .Release.Name | quote }}
{{- end }}

[openshell.drivers.podman]
supervisor_image = {{ .Values.bom.spec.openshell.supervisor.image | quote }}
sandbox_runtime_image = {{ .Values.bom.spec.openshell.sandbox.image | quote }}
# Agent sandboxes mount their trusted gate and audit volumes through caller
# driver config; an OpenClaw harness adds a third mount. Admission is limited
# to the installer's admin identity and exact volume targets.
# Resource admission and enable_bind_mounts keep their defaults (on / off),
# so only a volume labelled attachable for the caller's workspace can be
# attached, and no host path or image.
allow_driver_config = true
{{- if include "openshell-sandbox.credentialProxyEnabled" . }}
https_proxy = {{ printf "http://%s-credential-proxy.%s.svc.cluster.local:3128" (include "openshell-sandbox.fullname" .) .Release.Namespace | quote }}
proxy_ca_bundle = "/home/cloud-user/.config/openshell/credential-proxy-ca.pem"
proxy_connect_by_hostname = true
{{- end }}

{{- if eq $engine "apf" }}
{{- if not .Values.networkPolicy.enabled }}{{ fail "VM APF requires networkPolicy.enabled" }}{{ end }}

[[openshell.gateway.interceptors]]
name = "apf-policy-adapter"
grpc_endpoint = {{ printf "https://%s:18081" (include "openshell-sandbox.apfHost" .) | quote }}
audience = {{ printf "urn:openshell:extension:interceptor:%s" .Release.Name | quote }}
tls_ca_cert_path = "/etc/openshell/saw-apf-ca.pem"
order = 10
failure_policy = "fail_closed"
binding_policy = "dynamic"

[[openshell.supervisor.middleware]]
name = "apf-content-policy"
grpc_endpoint = {{ printf "https://%s:9099" (include "openshell-sandbox.apfHost" .) | quote }}
audience = {{ printf "urn:openshell:extension:middleware:%s" .Release.Name | quote }}
tls_ca_cert_path = "/etc/openshell/saw-apf-ca.pem"
max_payload_bytes = 4194304
{{- else }}

[[openshell.gateway.interceptors]]
name           = "governance"
grpc_endpoint  = {{ include "openshell-sandbox.governanceEndpoint" . | quote }}
allow_insecure_transport = {{ .Values.governance.allowInsecureTransport }}
order          = 10
failure_policy = {{ .Values.governance.failurePolicy | quote }}
binding_policy = {{ index (.Values.governance.bindingPolicy | default dict) $engine | default "allowlist" | quote }}
timeout        = {{ .Values.governance.timeout | quote }}
{{- range (index .Values.governance.bindings $engine) }}

[[openshell.gateway.interceptors.bindings]]
rpc = {{ printf "openshell.v1.OpenShell/%s" .rpc | quote }}
phases = [{{ range $i, $p := .phases }}{{ if $i }}, {{ end }}{{ $p | quote }}{{ end }}]
{{- end }}
{{- end }}
{{- end }}


{{/*
Sandbox UI routes: sandboxUi entries with the route host filled in,
<vm>-<workspace>-<sandbox>-ui.apps.<clusterDomain> (at most 62 characters
in its first label with 19-character names), or entry.host when set.
*/}}
{{- define "openshell-sandbox.sandboxUi" -}}
{{- $root := . -}}
{{- $out := list -}}
{{- $seen := dict -}}
{{- if .Values.oidc.enabled -}}
{{- range $e := .Values.sandboxUi | default list -}}
{{- $ws := $e.workspace | default "" | toString -}}
{{- $sb := $e.sandbox | default "" | toString -}}
{{- if not (and (regexMatch "^[a-z0-9]([-a-z0-9]*[a-z0-9])?$" $ws) (regexMatch "^[a-z0-9]([-a-z0-9]*[a-z0-9])?$" $sb)) -}}
{{- fail (printf "sandboxUi: workspace %q and sandbox %q must be lowercase DNS labels" $ws $sb) -}}
{{- end -}}
{{- if not (and $e.proxyPort $e.forwardPort) -}}
{{- fail (printf "sandboxUi %s/%s needs proxyPort and forwardPort" $ws $sb) -}}
{{- end -}}
{{- $label := printf "%s-%s-%s-ui" (include "openshell-sandbox.fullname" $root) $ws $sb -}}
{{- if gt (len $label) 63 -}}
{{- fail (printf "sandboxUi route label %q is %d characters; DNS labels allow 63" $label (len $label)) -}}
{{- end -}}
{{- $host := $e.host | default "" -}}
{{- if and (not $host) $root.Values.global -}}
{{- if $root.Values.global.clusterDomain -}}
{{- $host = printf "%s.apps.%s" $label $root.Values.global.clusterDomain -}}
{{- end -}}
{{- end -}}
{{- $port := int $e.proxyPort -}}
{{- if hasKey $seen (toString $port) -}}
{{- fail (printf "sandboxUi proxyPort %d is used twice" $port) -}}
{{- end -}}
{{- $_ := set $seen (toString $port) true -}}
{{- $out = append $out (dict "workspace" $ws "sandbox" $sb "name" $label "host" $host
      "proxyPort" $port "forwardPort" (int $e.forwardPort)
      "portName" (printf "ui-%d" $port)) -}}
{{- end -}}
{{- end -}}
{{- toJson $out -}}
{{- end }}

{{/* NetworkPolicy's outside rule is IPv4. Validate each excluded IPv4 CIDR at
render time so a typo cannot open part of the pod or service network. */}}
{{- define "openshell-sandbox.validateNetworkPolicyCIDR" -}}
{{- $value := . -}}
{{- if not (kindIs "string" $value) -}}
  {{- fail (printf "networkPolicy CIDR %v must be an IPv4 CIDR string" $value) -}}
{{- end -}}
{{- $parts := splitList "/" $value -}}
{{- if ne (len $parts) 2 -}}
  {{- fail (printf "networkPolicy CIDR %q must be an IPv4 CIDR" $value) -}}
{{- end -}}
{{- $address := index $parts 0 -}}
{{- $prefix := index $parts 1 -}}
{{- if not (regexMatch "^(0|[1-9][0-9]{0,2})(\\.(0|[1-9][0-9]{0,2})){3}$" $address) -}}
  {{- fail (printf "networkPolicy CIDR %q must be an IPv4 CIDR" $value) -}}
{{- end -}}
{{- range splitList "." $address -}}
  {{- if gt (int .) 255 -}}
    {{- fail (printf "networkPolicy CIDR %q has an octet above 255" $value) -}}
  {{- end -}}
{{- end -}}
{{- if or (not (regexMatch "^(0|[1-9][0-9]?)$" $prefix)) (gt (int $prefix) 32) -}}
  {{- fail (printf "networkPolicy CIDR %q has an invalid prefix" $value) -}}
{{- end -}}
{{- end }}

{{/* Return all outside-rule exclusions as JSON. The outside rule needs no
cluster addresses: the EgressFirewall narrows it to hostnames, and the
AdminNetworkPolicy denies other pods. Link-local is always closed. */}}
{{- define "openshell-sandbox.networkPolicyExcept" -}}
{{- $np := .Values.networkPolicy -}}
{{- $extra := $np.extraBlockedCIDRs | default list -}}
{{- if not (kindIs "slice" $extra) -}}
  {{- fail "networkPolicy.extraBlockedCIDRs must be a list of IPv4 CIDRs" -}}
{{- end -}}
{{- $cidrs := list "169.254.0.0/16" -}}
{{- range $extra -}}
  {{- include "openshell-sandbox.validateNetworkPolicyCIDR" . -}}
  {{- if not (has . $cidrs) -}}{{- $cidrs = append $cidrs . -}}{{- end -}}
{{- end -}}
{{- toJson $cidrs -}}
{{- end }}

{{/* Addresses the workload's outside rule must not reach: the base except list
plus every kubernetesApi.to cidrSelector, so a hosted API on an outside port
stays reachable only by the hooks (kubernetesApiEgress uses the base list). */}}
{{- define "openshell-sandbox.workloadExcept" -}}
{{- $cidrs := include "openshell-sandbox.networkPolicyExcept" . | fromJsonArray -}}
{{- range ((.Values.kubernetesApi | default dict).to | default list) -}}
  {{- if and (kindIs "map" .) (hasKey . "cidrSelector") -}}
    {{- include "openshell-sandbox.validateNetworkPolicyCIDR" .cidrSelector -}}
    {{- if not (has .cidrSelector $cidrs) -}}{{- $cidrs = append $cidrs .cidrSelector -}}{{- end -}}
  {{- end -}}
{{- end -}}
{{- toJson $cidrs -}}
{{- end }}

{{/* The Kubernetes API port the hooks use, validated. */}}
{{- define "openshell-sandbox.kubernetesApiPort" -}}
{{- $api := .Values.kubernetesApi | default dict -}}
{{- $raw := printf "%v" ($api.port | default 6443) -}}
{{- if or (not (regexMatch "^[1-9][0-9]{0,4}$" $raw)) (gt (int $raw) 65535) -}}
  {{- fail (printf "kubernetesApi.port %q is not a TCP port" $raw) -}}
{{- end -}}
{{- $raw -}}
{{- end }}

{{- define "openshell-sandbox.kubernetesApiNetworkPolicyPorts" -}}
{{- $ports := list (dict "protocol" "TCP" "port" 443) -}}
{{- $apiPort := int (include "openshell-sandbox.kubernetesApiPort" .) -}}
{{- if ne $apiPort 443 -}}{{- $ports = append $ports (dict "protocol" "TCP" "port" $apiPort) -}}{{- end -}}
{{- toJson $ports -}}
{{- end }}

{{/* NetworkPolicy egress for the hooks that call the Kubernetes API through
KUBERNETES_SERVICE_HOST: the Service port (443) and the API port, to any
address. The EgressFirewall limits this to kubernetesApi.to, and the
AdminNetworkPolicy keeps it off other pods. */}}
{{- define "openshell-sandbox.kubernetesApiEgress" -}}
{{- $except := include "openshell-sandbox.networkPolicyExcept" . | fromJsonArray -}}
{{- $ports := include "openshell-sandbox.kubernetesApiNetworkPolicyPorts" . | fromJsonArray -}}
{{- toYaml (list (dict "to" (list (dict "ipBlock" (dict "cidr" "0.0.0.0/0" "except" $except))) "ports" $ports)) -}}
{{- end }}

{{- define "openshell-sandbox.credentialProxyApiEgress" -}}
{{- if .Values.egress.enabled -}}
{{- include "openshell-sandbox.kubernetesApiEgress" . -}}
{{- else -}}
{{- $targets := (.Values.kubernetesApi | default dict).to | default list -}}
{{- $error := "credential proxy with egress.enabled=false requires kubernetesApi.to to list the API IPv4 addresses as /32 cidrSelector entries" -}}
{{- if or (not (kindIs "slice" $targets)) (not $targets) -}}{{- fail $error -}}{{- end -}}
{{- $peers := list -}}
{{- range $targets -}}
  {{- if or (not (kindIs "map" .)) (ne (len .) 1) (not (hasKey . "cidrSelector")) -}}{{- fail $error -}}{{- end -}}
  {{- include "openshell-sandbox.validateNetworkPolicyCIDR" .cidrSelector -}}
  {{- if not (hasSuffix "/32" .cidrSelector) -}}{{- fail $error -}}{{- end -}}
  {{- $peers = append $peers (dict "ipBlock" (dict "cidr" .cidrSelector)) -}}
{{- end -}}
{{- $ports := include "openshell-sandbox.kubernetesApiNetworkPolicyPorts" . | fromJsonArray -}}
{{- toYaml (list (dict "to" $peers "ports" $ports)) -}}
{{- end -}}
{{- end }}

{{/* External host/port actually contacted by CDI for the selected disk
source. A node pull and a DataSource clone have no importer outside flow. */}}
{{- define "openshell-sandbox.diskImportTargets" -}}
{{- $source := include "openshell-sandbox.diskSource" . -}}
{{- $url := "" -}}
{{- if eq $source "http" -}}
  {{- $url = .Values.source.httpURL | default "" -}}
{{- else if eq $source "registry" -}}
  {{- $candidate := include "openshell-sandbox.diskImageURL" . -}}
  {{- if or (not (hasPrefix "docker://" $candidate)) (eq (.Values.source.pullMethod | default "node") "pod") -}}
    {{- $url = $candidate -}}
  {{- end -}}
{{- end -}}
{{- $targets := list -}}
{{- $pair := include "openshell-sandbox.httpHostPort" $url | trim -}}
{{- if $pair -}}
  {{- $parts := splitList " " $pair -}}
  {{- $targets = append $targets (dict "host" (index $parts 0) "port" (int (index $parts 1))) -}}
{{- end -}}
{{- toJson $targets -}}
{{- end }}

{{/* Ports the EgressFirewall may allow outside the cluster, plus operator
extensions. Keep the firewall's unconditional 443/80 node rule in parity. */}}
{{- define "openshell-sandbox.networkPolicyExternalPorts" -}}
{{- $np := .Values.networkPolicy -}}
{{- if not (kindIs "slice" $np.externalPorts) -}}
  {{- fail "networkPolicy.externalPorts must be a list of TCP ports" -}}
{{- end -}}
{{- $ports := list 443 80 -}}
{{- range $np.externalPorts -}}
  {{- $raw := toString . -}}
  {{- if or (not (regexMatch "^[1-9][0-9]{0,4}$" $raw)) (gt (int $raw) 65535) -}}
    {{- fail (printf "networkPolicy.externalPorts contains invalid TCP port %q" $raw) -}}
  {{- end -}}
  {{- if not (has (int $raw) $ports) -}}{{- $ports = append $ports (int $raw) -}}{{- end -}}
{{- end -}}
{{- if (include "openshell-sandbox.keycloakRouteHost" . | trim) -}}
  {{- $port := int (include "openshell-sandbox.keycloakRoutePort" . | trim) -}}
  {{- if not (has $port $ports) -}}{{- $ports = append $ports $port -}}{{- end -}}
{{- end -}}
{{- range include "openshell-sandbox.diskImportTargets" . | fromJsonArray -}}
  {{- if not (has .port $ports) -}}{{- $ports = append $ports .port -}}{{- end -}}
{{- end -}}
{{- toJson $ports -}}
{{- end }}

{{/* DNS, registry, ingress-controller, and outside egress shared by the VM
and CDI. The caller controls the outside ports: CDI only gets import ports. */}}
{{- define "openshell-sandbox.commonEgressRules" -}}
{{- $root := index . 0 -}}
{{- $outsidePorts := index . 1 -}}
{{- $np := $root.Values.networkPolicy -}}
{{- $rules := list -}}
{{- if $np.allow.dns -}}
  {{- $peer := dict "namespaceSelector" (dict "matchLabels" (dict "kubernetes.io/metadata.name" "openshift-dns")) -}}
  {{- $rules = append $rules (dict "to" (list $peer) "ports" (list (dict "protocol" "UDP" "port" 5353) (dict "protocol" "TCP" "port" 5353))) -}}
{{- end -}}
{{- if $np.allow.internalRegistry -}}
  {{- $peer := dict "namespaceSelector" (dict "matchLabels" (dict "kubernetes.io/metadata.name" "openshift-image-registry")) "podSelector" (dict "matchLabels" (dict "docker-registry" "default")) -}}
  {{- $rules = append $rules (dict "to" (list $peer) "ports" (list (dict "protocol" "TCP" "port" 5000))) -}}
{{- end -}}
{{- if $np.allow.ingressController -}}
  {{/* Namespace-only also selects the ingress controller's host-network endpoints. */}}
  {{- $peer := dict "namespaceSelector" (dict "matchLabels" (dict "policy-group.network.openshift.io/ingress" "")) -}}
  {{- $rules = append $rules (dict "to" (list $peer) "ports" (list (dict "protocol" "TCP" "port" 443) (dict "protocol" "TCP" "port" 80))) -}}
{{- end -}}
{{- if gt (len $outsidePorts) 0 -}}
  {{- $except := include "openshell-sandbox.workloadExcept" $root | fromJsonArray -}}
  {{- $peer := dict "ipBlock" (dict "cidr" "0.0.0.0/0" "except" $except) -}}
  {{- $ports := list -}}
  {{- range $outsidePorts -}}{{- $ports = append $ports (dict "protocol" "TCP" "port" .) -}}{{- end -}}
  {{- $rules = append $rules (dict "to" (list $peer) "ports" $ports) -}}
{{- end -}}
{{- toYaml $rules -}}
{{- end }}

{{/* Reject extra rules that silently allow everything. A specific same-
namespace podSelector is permitted; an empty namespaceSelector is not. */}}
{{- define "openshell-sandbox.validateNetworkPolicyRule" -}}
{{- $direction := index . 0 -}}
{{- $rule := index . 1 -}}
{{- if not (kindIs "map" $rule) -}}
  {{- fail (printf "networkPolicy.extra%s entries must be rules" (title $direction)) -}}
{{- end -}}
{{- $key := "to" -}}
{{- if eq $direction "ingress" -}}{{- $key = "from" -}}{{- end -}}
{{- $peers := get $rule $key -}}
{{- if not (kindIs "slice" $peers) -}}
  {{- fail (printf "networkPolicy.extra%s rule must have a non-empty %s list" (title $direction) $key) -}}
{{- end -}}
{{- if eq (len $peers) 0 -}}
  {{- fail (printf "networkPolicy.extra%s rule must have a non-empty %s list" (title $direction) $key) -}}
{{- end -}}
{{- range $peer := $peers -}}
  {{- if not (kindIs "map" $peer) -}}
    {{- fail (printf "networkPolicy.extra%s peers must be objects" (title $direction)) -}}
  {{- end -}}
  {{- if eq (len $peer) 0 -}}
    {{- fail (printf "networkPolicy.extra%s has an empty allow-all peer" (title $direction)) -}}
  {{- end -}}
  {{- if hasKey $peer "namespaceSelector" -}}
    {{- $selector := get $peer "namespaceSelector" -}}
    {{- if or (not (kindIs "map" $selector)) (and (empty (get $selector "matchLabels")) (empty (get $selector "matchExpressions"))) -}}
      {{- fail (printf "networkPolicy.extra%s has an empty namespaceSelector" (title $direction)) -}}
    {{- end -}}
  {{- end -}}
  {{- if hasKey $peer "ipBlock" -}}
    {{- $block := get $peer "ipBlock" -}}
    {{- if not (kindIs "map" $block) -}}
      {{- fail (printf "networkPolicy.extra%s ipBlock must be an object" (title $direction)) -}}
    {{- end -}}
    {{- if and (has (get $block "cidr") (list "0.0.0.0/0" "::/0")) (empty (get $block "except")) -}}
      {{- fail (printf "networkPolicy.extra%s has an allow-all ipBlock without except" (title $direction)) -}}
    {{- end -}}
  {{- end -}}
{{- end -}}
{{- end }}

{{/* The Secret behind a VM Secret disk: provider Secrets only as their
key-less -meta copies; the issuer CA bundle and registry pull token as is. */}}
{{- define "openshell-sandbox.vmSecretSource" -}}
{{- $root := index . 0 -}}{{- $name := index . 1 -}}
{{- if or (not (include "openshell-sandbox.credentialProxyEnabled" $root)) (has $name (list (include "openshell-sandbox.caBundleSecret" $root) ($root.Values.registry.authSecret | default ""))) -}}{{ $name }}{{- else -}}{{ $name }}-meta{{- end -}}
{{- end }}

{{/* Pattern parameters may be strings. Only explicit false disables proxying. */}}
{{- define "openshell-sandbox.credentialProxyEnabled" -}}
{{- if ne (toString .Values.credentialProxy.enabled) "false" -}}true{{- end -}}
{{- end -}}
{{- define "openshell-sandbox.credentialMode" -}}
{{- if include "openshell-sandbox.credentialProxyEnabled" . -}}proxy{{- else -}}direct{{- end -}}
{{- end -}}
{{- define "openshell-sandbox.credentialModeConfigMap" -}}
{{- if include "openshell-sandbox.credentialProxyEnabled" . -}}saw-proxy-ca{{- else -}}{{ include "openshell-sandbox.fullname" . }}-credential-mode{{- end -}}
{{- end -}}

{{/* Never let a requested but unimplemented backend fall through to the VM. */}}
{{- define "openshell-sandbox.validateDeploymentMode" -}}
{{- $deployment := .Values.deployment -}}
{{- if not (kindIs "map" $deployment) -}}
{{- fail "deployment must be an object with a mode" -}}
{{- end -}}
{{- range $key, $_ := $deployment -}}
{{- if ne $key "mode" -}}{{- fail (printf "unknown deployment field %q" $key) -}}{{- end -}}
{{- end -}}
{{- $mode := get $deployment "mode" -}}
{{- if not (kindIs "string" $mode) -}}{{- fail "deployment.mode must be a string" -}}{{- end -}}
{{- if not (has $mode (list "vm" "container")) -}}
{{- fail "deployment.mode must be one of vm, container" -}}
{{- end -}}
{{- if ne $mode "vm" -}}
{{- fail (printf "deployment.mode=%s is not implemented in this revision; no VM fallback (see docs/container-workspaces.md)" $mode) -}}
{{- end -}}
{{- end -}}

{{/* NetworkPolicy rule ports as AdminNetworkPolicy ports. No ports means every
port, as in a NetworkPolicy; a protocol without a port means every port of it. */}}
{{- define "openshell-sandbox.anpPorts" -}}
{{- $out := list -}}
{{- range . -}}
  {{- $protocol := .protocol | default "TCP" -}}
  {{- if not (hasKey . "port") -}}
    {{- $out = append $out (dict "portRange" (dict "protocol" $protocol "start" 1 "end" 65535)) -}}
  {{- else if kindIs "string" .port -}}
    {{- $out = append $out (dict "namedPort" .port) -}}
  {{- else if .endPort -}}
    {{- $out = append $out (dict "portRange" (dict "protocol" $protocol "start" (int .port) "end" (int .endPort))) -}}
  {{- else -}}
    {{- $out = append $out (dict "portNumber" (dict "protocol" $protocol "port" (int .port))) -}}
  {{- end -}}
{{- end -}}
{{- toJson $out -}}
{{- end }}
