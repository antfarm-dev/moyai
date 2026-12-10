"""Reuse approved GHCR auth for pods; stage only the guest in the private registry.

Pure GitOps rendering. No cluster/network access and no credential values.
Internal registry is HTTP with existing node/pod network access controls, NOT
an authenticated registry. Never add a public ingress or general pod access.
"""
import base64
import hashlib
from pathlib import Path

from .cnpg import API_ENDPOINTS, API_SERVICE

PYTHON = 'python:3.13-alpine@sha256:758d04216452bb905dc25d2c34792b88c111eb4306b754a4cabb655293fca8a5'
SKOPEO = 'quay.io/skopeo/stable@sha256:e1b2cc5bf00afc34574ea002a58b8693eb6e6ed94aac47cfdf22b7d7e477a8ca'
GUEST_DIGEST = 'sha256:3ed20cfa3042e76bbb58f335d9e73ad9a5362290d9e9d5af210735fdc618b112'
GUEST_SOURCE = 'ghcr.io/antfarm-dev/moyai-substrate-guest@' + GUEST_DIGEST
GUEST_TARGET = '10.43.95.1:5000/moyai/guest@' + GUEST_DIGEST
GUEST_SOURCE_REVISION = '79d43502a7e3232026d8eff93a7868d5528ab8a8'
PULL_SECRET = 'ghcr-pull-secret'
BOOTSTRAP_PULL_SECRET = 'moyai-ghcr-pull'
SYNC_NAME = 'moyai-registry-sync'
MIRROR_NAME = 'moyai-guest-mirror-' + GUEST_DIGEST.removeprefix('sha256:')[:12]


def application_options():
    return {
        'ignoreDifferences': [{'group': '', 'kind': 'Secret', 'name': PULL_SECRET,
            'namespace': 'moyai', 'jsonPointers': ['/data/.dockerconfigjson']},
            {'group': '', 'kind': 'Secret', 'name': BOOTSTRAP_PULL_SECRET,
             'namespace': 'ate-system', 'jsonPointers': ['/data/.dockerconfigjson']}],
    }


def mirror_script():
    # Tags are transport only: templates consume the independently checked digest.
    return f'''set -eu
export HOME=/work XDG_RUNTIME_DIR=/work
source='docker://{GUEST_SOURCE}'
target='docker://registry.internal-registry.svc.cluster.local:5000/moyai/guest:sha-{GUEST_DIGEST[7:19]}'
expected='{GUEST_DIGEST}'
if skopeo inspect --raw --tls-verify=false "$target" > /work/manifest.json 2>/work/inspect.err; then
  actual="sha256:$(sha256sum /work/manifest.json | cut -d ' ' -f 1)"
  test "$actual" = "$expected" || {{ echo 'Existing mirror tag differs; refusing overwrite' >&2; exit 1; }}
else
  # Do not treat authorization, TLS, network or arbitrary read failures as absence.
  grep -Eiq 'manifest unknown|name unknown' /work/inspect.err || {{ echo 'Mirror inspection failed; refusing uncertain copy' >&2; exit 1; }}
  skopeo copy --all --preserve-digests --src-authfile /run/ghcr/.dockerconfigjson \\
    --src-tls-verify=true --dest-tls-verify=false "$source" "$target"
  skopeo inspect --raw --tls-verify=false "$target" > /work/manifest.json
  actual="sha256:$(sha256sum /work/manifest.json | cut -d ' ' -f 1)"
  test "$actual" = "$expected" || {{ echo 'Mirror read-back digest differs' >&2; exit 1; }}
fi
printf 'VERIFIED guest mirror: %s\\n' '{GUEST_TARGET}'
'''


def resources():
    def meta(name, namespace='moyai', retained=False):
        value = {'name': name, 'namespace': namespace, 'labels': {'moyai.dev/registry-access': 'true'}}
        if retained:
            value['annotations'] = {'argocd.argoproj.io/sync-options': 'Prune=false,Delete=false'}
        return value

    container_security = {'allowPrivilegeEscalation': False, 'readOnlyRootFilesystem': True,
                          'capabilities': {'drop': ['ALL']}}
    pod_security = {'runAsNonRoot': True, 'runAsUser': 65532, 'runAsGroup': 65532,
                    'fsGroup': 65532, 'seccompProfile': {'type': 'RuntimeDefault'}}
    script = (Path(__file__).parent / 'sync_registry_secret.py').read_text()
    config_name = SYNC_NAME + '-' + hashlib.sha256(script.encode()).hexdigest()[:12]
    placeholder = {'apiVersion': 'v1', 'kind': 'Secret', 'metadata': meta(PULL_SECRET, retained=True),
                   'type': 'kubernetes.io/dockerconfigjson',
                   'data': {'.dockerconfigjson': base64.b64encode(b'{"auths":{}}').decode()}}
    placeholder['metadata']['annotations']['moyai.dev/registry-source'] = 'antfarm/ghcr-pull-secret'
    bootstrap_placeholder = {'apiVersion': 'v1', 'kind': 'Secret',
        'metadata': meta(BOOTSTRAP_PULL_SECRET, 'ate-system', retained=True),
        'type': placeholder['type'], 'data': dict(placeholder['data'])}
    bootstrap_placeholder['metadata']['annotations']['moyai.dev/registry-source'] = 'antfarm/ghcr-pull-secret'
    sync_pod = {'metadata': {'labels': {'app': SYNC_NAME}}, 'spec': {
        'serviceAccountName': SYNC_NAME, 'automountServiceAccountToken': False,
        'restartPolicy': 'Never', 'securityContext': pod_security,
        'containers': [{'name': 'sync', 'image': PYTHON, 'command': ['python3', '-B', '/config/sync.py'],
            'securityContext': container_security,
            'resources': {'requests': {'cpu': '10m', 'memory': '32Mi'}, 'limits': {'cpu': '100m', 'memory': '96Mi'}},
            'volumeMounts': [{'name': 'config', 'mountPath': '/config', 'readOnly': True},
                             {'name': 'kube', 'mountPath': '/var/run/kube', 'readOnly': True}]}],
        'volumes': [{'name': 'config', 'configMap': {'name': config_name}},
                    {'name': 'kube', 'projected': {'defaultMode': 0o440, 'sources': [
                        {'serviceAccountToken': {'path': 'token', 'expirationSeconds': 600}},
                        {'configMap': {'name': 'kube-root-ca.crt', 'items': [{'key': 'ca.crt', 'path': 'ca.crt'}]}}]}}],
    }}
    source_role = {'apiVersion': 'rbac.authorization.k8s.io/v1', 'kind': 'Role',
        'metadata': meta(SYNC_NAME + '-source', 'antfarm'), 'rules': [
            {'apiGroups': [''], 'resources': ['secrets'], 'resourceNames': [PULL_SECRET], 'verbs': ['get']}]}
    target_role = {'apiVersion': 'rbac.authorization.k8s.io/v1', 'kind': 'Role',
        'metadata': meta(SYNC_NAME + '-target'), 'rules': [
            {'apiGroups': [''], 'resources': ['secrets'], 'resourceNames': [PULL_SECRET], 'verbs': ['get', 'patch']}]}
    bootstrap_role = {'apiVersion': 'rbac.authorization.k8s.io/v1', 'kind': 'Role',
        'metadata': meta(SYNC_NAME + '-bootstrap-target', 'ate-system'), 'rules': [
            {'apiGroups': [''], 'resources': ['secrets'], 'resourceNames': [BOOTSTRAP_PULL_SECRET], 'verbs': ['get', 'patch']}]}
    bindings = [{'apiVersion': 'rbac.authorization.k8s.io/v1', 'kind': 'RoleBinding',
        'metadata': meta(role['metadata']['name'], role['metadata']['namespace']),
        'roleRef': {'apiGroup': 'rbac.authorization.k8s.io', 'kind': 'Role', 'name': role['metadata']['name']},
        'subjects': [{'kind': 'ServiceAccount', 'name': SYNC_NAME, 'namespace': 'moyai'}]}
        for role in (source_role, target_role, bootstrap_role)]
    sync_network = {'apiVersion': 'networking.k8s.io/v1', 'kind': 'NetworkPolicy',
        'metadata': meta(SYNC_NAME), 'spec': {'podSelector': {'matchLabels': {'app': SYNC_NAME}},
            'policyTypes': ['Ingress', 'Egress'], 'ingress': [], 'egress': [
                {'to': [{'namespaceSelector': {'matchLabels': {'kubernetes.io/metadata.name': 'kube-system'}},
                         'podSelector': {'matchLabels': {'k8s-app': 'kube-dns'}}}],
                 'ports': [{'protocol': p, 'port': 53} for p in ('UDP', 'TCP')]},
                {'to': [{'ipBlock': {'cidr': API_SERVICE + '/32'}}], 'ports': [{'protocol': 'TCP', 'port': 443}]},
                {'to': [{'ipBlock': {'cidr': ip + '/32'}} for ip in API_ENDPOINTS],
                 'ports': [{'protocol': 'TCP', 'port': 6443}]},
            ]}}
    mirror_pod = {'metadata': {'labels': {'app': 'moyai-guest-mirror'}}, 'spec': {
        'automountServiceAccountToken': False, 'restartPolicy': 'Never',
        'nodeSelector': {'kubernetes.io/arch': 'amd64'}, 'securityContext': pod_security,
        'containers': [{'name': 'mirror', 'image': SKOPEO, 'command': ['/bin/sh', '-ec', mirror_script()],
            'securityContext': container_security,
            'resources': {'requests': {'cpu': '100m', 'memory': '128Mi', 'ephemeral-storage': '128Mi'},
                          'limits': {'cpu': '1', 'memory': '512Mi', 'ephemeral-storage': '2Gi'}},
            'volumeMounts': [{'name': 'ghcr', 'mountPath': '/run/ghcr', 'readOnly': True},
                             {'name': 'work', 'mountPath': '/work'}]}],
        'volumes': [{'name': 'ghcr', 'secret': {'secretName': PULL_SECRET, 'defaultMode': 0o440}},
                    {'name': 'work', 'emptyDir': {'sizeLimit': '2Gi'}}],
    }}
    mirror_network = {'apiVersion': 'networking.k8s.io/v1', 'kind': 'NetworkPolicy',
        'metadata': meta('moyai-guest-mirror', 'antfarm'), 'spec': {
            'podSelector': {'matchLabels': {'app': 'moyai-guest-mirror'}}, 'policyTypes': ['Ingress', 'Egress'],
            'ingress': [], 'egress': [
                {'to': [{'namespaceSelector': {'matchLabels': {'kubernetes.io/metadata.name': 'kube-system'}},
                         'podSelector': {'matchLabels': {'k8s-app': 'kube-dns'}}}],
                 'ports': [{'protocol': p, 'port': 53} for p in ('UDP', 'TCP')]},
                {'to': [{'namespaceSelector': {'matchLabels': {'kubernetes.io/metadata.name': 'internal-registry'}},
                         'podSelector': {'matchLabels': {'app.kubernetes.io/name': 'registry'}}}],
                 'ports': [{'protocol': 'TCP', 'port': 5000}]},
                {'to': [{'ipBlock': {'cidr': '0.0.0.0/0', 'except': [
                    '0.0.0.0/8', '10.0.0.0/8', '100.64.0.0/10', '127.0.0.0/8', '169.254.0.0/16',
                    '172.16.0.0/12', '192.168.0.0/16', '224.0.0.0/4', '240.0.0.0/4']}}],
                 'ports': [{'protocol': 'TCP', 'port': 443}]},
            ]}}
    registry_ingress = {'apiVersion': 'networking.k8s.io/v1', 'kind': 'NetworkPolicy',
        'metadata': meta('registry-from-moyai-mirror', 'internal-registry'), 'spec': {
            'podSelector': {'matchLabels': {'app.kubernetes.io/name': 'registry'}}, 'policyTypes': ['Ingress'],
            'ingress': [{'from': [{'namespaceSelector': {'matchLabels': {'kubernetes.io/metadata.name': 'antfarm'}},
                                  'podSelector': {'matchLabels': {'app': 'moyai-guest-mirror'}}}],
                         'ports': [{'protocol': 'TCP', 'port': 5000}]}]}}
    return [placeholder, bootstrap_placeholder,
        {'apiVersion': 'v1', 'kind': 'ServiceAccount', 'metadata': meta(SYNC_NAME), 'automountServiceAccountToken': False},
        source_role, target_role, bootstrap_role, *bindings,
        {'apiVersion': 'v1', 'kind': 'ConfigMap', 'metadata': meta(config_name), 'data': {'sync.py': script}},
        {'apiVersion': 'batch/v1', 'kind': 'CronJob', 'metadata': meta(SYNC_NAME), 'spec': {
            'schedule': '*/5 * * * *', 'concurrencyPolicy': 'Forbid', 'startingDeadlineSeconds': 120,
            'successfulJobsHistoryLimit': 1, 'failedJobsHistoryLimit': 1,
            'jobTemplate': {'spec': {'backoffLimit': 1, 'activeDeadlineSeconds': 90, 'template': sync_pod}}}},
        sync_network, mirror_network, registry_ingress,
        {'apiVersion': 'batch/v1', 'kind': 'Job', 'metadata': meta(MIRROR_NAME, 'antfarm'),
         'spec': {'backoffLimit': 1, 'activeDeadlineSeconds': 900, 'template': mirror_pod}},
    ]
