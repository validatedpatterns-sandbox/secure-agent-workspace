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
{{- $v := deepCopy .Values.apf.values -}}
{{- range $component := list $v.policyGateway $v.policyService -}}
{{- if not (regexMatch "^sha256:[a-f0-9]{64}$" ($component.image.digest | default "")) -}}
{{- fail "APF images must be pinned by digest" -}}
{{- end -}}
{{- end -}}
{{- if or (not $v.policyGateway.openshell.egress.enabled) $v.policyGateway.openshell.admission.allowInsecureTransport -}}
{{- fail "workspace APF requires authenticated admission and egress" -}}
{{- end -}}
{{- $_ := set $v.policyService.bundle.local "existingConfigMap" .Values.apf.bundleConfigMap -}}
{{- $_ := set $v.policyService "trustRoot" (dict "existingConfigMap" .Values.apf.trustConfigMap) -}}
{{- $sum := printf "%s:%s:%s" (.Files.Get "files/apf/bundle.tar.gz" | sha256sum) (.Files.Get "files/apf/apf.pub" | sha256sum) .Values.apf.runtimeRevision | sha256sum -}}
{{- $_ := set $v "rollout" (dict "revision" $sum) -}}
{{- $peer := dict "podSelector" (dict "matchLabels" (dict "kubevirt.io" "virt-launcher" "openshell.pattern/role" "gateway" "app.kubernetes.io/instance" $workspace)) -}}
{{- $_ := set $v "networkPolicy" (dict "enabled" true "admissionFrom" (list $peer) "egressFrom" (list $peer)) -}}
{{- toYaml $v -}}
{{- end -}}
