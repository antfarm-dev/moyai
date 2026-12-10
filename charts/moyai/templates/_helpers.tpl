{{- define "moyai.name" -}}
{{- printf "%s-moyai" .Release.Name | trunc 50 | trimSuffix "-" -}}
{{- end -}}
{{- define "moyai.image" -}}
{{- printf "%s@%s" .Values.image.repository (required "image.digest must pin a Moyai release containing this chart's runtime" .Values.image.digest) -}}
{{- end -}}
{{- define "moyai.path" -}}
{{- trimSuffix "/" ((urlParse .Values.publicUrl).path) -}}
{{- end -}}
{{- define "moyai.account" -}}
{{- default (include "moyai.name" .) .Values.serviceAccount.name -}}
{{- end -}}
{{- define "moyai.env" -}}
envFrom:
  - secretRef: {name: {{ .Values.runtimeSecret | quote }}}
  - configMapRef: {name: {{ include "moyai.name" . }}-config}
env:
  {{- if .Values.objectStorageSecret }}
  - name: OBJECT_STORAGE_ACCESS_KEY_ID
    valueFrom:
      secretKeyRef: {name: {{ .Values.objectStorageSecret | quote }}, key: accessKey}
  - name: OBJECT_STORAGE_SECRET_ACCESS_KEY
    valueFrom:
      secretKeyRef: {name: {{ .Values.objectStorageSecret | quote }}, key: secretKey}
  {{- end }}
  - name: MOYAI_DATABASE_URL
    valueFrom:
      secretKeyRef: {name: {{ .Values.databaseSecret | quote }}, key: {{ .Values.databaseSecretKey | quote }}}
{{- end -}}
{{- define "moyai.mounts" -}}
volumeMounts:
  - {name: state, mountPath: /data}
  - {name: ingress, mountPath: /data/ingress}
  {{- if .Values.databaseCASecret }}
  - {name: database-ca, mountPath: /run/moyai-postgres-ca, readOnly: true}
  {{- end }}
  {{- if .Values.kubernetesSandbox.enabled }}
  - {name: kubernetes-api, mountPath: /var/run/secrets/moyai-kubernetes, readOnly: true}
  {{- end }}
{{- end -}}
{{- define "moyai.security" -}}
securityContext:
  allowPrivilegeEscalation: false
  capabilities: {drop: [ALL]}
{{- end -}}
{{- define "moyai.sandboxNamespace" -}}
{{- default (printf "%s-sandboxes" (include "moyai.name" .)) .Values.kubernetesSandbox.namespace -}}
{{- end -}}

{{- define "moyai.substrateMounts" -}}
{{- if .Values.substrateSandbox.enabled }}
- {name: substrate-token, mountPath: /run/moyai-substrate/token, readOnly: true}
- {name: substrate-ca, mountPath: /run/moyai-substrate/ca, readOnly: true}
- {name: substrate-router-identity, mountPath: /run/moyai-substrate/router, readOnly: true}
- {name: substrate-signing, mountPath: /run/moyai-substrate/signing, readOnly: true}
{{- end }}
{{- end -}}
