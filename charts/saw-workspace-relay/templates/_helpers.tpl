{{- define "relay.credentialsSecret" -}}
{{- if eq .Release.Namespace .Values.trustedNamespace -}}
{{- printf "%s-credentials" .Release.Name -}}
{{- else -}}
relay-credentials
{{- end -}}
{{- end -}}
