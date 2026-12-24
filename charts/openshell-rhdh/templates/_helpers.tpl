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
{{- toJson $modes -}}
{{- end -}}

{{/* Generated forms have vm as their safe default; project the administrator's
allowlist into both forms without enabling privileged form parameters. */}}
{{- define "openshell-rhdh.createTemplate" -}}
{{- $root := .root -}}
{{- $template := $root.Files.Get .path | fromYaml -}}
{{- $step := last $template.spec.parameters -}}
{{- $modes := include "openshell-rhdh.deploymentModes" $root | fromJsonArray -}}
{{- $approved := (.root.Values.openshellWorkspace | default dict).profiles | default dict -}}
{{- $profilesByMode := dict -}}
{{- range $mode := list "container" "kata" -}}
{{- $ids := list -}}{{- $names := list -}}
{{- range $i, $id := $step.properties.profile.enum -}}
{{- if and (include "openshell-rhdh.directWorkspaces" $root) (hasKey $approved $id) -}}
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
{{- $_ := set $field "description" "Profiles configured for this deployment." -}}
{{- else -}}
{{- $_ := set $field "enum" $vmIDs -}}{{- $_ := set $field "enumNames" $vmNames -}}
{{- end -}}
{{- $branches = append $branches (dict "properties" (dict "deploymentMode" (dict "enum" (list $mode)) "profile" $field)) -}}
{{- end -}}
{{- $_ := unset $step.properties "profile" -}}
{{- $_ := set $step.dependencies "deploymentMode" (dict "oneOf" $branches) -}}
{{- include "openshell-rhdh.workspaceVersionStep" (dict "root" $root "template" $template) -}}
{{- include "openshell-rhdh.readinessTemplate" (dict "root" $root "template" $template) -}}
{{- end -}}
{{- define "openshell-rhdh.directWorkspaces" -}}
{{- if and (dig "profiles" dict (.Values.openshellWorkspace | default dict))
           (or (has "container" .Values.portal.deploymentModes) (has "kata" .Values.portal.deploymentModes)) -}}
true
{{- end -}}
{{- end -}}

{{- define "openshell-rhdh.confidentialWorkspaces" -}}
{{- $site := .Values.openshellWorkspace | default dict -}}
{{- $enabled := false -}}
{{- if kindIs "map" $site.confidential -}}
{{- range $site.confidential.registrations -}}
{{- if eq .intake "portal" -}}
{{- include "saw-users.requireAROConfidentialEnrollment" $ -}}
{{- $enabled = true -}}
{{- end -}}
{{- end -}}
{{- end -}}
{{- if and (include "openshell-rhdh.directWorkspaces" .) (has "kata" .Values.portal.deploymentModes)
      (dig "confidential" "enabled" false .Values.global) (eq (dig "confidential" "hardware" "" .Values.global) "azure-peerpods")
      $enabled -}}true
{{- end -}}
{{- end -}}

{{- define "openshell-rhdh.workspaceVersionStep" -}}
{{- if include "openshell-rhdh.directWorkspaces" .root -}}
{{- $template := .template -}}
{{- $name := $template.metadata.name -}}
{{- $versionStep := "workspace-version" -}}
{{- if eq $name "set-saw-workspace-state" -}}
{{- $versionStep = "current" -}}
{{- else -}}
{{- $query := "workspace?reference=1" -}}
{{- if eq $name "create-saw-workspace-for-user" -}}
{{- $query = printf "%s&user=${{ parameters.forUser }}" $query -}}
{{- else if hasPrefix "delete-saw-workspace" $name -}}
{{- $query = printf "%s&workspace=${{ parameters.workspace }}" $query -}}
{{- if eq $name "delete-saw-workspace-for-user" -}}
{{- $query = printf "%s&retirement=1" $query -}}
{{- end -}}
{{- end -}}
{{- $step := dict "id" $versionStep "name" "Verify the current workspace"
    "action" "http:backstage:request" "input" (dict "method" "GET"
    "path" (printf "/proxy/saw-status/%s" $query) "timeout" 90000
    "headers" (dict "X-Saw-Token" "${{ secrets.backstageToken }}")) -}}
{{- $_ := set $template.spec "steps" (prepend $template.spec.steps $step) -}}
{{- end -}}
{{- range $step := $template.spec.steps -}}
{{- if and (eq $name "set-saw-workspace-state") (eq $step.id "current") -}}
{{- $_ := set $step "name" "Read current workspace state" -}}
{{- end -}}
{{- if eq $step.id "request" -}}
{{- $_ := set $step.input.body.stringData "workspaceVersion" (printf "${{ steps['%s'].output.body.workspaceVersion }}" $versionStep) -}}
{{- end -}}
{{- end -}}
{{- end -}}
{{- end -}}

{{- define "openshell-rhdh.portalScriptsChecksum" -}}
{{- $files := list "portal.py" "openshell_workspace.py" "workspace.py" "profile-catalog.json" -}}
{{- $hashes := list -}}
{{- range $name := $files -}}
{{- $hashes = append $hashes ($.Files.Get (printf "files/%s" $name) | sha256sum) -}}
{{- end -}}
{{- join "" $hashes | sha256sum | trunc 16 -}}
{{- end -}}
