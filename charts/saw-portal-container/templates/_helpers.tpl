{{/* Targets are derived from the selected BOM, never a fixed profile. */}}
{{- define "portal.targets" -}}
{{- $s := include "portal.site" . | fromJson -}}
{{ required "BOM-derived sandbox targets are required" $s.targets | toJson }}
{{- end -}}
{{- define "portal.claims" -}}
{{- $claims := list -}}
{{- range $slot := include "portal.targets" . | fromJson -}}
{{- /* A generic slot (toolGate: false) has only its workspace volume. */ -}}
{{- range $prefix := ternary (list "workspace-") (list "workspace-" "saw-gate-" "saw-audit-") (eq (toString $slot.toolGate) "false") -}}
{{- $claims = append $claims (printf "%s%s" $prefix $slot.base) -}}
{{- end -}}{{- end -}}
{{ $claims | toJson }}
{{- end -}}

{{/* The namespace whose ImageStreams the runtime image is pulled from: the
site's buildNamespace when the image is in the OpenShift internal registry,
else "" (a published image needs no pull grant, and the namespace need not
exist). Takes the enrollment or automaticEnrollment dict. */}}
{{- define "portal.pullNamespace" -}}
{{- if hasPrefix "image-registry.openshift-image-registry.svc:5000/" (.image | default "") -}}{{ .buildNamespace }}{{- end -}}
{{- end -}}

{{/* Chart revisions a site may use. Reviewed sites pin every chart to a full
commit SHA; an autoApprove (development) site may follow a branch. The
portal and installer preflight apply the same rule (preflight.py). */}}
{{- define "portal.revisionPattern" -}}
{{- $a := (include "portal.site" . | fromJson).automaticEnrollment | default dict -}}
{{- if eq (toString ($a.autoApprove | default false)) "true" -}}^[A-Za-z0-9][A-Za-z0-9._/-]*${{- else -}}^[a-f0-9]{40}${{- end -}}
{{- end -}}

{{/* Recursive merge of .over into .base by key presence (as saw-users.deepMerge):
a false, 0 or "" in .over replaces the base value. Maps merge; every other
value (lists included) is replaced. Returns JSON. */}}
{{- define "portal.deepMerge" -}}
{{- $out := deepCopy (.base | default dict) -}}
{{- range $key, $value := (.over | default dict) -}}
{{- $current := index $out $key -}}
{{- if and (kindIs "map" $value) (kindIs "map" $current) -}}
{{- $_ := set $out $key (include "portal.deepMerge" (dict "base" $current "over" $value) | fromJson) -}}
{{- else -}}
{{- $_ := set $out $key $value -}}
{{- end -}}
{{- end -}}
{{- toJson $out -}}
{{- end -}}

{{/* The site layered over siteDefaults. A published enrollment carries the
site's relay settings and build namespace; fill what the site left to the
defaults, and let the relay follow the enrollment revision. Returns JSON. */}}
{{- define "portal.site" -}}
{{- $site := include "portal.deepMerge" (dict "base" .Values.siteDefaults "over" (.Values.site | default dict)) | fromJson -}}
{{- with $site.confidential -}}
{{- $profile := .hardware -}}
{{- $global := $.Values.global.confidential | default dict -}}
{{- if or (not $global.enabled) (ne $global.hardware $profile) (not $site.kataRuntimeClass) -}}
{{- fail "confidential site requires the selected hardware and Kata workload placement" -}}
{{- end -}}
{{- $runtime := ternary "kata-remote" "kata-cc" (eq $profile "azure-peerpods") -}}
{{- if and $site.supervisorRuntimeClass (ne $site.supervisorRuntimeClass $runtime) }}{{ fail "supervisor RuntimeClass differs from selected hardware" }}{{ end -}}
{{- $_ := set $site "supervisorRuntimeClass" $runtime -}}
{{- $images := list -}}
{{- range required "confidential launch approvals are required" $site.confidentialSupervisors -}}
{{- $images = append $images .image -}}
{{- end -}}
{{- if ne (len (uniq $images)) 1 }}{{ fail "one pinned supervisor image is required per registration" }}{{ end -}}
{{- $gateway := $site.stack.gateway.values.kubernetes -}}
{{- $_ := set $gateway "supervisor" (mergeOverwrite ($gateway.supervisor | default dict) (dict "image" (first $images))) -}}
{{- end -}}
{{- if and (eq (int ($site.lifecycleVersion | default 0)) 1) (not ($site.auditReceipts | default false)) -}}
{{- range $site.targets -}}
{{- if .modelInput -}}{{ fail "model selection requires auditReceipts=true" }}{{- end -}}
{{- end -}}
{{- end -}}
{{- with $site.enrollment -}}
{{- $a := $site.automaticEnrollment -}}
{{- $_ := set . "relay" (include "portal.deepMerge" (dict "base" ($a.relay | default dict) "over" (.relay | default dict)) | fromJson) -}}
{{- if not .relay.revision }}{{ $_ := set .relay "revision" .revision }}{{ end -}}
{{- if not .buildNamespace }}{{ $_ := set . "buildNamespace" $a.buildNamespace }}{{ end -}}
{{- end -}}
{{- toJson $site -}}
{{- end -}}
