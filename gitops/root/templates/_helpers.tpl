{{/* Checks of the values that decide what is deployed; each failure names the key and never prints a stack value. */}}

{{- define "root.checks" -}}
{{- if not (has .Values.envType (list "dev" "prod")) -}}
{{- fail "envType must be dev or prod" -}}
{{- end -}}
{{- range $name := list "repoUrl" "clusterName" "vpcId" -}}
{{- if not (get $.Values $name) -}}
{{- fail (printf "%s is required (a deploy-time parameter of the root application)" $name) -}}
{{- end -}}
{{- end -}}
{{- if not (regexMatch "^sha256:[0-9a-f]{64}$" (toString .Values.release.imageDigest)) -}}
{{- fail "release.imageDigest must be a sha256 digest (sha256: and 64 lower-case hex digits)" -}}
{{- end -}}
{{- if not (regexMatch "^[0-9a-f]{40}$" (toString .Values.release.chartRevision)) -}}
{{- fail "release.chartRevision must be a full commit identifier (40 lower-case hex digits)" -}}
{{- end -}}
{{- if not (regexMatch "^[0-9]+\\.[0-9]+\\.[0-9]+$" (toString .Values.release.controllerVersion)) -}}
{{- fail "release.controllerVersion must be one exact version such as 3.6.0, not a range, a tag or empty" -}}
{{- end -}}
{{- end -}}

{{/* Fills the dict $out (first item) with the leaves of a nested map under dotted names. */}}
{{- define "root.flatten" -}}
{{- $out := index . 0 -}}
{{- $prefix := index . 1 -}}
{{- range $key, $value := index . 2 -}}
{{- $name := ternary $key (printf "%s.%s" $prefix $key) (eq $prefix "") -}}
{{- if kindIs "map" $value -}}
{{- $_ := include "root.flatten" (list $out $name $value) -}}
{{- else -}}
{{- $_ := set $out $name $value -}}
{{- end -}}
{{- end -}}
{{- end -}}

{{/* The stack values as one dict of dotted names; a missing required value or an unknown one stops the render. */}}
{{- define "root.stack" -}}
{{- $flat := dict -}}
{{- $_ := include "root.flatten" (list $flat "" .Values.stack) -}}
{{- $required := list "image.repository" "app.alertsTopicArn" "app.appSecretArn" "app.masterSecretArn" "app.dbHost" "app.dbInstanceHost" "app.dbName" "app.allowedOrigin" "cursor.secretArn" "ingress.certificateArn" "ingress.securityGroupId" "auth.userPoolId" "auth.appClientId" "ingest.queueUrl" "ingest.bucketName" -}}
{{- $optional := list "ingress.wafAclArn" "ingress.accessLogs.bucket" -}}
{{- range $name := $required -}}
{{- if not (get $flat $name) -}}
{{- fail (printf "stack.%s is required (a deploy-time parameter of the root application)" $name) -}}
{{- end -}}
{{- end -}}
{{- range $name, $value := $flat -}}
{{- if not (or (has $name $required) (has $name $optional)) -}}
{{- fail (printf "stack.%s is not a known stack value" $name) -}}
{{- end -}}
{{- end -}}
{{- $flat | toJson -}}
{{- end -}}

{{/* Differences that Argo CD must not fight: HPA replicas, the controller webhook CA bundle and its TLS secret. */}}
{{- define "root.ignoreDifferences" -}}
- group: apps
  kind: Deployment
  jsonPointers:
    - /spec/replicas
- group: admissionregistration.k8s.io
  kind: MutatingWebhookConfiguration
  jqPathExpressions:
    - .webhooks[]?.clientConfig.caBundle
- group: admissionregistration.k8s.io
  kind: ValidatingWebhookConfiguration
  jqPathExpressions:
    - .webhooks[]?.clientConfig.caBundle
- kind: Secret
  name: aws-load-balancer-tls
  jsonPointers:
    - /data
{{- end -}}

{{/* Automated sync with prune and self-heal, three retries with backoff. */}}
{{- define "root.syncPolicy" -}}
automated:
  prune: true
  selfHeal: true
retry:
  limit: 3
  backoff:
    duration: 10s
    factor: 2
    maxDuration: 3m
{{- end -}}
