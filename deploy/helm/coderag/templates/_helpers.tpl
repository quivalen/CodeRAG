{{/*
Expand the name of the chart.
*/}}
{{- define "coderag.name" -}}
{{- default .Chart.Name .Values.nameOverride | trunc 63 | trimSuffix "-" -}}
{{- end -}}

{{/*
Create a default fully qualified app name (truncated to 63 chars for DNS).
*/}}
{{- define "coderag.fullname" -}}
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

{{/*
Chart name and version, as used in the helm.sh/chart label.
*/}}
{{- define "coderag.chart" -}}
{{- printf "%s-%s" .Chart.Name .Chart.Version | replace "+" "_" | trunc 63 | trimSuffix "-" -}}
{{- end -}}

{{/*
Common labels.
*/}}
{{- define "coderag.labels" -}}
helm.sh/chart: {{ include "coderag.chart" . }}
{{ include "coderag.selectorLabels" . }}
{{- if .Chart.AppVersion }}
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
{{- end }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
app.kubernetes.io/part-of: coderag
{{- end -}}

{{/*
Selector labels (stable across upgrades — never add version here).
*/}}
{{- define "coderag.selectorLabels" -}}
app.kubernetes.io/name: {{ include "coderag.name" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end -}}

{{/*
ServiceAccount name to use.
*/}}
{{- define "coderag.serviceAccountName" -}}
{{- if .Values.serviceAccount.create -}}
{{- default (include "coderag.fullname" .) .Values.serviceAccount.name -}}
{{- else -}}
{{- default "default" .Values.serviceAccount.name -}}
{{- end -}}
{{- end -}}

{{/*
Resolved image tag. No versioned images are published, so default to the
rolling `beta` channel.
*/}}
{{- define "coderag.imageTag" -}}
{{- .Values.image.tag | default "beta" -}}
{{- end -}}

{{- define "coderag.serverImage" -}}
{{- printf "%s:%s" .Values.image.repository (include "coderag.imageTag" .) -}}
{{- end -}}

{{- define "coderag.uiImage" -}}
{{- printf "%s:%s%s" .Values.image.repository (include "coderag.imageTag" .) .Values.image.uiSuffix -}}
{{- end -}}

{{/*
Name of the Secret holding API keys (existing or chart-managed).
*/}}
{{- define "coderag.secretName" -}}
{{- if .Values.secrets.existingSecret -}}
{{- .Values.secrets.existingSecret -}}
{{- else -}}
{{- printf "%s-secrets" (include "coderag.fullname" .) -}}
{{- end -}}
{{- end -}}

{{/*
Service name / in-cluster base URL for the HTTP API (used by the index jobs).
*/}}
{{- define "coderag.serverServiceName" -}}
{{- printf "%s-server" (include "coderag.fullname" .) -}}
{{- end -}}

{{- define "coderag.serverUrl" -}}
{{- printf "http://%s:%v" (include "coderag.serverServiceName" .) .Values.server.service.port -}}
{{- end -}}

{{/*
Name of the PVC holding the SERVER's index — the chart-managed claim, or the
existingClaim the operator supplied. Used by the server pod and by the UI when
ui.useServerIndex shares that same volume.
*/}}
{{- define "coderag.serverDataClaimName" -}}
{{- if .Values.persistence.existingClaim -}}
{{- .Values.persistence.existingClaim -}}
{{- else -}}
{{- printf "%s-server-data" (include "coderag.fullname" .) -}}
{{- end -}}
{{- end -}}

{{/*
envFrom block shared by the server and UI containers: non-secret config plus the
optional API-key Secret.
*/}}
{{- define "coderag.envFrom" -}}
- configMapRef:
    name: {{ include "coderag.fullname" . }}-config
- secretRef:
    name: {{ include "coderag.secretName" . }}
    optional: true
{{- end -}}

{{/*
PersistentVolumeClaim spec body. Call with (dict "p" <persistence-values>).
Storage class resolution (Bitnami convention):
  ""        -> omit storageClassName  -> use the cluster's default StorageClass
  "-"       -> storageClassName: ""    -> static binding, no dynamic provisioning
  "<name>"  -> storageClassName: <name>
Plus optional volumeName (bind a specific PV) and selector (match a PV by labels) —
the common ways to use pre-provisioned storage (NFS, local/hostPath, Longhorn, …).
*/}}
{{- define "coderag.pvcSpec" -}}
{{- $p := .p -}}
accessModes:
  {{- toYaml $p.accessModes | nindent 2 }}
resources:
  requests:
    storage: {{ $p.size | quote }}
{{- if $p.storageClass }}
{{- if eq "-" $p.storageClass }}
storageClassName: ""
{{- else }}
storageClassName: {{ $p.storageClass | quote }}
{{- end }}
{{- end }}
{{- with $p.volumeName }}
volumeName: {{ . | quote }}
{{- end }}
{{- with $p.selector }}
selector:
  {{- toYaml . | nindent 2 }}
{{- end }}
{{- end -}}

{{/*
git clone/sync container spec. Call with a dict: (dict "ctx" . "name" "git-clone" "mode" "clone").
mode = "clone" (init container) | "sync" (sidecar loop).
*/}}
{{- define "coderag.gitContainer" -}}
{{- $ctx := .ctx -}}
{{- $ws := $ctx.Values.workspace -}}
- name: {{ .name }}
  image: {{ $ws.git.image | quote }}
  imagePullPolicy: {{ $ctx.Values.image.pullPolicy }}
  securityContext:
    {{- toYaml $ctx.Values.securityContext | nindent 4 }}
  resources:
    {{- toYaml $ws.git.resources | nindent 4 }}
  env:
    - name: HOME
      value: /tmp
    # Restrict git to safe transports and never prompt for credentials interactively
    # (a missing/incorrect credential should fail fast, not hang the pod).
    - name: GIT_ALLOW_PROTOCOL
      value: "https:git"
    - name: GIT_TERMINAL_PROMPT
      value: "0"
    - name: GIT_REPO
      value: {{ $ws.git.repository | required "workspace.git.repository is required when workspace.source=git" | quote }}
    - name: GIT_REF
      value: {{ $ws.git.ref | quote }}
    - name: GIT_DEPTH
      value: {{ $ws.git.depth | quote }}
    - name: DEST
      value: {{ $ws.mountPath | quote }}
    - name: SYNC_PERIOD
      value: {{ $ws.git.sync.periodSeconds | quote }}
  command: ["/bin/sh", "-c"]
  args:
    {{- if eq .mode "clone" }}
    - |
      set -e
      # `--` terminates option parsing so a repository URL or ref that starts with a
      # dash (e.g. "-oProxyCommand=...") is treated as a positional arg, never a flag.
      if [ -d "$DEST/.git" ]; then
        echo "Workspace already present; pulling latest."
        git config --global --add safe.directory "$DEST" || true
        git -C "$DEST" pull --ff-only -- || true
      else
        echo "Cloning $GIT_REPO into $DEST ..."
        if [ -n "$GIT_REF" ]; then
          git clone --depth="$GIT_DEPTH" --branch "$GIT_REF" -- "$GIT_REPO" "$DEST"
        else
          git clone --depth="$GIT_DEPTH" -- "$GIT_REPO" "$DEST"
        fi
      fi
      git config --global --add safe.directory "$DEST" || true
    {{- else }}
    - |
      git config --global --add safe.directory "$DEST" || true
      while true; do
        sleep "$SYNC_PERIOD"
        echo "[git-sync] pulling $DEST ..."
        # `--` terminates option parsing (defence-in-depth against a dash-leading ref).
        git -C "$DEST" pull --ff-only -- || echo "[git-sync] pull failed (continuing)"
      done
    {{- end }}
  {{- if eq .mode "sync" }}
  # Lightweight liveness/readiness for the long-running sync sidecar: it is healthy
  # once the workspace has been cloned (the clone init container guarantees this
  # before the sidecar starts). These also satisfy admission policies that require a
  # probe on every container (e.g. Kyverno require-probes). The short-lived "clone"
  # init container takes no probes.
  livenessProbe:
    exec:
      command: ["/bin/sh", "-c", "test -d \"$DEST/.git\""]
    initialDelaySeconds: 10
    periodSeconds: 30
    timeoutSeconds: 5
  readinessProbe:
    exec:
      command: ["/bin/sh", "-c", "test -d \"$DEST/.git\""]
    initialDelaySeconds: 5
    periodSeconds: 30
    timeoutSeconds: 5
  {{- end }}
  volumeMounts:
    - name: workspace
      mountPath: {{ $ws.mountPath }}
    - name: tmp
      mountPath: /tmp
{{- end -}}

{{/*
Pod volumes for a writer (server/ui). Call with (dict "ctx" . "component" "server").
*/}}
{{- define "coderag.volumes" -}}
{{- $ctx := .ctx -}}
{{- $component := .component -}}
- name: data
  {{- if $ctx.Values.persistence.enabled }}
  persistentVolumeClaim:
    {{- if and (eq $component "server") $ctx.Values.persistence.existingClaim }}
    claimName: {{ $ctx.Values.persistence.existingClaim }}
    {{- else if and (eq $component "ui") $ctx.Values.ui.useServerIndex }}
    claimName: {{ include "coderag.serverDataClaimName" $ctx }}
    {{- else if and (eq $component "ui") $ctx.Values.ui.persistence.existingClaim }}
    claimName: {{ $ctx.Values.ui.persistence.existingClaim }}
    {{- else }}
    claimName: {{ printf "%s-%s-data" (include "coderag.fullname" $ctx) $component }}
    {{- end }}
  {{- else }}
  emptyDir: {}
  {{- end }}
- name: workspace
  {{- if eq $ctx.Values.workspace.source "existingClaim" }}
  persistentVolumeClaim:
    claimName: {{ $ctx.Values.workspace.existingClaim | required "workspace.existingClaim is required when workspace.source=existingClaim" }}
  {{- else }}
  emptyDir: {}
  {{- end }}
- name: tmp
  emptyDir: {}
# Writable HOME so stray ~/.cache and ~/.config writes succeed under a
# read-only root filesystem (Kubernetes does not set HOME from the image's passwd entry).
- name: home
  emptyDir: {}
{{- with $ctx.Values.extraVolumes }}
{{- toYaml . | nindent 0 }}
{{- end }}
{{- end -}}
