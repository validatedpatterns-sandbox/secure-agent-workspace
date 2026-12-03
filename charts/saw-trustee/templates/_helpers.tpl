{{- define "saw-trustee.bridgeResources" -}}
{{- $b := .Values.trustee.credentialBridge -}}
{{- $resources := list -}}
{{- range $registration, $record := $b.registrations -}}
{{- range $purpose, $resource := $record.resources -}}
{{- $identity := list $b.installationID $record.owner.issuer $record.owner.subject $registration $resource.guestRole $purpose -}}
{{- $name := printf "saw-cc-%s" ($identity | toJson | sha256sum | trunc 56) -}}
{{- $path := printf "%s/%s/%s/%s/%s/%s" $b.vault.prefix $b.installationID $registration $resource.guestRole $purpose $name -}}
{{- $sourceDigest := list $b.vault.server $b.vault.mount $path $resource.property | toJson | sha256sum -}}
{{- $resources = append $resources (dict "name" $name "registrationID" $registration "owner" $record.owner "guestRole" $resource.guestRole "purpose" $purpose "vaultPath" $path "vaultProperty" $resource.property "sourceDigest" $sourceDigest "kbsResource" (printf "default/%s/value" $name)) -}}
{{- end -}}
{{- end -}}
{{- if gt (len $resources) 3 }}{{ fail "credentialBridge supports at most 3 staged resources per installation" }}{{ end -}}
{{- $resources | toJson -}}
{{- end -}}
