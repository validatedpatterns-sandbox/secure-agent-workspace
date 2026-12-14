{{- define "relay.credentialsSecret" -}}
{{- if eq .Release.Namespace .Values.trustedNamespace -}}
{{- printf "%s-credentials" .Release.Name -}}
{{- else -}}
relay-credentials
{{- end -}}
{{- end -}}

{{- define "relay.namedID" -}}
{{- printf "%s/%s/%s" .Release.Namespace .Values.workspace .Values.sandbox | sha256sum | trunc 16 -}}
{{- end -}}
