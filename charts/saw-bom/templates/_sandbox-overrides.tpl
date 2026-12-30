{{- define "saw-bom.applySandboxOverrides" -}}
{{- if not (kindIs "slice" .overrides) -}}{{ fail "sandboxOverrides must be a list" }}{{- end -}}
{{- if .overrides -}}
{{- $workspaces := dict -}}
{{- $templates := dict -}}
{{- $targets := dict -}}
{{- range $ws := .workspaces -}}
{{- if $ws.enabled -}}
{{- if hasKey $workspaces $ws.name -}}{{ fail (printf "ambiguous workspace %q in selected profiles" $ws.name) }}{{- end -}}
{{- $_ := set $workspaces $ws.name $ws -}}
{{- range $sb := $ws.sandboxes -}}
{{- $key := printf "%s/%s" $ws.name $sb.name -}}
{{- if hasKey $targets $key -}}{{ fail (printf "duplicate profile sandbox %s" $key) }}{{- end -}}
{{- $_ := set $targets $key $sb -}}
{{- $_ := set $templates $key (deepCopy $sb) -}}
{{- end -}}
{{- end -}}
{{- end -}}
{{- $seen := dict -}}
{{- $pin := "^[a-z0-9][a-z0-9./:_-]*@sha256:[0-9a-f]{64}$" -}}
{{- range $override := .overrides -}}
{{- if not (kindIs "map" $override) -}}{{ fail "each sandboxOverrides entry must be a mapping" }}{{- end -}}
{{- if omit $override "workspace" "name" "from" "enabled" "image" "harnessRef" -}}
{{- fail "sandboxOverrides only supports workspace, name, from, enabled, image and harnessRef" -}}
{{- end -}}
{{- $ws := get $workspaces (required "sandboxOverrides requires workspace" $override.workspace) -}}
{{- if not $ws -}}{{ fail (printf "unknown or disabled workspace %q" $override.workspace) }}{{- end -}}
{{- $name := required "sandboxOverrides requires name" $override.name -}}
{{- if or (not (kindIs "string" $name)) (gt (len $name) 19) (not (regexMatch "^[a-z0-9]([-a-z0-9]*[a-z0-9])?$" $name)) -}}
{{- fail "sandboxOverrides name must be a lowercase DNS label of at most 19 characters" -}}
{{- end -}}
{{- $key := printf "%s/%s" $ws.name $name -}}
{{- if hasKey $seen $key -}}{{ fail (printf "duplicate sandbox override %s" $key) }}{{- end -}}
{{- $_ := set $seen $key true -}}
{{- $target := get $targets $key -}}
{{- if hasKey $override "from" -}}
{{- if $target -}}{{ fail (printf "cannot create %s: sandbox already exists" $key) }}{{- end -}}
{{- $source := printf "%s/%s" $ws.name $override.from -}}
{{- $target = deepCopy (required (printf "unknown sandbox template %s" $source) (get $templates $source)) -}}
{{- $_ := set $target "name" $name -}}
{{- $_ := set $target "enabled" true -}}
{{- $_ := unset $target "ui" -}}
{{- $_ := unset $target "uiRoute" -}}
{{- $_ := set $ws "sandboxes" (append $ws.sandboxes $target) -}}
{{- else if not $target -}}
{{- fail (printf "unknown sandbox %s: use from to create a named copy" $key) -}}
{{- end -}}
{{- if hasKey $override "enabled" -}}
{{- if not (kindIs "bool" $override.enabled) -}}{{ fail (printf "%s: enabled must be a boolean" $key) }}{{- end -}}
{{- $_ := set $target "enabled" $override.enabled -}}
{{- end -}}
{{- if hasKey $override "image" -}}
{{- if not (regexMatch $pin $override.image) -}}{{ fail (printf "%s: image must be pinned by digest" $key) }}{{- end -}}
{{- $_ := set $target "image" $override.image -}}
{{- end -}}
{{- if hasKey $override "harnessRef" -}}
{{- if not (and (kindIs "bool" $.harnessEnabled) $.harnessEnabled) -}}{{ fail (printf "%s: harnessRef requires harnessEnabled: true" $key) }}{{- end -}}
{{- if not (has $target.type (list "openclaw" "nemoclaw")) -}}{{ fail (printf "%s: only agents support a harness" $key) }}{{- end -}}
{{- if $target.harnessRequired -}}{{ fail (printf "%s: cannot override a required harness" $key) }}{{- end -}}
{{- $ref := $override.harnessRef -}}
{{- if or (not (kindIs "map" $ref)) (omit $ref "name" "image" "digest") (eq (hasKey $ref "name") (hasKey $ref "image")) -}}
{{- fail (printf "%s: harnessRef requires either name and optional digest, or image" $key) -}}
{{- end -}}
{{- if hasKey $ref "image" -}}
{{- if or (hasKey $ref "digest") (not (regexMatch $pin $ref.image)) -}}{{ fail (printf "%s: use only a digest-pinned harnessRef.image" $key) }}{{- end -}}
{{- else if or (not (kindIs "string" $ref.name)) (not $ref.name) -}}{{ fail (printf "%s: empty harnessRef.name" $key) }}
{{- else if and (hasKey $ref "digest") (not (regexMatch "^sha256:[0-9a-f]{64}$" $ref.digest)) -}}
{{- fail (printf "%s: invalid harnessRef.digest" $key) }}{{- end -}}
{{- $_ := set $target "harnessRef" $ref -}}
{{- end -}}
{{- end -}}
{{- end -}}
{{- end -}}
