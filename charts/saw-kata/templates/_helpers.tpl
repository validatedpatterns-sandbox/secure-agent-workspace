{{- define "saw-kata.confidential" -}}
{{- $c := .Values.global.confidential -}}
{{- if and $c.hardware (not (has $c.hardware (list "amd-snp" "intel-tdx" "azure-peerpods"))) -}}
{{- fail "global.confidential.hardware must be amd-snp, intel-tdx or azure-peerpods" -}}
{{- end -}}
{{- if and .Values.peerPods.enabled (or (not $c.enabled) (ne $c.hardware "azure-peerpods")) -}}
{{- fail "peerPods requires global.confidential.enabled=true and hardware=azure-peerpods" -}}
{{- end -}}
{{- and $c.enabled (ne $c.hardware "") -}}
{{- end -}}
{{- define "saw-kata.enabled" -}}
{{- or .Values.enabled (eq (include "saw-kata.confidential" .) "true") -}}
{{- end -}}
