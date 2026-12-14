{{- define "saw-container-workspace.gateway" -}}
{{- $gateway := .Values.gatewayRelease | default (printf "%s-gateway" .Release.Namespace) -}}
{{- if or (not (regexMatch "^saw-[a-z0-9]([-a-z0-9]*[a-z0-9])?$" .Release.Namespace)) (not (regexMatch "^[a-z0-9]([-a-z0-9]*[a-z0-9])?$" $gateway)) (gt (len $gateway) 53) -}}
{{- fail "workspace namespace and gateway name must be dedicated DNS labels" -}}
{{- end -}}
{{- $gateway -}}
{{- end -}}

{{- define "saw-container-workspace.reconcilerModelClaims" -}}
{{- $claims := list -}}
{{- $reconciler := .Values.reconciler | default dict -}}
{{- if $reconciler.enabled -}}
{{- range ($reconciler.compiler | default dict).bindings -}}
{{- if and .toolGate .toolGate.modelSelector -}}
{{- $claims = append $claims .toolGate.trusted.claimName -}}
{{- end -}}
{{- end -}}
{{- end -}}
{{- $claims | sortAlpha | toJson -}}
{{- end -}}
