{{- define "saw-users.workspaceSource" -}}
{{- dict "repoURL" .root.Values.global.repoURL "targetRevision"
      .root.Values.global.targetRevision
      "path" .path "helm" (dict "releaseName" .release "valuesObject" .values) | toJson -}}
{{- end -}}

{{- define "saw-users.workspaceProject" -}}saw-upstream{{- end -}}

{{- define "saw-users.workspaceReconcilerImage" -}}
{{- $published := (.Files.Get "files/companion-values.yaml" | fromYaml).bootstrapImage -}}
{{- $image := default $published .Values.openshellWorkspace.reconcilerImage -}}
{{- if not (and (kindIs "string" $image) (regexMatch "^[^[:space:]@]+@sha256:[a-f0-9]{64}$" $image)) -}}
{{- fail "the upstream reconciler image must be an immutable digest" -}}
{{- end -}}
{{- $image -}}
{{- end -}}

{{- define "saw-users.workspaceRelayCA" -}}
{{- default (dig "oidc" "caBundle" "" .) (dig "relay" "caBundle" "" .) -}}
{{- end -}}

{{- define "saw-users.confidentialImage" -}}
{{- if not (regexMatch "^[^/@[:space:]]+/[^@[:space:]]+@sha256:[a-f0-9]{64}$" .) -}}
{{- fail "confidential carry images must be pinned to a registry digest" -}}
{{- end -}}
{{- $parts := splitList "@" . -}}
{{- $registry := first (splitList "/" (first $parts)) -}}
{{- dict "registry" $registry "repository" (trimPrefix (printf "%s/" $registry) (first $parts)) "digest" (last $parts) | toJson -}}
{{- end -}}

{{- define "saw-users.requireAROConfidentialEnrollment" -}}
{{- if or (not (deepEqual (dig "confidential" "enabled" false .Values.global) true))
      (ne (dig "confidential" "hardware" "" .Values.global) "azure-peerpods") -}}
{{- fail "confidential enrollment requires the Azure Peer Pods foundation" -}}
{{- end -}}
{{- end -}}

{{- define "saw-users.workspaceResources" -}}
{{- $root := .root -}}
{{- $user := .user -}}
{{- $owner := $user.name -}}
{{- $site := $root.Values.openshellWorkspace -}}
{{- $scope := dict "root" $root "user" $user -}}
{{- $mode := dig "deployment" "mode" "vm" ($user.values | default dict) -}}
{{- $apf := eq (include "saw-users.governanceEngine" $scope) "apf" -}}
{{- $apfUser := dig "governance" "apf" dict ($user.values | default dict) -}}
{{- $profiles := include "saw-users.profileNames" $scope | fromJsonArray -}}
{{- if or (ne (len $profiles) 1) $user.imageOverrides -}}
{{- fail (printf "workspace %q requires one workspace profile with site-owned images" $owner) -}}
{{- end -}}
{{- $profile := first $profiles -}}
{{- if $site.auditReceipts -}}
{{- fail "OpenShell workspaces require local audit" -}}
{{- end -}}
{{- $profileConfig := required (printf "OpenShell profile %q is undefined" $profile) (index ($site.profiles | default dict) $profile) -}}
{{- $slots := required "workspace profile requires its slots" $profileConfig.slots | deepCopy -}}
{{- $intake := .intake | default "git" -}}
{{- $enrollment := dict -}}
{{- if $site.confidential -}}
{{- if not (kindIs "map" $site.confidential) -}}{{ fail "confidential workspaces require site-owned registrations" }}{{- end -}}
{{- $registrations := $site.confidential.registrations | default dict -}}
{{- if hasKey $registrations $owner -}}
{{- include "saw-users.requireAROConfidentialEnrollment" $root -}}
{{- $enrollment = index $registrations $owner -}}
{{- if or (not (kindIs "map" $enrollment)) (ne $enrollment.intake $intake)
      (omit $enrollment "intake" "approval") -}}{{ fail "invalid confidential enrollment or intake" }}{{- end -}}
{{- end -}}
{{- end -}}
{{- if $enrollment -}}
{{- if or (ne $mode "kata") $apf (ne $profile "custom-inference") (ne (len $slots) 1)
      (dig "webSearch" "enabled" false $user) -}}
{{- fail "confidential enrollment requires the Azure foundation, ordinary Kata agent, single custom-inference slot, default governance and no web search" -}}
{{- end -}}
{{- $user = mergeOverwrite (deepCopy $user) (dict "webSearch" (dict "enabled" false)) -}}
{{- $_ := set $scope "user" $user -}}
{{- end -}}
{{- $approval := $enrollment.approval | default dict -}}
{{- $storage := $site.storage | default dict -}}
{{- $trust := dict -}}
{{- $issuer := dig "oidc" "issuer" "" $site | default (printf "https://openshell-keycloak-ingress-saw-keycloak.apps.%s/realms/openshell" $root.Values.global.clusterDomain) -}}
{{- if not (hasPrefix "https://" $issuer) -}}{{ fail "the OIDC issuer must use HTTPS" }}{{- end -}}
{{- $ownerResolver := dict "issuer" $issuer "namespace" $root.Values.ownerResolution.resolverNamespace
      "serviceAccount" $root.Values.ownerResolution.resolverServiceAccount -}}
{{- if $site.oidc.external -}}
{{- if not (regexMatch "^[A-Za-z0-9._:@/-]{1,255}$" ($user.ownerSubject | default "")) -}}
{{- fail "an external issuer requires the platform-verified subject for a Git owner" -}}
{{- end -}}
{{- $_ := set $ownerResolver "externalSubject" $user.ownerSubject -}}
{{- else if $user.ownerSubject -}}
{{- fail "pattern Keycloak resolves the owner from the workspace name" -}}
{{- end -}}
{{- $governance := required "site governance namespace required" $site.governanceNamespace -}}
{{- if not (regexMatch "^[a-z0-9]([-a-z0-9]*[a-z0-9])?$" $governance) -}}{{ fail "invalid governance namespace" }}{{- end -}}
{{- $ns := printf "saw-%s" $owner -}}
{{- $gateway := printf "%s-gateway" $ns -}}
{{- $apfConfig := dict -}}
{{- $apfRuntime := dict -}}
{{- $apfPeer := dict "matchLabels" (dict "app.kubernetes.io/name" "apf" "app.kubernetes.io/instance" "saw-apf") -}}
{{- if $apf -}}
{{- $apfConfig = ($root.Files.Get "files/apf-defaults.yaml" | fromYaml).apf -}}
{{- $digest := dig "apf" "gatewayImageDigest" "" $site -}}
{{- $bundle := dig "apf" "policyBundleSHA256" "" $site -}}
{{- if or (not (regexMatch "^sha256:[a-f0-9]{64}$" $digest)) (eq $digest $apfConfig.values.policyGateway.image.digest) -}}
{{- fail "Container and Kata APF require an APF gateway image that authorizes the reconciler's mTLS operator" -}}
{{- end -}}
{{- if not (regexMatch "^[a-f0-9]{64}$" $bundle) -}}
{{- fail "Container and Kata APF require the hash of a signed Kubernetes policy bundle" -}}
{{- end -}}
{{- if not (regexMatch "^-----BEGIN CERTIFICATE-----\n[A-Za-z0-9+/=\n]+-----END CERTIFICATE-----$" (trim ($apfUser.caBundle | default ""))) -}}
{{- fail "Container and Kata APF require values.governance.apf.caBundle containing the public listener CA" -}}
{{- end -}}
{{- $_ := set $apfConfig.values.policyGateway.image "digest" $digest -}}
{{- $_ := set $apfConfig "runtimeMode" $mode -}}
{{- $_ := set $apfConfig "expectedBundleSHA256" $bundle -}}
{{- $revision := printf "%s:%s:%s" $bundle ($apfUser.caBundle | sha256sum) ($apfUser.runtimeRevision | default "1") | sha256sum -}}
{{- $apfRuntime = include "governance.apfValuesFor" (dict "workspace" $owner "config" $apfConfig "revision" $revision) | fromYaml -}}
{{- end -}}
{{- $bom := printf "%s-bom" $ns -}}
{{- $argo := include "saw-users.argoNamespace" $root -}}
{{- $labels := dict "openshell.pattern/owner" $owner "saw.redhat.com/workspace-backend" "upstream"
      "saw.redhat.com/workspace-intake" (.intake | default "git") "saw.redhat.com/workspace-mode" $mode -}}
{{- with $root.Values.global.installerRunID -}}{{- $_ := set $labels "saw.redhat.com/owner-run-id" . -}}{{- end -}}
{{- if eq .intake "portal" -}}{{- $_ := set $labels "saw.redhat.com/portal" "true" -}}{{- end -}}
{{- if $enrollment -}}{{- $_ := set $labels "saw.redhat.com/workspace-confidential" "true" -}}{{- end -}}
{{- $prune := ternary $user.pruneOnRemove true (hasKey $user "pruneOnRemove") -}}
{{- $namespaceLabels := merge (dict "pod-security.kubernetes.io/enforce" "restricted"
      "saw.redhat.com/runtime-owner" $ns "argocd.argoproj.io/managed-by" $argo) $labels -}}
{{- $nsAnnotations := dict "argocd.argoproj.io/sync-wave" "-8" "argocd.argoproj.io/sync-options"
      (ternary "PruneLast=true" "Prune=false,Delete=false" $prune) -}}
{{- $namespace := dict "apiVersion" "v1" "kind" "Namespace" "metadata" (dict
      "name" $ns "labels" $namespaceLabels "annotations" $nsAnnotations) -}}
{{- $supportAnnotations := dict "argocd.argoproj.io/sync-wave" "-7"
      "argocd.argoproj.io/sync-options" (ternary "PruneLast=true" "Prune=false,Delete=false" $prune) -}}
{{- $deny := dict "apiVersion" "networking.k8s.io/v1" "kind" "NetworkPolicy" "metadata" (dict
      "name" "saw-intake-deny" "namespace" $ns "annotations" $supportAnnotations "labels" $labels)
      "spec" (dict "podSelector" dict "policyTypes" (list "Ingress" "Egress") "ingress" list "egress" list) -}}
{{- if and $enrollment (not (hasKey $enrollment "approval")) -}}
{{- list $namespace $deny | toJson -}}
{{- else -}}
{{- $launches := dict -}}
{{- $confidential := dict -}}
{{- $approvalBinding := dict -}}
{{- if $enrollment -}}
{{- $idPattern := "^[a-f0-9]{8}(-[a-f0-9]{4}){3}-[a-f0-9]{12}$" -}}
{{- if and (eq $intake "git") (hasKey $approval "registryUID") -}}
{{- fail "confidential Git approval must not bind a Developer Hub registry" -}}
{{- end -}}
{{- range $field := list "installationID" "namespaceUID" -}}
{{- if not (regexMatch $idPattern (get $approval $field | toString)) -}}{{ fail (printf "confidential approval requires %s" $field) }}{{- end -}}
{{- end -}}
{{- if eq $approval.installationID $approval.namespaceUID -}}{{ fail "installation and namespace identities must be distinct" }}{{- end -}}
{{- if or (ne $approval.ownerIssuer $issuer) (not (regexMatch "^[A-Za-z0-9._:@/-]{1,255}$" ($approval.ownerSubject | default "")))
      (ne ($approval.endpoint | default "") ($profileConfig.customInferenceURL | default ""))
      (not (regexMatch "^https://[a-zA-Z0-9.-]+(:443)?(/[^[:space:]?#]*)?$" ($approval.endpoint | default "")))
      (not (regexMatch "^[a-f0-9]{16}$" ($approval.registrationID | toString)))
      (not (regexMatch "^[a-f0-9]{64}$" ($approval.initdataSHA256 | toString))) -}}
{{- fail "confidential approval requires the site issuer, verified subject, HTTPS provider endpoint, registration ID and initdata digest" -}}
{{- end -}}
{{- if and $site.oidc.external (ne $approval.ownerSubject $user.ownerSubject) -}}{{ fail "confidential approval does not match the external owner" }}{{- end -}}
{{- if not $site.oidc.external -}}{{ $_ := set $ownerResolver "expectedSubject" $approval.ownerSubject }}{{- end -}}
{{- $runtime := required "confidential approval requires an operator-created RuntimeClass" $approval.runtimeClass -}}
{{- if or (ne $runtime.name "kata-remote") (not (regexMatch $idPattern ($runtime.uid | toString)))
          (not (regexMatch "^[a-f0-9]{64}$" ($runtime.sha256 | toString))) -}}{{ fail "invalid kata-remote identity or placement digest" }}{{- end -}}
{{- $slot := first (keys $slots) -}}
{{- $launch := required "confidential approval requires the measured launch" $approval.launch -}}
{{- if or (not $launch.image) (not (regexMatch "^[A-Za-z0-9+/]+=*$" ($launch.init_data | default "")))
          (not (hasKey ($launch.bootstrap_json | default "" | fromJson) "nativeCredentials")) (ne (len $launch) 3) -}}
{{- fail "confidential approval requires exact image, initdata and bootstrap inputs" -}}
{{- end -}}
{{- $launches = dict $slot $launch -}}
{{- $resource := printf "saw-cc-%s" (list $approval.installationID $issuer $approval.ownerSubject $approval.registrationID "supervisor" "inference" | toJson | sha256sum | trunc 56) -}}
{{- $approvalBinding = dict "secret" "inference" "key" "api_key" "type" "custom-inference" -}}
{{- $uri := printf "kbs:///default/%s/value" $resource -}}
{{- $confidential = dict "hardware" "azure-peerpods" "installationID" $approval.installationID "runtimeClass" $runtime
      "ownerIssuer" $issuer "registrationID" $approval.registrationID "initdataSHA256" $approval.initdataSHA256
      "bindings" (list (merge (dict "uri" $uri) (deepCopy $approvalBinding))) -}}
{{- end -}}
{{- $state := $user.desiredState | default "Running" -}}
{{- if not (has $state (list "Running" "Stopped")) -}}{{ fail "desiredState must be Running or Stopped" }}{{- end -}}
{{- $desiredRequest := dict "schemaVersion" 1 "desiredState" $state "profile" $profile -}}
{{- with $user.modelInputs -}}{{ $_ := set $desiredRequest "modelInputs" . -}}{{- end -}}
{{- with $user.restartGeneration -}}{{ $_ := set $desiredRequest "restartGeneration" . -}}{{- end -}}
{{- $desired := dict "apiVersion" "v1" "kind" "ConfigMap" "metadata" (dict "name" "saw-workspace-desired"
      "namespace" $ns "labels" (merge (dict "saw.redhat.com/runtime-owner" $ns) $labels)
      "annotations" $supportAnnotations) "data" (dict "workspace.json" ($desiredRequest | toJson)) -}}
{{- $gatewayValues := $root.Files.Get "files/openshell-gateway-values.yaml" | fromYaml -}}
{{- range $name := list "agentResources" "gatewayResources" -}}
{{- $budget := required (printf "%s is required" $name) (get $site $name) -}}
{{- range $key := list "cpu" "memory" -}}
{{- $limit := required (printf "%s.limits.%s is required" $name $key) (get ($budget.limits | default dict) $key) -}}
{{- if not (or (kindIs "string" $limit) (and (eq $name "gatewayResources") (kindIs "float64" $limit))) -}}
{{- fail (printf "%s.limits.%s must be a resource quantity" $name $key) -}}
{{- end -}}
{{- end -}}
{{- end -}}
{{- $_ := set $gatewayValues "resources" $site.gatewayResources -}}
{{- $_ := set $gatewayValues "fullnameOverride" $gateway -}}
{{- $_ := set $gatewayValues.serviceAccount "name" $gateway -}}
{{- $_ := set $gatewayValues.sandboxServiceAccount "name" (printf "%s-sandbox" $gateway) -}}
{{- $_ := set $gatewayValues.server.tls "certSecretName" (printf "%s-server-tls" $gateway) -}}
{{- $_ := set $gatewayValues.server "extraVolumes" (list (dict "name" "saw-client-trust"
      "secret" (dict "secretName" (printf "%s-client-trust" $gateway) "items" (list (dict "key" "ca.crt" "path" "ca.crt"))))) -}}
{{- $_ := set $gatewayValues.server.tls "clientTlsSecretName" (printf "%s-peer-tls" $gateway) -}}
{{- $_ := set $gatewayValues.server.sandboxJwt "signingSecretName" (printf "%s-jwt" $gateway) -}}
{{- $_ := set $gatewayValues.server.credentialStorage "existingSecret" (printf "%s-kek" $gateway) -}}
{{- $_ := set $gatewayValues.server.oidc "issuer" $issuer -}}
{{- $oidcMap := $site.oidc.caConfigMapName | default "" -}}
{{- with $site.oidc.caBundle -}}
{{- $oidcMap = $oidcMap | default (printf "%s-oidc-ca" $gateway) -}}
{{- $_ := set $trust $oidcMap (dict "ca.crt" .) -}}
{{- end -}}
{{- $_ := set $gatewayValues.server.oidc "caConfigMapName" $oidcMap -}}
{{- with $storage.gatewayClass -}}{{ $_ := set $gatewayValues.server "dataStorageClass" . -}}{{- end -}}
{{- with $site.oidc.audience -}}{{ $_ := set $gatewayValues.server.oidc "audience" . -}}{{- end -}}
{{- $_ := set (first (get $gatewayValues.gatewayConfig "openshell.gateway.interceptors")) "grpc_endpoint"
      (printf "http://governance-interceptor.%s.svc:18081" $governance) -}}
{{- if $apf -}}
{{- $apfHost := printf "saw-apf.%s.svc.cluster.local" $ns -}}
{{- $caPath := "/etc/apf-ca/ca.crt" -}}
{{- $_ := set $trust "saw-apf-listener-ca" (dict "ca.crt" $apfUser.caBundle) -}}
{{- $_ := set $gatewayValues "podAnnotations" (dict "saw.redhat.com/apf-ca-sha256" (sha256sum $apfUser.caBundle)) -}}
{{- $_ := set $gatewayValues.server "extraVolumes" (append $gatewayValues.server.extraVolumes (dict "name" "saw-apf-ca" "configMap" (dict "name" "saw-apf-listener-ca"))) -}}
{{- $_ := set $gatewayValues.server "extraVolumeMounts" (append $gatewayValues.server.extraVolumeMounts (dict "name" "saw-apf-ca" "mountPath" "/etc/apf-ca" "readOnly" true)) -}}
{{- $_ := set (get $gatewayValues.gatewayConfig "openshell.gateway") "provider_profile_sources"
      (list (dict "type" "interceptor" "name" "apf-policy-adapter")) -}}
{{- $_ := set $gatewayValues.gatewayConfig "openshell.gateway.interceptors"
      (list (dict "name" "apf-policy-adapter" "grpc_endpoint" (printf "https://%s:18081" $apfHost)
      "audience" (printf "urn:openshell:extension:interceptor:%s" $gateway) "tls_ca_cert_path" $caPath
      "binding_policy" "dynamic" "failure_policy" "fail_closed" "order" 10)) -}}
{{- $_ := set $gatewayValues.gatewayConfig "openshell.supervisor.middleware"
      (list (dict "name" "apf-content-policy" "grpc_endpoint" (printf "https://%s:9099" $apfHost)
      "audience" (printf "urn:openshell:extension:middleware:%s" $gateway) "tls_ca_cert_path" $caPath
      "max_payload_bytes" 4194304)) -}}
{{- end -}}
{{- $routeHost := "" -}}
{{- if $site.gatewayRoute -}}
{{- $routeHost = printf "%s.apps.%s" $gateway $root.Values.global.clusterDomain -}}
{{- if not (regexMatch "^[a-z0-9]([-a-z0-9]*[a-z0-9])?([.][a-z0-9]([-a-z0-9]*[a-z0-9])?)+$" $routeHost) -}}
{{- fail "gateway route requires a canonical cluster DNS name" -}}
{{- end -}}
{{- $_ := set $gatewayValues "openshiftRoute" (dict "enabled" true "host" $routeHost) -}}
{{- end -}}
{{- $sans := list (printf "%s.%s" $gateway $ns) -}}
{{- if $routeHost -}}{{- $sans = append $sans $routeHost -}}{{- end -}}
{{- $_ := set $gatewayValues.pkiInitJob "serverDnsNames" $sans -}}
{{- with $site.proxy -}}
{{- $proxyCA := .caConfigMapName | default "" -}}
{{- $proxyKey := .caKey | default "ca.crt" -}}
{{- with .caBundle -}}
{{- $proxyCA = $proxyCA | default (printf "%s-proxy-ca" $gateway) -}}
{{- if hasKey $trust $proxyCA -}}{{ fail "OIDC and proxy CA bundles require distinct ConfigMaps" }}{{- end -}}
{{- $_ := set $trust $proxyCA (dict $proxyKey .) -}}
{{- end -}}
{{- $_ := set $gatewayValues "upstreamProxy" (dict "url" .url "connectByHostname" true "caBundle" (dict "configMapName" $proxyCA "key" $proxyKey)) -}}
{{- end -}}
{{- $telemetry := $site.telemetry | default dict -}}
{{- $collectorPeer := dict -}}
{{- $collectorPort := 0 -}}
{{- with $telemetry.ocsfEndpoint -}}
{{- $_ := set $gatewayValues.gatewayConfig "openshell.gateway.otlp.ocsf" (dict "enabled" true "endpoint" .) -}}
{{- if $telemetry.agentTraces -}}
{{- $_ := set $gatewayValues.gatewayConfig "openshell.gateway.otlp.agent" (dict "enabled" true "endpoint" .) -}}
{{- end -}}
{{- with $telemetry.collector -}}
{{- $collectorPort = int .port -}}
{{- if or (not (regexMatch "^[a-z0-9]([-a-z0-9]{0,61}[a-z0-9])?$" (toString .namespace)))
    (not (kindIs "map" .podLabels)) (not .podLabels)
    (not (regexMatch "^[0-9]+$" (toString .port))) (lt $collectorPort 1) (gt $collectorPort 65535) -}}
{{- fail "telemetry.collector requires a namespace, explicit pod labels and a valid TCP port" -}}
{{- end -}}
{{- $collectorPeer = dict "namespaceSelector" (dict "matchLabels" (dict "kubernetes.io/metadata.name" .namespace))
      "podSelector" (dict "matchLabels" .podLabels) -}}
{{- end -}}
{{- end -}}
{{- if eq $mode "kata" -}}
{{- $_ := set $gatewayValues.server "defaultRuntimeClassName" "saw-kata" -}}
{{- $_ := set (get $gatewayValues.gatewayConfig "openshell.drivers.kubernetes") "supervisor_runtime_class_name" "saw-kata" -}}
{{- range $name := list "OPENSHELL_PROVISIONING_REPAIR_WINDOW_SECONDS" "OPENSHELL_RUNTIME_BOOTSTRAP_GRACE_SECONDS" "OPENSHELL_ATTACH_REQUEST_TIMEOUT_SECONDS" -}}
{{- $_ := set $gatewayValues.server "extraEnv" (append $gatewayValues.server.extraEnv (dict "name" $name "value" "900")) -}}
{{- end -}}
{{- end -}}
{{- if $confidential -}}
{{- $carryGateway := include "saw-users.confidentialImage" ($approval.gatewayImage | default "") | fromJson -}}
{{- $carrySupervisor := include "saw-users.confidentialImage" $approval.launch.image | fromJson -}}
{{- if or (eq $carryGateway.digest $gatewayValues.gateway.image.digest) (eq $carrySupervisor.digest $gatewayValues.supervisor.image.digest) -}}
{{- fail "confidential enrollment requires the reviewed carry digests, not the stock images" -}}
{{- end -}}
{{- $_ := set $gatewayValues.gateway "image" $carryGateway -}}
{{- $_ := set $gatewayValues.supervisor "image" $carrySupervisor -}}
{{- $driver := get $gatewayValues.gatewayConfig "openshell.drivers.kubernetes" -}}
{{- $_ := set $driver "supervisor_runtime_class_name" "kata-remote" -}}
{{- $_ := set $driver "confidential_mode" true -}}
{{- $_ := set $driver "confidential_supervisors" (dict (printf "%s/%s" $ns (first (keys $slots) | replace "/" "--")) $approval.launch) -}}
{{- end -}}
{{- $credentialBindings := list -}}
{{- range $binding := include "saw-users.credentialBindings" $scope | fromJsonArray -}}
{{- range $type := $binding.providers -}}
{{- $provider := dict "secret" $binding.name "key" $binding.key "type" $type -}}
{{- if $binding.refresh -}}{{ $_ := set $provider "refresh" "oauth2_refresh_token" }}{{- end -}}
{{- $credentialBindings = append $credentialBindings $provider -}}
{{- end -}}
{{- end -}}
{{- if and $confidential (ne ($credentialBindings | toJson) (list $approvalBinding | toJson)) -}}
{{- fail "confidential workspace requires only the site's static custom-inference credential binding" -}}
{{- end -}}
{{- $prefix := $user.vaultPrefix | default $root.Values.defaults.vaultPrefix | trimSuffix "/" -}}
{{- if not (hasSuffix (printf "/%s" $ns) $prefix) -}}{{ $prefix = printf "%s/%s" $prefix $ns }}{{- end -}}
{{- $bindings := dict -}}
{{- $images := dict -}}
{{- $policySlots := dict -}}
{{- $imageOverrides := dict -}}
{{- $relaySlots := list -}}
{{- $harnessEnabled := false -}}
{{- $modelInputs := dict -}}
{{- $modelSlots := dict -}}
{{- range (include "saw-users.userCatalog" $scope | fromJsonArray) -}}
{{- range .workspaces -}}
{{- $workspaceName := .name -}}
{{- if .enabled -}}
{{- range .sandboxes -}}
{{- if and .enabled .modelInput -}}
{{- $_ := set $modelInputs .modelInput true -}}
{{- range .modelSettingInputs -}}{{ $_ := set $modelInputs . true -}}{{- end -}}
{{- if has .type (list "openclaw" "nemoclaw") -}}
{{- $_ := set $modelSlots (printf "%s/%s" $workspaceName .name) true -}}
{{- end -}}
{{- end -}}
{{- end -}}
{{- end -}}
{{- end -}}
{{- end -}}
{{- range $name, $slot := $slots -}}
{{- if not (regexMatch "^[a-z0-9][a-z0-9-]*/[a-z0-9][a-z0-9-]*$" $name) -}}
{{- fail "approved slot keys must be workspace/sandbox" -}}
{{- end -}}
{{- if not (regexMatch "^.+@sha256:[a-f0-9]{64}$" $slot.image) -}}{{ fail "slot images must be digest pinned" }}{{- end -}}
{{- $base := required "slot PVC base required" $slot.base -}}
{{- $binding := dict "resources" $site.agentResources "workspace" (dict "claimName" (printf "workspace-%s" $base) "readOnly" false) -}}
{{- if ne (toString $slot.toolGate) "false" -}}
{{- $gate := dict "trusted" (dict "claimName" (printf "saw-gate-%s" $base) "readOnly" true)
      "audit" (dict "claimName" (printf "saw-audit-%s" $base) "readOnly" false) "ownerLogin" $owner "localAudit" true -}}
{{- if hasKey $modelSlots $name -}}
{{- $_ := set $gate "modelSelector" true -}}
{{- $_ := set $slot "modelSelector" true -}}
{{- end -}}
{{- with $slot.harness -}}
{{- $_ := set $gate "harness" . -}}
{{- $harnessEnabled = true -}}
{{- end -}}
{{- $_ := set $binding "toolGate" $gate -}}
{{- end -}}
{{- with $slot.dataMounts -}}{{ $_ := set $binding "mounts" . -}}{{- end -}}
{{- $hash := printf "%s/%s" $ns $name | sha256sum | trunc 16 -}}
{{- if $slot.ui -}}
{{- $_ := set $binding "browser" (dict "ownerLogin" $owner "origin" (printf "https://ui-%s.apps.%s" $hash $root.Values.global.clusterDomain)) -}}
{{- end -}}
{{- $_ := set $bindings $name $binding -}}
{{- $_ := set $images $name (list $slot.image) -}}
{{- $sandboxName := last (splitList "/" $name) -}}
{{- if and (hasKey $imageOverrides $sandboxName) (ne (index $imageOverrides $sandboxName) $slot.image) -}}
{{- fail "the BOM cannot assign different images to slots that share a sandbox name" -}}
{{- end -}}
{{- $_ := set $imageOverrides $sandboxName $slot.image -}}
{{- $slotName := replace "/" "--" $name -}}
{{- $_ := set $policySlots $slotName (dict "base" $base "image" $slot.image
      "relayID" $hash "dataMounts" ($slot.dataMounts | default list)) -}}
{{- if $slot.ui -}}{{ $relaySlots = append $relaySlots $name }}{{- end -}}
{{- end -}}
{{- $defaultImage := index $slots (keys $slots | sortAlpha | first) -}}
{{- $imageParts := splitList "@" $defaultImage.image -}}
{{- $_ := set $gatewayValues.sandbox.image "repository" (first $imageParts) -}}
{{- $_ := set $gatewayValues.sandbox.image "digest" (last $imageParts) -}}
{{- $compiler := dict "mode" $mode "gatewayVersion" "0.1.10-rhaiv.0" "bindings" $bindings
      "credentialBindings" $credentialBindings -}}
{{- if eq $mode "kata" -}}
{{- if not (regexMatch "^[0-9a-f]{64}$" (default "" $site.kataRuntimeClassDigest)) -}}
{{- fail "Kata requires a digest matching the site's saw-kata RuntimeClass placement" -}}
{{- end -}}
{{- $_ := set $compiler "workloadRuntimeClassDigest" $site.kataRuntimeClassDigest -}}
{{- end -}}
{{- $workspace := dict "mode" $mode "slots" $slots "credentialBindings" $credentialBindings
      "vaultPrefix" $prefix "secretStore" ($site.secretStore | default "vault-backend") -}}
{{- with $storage.workspaceClass -}}{{ $_ := set $workspace "storageClass" . -}}{{- end -}}
{{- with $storage.sharedClass -}}{{ $_ := set $workspace "sharedStorageClass" . -}}{{- end -}}
{{- with $profileConfig.customInferenceURL -}}
{{- $_ := set $workspace "customInferenceURL" . -}}
{{- $_ := set $compiler "customInferenceURL" . -}}
{{- end -}}
{{- $reconcilerImage := include "saw-users.workspaceReconcilerImage" $root -}}
{{- if $confidential -}}
{{- $candidate := required "confidential approval requires the branch-built reconciler image" $approval.reconcilerImage -}}
{{- if or (eq $candidate $reconcilerImage) (not (regexMatch "^[^[:space:]@]+@sha256:[a-f0-9]{64}$" $candidate)) -}}
{{- fail "confidential reconciler requires a reviewed branch image digest, not the ordinary workspace default" -}}
{{- end -}}
{{- $reconcilerImage = $candidate -}}
{{- end -}}
{{- $reconciler := dict "image" $reconcilerImage
      "ownerIssuer" $issuer "approvedProfiles" (list $profile) "compiler" $compiler "allowedImages" $images "relaySlots" $relaySlots
      "modelInputKeys" (keys $modelInputs | sortAlpha) -}}
{{- if $confidential -}}
{{- $_ := set $compiler "confidential" $confidential -}}
{{- $_ := set $workspace "confidential" true -}}
{{- $binding := dict "namespaceUID" $approval.namespaceUID "ownerSubject" $approval.ownerSubject "launches" $launches
      "trusteeNamespace" ($approval.trusteeNamespace | default "trustee-operator-system") -}}
{{- if eq $intake "portal" -}}
{{- if or (not (regexMatch "^[a-f0-9]{8}(-[a-f0-9]{4}){3}-[a-f0-9]{12}$" ($approval.registryUID | toString)))
          (not (regexMatch "^saw-[a-z0-9]([a-z0-9-]*[a-z0-9])?$" (.registryNamespace | default ""))) -}}
{{- fail "confidential Developer Hub approval requires the named registry incarnation" -}}
{{- end -}}
{{- $_ := set $binding "registry" (dict "uid" $approval.registryUID "namespace" .registryNamespace) -}}
{{- end -}}
{{- $_ := set $reconciler "confidentialEnrollment" $binding -}}
{{- end -}}
{{- with $storage.reconcilerClass -}}{{ $_ := set $reconciler "storageClass" . -}}{{- end -}}
{{- $companionNetwork := required "shared companion network contract required" $site.companionNetwork | deepCopy -}}
{{- if $apf -}}
{{- $_ := unset $companionNetwork "governanceNamespace" -}}
{{- else -}}
{{- $_ := set $companionNetwork "governanceNamespace" $governance -}}
{{- end -}}
{{- $govPeer := dict "namespaceSelector" (dict "matchLabels" (dict "kubernetes.io/metadata.name" $governance))
      "podSelector" (dict "matchLabels" (dict "app.kubernetes.io/name" "governance-interceptor")) -}}
{{- $govPorts := list (dict "protocol" "TCP" "port" 18081) -}}
{{- if $apf -}}
{{- $govPeer = dict "podSelector" $apfPeer -}}
{{- /* The gateway registers the middleware before the supervisor calls it. */ -}}
{{- $govPorts = append $govPorts (dict "protocol" "TCP" "port" 9099) -}}
{{- end -}}
{{- $_ := set $companionNetwork.gateway "egress" (prepend ($companionNetwork.gateway.egress | default list)
      (dict "to" (list $govPeer) "ports" $govPorts)) -}}
{{- if $collectorPeer -}}
{{- $_ := set $companionNetwork.gateway "egress" (append $companionNetwork.gateway.egress
      (dict "to" (list $collectorPeer) "ports" (list (dict "protocol" "TCP" "port" $collectorPort)))) -}}
{{- end -}}
{{- $companion := dict "gatewayRelease" $gateway "routeHost" $routeHost "workspace" $workspace
      "network" $companionNetwork "reconciler" $reconciler "ownerResolver" $ownerResolver "trustConfigMaps" $trust
      "bootstrapImage" $reconcilerImage "certgenImage"
      (printf "%s/%s@%s" $gatewayValues.gateway.image.registry $gatewayValues.gateway.image.repository $gatewayValues.gateway.image.digest) -}}
{{- if $apf -}}
{{- $apfGateway := $apfRuntime.policyGateway.image -}}
{{- $apfService := $apfRuntime.policyService.image -}}
{{- $_ := set $companion "apfImages" (dict "gateway" (printf "%s/%s@%s" $apfGateway.registry $apfGateway.repository $apfGateway.digest)
      "service" (printf "%s/%s@%s" $apfService.registry $apfService.repository $apfService.digest)) -}}
{{- end -}}
{{- $policyNetwork := required "shared supervisor network contract required" $site.network | deepCopy -}}
{{- $localPeer := dict "matchLabels" (dict "kubernetes.io/metadata.name" $ns) -}}
{{- $local := list (dict "name" "gateway" "to" (list (dict "pods" (dict "namespaceSelector" $localPeer
       "podSelector" (dict "matchLabels" (dict "app.kubernetes.io/name" "openshell" "app.kubernetes.io/instance" $gateway)))))
       "ports" (list (dict "portNumber" (dict "protocol" "TCP" "port" 8080))))
       (dict "name" "workload-boundary" "to" (list (dict "pods" (dict "namespaceSelector" $localPeer
       "podSelector" (dict "matchLabels" (dict "openshell.ai/boundary-role" "workload" "openshell.ai/gateway-id" $gateway)))))
       "ports" (list (dict "portNumber" (dict "protocol" "TCP" "port" 5500)))) -}}
{{- $_ := set $policyNetwork "egress" (concat ($policyNetwork.egress | default list) $local) -}}
{{- if $confidential -}}
{{- $trustee := $approval.trusteeNamespace | default "trustee-operator-system" -}}
{{- if not (regexMatch "^[a-z0-9]([a-z0-9-]*[a-z0-9])?$" $trustee) -}}{{ fail "invalid Trustee namespace" }}{{- end -}}
{{- $peer := dict "pods" (dict "namespaceSelector" (dict "matchLabels" (dict "kubernetes.io/metadata.name" $trustee)) "podSelector" (dict "matchLabels" (dict "app" "kbs"))) -}}
{{- $_ := set $policyNetwork "egress" (append $policyNetwork.egress (dict "name" "trustee-kbs" "to" (list $peer)
      "ports" (list (dict "portNumber" (dict "protocol" "TCP" "port" 8080))))) -}}
{{- end -}}
{{- if $apf -}}
{{- $_ := set $policyNetwork "egress" (append $policyNetwork.egress
      (dict "name" "apf-middleware" "to" (list (dict "pods" (dict "namespaceSelector" $localPeer "podSelector" $apfPeer)))
      "ports" (list (dict "portNumber" (dict "protocol" "TCP" "port" 9099))))) -}}
{{- end -}}
{{- if $collectorPeer -}}
{{- /* Keep the supervisor rule a site already supplied under this name. */ -}}
{{- $siteCollectorRule := false -}}
{{- range $policyNetwork.egress -}}
{{- if eq .name "ocsf-collector" -}}{{- $siteCollectorRule = true -}}{{- end -}}
{{- end -}}
{{- if not $siteCollectorRule -}}
{{- $_ := set $policyNetwork "egress" (append $policyNetwork.egress
      (dict "name" "ocsf-collector" "to" (list (dict "pods" $collectorPeer))
      "ports" (list (dict "portNumber" (dict "protocol" "TCP" "port" $collectorPort))))) -}}
{{- end -}}
{{- end -}}
{{- $runtimeClass := ternary "saw-kata" "" (eq $mode "kata") -}}
{{- $supervisor := $gatewayValues.supervisor.image -}}
{{- $runtimeImage := $gatewayValues.sandboxRuntime.image -}}
{{- $policy := dict "enabled" true "sharedNamespace" true "targetNamespace" $ns "gatewayId" $gateway
      "gatewayServiceAccount" $gateway "sandboxServiceAccount" (printf "%s-sandbox" $gateway)
      "mode" $mode "workloadRuntimeClassName" $runtimeClass "supervisorRuntimeClassName" $runtimeClass
      "serverTLSSecret" (printf "%s-peer-tls" $gateway) "network" $policyNetwork "slots" $policySlots
      "supervisorImage" (printf "%s/%s@%s" $supervisor.registry $supervisor.repository $supervisor.digest)
      "runtimeImage" (printf "%s/%s@%s" $runtimeImage.registry $runtimeImage.repository $runtimeImage.digest)
      "preparationImage" $reconcilerImage "ocsfEndpoint" ($telemetry.ocsfEndpoint | default "")
      "agentTraceEndpoint" (ternary ($telemetry.ocsfEndpoint | default "") "" ($telemetry.agentTraces | default false))
      "supervisorCommand" (list "/openshell-supervisor" "--backend-descriptor-file" "/.openshell/supervisor/runtime-descriptor.json"
      "--auth-bundle-file" "/.openshell/supervisor/auth.json" "--workdir" "/sandbox" "--health-socket-path" "/run/openshell/health.sock"
      "--health-port" "5501") -}}
{{- if $confidential -}}
{{- $_ := set $policy "supervisorRuntimeClassName" "kata-remote" -}}
{{- $_ := set $policy "confidentialSupervisors" $launches -}}
{{- $_ := set $policy "confidentialNamespaceUID" $approval.namespaceUID -}}
{{- end -}}
{{- $companionSources := list
      (include "saw-users.workspaceSource" (dict "root" $root "owner" $owner "path" "charts/saw-container-workspace" "release" $ns "values" $companion) | fromJson)
      (include "saw-users.workspaceSource" (dict "root" $root "owner" $owner "path" "charts/saw-runtime-policies" "release" $gateway "values" $policy) | fromJson) -}}
{{- if $apf -}}
{{- $apfInputs := dict "application" (dict "enabled" false) "workspace" $owner
      "expectedBundleSHA256" $apfConfig.expectedBundleSHA256 "externalSecrets" (dict "vaultPrefix" $prefix) -}}
{{- $companionSources = append $companionSources (include "saw-users.workspaceSource" (dict "root" $root
      "path" "charts/governance-interceptor" "release" "saw-apf-inputs" "values" (dict "engine" "apf" "apf" $apfInputs)) | fromJson) -}}
{{- $companionSources = append $companionSources (dict "repoURL" $apfConfig.chart.repoURL "targetRevision" $apfConfig.chart.digest
      "path" "." "helm" (dict "releaseName" "saw-apf" "valuesObject" $apfRuntime)) -}}
{{- end -}}
{{- range $slot := $relaySlots -}}
{{- $siteRelay := required "browser slots require a shared relay configuration" $site.relay | deepCopy -}}
{{- with include "saw-users.workspaceRelayCA" $site -}}
{{- $_ := set $siteRelay "caBundle" . -}}
{{- end -}}
{{- $hash := printf "%s/%s" $ns $slot | sha256sum | trunc 16 -}}
{{- $release := printf "ui-%s" $hash -}}
{{- $parts := splitList "/" $slot -}}
{{- $relay := mergeOverwrite $siteRelay (dict "enabled" true "clientID" (printf "saw-relay-%s" $hash)
      "gateway" $gateway "workspace" (first $parts) "sandbox" (last $parts)
      "gatewayEndpoint" (printf "https://%s.%s.svc.cluster.local:8080" $gateway $ns)
      "issuer" $issuer "host" (printf "%s.apps.%s" $release $root.Values.global.clusterDomain)) -}}
{{- $companionSources = append $companionSources (include "saw-users.workspaceSource" (dict "root" $root "owner" $owner
      "path" "charts/saw-workspace-relay" "release" $release "values" $relay) | fromJson) -}}
{{- end -}}
{{- $bomValues := include "saw-users.profiles" $scope | fromYaml -}}
{{- $_ := set $bomValues "imageOverrides" $imageOverrides -}}
{{- $_ := set $bomValues "harnessEnabled" $harnessEnabled -}}
{{- /* Argo's Application valuesObject can lose null leaves. String-backed Helm
parameters pass typed nulls to Helm, which removes the stock fixed identities
and lets OpenShift restricted-v2 assign the workspace UID and fsGroup. */ -}}
{{- $gatewayParameters := list (dict "name" "podSecurityContext.fsGroup" "value" "null")
      (dict "name" "securityContext.runAsUser" "value" "null") -}}
{{- $appSources := dict
      $gateway (dict "repoURL" "oci://quay.io/ai-openshell/charts/openshell"
      "targetRevision" "sha256:b54e51396fbbbb1ef00b9272590a261c62455ea880ce6f6c0f4c15dbcb3afd94"
      "path" "." "helm" (dict "releaseName" $gateway "valuesObject" $gatewayValues "parameters" $gatewayParameters))
      $bom (include "saw-users.workspaceSource" (dict "root" $root "owner" $owner "path" "charts/saw-bom"
      "release" $bom "values" $bomValues) | fromJson) -}}
{{- $result := list $namespace $deny $desired -}}
{{- range $name := list $ns $gateway $bom -}}
{{- $meta := dict "name" $name "namespace" $argo "labels" $labels "annotations" (dict
      "argocd.argoproj.io/sync-wave" "0") -}}
{{- if eq $name $gateway -}}
{{- /* The stock StatefulSet leaves defaults for the Kubernetes API to fill in. */ -}}
{{- $_ := set $meta.annotations "argocd.argoproj.io/compare-options" "ServerSideDiff=true" -}}
{{- end -}}
{{- if $prune -}}
{{- $_ := set $meta "finalizers" (list "resources-finalizer.argocd.argoproj.io") -}}
{{- end -}}
{{- $retry := dict "limit" $root.Values.argo.retryLimit -}}
{{- if eq $name $ns -}}
{{- $retry = dict "limit" $root.Values.argo.companionRetryLimit "refresh" true -}}
{{- end -}}
{{- $spec := dict "project" (include "saw-users.workspaceProject" $root) "destination" (dict "name" $root.Values.argo.destinationName "namespace" $ns)
      "syncPolicy" (dict "automated" (dict "selfHeal" true "prune" true)
      "syncOptions" (list "ServerSideApply=true") "retry" $retry) -}}
{{- if eq $name $ns -}}
{{- $_ := set $spec "sources" $companionSources -}}
{{- else -}}
{{- $_ := set $spec "source" (index $appSources $name) -}}
{{- end -}}
{{- $result = append $result (dict "apiVersion" "argoproj.io/v1alpha1" "kind" "Application" "metadata" $meta "spec" $spec) -}}
{{- end -}}
{{- $result | toJson -}}
{{- end -}}
{{- end -}}
