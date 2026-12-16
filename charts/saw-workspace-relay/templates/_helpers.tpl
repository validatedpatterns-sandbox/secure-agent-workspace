{{- define "relay.credentialsSecret" -}}
{{- printf "%s-credentials" .Release.Name -}}
{{- end -}}

{{- define "relay.slotID" -}}
{{- printf "%s/%s/%s" .Release.Namespace .Values.workspace .Values.sandbox | sha256sum | trunc 16 -}}
{{- end -}}
