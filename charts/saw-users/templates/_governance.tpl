{{- define "saw-users.governanceEngine" -}}
{{- $values := .user.values | default dict -}}
{{- $engine := dig "governance" "engine" "" $values -}}
{{- if not $engine -}}
{{- $engine = ternary "apf" "governance-policy" (dig "apf" "enforce" false .user) -}}
{{- end -}}
{{- if eq $engine "interceptor" -}}{{- $engine = "governance-policy" -}}{{- end -}}
{{- if not (has $engine (list "governance-policy" "apf")) -}}
{{- fail "governance.engine must be governance-policy or apf" -}}
{{- end -}}
{{- $engine -}}
{{- end -}}
