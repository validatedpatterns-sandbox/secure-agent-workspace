{{- /* CEL requires one value type per map literal. Use dyn for the mixed
JSON types emitted by the same Application renderer. */ -}}
{{- define "saw-users.portalApplicationCEL" -}}
{{- if kindIs "map" . -}}
{{- $entries := list -}}
{{- range $key, $value := . -}}
{{- $entries = append $entries (printf "%s:dyn(%s)" ($key | toJson) (include "saw-users.portalApplicationCEL" $value)) -}}
{{- end -}}
{{- printf "{%s}" (join "," $entries) -}}
{{- else if kindIs "slice" . -}}
{{- $entries := list -}}
{{- range . -}}
{{- $entries = append $entries (printf "dyn(%s)" (include "saw-users.portalApplicationCEL" .)) -}}
{{- end -}}
{{- printf "[%s]" (join "," $entries) -}}
{{- else -}}
{{- toJson . -}}
{{- end -}}
{{- end -}}

{{- define "saw-users.upstreamPortalApplications" -}}
{{- $argo := include "saw-users.argoNamespace" .root -}}
{{- $portal := .root.Values.upstreamWorkspaces.portalNamespace -}}
{{- $policy := "saw-portal-approved-applications" -}}
{{- $specs := .specs }}
---
apiVersion: admissionregistration.k8s.io/v1
kind: ValidatingAdmissionPolicy
metadata:
  name: {{ $policy }}
  annotations: {argocd.argoproj.io/sync-wave: "-12"}
spec:
  failurePolicy: Fail
  matchConstraints:
    resourceRules:
      - {apiGroups: [argoproj.io], apiVersions: [v1alpha1], resources: [applications], operations: [CREATE, UPDATE]}
  matchConditions:
    - name: named-application
      expression: >-
        request.userInfo.username == {{ printf "system:serviceaccount:%s:saw-named-workspaces" $portal | toJson }}
  validations:
    - expression: >-
        request.namespace == {{ $argo | toJson }} &&
        object.metadata.name in {{ keys $specs | sortAlpha | toJson }}
      message: The portal may write only site-approved Applications.
    {{- range $name, $spec := $specs }}
    - expression: >-
        object.metadata.name != {{ $name | toJson }} || dyn(object.spec) == {{ include "saw-users.portalApplicationCEL" $spec }}
      message: The portal Application spec must match the site-approved chart contract.
    {{- end }}
    - expression: >-
        (!has(object.operation) || (oldObject != null && has(oldObject.operation) && object.operation == oldObject.operation)) &&
        (!has(object.metadata.ownerReferences) || size(object.metadata.ownerReferences) == 0) &&
        has(object.metadata.finalizers) && object.metadata.finalizers == ['resources-finalizer.argocd.argoproj.io']
      message: The portal cannot initiate manual sync or redirect Application ownership.
---
apiVersion: admissionregistration.k8s.io/v1
kind: ValidatingAdmissionPolicyBinding
metadata:
  name: {{ $policy }}
  annotations: {argocd.argoproj.io/sync-wave: "-11"}
spec:
  policyName: {{ $policy }}
  validationActions: [Deny]
{{- if $specs }}
---
apiVersion: rbac.authorization.k8s.io/v1
kind: Role
metadata:
  name: {{ $policy }}
  namespace: {{ $argo }}
  annotations: {argocd.argoproj.io/sync-wave: "-10"}
rules:
  - {apiGroups: [argoproj.io], resources: [applications], verbs: [create]}
  - {apiGroups: [argoproj.io], resources: [applications], resourceNames: {{ keys $specs | sortAlpha | toJson }}, verbs: [get, update]}
---
apiVersion: rbac.authorization.k8s.io/v1
kind: RoleBinding
metadata:
  name: {{ $policy }}
  namespace: {{ $argo }}
  annotations: {argocd.argoproj.io/sync-wave: "-10"}
roleRef: {apiGroup: rbac.authorization.k8s.io, kind: Role, name: {{ $policy }}}
subjects: [{kind: ServiceAccount, name: saw-named-workspaces, namespace: {{ $portal }}}]
{{- end }}
{{- end }}
