{{- define "portal.controlNamespace" -}}
{{- $legacy := printf "saw-ctl-%s" .Values.registration -}}
{{- $stable := printf "saw-ctl-%s" (.Values.owner | sha256sum | trunc 20) -}}
{{- $name := dig "controlNamespace" $legacy (.Values.site | default dict) -}}
{{- if not (has $name (list $legacy $stable)) -}}{{ fail "invalid control namespace" }}{{- end -}}
{{- $name -}}
{{- end -}}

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
{{- if ne (.registrationID | default "") $.Values.registration -}}
{{- fail "confidential approval must match the workspace registration" -}}
{{- end -}}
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
{{- /* An ingress allowance alone cannot cross the supervisor ANP's private
      destination deny. Require its destination to be reviewed before the
      boundary is captured and the registration becomes immutable. */ -}}
{{- $kbs := list -}}
{{- range $site.stack.policy.values.network.egress -}}
{{- if eq .name "trustee-kbs" }}{{- $kbs = append $kbs . -}}{{- end -}}
{{- end -}}
{{- if ne (len $kbs) 1 }}{{ fail "confidential supervisor requires one reviewed trustee-kbs egress rule" }}{{ end -}}
{{- $rule := first $kbs -}}
{{- if or (ne (len ($rule.to | default list)) 1) (ne (len ($rule.ports | default list)) 1) -}}
{{- fail "confidential trustee-kbs egress requires one explicit pod destination and TCP port" -}}
{{- end -}}
{{- $peer := first $rule.to -}}
{{- $pods := $peer.pods | default dict -}}
{{- $selector := $pods.namespaceSelector | default dict -}}
{{- $ns := dig "matchLabels" "kubernetes.io/metadata.name" "" $selector -}}
{{- $labels := ($pods.podSelector | default dict).matchLabels | default dict -}}
{{- $port := (first $rule.ports).portNumber | default dict -}}
{{- if or (ne (len $peer) 1) (ne (len $pods) 2) (ne (len $selector) 1)
      (ne (len ($selector.matchLabels | default dict)) 1)
      (not (regexMatch "^[a-z0-9]([-a-z0-9]{0,61}[a-z0-9])?$" $ns))
      (ne (len ($pods.podSelector | default dict)) 1) (empty $labels)
      (ne (len (first $rule.ports)) 1) (ne (len $port) 2)
      (ne ($port.protocol | default "") "TCP")
      (not (regexMatch "^[0-9]+$" (toString $port.port))) (lt (int $port.port) 1) (gt (int $port.port) 65535) -}}
{{- fail "confidential trustee-kbs egress requires an exact namespace, pod labels and TCP port" -}}
{{- end -}}
{{- end -}}
{{- with $site.enrollment -}}
{{- $published := dig "intent" "bindings" "confidential" dict . -}}
{{- if or $published $site.confidential -}}
{{- if or (ne (.registration | default "") $.Values.registration)
      (ne ($published.registrationID | default "") $.Values.registration)
      (ne (toJson $published) (toJson ($site.confidential | default dict))) -}}
{{- fail "confidential enrollment must match the workspace registration and approval" -}}
{{- end -}}
{{- end -}}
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
