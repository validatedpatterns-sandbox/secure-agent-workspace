{{- define "saw.governedProxyPolicy" -}}
{{- $bindings := list -}}
{{- range .bindings -}}
  {{- if has .name $.attached -}}
  {{- if and .name (not (regexMatch "^[a-z0-9]([a-z0-9.-]*[a-z0-9])?$" .name)) -}}{{ fail (printf "invalid secret name %q" .name) }}{{- end -}}
  {{- if not (regexMatch "^[A-Za-z0-9_.-]+$" (.key | default "")) -}}
    {{- fail (printf "credentialProxy.secrets[%s].key is invalid" .name) }}{{- end -}}
  {{- if not .providers -}}{{- fail (printf "credentialProxy.secrets[%s].providers is required" .name) }}{{- end -}}
  {{- if and (hasKey . "refresh") (not (kindIs "bool" .refresh)) -}}
    {{- fail "credentialProxy.secrets[].refresh must be a boolean" -}}
  {{- end -}}
  {{- $binding := dict "secret" .name "key" .key "providers" .providers -}}
  {{- if .refresh -}}
    {{- if ne (len .providers) 1 -}}{{- fail "refresh binding requires exactly one provider type" -}}{{- end -}}
    {{- $_ := set $binding "refresh" true -}}
  {{- end -}}
  {{- $bindings = append $bindings $binding -}}
  {{- end -}}
{{- end -}}
{{ dict "markerPrefix" "saw-cred" "allowHosts" .allowHosts "bindings" $bindings | toJson }}
{{- end -}}
