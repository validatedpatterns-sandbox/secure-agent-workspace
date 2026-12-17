{{- define "saw-users.governanceEngine" -}}
{{- if hasKey .user "apf" -}}
{{- fail (printf "user %s: the top-level apf block is gone; set values.governance.engine: apf and values.governance.apf" .user.name) -}}
{{- end -}}
{{- $engine := dig "governance" "engine" "interceptor" (.user.values | default dict) -}}
{{- if not (has $engine (list "interceptor" "apf")) -}}
{{- fail "governance.engine must be interceptor or apf" -}}
{{- end -}}
{{- $engine -}}
{{- end -}}
