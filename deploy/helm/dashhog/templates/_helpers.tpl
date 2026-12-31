{{- define "dashhog.name" -}}
{{- $name := printf "%s-dashhog" .Release.Name -}}
{{- if or (gt (len $name) 50) (regexMatch "^[0-9]" $name) -}}
{{- printf "dashhog-%s-%s" (.Release.Name | trunc 32 | trimSuffix "-") (.Release.Name | sha256sum | trunc 8) -}}
{{- else -}}
{{- $name -}}
{{- end -}}
{{- end -}}

{{- define "dashhog.secret" -}}
{{- default (printf "%s-secrets" (include "dashhog.name" .)) .Values.existingSecret -}}
{{- end -}}

{{- define "dashhog.labels" -}}
app.kubernetes.io/name: dashhog
app.kubernetes.io/instance: {{ .Release.Name | quote }}
{{- end -}}

{{- define "dashhog.pod" -}}
automountServiceAccountToken: false
enableServiceLinks: false
{{- with .Values.imagePullSecrets }}
imagePullSecrets:
  {{- toYaml . | nindent 2 }}
{{- end }}
{{- end -}}

{{- define "dashhog.restricted" -}}
allowPrivilegeEscalation: false
capabilities:
  drop: ["ALL"]
{{- end -}}
