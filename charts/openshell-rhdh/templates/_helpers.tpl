{{- define "openshell-rhdh.labels" -}}
app.kubernetes.io/part-of: openshell-rhdh
app.kubernetes.io/managed-by: {{ .Release.Service }}
{{- end -}}

{{- define "openshell-rhdh.domain" -}}
{{- required "global.clusterDomain is required" .Values.global.clusterDomain -}}
{{- end -}}

{{- define "openshell-rhdh.host" -}}
{{- .Values.rhdh.host | default (printf "backstage-%s-%s.apps.%s" .Values.rhdh.name .Values.rhdh.namespace (include "openshell-rhdh.domain" .)) -}}
{{- end -}}

{{- define "openshell-rhdh.url" -}}
{{- printf "https://%s" (include "openshell-rhdh.host" .) -}}
{{- end -}}

{{- define "openshell-rhdh.keycloakHost" -}}
{{- .Values.keycloak.host | default (printf "%s-ingress-%s.apps.%s" .Values.keycloak.name .Values.keycloak.namespace (include "openshell-rhdh.domain" .)) -}}
{{- end -}}

{{- define "openshell-rhdh.issuer" -}}
{{- printf "https://%s/realms/%s" (include "openshell-rhdh.keycloakHost" .) .Values.keycloak.realm -}}
{{- end -}}

{{- /* The init container that writes the CA bundle (files/ca-bundle.py)
to the saw-ca volume, and the volumes it needs; see tls in values.yaml.
Each pod mounts saw-ca at /opt/saw-ca and reads /opt/saw-ca/ca-bundle.crt. */ -}}
{{- define "openshell-rhdh.caInitContainer" -}}
- name: saw-ca-bundle
  image: {{ .Values.portal.image }}
  command: ["python3", "/opt/saw-ca-sources/ca-bundle.py", "/opt/saw-ca/ca-bundle.crt"]
  env:
    - name: TRUSTED_CA_FILE
      value: /opt/saw-trusted-ca/ca-bundle.crt
    - name: EXTRA_CA_FILE
      value: /opt/saw-ca-sources/extra-ca.crt
    - name: SA_DIR
      value: /opt/saw-ca-sa
  volumeMounts:
    - name: saw-ca
      mountPath: /opt/saw-ca
    - name: saw-ca-sources
      mountPath: /opt/saw-ca-sources
      readOnly: true
    - name: saw-trusted-ca
      mountPath: /opt/saw-trusted-ca
      readOnly: true
    - name: saw-ca-sa
      mountPath: /opt/saw-ca-sa
      readOnly: true
  resources:
    requests: { cpu: 10m, memory: 32Mi }
    limits: { memory: 64Mi }
  securityContext:
    allowPrivilegeEscalation: false
    runAsNonRoot: true
    capabilities: { drop: [ALL] }
    seccompProfile: { type: RuntimeDefault }
{{- end -}}

{{- define "openshell-rhdh.caVolumes" -}}
- name: saw-ca
  emptyDir: {}
- name: saw-ca-sources
  configMap:
    name: saw-ca-sources
- name: saw-trusted-ca
  configMap:
    name: saw-trusted-ca
    optional: true
# The service account's token, the Kubernetes API's CA and the service CA,
# for the init container only: the RHDH operator does not mount the service
# account into its pod (automountServiceAccountToken: false), and without
# the API's CA RHDH cannot verify kubernetes.default.svc.
- name: saw-ca-sa
  projected:
    sources:
      - serviceAccountToken:
          path: token
          expirationSeconds: 3600
      - configMap:
          name: kube-root-ca.crt
          items: [{key: ca.crt, path: ca.crt}]
      - configMap:
          name: openshift-service-ca.crt
          items: [{key: service-ca.crt, path: service-ca.crt}]
          optional: true
{{- end -}}

{{- define "openshell-rhdh.caNamespaces" -}}
{{- list .Values.rhdh.namespace .Values.portal.namespace | uniq | toJson -}}
{{- end -}}

{{- define "openshell-rhdh.argoNamespace" -}}
{{- .Values.applicationSet.namespace | default .Values.global.vpArgoNamespace | default "vp-gitops" -}}
{{- end -}}

{{/*
Token the ApplicationSet controller sends to the plugin generator. It only
guards a read-only list of workspace names and profiles, so a value derived
from the release is enough and keeps renders stable.
*/}}
{{- define "openshell-rhdh.generatorToken" -}}
{{- printf "%s/%s/%s" .Release.Namespace .Release.Name .Values.portal.namespace | sha256sum -}}
{{- end -}}

{{/* saw-users values every portal workspace starts from. */}}
{{- define "openshell-rhdh.sawUsersValues" -}}
{{- $v := deepCopy (.Values.sawUsers | default dict) -}}
{{- /* The Pattern supplies overrides/saw-users.yaml to both charts. Share
      its operator defaults (including the proxy image pin), while explicit
      portal sawUsers.defaults overrides retain precedence. */ -}}
{{- if or .Values.defaults (hasKey $v "defaults") -}}
{{- $shared := deepCopy (.Values.defaults | default dict) -}}
{{- $_ := set $v "defaults" (mergeOverwrite $shared (deepCopy (index $v "defaults" | default dict))) -}}
{{- end -}}
{{- $g := dict "repoURL" .Values.global.repoURL "targetRevision" .Values.global.targetRevision
      "clusterDomain" .Values.global.clusterDomain "pattern" (.Values.global.pattern | default "secure-agent-workspace")
      "vpArgoNamespace" (.Values.global.vpArgoNamespace | default "vp-gitops") -}}
{{- if .Values.global.sshPublicKey -}}{{- $_ := set $g "sshPublicKey" .Values.global.sshPublicKey -}}{{- end -}}
{{- /* Confidential sites must retain the operator's opt-in and hardware
      selection through the generator, saw-users and workspace composition. */ -}}
{{- if .Values.global.confidential -}}{{- $_ := set $g "confidential" (deepCopy .Values.global.confidential) -}}{{- end -}}
{{- $_ := set $v "global" $g -}}
{{- $_ := set $v "containerSites" (.Values.portal.containerSites | default dict) -}}
{{- $labels := deepCopy (index $v "namespaceLabels" | default dict) -}}
{{- $_ := set $labels "saw.redhat.com/portal" "true" -}}
{{- $_ := set $v "namespaceLabels" $labels -}}
{{- toJson $v -}}
{{- end -}}

{{/* The Backstage CR's apiVersion: rhdh.apiVersion, or the newest served. */}}
{{- define "openshell-rhdh.backstageApiVersion" -}}
{{- if .Values.rhdh.apiVersion -}}
{{- .Values.rhdh.apiVersion -}}
{{- else -}}
{{- $found := "" -}}
{{- range list "v1alpha5" "v1alpha4" "v1alpha3" -}}
{{- if and (not $found) ($.Capabilities.APIVersions.Has (printf "rhdh.redhat.com/%s/Backstage" .)) -}}
{{- $found = printf "rhdh.redhat.com/%s" . -}}
{{- end -}}
{{- end -}}
{{- $found | default "rhdh.redhat.com/v1alpha5" -}}
{{- end -}}
{{- end -}}

{{/* Operator-owned request policy; never derive it from a user request. */}}
{{- define "openshell-rhdh.deploymentModes" -}}
{{- $modes := .Values.portal.deploymentModes -}}
{{- if not (kindIs "slice" $modes) -}}
{{- fail "portal.deploymentModes must be a list containing vm" -}}
{{- end -}}
{{- $seen := dict -}}
{{- range $mode := $modes -}}
{{- if not (kindIs "string" $mode) -}}
{{- fail "portal.deploymentModes must contain only strings" -}}
{{- end -}}
{{- if not (has $mode (list "vm" "container" "kata")) -}}
{{- fail "portal.deploymentModes supports vm, container and kata" -}}
{{- end -}}
{{- if hasKey $seen $mode -}}{{- fail "portal.deploymentModes must not contain duplicates" -}}{{- end -}}
{{- $_ := set $seen $mode true -}}
{{- end -}}
{{- if not (hasKey $seen "vm") -}}{{- fail "portal.deploymentModes must include default vm" -}}{{- end -}}
{{- range $owner, $intake := include "openshell-rhdh.namedIntakes" . | fromJson -}}
{{- if and (eq $intake.intake "portal") (not (hasKey $seen $intake.mode)) -}}
{{- $modes = append $modes $intake.mode -}}
{{- $_ := set $seen $intake.mode true -}}
{{- end -}}
{{- end -}}
{{- toJson $modes -}}
{{- end -}}

{{/* Owner approvals can be rendered from values or read from a cluster Secret. */}}
{{- define "openshell-rhdh.containerSitesConfigured" -}}
{{- if and .Values.portal.containerSites .Values.portal.containerSitesSecretName -}}
{{- fail "set only one of portal.containerSites and portal.containerSitesSecretName" -}}
{{- end -}}
{{- if or .Values.portal.containerSites .Values.portal.containerSitesSecretName .Values.containerDefaults -}}true{{- else -}}false{{- end -}}
{{- end -}}

{{- define "openshell-rhdh.containerSitesEnv" -}}
- name: SAW_CONTAINER_SITES
  {{- if .Values.portal.containerSitesSecretName }}
  valueFrom:
    secretKeyRef:
      name: {{ .Values.portal.containerSitesSecretName | quote }}
      key: container-sites.json
  {{- else }}
  value: {{ .Values.portal.containerSites | default dict | toJson | quote }}
  {{- end }}
{{- /* Shared site for every owner without their own entry (saw-users'
containerDefaults, from overrides/saw-container.yaml). Subjects come
from the owner directory; unset chart revisions follow the pattern branch. */}}
- name: SAW_CONTAINER_DEFAULTS
  value: {{ .Values.containerDefaults | default dict | toJson | quote }}
- name: SAW_TARGET_REVISION
  value: {{ .Values.global.targetRevision | default "" | quote }}
- name: SAW_PINNED_WORKSPACES
  value: {{ keys (.Values.sawUsers.workspaceRevisions | default dict) | sortAlpha | toJson | quote }}
{{- end -}}

{{/* Generated forms have vm as their safe default; project the administrator's
allowlist into both forms without enabling privileged form parameters. */}}
{{- define "openshell-rhdh.createTemplate" -}}
{{- $root := .root -}}
{{- $template := $root.Files.Get .path | fromYaml -}}
{{- $step := last $template.spec.parameters -}}
{{- $modes := include "openshell-rhdh.deploymentModes" $root | fromJsonArray -}}
{{- /* The form can advertise a site-wide union, never an owner authorization.
The server still verifies the authenticated owner's exact profile approval. */ -}}
{{- $approved := dict "container" (dict) "kata" (dict) -}}
{{- if $root.Values.portal.containerSitesSecretName -}}
{{- /* Secret contents are runtime-only. The pipeline performs owner-specific
      checks; the form can show the enabled site modes and catalog profiles. */ -}}
{{- range $mode := list "container" "kata" -}}
{{- if has $mode $modes -}}
{{- range $id := $step.properties.profile.enum -}}
{{- $_ := set (index $approved $mode) $id true -}}
{{- end -}}
{{- end -}}
{{- end -}}
{{- else -}}
{{- range $site := $root.Values.portal.containerSites | default dict -}}
{{- if and (kindIs "map" $site) (regexMatch "^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$" (toString ($site.subject | default ""))) -}}
{{- $mode := "container" -}}
{{- if hasKey $site "kataRuntimeClass" -}}
{{- $class := $site.kataRuntimeClass -}}
{{- if not (and (kindIs "map" $class) (eq (len $class) 3) (regexMatch "^[a-z0-9]([-a-z0-9]{0,61}[a-z0-9])?$" (toString ($class.name | default ""))) (regexMatch "^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$" (toString ($class.uid | default ""))) (regexMatch "^[0-9a-f]{64}$" (toString ($class.sha256 | default "")))) -}}
{{- fail "Kata site requires a reviewed RuntimeClass name, UID and placement digest" -}}{{- end -}}
{{- $mode = "kata" -}}
{{- end -}}
{{- $enrollment := $site.automaticEnrollment | default dict -}}
{{- if eq (toString ($enrollment.autoApprove | default false)) "true" -}}
{{- range $id := $step.properties.profile.enum -}}
{{- $_ := set (index $approved $mode) $id true -}}
{{- end -}}
{{- else -}}
{{- range $id, $digest := $enrollment.approvedProfiles | default dict -}}
{{- if regexMatch "^[0-9a-f]{64}$" (toString $digest) -}}{{- $_ := set (index $approved $mode) $id true -}}{{- end -}}
{{- end -}}
{{- end -}}
{{- end -}}
{{- end -}}
{{- end -}}
{{- with $root.Values.containerDefaults -}}
{{- /* The shared site serves every owner: autoApprove offers each catalog
profile, otherwise its approvedProfiles. */ -}}
{{- $a := .automaticEnrollment | default dict -}}
{{- if has "container" $modes -}}
{{- range $id := $step.properties.profile.enum -}}
{{- if or (eq (toString ($a.autoApprove | default false)) "true") (hasKey ($a.approvedProfiles | default dict) $id) -}}
{{- $_ := set (index $approved "container") $id true -}}
{{- end -}}
{{- end -}}
{{- end -}}
{{- end -}}
{{- range $owner, $intake := include "openshell-rhdh.namedIntakes" $root | fromJson -}}
{{- if eq $intake.intake "portal" -}}
{{- $_ := set (index $approved $intake.mode) $intake.profile true -}}
{{- end -}}
{{- end -}}
{{- $profilesByMode := dict -}}
{{- range $mode := list "container" "kata" -}}
{{- $ids := list -}}{{- $names := list -}}
{{- range $i, $id := $step.properties.profile.enum -}}
{{- if hasKey (index $approved $mode) $id -}}
{{- $ids = append $ids $id -}}{{- $names = append $names (index $step.properties.profile.enumNames $i) -}}
{{- end -}}
{{- end -}}
{{- if not $ids -}}{{- $modes = without $modes $mode -}}{{- end -}}
{{- $_ := set $profilesByMode $mode (dict "enum" $ids "enumNames" $names) -}}
{{- end -}}
{{- $_ := set $step.properties.deploymentMode "enum" $modes -}}
{{- $labels := dict "vm" "Virtual machine" "container" "Container" "kata" "Kata" -}}
{{- $names := list -}}
{{- range $mode := $modes -}}{{- $names = append $names (index $labels $mode) -}}{{- end -}}
{{- $_ := set $step.properties.deploymentMode "enumNames" $names -}}
{{- /* Put the profile enum in each deployment branch rather than merging a
restricted enum with the broad generated field. Keep the generated profile
dependency and its credential fields shared by all deployment branches. */ -}}
{{- $profileField := deepCopy $step.properties.profile -}}
{{- $vmIDs := list -}}{{- $vmNames := list -}}
{{- range $i, $id := $profileField.enum -}}
{{- $vmIDs = append $vmIDs $id -}}{{- $vmNames = append $vmNames (index $profileField.enumNames $i) -}}
{{- end -}}
{{- $branches := list -}}
{{- range $mode := $modes -}}
{{- $field := deepCopy $profileField -}}
{{- if hasKey $profilesByMode $mode -}}
{{- $choices := index $profilesByMode $mode -}}
{{- $_ := set $field "enum" $choices.enum -}}{{- $_ := set $field "enumNames" $choices.enumNames -}}
{{- $_ := set $field "default" (first $choices.enum) -}}
{{- $_ := set $field "description" "Profiles configured for this deployment. Your administrator must also approve the selected profile for your account." -}}
{{- else -}}
{{- $_ := set $field "enum" $vmIDs -}}{{- $_ := set $field "enumNames" $vmNames -}}
{{- end -}}
{{- $branches = append $branches (dict "properties" (dict "deploymentMode" (dict "enum" (list $mode)) "profile" $field)) -}}
{{- end -}}
{{- $_ := unset $step.properties "profile" -}}
{{- $_ := set $step.dependencies "deploymentMode" (dict "oneOf" $branches) -}}
{{- include "openshell-rhdh.namedVersionStep" (dict "root" $root "template" $template) -}}
{{- include "openshell-rhdh.readinessTemplate" (dict "root" $root "template" $template) -}}
{{- end -}}
{{- define "openshell-rhdh.namedIntakes" -}}
{{- $intakes := dict -}}
{{- if .Values.upstreamWorkspaces.enabled -}}
{{- $site := .Values.upstreamWorkspaces.site -}}
{{- range $name, $owner := .Values.upstreamWorkspaces.owners -}}
{{- $profile := (index ($site.profiles | default dict) $owner.profile) | default dict -}}
{{- $_ := set $intakes $name (dict "intake" $owner.intake "mode" $owner.mode "profile" $owner.profile
      "issuer" (dig "oidc" "issuer" "" $site) "customInferenceURL" ($profile.customInferenceURL | default "")
      "acceptNew" $.Values.upstreamWorkspaces.portalAcceptNew) -}}
{{- end -}}
{{- end -}}
{{- $intakes | toJson -}}
{{- end -}}

{{- define "openshell-rhdh.namedPortalConfigured" -}}
{{- $configured := false -}}
{{- range $owner, $intake := include "openshell-rhdh.namedIntakes" . | fromJson -}}
{{- if eq $intake.intake "portal" -}}{{- $configured = true -}}{{- end -}}
{{- end -}}
{{- $configured -}}
{{- end -}}

{{- define "openshell-rhdh.namedVersionStep" -}}
{{- if eq (include "openshell-rhdh.namedPortalConfigured" .root) "true" -}}
{{- $template := .template -}}
{{- $name := $template.metadata.name -}}
{{- $query := "workspace?reference=1" -}}
{{- if eq $name "create-saw-workspace-for-user" -}}
{{- $query = printf "%s&user=${{ parameters.forUser }}" $query -}}
{{- else if hasPrefix "delete-saw-workspace" $name -}}
{{- $query = printf "%s&workspace=${{ parameters.workspace }}" $query -}}
{{- if eq $name "delete-saw-workspace-for-user" -}}
{{- $query = printf "%s&retirement=1" $query -}}
{{- end -}}
{{- end -}}
{{- $step := dict "id" "workspace-version" "name" "Verify the current workspace"
    "action" "http:backstage:request" "input" (dict "method" "GET"
    "path" (printf "/proxy/saw-status/%s" $query) "timeout" 90000
    "headers" (dict "X-Saw-Token" "${{ secrets.backstageToken }}")) -}}
{{- $_ := set $template.spec "steps" (prepend $template.spec.steps $step) -}}
{{- range $step := $template.spec.steps -}}
{{- if and (eq $name "set-saw-workspace-state") (eq $step.id "current") -}}
{{- $_ := set $step "name" "Read current workspace state" -}}
{{- end -}}
{{- if eq $step.id "request" -}}
{{- $_ := set $step.input.body.stringData "workspaceVersion" "${{ steps['workspace-version'].output.body.workspaceVersion }}" -}}
{{- end -}}
{{- end -}}
{{- if eq $name "set-saw-workspace-state" -}}
{{- $_ := set $template.metadata "title" "Stop, start or restart my workspace" -}}
{{- $operation := (first $template.spec.parameters).properties.operation -}}
{{- $_ := set $operation "enum" (list "stop" "start" "restart") -}}
{{- $_ := set $operation "description" "Restart is available for workspaces using upstream OpenShell." -}}
{{- end -}}
{{- end -}}
{{- end -}}

{{- define "openshell-rhdh.portalScriptsChecksum" -}}
{{- $files := list "portal.py" "named_workspace.py" "workspace.py" "preflight.py" "profile-catalog.json" -}}
{{- $hashes := list -}}
{{- range $name := $files -}}
{{- $hashes = append $hashes ($.Files.Get (printf "files/%s" $name) | sha256sum) -}}
{{- end -}}
{{- join "" $hashes | sha256sum | trunc 16 -}}
{{- end -}}
