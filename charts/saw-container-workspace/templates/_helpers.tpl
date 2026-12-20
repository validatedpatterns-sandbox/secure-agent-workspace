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
{{- $gateway := include "saw-container-workspace.gateway" . -}}
{{- $dns := printf "%s.%s.svc" $gateway .Release.Namespace -}}
{{- $args := list "generate-certs" (printf "--server-secret-name=%s-server-tls" $gateway)
      (printf "--client-secret-name=%s-peer-tls" $gateway) (printf "--jwt-secret-name=%s-jwt" $gateway) -}}
{{- range list $gateway $dns (printf "%s.cluster.local" $dns) "localhost" (printf "%s.localhost" $gateway)
      (printf "*.%s.localhost" $gateway) "host.docker.internal" "host.containers.internal" "127.0.0.1"
      (printf "%s.%s" $gateway $.Release.Namespace) $.Values.routeHost -}}
{{- if . -}}{{- $args = append $args (printf "--server-san=%s" .) -}}{{- end -}}
{{- end -}}
{{- $args | toJson -}}
{{- end -}}

{{- define "saw-container-workspace.reconcilerModelClaims" -}}
{{- $claims := list -}}
{{- $reconciler := .Values.reconciler | default dict -}}
{{- range ($reconciler.compiler | default dict).bindings -}}
{{- if and .toolGate .toolGate.modelSelector -}}
{{- $claims = append $claims .toolGate.trusted.claimName -}}
{{- end -}}
{{- end -}}
{{- $claims | sortAlpha | toJson -}}
{{- end -}}
