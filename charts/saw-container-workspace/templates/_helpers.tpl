{{- define "saw-container-workspace.gateway" -}}
{{- $gateway := .Values.gatewayRelease | default (printf "%s-gateway" .Release.Namespace) -}}
{{- if or (not (regexMatch "^saw-[a-z0-9]([-a-z0-9]*[a-z0-9])?$" .Release.Namespace)) (not (regexMatch "^[a-z0-9]([-a-z0-9]*[a-z0-9])?$" $gateway)) (gt (len $gateway) 53) -}}
{{- fail "workspace namespace and gateway name must be dedicated DNS labels" -}}
{{- end -}}
{{- $gateway -}}
{{- end -}}

{{- define "saw-container-workspace.pkiScript" -}}
{{- $gateway := include "saw-container-workspace.gateway" . -}}
{{- $scripts := printf "%s\n%s" (.Files.Get "files/pki.py") (.Files.Get "files/bootstrap.py") -}}
{{- printf "%s-pki-%s" $gateway (sha256sum $scripts | trunc 10) -}}
{{- end -}}

{{- define "saw-container-workspace.pkiArgs" -}}
{{- $gateway := include "saw-container-workspace.gateway" . -}}
{{- $dns := printf "%s.%s.svc" $gateway .Release.Namespace -}}
{{- $args := list .Release.Namespace $gateway $gateway (printf "%s.%s" $gateway .Release.Namespace) $dns (printf "%s.cluster.local" $dns) -}}
{{- if .Values.routeHost -}}
{{- if not (regexMatch "^[a-z0-9]([a-z0-9.-]*[a-z0-9])?$" .Values.routeHost) -}}{{ fail "gateway Route host must be a DNS name" }}{{- end -}}
{{- $args = append $args .Values.routeHost -}}
{{- end -}}
{{- $args | toJson -}}
{{- end -}}

{{- define "saw-container-workspace.certgenArgs" -}}
{{- $args := list "generate-certs" "--output-dir=/pki/certgen" -}}
{{- range (include "saw-container-workspace.pkiArgs" . | fromJsonArray | rest | rest) -}}
{{- $args = append $args (printf "--server-san=%s" .) -}}
{{- end -}}
{{- $args | toJson -}}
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
