{{- define "governance.engine" -}}
{{- if not (has .Values.engine (list "interceptor" "apf")) -}}
{{- fail "engine must be interceptor or apf" -}}
{{- end -}}
{{- .Values.engine -}}
{{- end -}}

{{- define "governance.argoNamespace" -}}
{{- (.Values.global | default dict).vpArgoNamespace | default .Values.argo.namespace -}}
{{- end -}}

{{- define "governance.apfWorkspace" -}}
{{- $name := required "apf.workspace is required" .Values.apf.workspace -}}
{{- if or (not (regexMatch "^[a-z]([a-z0-9-]{0,17}[a-z0-9])?$" $name)) (ne .Release.Namespace (printf "saw-%s" $name)) -}}
{{- fail "APF must have a valid workspace name and use namespace saw-<workspace>" -}}
{{- end -}}
{{- $name -}}
{{- end -}}

{{- define "governance.apfValues" -}}
{{- $workspace := include "governance.apfWorkspace" . -}}
{{- $sum := printf "%s:%s:%s" (.Files.Get "files/apf/bundle.tar.gz" | sha256sum) (.Files.Get "files/apf/apf.pub" | sha256sum) .Values.apf.runtimeRevision | sha256sum -}}
{{- include "governance.apfValuesFor" (dict "workspace" $workspace "config" .Values.apf "revision" $sum) -}}
{{- end -}}

{{- define "governance.apfValuesFor" -}}
{{- $workspace := .workspace -}}
{{- $config := .config -}}
{{- $v := deepCopy $config.values -}}
{{- range $component := list $v.policyGateway $v.policyService -}}
{{- if not (regexMatch "^sha256:[a-f0-9]{64}$" ($component.image.digest | default "")) -}}
{{- fail "APF images must be pinned by digest" -}}
{{- end -}}
{{- end -}}
{{- if or (not $v.policyGateway.openshell.egress.enabled) $v.policyGateway.openshell.admission.allowInsecureTransport -}}
{{- fail "workspace APF requires authenticated admission and egress" -}}
{{- end -}}
{{- $_ := set $v.policyService.bundle.local "existingConfigMap" $config.bundleConfigMap -}}
{{- $_ := set $v.policyService "trustRoot" (dict "existingConfigMap" $config.trustConfigMap) -}}
{{- $_ := set $v "rollout" (dict "revision" .revision) -}}
{{- $mode := $config.runtimeMode -}}
{{- if not (has $mode (list "vm" "container" "kata")) -}}
{{- fail "APF workspace runtime mode must be vm, container or kata" -}}
{{- end -}}
{{- $driver := ternary "podman" "kubernetes" (eq $mode "vm") -}}
{{- $driverArgument := printf "--openshell-compute-driver=%s" $driver -}}
{{- $args := list $driverArgument -}}
{{- range $arg := $v.policyGateway.extraArgs -}}
{{- if ne $arg $driverArgument -}}
{{- if hasPrefix "--openshell-compute-driver" $arg -}}{{ fail "APF's compute driver comes from the workspace runtime" }}{{- end -}}
{{- $args = append $args $arg -}}
{{- end -}}
{{- end -}}
{{- $_ := set $v.policyGateway "extraArgs" $args -}}
{{- $gateway := dict "kubevirt.io" "virt-launcher" "openshell.pattern/role" "gateway" "app.kubernetes.io/instance" $workspace -}}
{{- $egressPeers := list -}}
{{- if ne $mode "vm" -}}
{{- $gatewayName := printf "saw-%s-gateway" $workspace -}}
{{- $gateway = dict "app.kubernetes.io/name" "openshell" "app.kubernetes.io/instance" $gatewayName -}}
{{- $egressPeers = append $egressPeers (dict "podSelector" (dict "matchLabels"
    (dict "openshell.ai/boundary-role" "supervisor" "openshell.ai/gateway-id" $gatewayName))) -}}
{{- end -}}
{{- $admissionPeer := dict "podSelector" (dict "matchLabels" $gateway) -}}
{{- $_ := set $v "networkPolicy" (dict "enabled" true "admissionFrom" (list $admissionPeer) "egressFrom" (prepend $egressPeers $admissionPeer)) -}}
{{- toYaml $v -}}
{{- end -}}
