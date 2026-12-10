"""Render isolated, create-only Substrate provisioning; no live API access."""
import hashlib
import json
from pathlib import Path

from .cnpg import API_ENDPOINTS, API_SERVICE
from .private_registry import BOOTSTRAP_PULL_SECRET, GUEST_TARGET, MIRROR_NAME

APP_IMAGE = 'ghcr.io/antfarm-dev/moyai-substrate@sha256:6dfa7aab5556b6f874d73cfcb4024e72851f652b1bbc135e44ca87acb1e99194'
STATE_NAME = 'moyai-substrate-state'
JOB_PREFIX = 'moyai-substrate-provision'
OWNER = 'substrate-bootstrap-owner'


def application_options():
    return {'group': '', 'kind': 'ConfigMap', 'name': STATE_NAME, 'namespace': 'ate-system',
            'jsonPointers': ['/data/state.json']}


def resources(*, recovery_uid=None):
    def meta(name, namespace='ate-system', retained=False):
        value = {'name': name, 'namespace': namespace,
                 'labels': {'moyai.dev/substrate-bootstrap': 'true'}}
        if retained:
            value['annotations'] = {'argocd.argoproj.io/sync-options': 'Prune=false,Delete=false'}
        return value

    if recovery_uid is not None:
        import re
        if not re.fullmatch(r'[A-Za-z0-9-]{1,128}', recovery_uid):
            raise ValueError('Explicit recovery UID must be a single resource identity')
    directory = Path(__file__).parent
    files = {name: (directory / name).read_text() for name in (
        'contracts.py', 'provision.py', 'provision_job.py', 'sync_registry_secret.py')}
    files['actor_template.py'] = (directory.parent / 'substrate_poc/broker/bootstrap.py').read_text()
    fingerprint = hashlib.sha256(json.dumps([files, APP_IMAGE, GUEST_TARGET, recovery_uid], sort_keys=True).encode()).hexdigest()[:12]
    config_name = JOB_PREFIX + '-' + fingerprint
    state = {'apiVersion': 'v1', 'kind': 'ConfigMap', 'metadata': meta(STATE_NAME, retained=True),
             'data': {'state.json': json.dumps({'version': 1, 'phase': 'empty'}, sort_keys=True)}}
    state['metadata']['annotations']['moyai.dev/provisioning-state'] = 'v1'
    roles = [
        {'apiVersion': 'rbac.authorization.k8s.io/v1', 'kind': 'Role',
         'metadata': meta(JOB_PREFIX + '-signing', 'moyai'), 'rules': [
             {'apiGroups': [''], 'resources': ['secrets'], 'resourceNames': ['moyai-substrate-signing'], 'verbs': ['get']}]},
        {'apiVersion': 'rbac.authorization.k8s.io/v1', 'kind': 'Role',
         'metadata': meta(JOB_PREFIX + '-mirror', 'antfarm'), 'rules': [
             {'apiGroups': ['batch'], 'resources': ['jobs'], 'resourceNames': [MIRROR_NAME], 'verbs': ['get']}]},
        {'apiVersion': 'rbac.authorization.k8s.io/v1', 'kind': 'Role',
         'metadata': meta(JOB_PREFIX + '-state'), 'rules': [
             {'apiGroups': [''], 'resources': ['configmaps'], 'resourceNames': [STATE_NAME], 'verbs': ['get', 'patch']}]},
    ]
    bindings = [{'apiVersion': 'rbac.authorization.k8s.io/v1', 'kind': 'RoleBinding',
        'metadata': meta(role['metadata']['name'], role['metadata']['namespace']),
        'roleRef': {'apiGroup': 'rbac.authorization.k8s.io', 'kind': 'Role', 'name': role['metadata']['name']},
        'subjects': [{'kind': 'ServiceAccount', 'name': OWNER, 'namespace': 'ate-system'}]} for role in roles]
    items = [{'key': name, 'path': 'integration/substrate_install/' + name} for name in files if name != 'actor_template.py']
    items.append({'key': 'actor_template.py', 'path': 'integration/substrate_poc/broker/bootstrap.py'})
    args = ['--guest-image', GUEST_TARGET, '--mirror-name', MIRROR_NAME]
    if recovery_uid:
        args += ['--recovery-uid', recovery_uid]
    job = {'apiVersion': 'batch/v1', 'kind': 'Job', 'metadata': meta(config_name), 'spec': {
        'backoffLimit': 0, 'activeDeadlineSeconds': 1200,
        'template': {'metadata': {'labels': {'app': JOB_PREFIX}, 'annotations': {'sidecar.istio.io/inject': 'false'}},
            'spec': {'serviceAccountName': OWNER, 'automountServiceAccountToken': False,
                'imagePullSecrets': [{'name': BOOTSTRAP_PULL_SECRET}],
                'restartPolicy': 'Never', 'nodeSelector': {'kubernetes.io/arch': 'amd64'},
                'securityContext': {'runAsNonRoot': True, 'runAsUser': 10001, 'runAsGroup': 10001,
                                    'fsGroup': 10001, 'seccompProfile': {'type': 'RuntimeDefault'}},
                'containers': [{'name': 'provision', 'image': APP_IMAGE,
                    'command': ['/app/.venv/bin/python', '-B', '-m', 'integration.substrate_install.provision_job'],
                    'args': args, 'env': [{'name': 'PYTHONPATH', 'value': '/config'}],
                    'securityContext': {'allowPrivilegeEscalation': False, 'readOnlyRootFilesystem': True,
                                        'capabilities': {'drop': ['ALL']}},
                    'resources': {'requests': {'cpu': '100m', 'memory': '128Mi'}, 'limits': {'cpu': '1', 'memory': '512Mi'}},
                    'volumeMounts': [{'name': 'config', 'mountPath': '/config', 'readOnly': True},
                                     {'name': 'kube', 'mountPath': '/var/run/kube', 'readOnly': True},
                                     {'name': 'substrate-token', 'mountPath': '/run/substrate', 'readOnly': True},
                                     {'name': 'substrate-ca', 'mountPath': '/run/substrate-ca', 'readOnly': True}]}],
                'volumes': [{'name': 'config', 'configMap': {'name': config_name, 'items': items}},
                    {'name': 'kube', 'projected': {'defaultMode': 0o440, 'sources': [
                        {'serviceAccountToken': {'path': 'token', 'expirationSeconds': 600}},
                        {'configMap': {'name': 'kube-root-ca.crt', 'items': [{'key': 'ca.crt', 'path': 'ca.crt'}]}}] }},
                    {'name': 'substrate-token', 'projected': {'defaultMode': 0o440, 'sources': [
                        {'serviceAccountToken': {'path': 'token', 'audience': 'api.ate-system.svc', 'expirationSeconds': 600}}]}},
                    {'name': 'substrate-ca', 'projected': {'sources': [{'clusterTrustBundle': {
                        'signerName': 'servicedns.podcert.ate.dev/identity',
                        'labelSelector': {'matchLabels': {'podcert.ate.dev/canarying': 'live'}}, 'path': 'trust-bundle.pem'}}]}},
                ],
            }},
    }}
    egress = {'apiVersion': 'networking.k8s.io/v1', 'kind': 'NetworkPolicy',
        'metadata': meta(JOB_PREFIX), 'spec': {'podSelector': {'matchLabels': {'app': JOB_PREFIX}},
            'policyTypes': ['Ingress', 'Egress'], 'ingress': [], 'egress': [
                {'to': [{'namespaceSelector': {'matchLabels': {'kubernetes.io/metadata.name': 'kube-system'}},
                         'podSelector': {'matchLabels': {'k8s-app': 'kube-dns'}}}],
                 'ports': [{'protocol': p, 'port': 53} for p in ('UDP', 'TCP')]},
                {'to': [{'ipBlock': {'cidr': API_SERVICE + '/32'}}], 'ports': [{'protocol': 'TCP', 'port': 443}]},
                {'to': [{'ipBlock': {'cidr': ip + '/32'}} for ip in API_ENDPOINTS],
                 'ports': [{'protocol': 'TCP', 'port': 6443}]},
                {'to': [{'podSelector': {'matchLabels': {'app': 'ate-api-server'}}}],
                 'ports': [{'protocol': 'TCP', 'port': 443}]},
            ]}}
    ingress = {'apiVersion': 'networking.k8s.io/v1', 'kind': 'NetworkPolicy',
        'metadata': meta(JOB_PREFIX + '-to-api'), 'spec': {'podSelector': {'matchLabels': {'app': 'ate-api-server'}},
            'policyTypes': ['Ingress'], 'ingress': [{'from': [{'podSelector': {'matchLabels': {'app': JOB_PREFIX}}}],
                                                   'ports': [{'protocol': 'TCP', 'port': 443}]}]}}
    return [state, *roles, *bindings,
            {'apiVersion': 'v1', 'kind': 'ConfigMap', 'metadata': meta(config_name), 'data': files},
            egress, ingress, job]
