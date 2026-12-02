{{/* Chart name */}}
{{- define "otflens.name" -}}
{{- default .Chart.Name .Values.nameOverride | trunc 63 | trimSuffix "-" -}}
{{- end -}}

{{/* Fully qualified app name */}}
{{- define "otflens.fullname" -}}
{{- if .Values.fullnameOverride -}}
{{- .Values.fullnameOverride | trunc 63 | trimSuffix "-" -}}
{{- else -}}
{{- $name := default .Chart.Name .Values.nameOverride -}}
{{- if contains $name .Release.Name -}}
{{- .Release.Name | trunc 63 | trimSuffix "-" -}}
{{- else -}}
{{- printf "%s-%s" .Release.Name $name | trunc 63 | trimSuffix "-" -}}
{{- end -}}
{{- end -}}
{{- end -}}

{{- define "otflens.chart" -}}
{{- printf "%s-%s" .Chart.Name .Chart.Version | replace "+" "_" | trunc 63 | trimSuffix "-" -}}
{{- end -}}

{{/* Common labels (no component) */}}
{{- define "otflens.labels" -}}
helm.sh/chart: {{ include "otflens.chart" . }}
app.kubernetes.io/name: {{ include "otflens.name" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
app.kubernetes.io/part-of: otflens
{{- end -}}

{{/* Selector labels; usage: include "otflens.selectorLabels" (dict "root" . "component" "backend") */}}
{{- define "otflens.selectorLabels" -}}
app.kubernetes.io/name: {{ include "otflens.name" .root }}
app.kubernetes.io/instance: {{ .root.Release.Name }}
app.kubernetes.io/component: {{ .component }}
{{- end -}}

{{- define "otflens.serviceAccountName" -}}
{{- if .Values.serviceAccount.create -}}
{{- default (include "otflens.fullname" .) .Values.serviceAccount.name -}}
{{- else -}}
{{- default "default" .Values.serviceAccount.name -}}
{{- end -}}
{{- end -}}

{{/* Name of the Secret holding application secrets */}}
{{- define "otflens.appSecretName" -}}
{{- if .Values.existingSecret -}}
{{- .Values.existingSecret -}}
{{- else if .Values.secret.create -}}
{{- printf "%s-secrets" (include "otflens.fullname" .) -}}
{{- else -}}
{{- fail "Set existingSecret (recommended) or secret.create=true with secret.values (dev/test only)." -}}
{{- end -}}
{{- end -}}

{{- define "otflens.backendImage" -}}
{{- printf "%s:%s" .Values.backend.image.repository (default .Chart.AppVersion .Values.backend.image.tag) -}}
{{- end -}}

{{- define "otflens.workerImage" -}}
{{- $repo := default .Values.backend.image.repository .Values.worker.image.repository -}}
{{- $tag := default (default .Chart.AppVersion .Values.backend.image.tag) .Values.worker.image.tag -}}
{{- printf "%s:%s" $repo $tag -}}
{{- end -}}

{{- define "otflens.frontendImage" -}}
{{- printf "%s:%s" .Values.frontend.image.repository (default .Chart.AppVersion .Values.frontend.image.tag) -}}
{{- end -}}

{{/* Env vars sourced from Secrets. Shared by backend, worker and migration job. */}}
{{- define "otflens.secretEnv" -}}
{{- $app := include "otflens.appSecretName" . -}}
- name: OTFLENS_SECRET_KEY
  valueFrom:
    secretKeyRef:
      name: {{ $app }}
      key: {{ .Values.secretKeys.secretKey }}
- name: OTFLENS_BOOTSTRAP_ADMIN_PASSWORD
  valueFrom:
    secretKeyRef:
      name: {{ $app }}
      key: {{ .Values.secretKeys.bootstrapAdminPassword }}
- name: OTFLENS_DATABASE_URL
  valueFrom:
    secretKeyRef:
      name: {{ default $app .Values.externalDatabase.existingSecret }}
      key: {{ default .Values.secretKeys.databaseUrl .Values.externalDatabase.existingSecretKey }}
- name: OTFLENS_REDIS_URL
  valueFrom:
    secretKeyRef:
      name: {{ default $app .Values.externalRedis.existingSecret }}
      key: {{ default .Values.secretKeys.redisUrl .Values.externalRedis.existingSecretKey }}
- name: OTFLENS_CELERY_BROKER_URL
  valueFrom:
    secretKeyRef:
      name: {{ default $app .Values.externalRedis.existingSecret }}
      key: {{ default .Values.secretKeys.celeryBrokerUrl .Values.externalRedis.brokerSecretKey }}
{{- if and .Values.config.oidc.enabled .Values.config.oidc.existingSecret }}
- name: OTFLENS_OIDC_CLIENT_SECRET
  valueFrom:
    secretKeyRef:
      name: {{ .Values.config.oidc.existingSecret }}
      key: {{ .Values.config.oidc.existingSecretKey }}
{{- end }}
{{- end -}}
