"""Render a bounded broker test deployment; never applies cluster resources.

The secret must be provisioned separately and contain session configuration,
three bearer tokens, TLS key/certificate, and the guest signing key. Review
network labels against the target cluster before a user-operated Argo sync.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
from uuid import UUID

NAMESPACE = 'moyai-substrate-test'


def render_cleanup(driver_image, secret_name):
    """Return a separate, manually selected Job; never include it in the test sync."""
    if not re.fullmatch(r'[^\s@]+@sha256:[0-9a-f]{64}', driver_image):
        raise ValueError('Image must use an immutable sha256 digest')
    if len(secret_name) > 63 or not re.fullmatch(r'[a-z0-9](?:[a-z0-9-]*[a-z0-9])?', secret_name):
        raise ValueError('Invalid secret name')
    keys = ('session-a-token', 'session-b-token', 'operator-token', 'tls.crt')
    return {'apiVersion': 'batch/v1', 'kind': 'Job',
        'metadata': {'name': 'moyai-substrate-test-cleanup', 'namespace': NAMESPACE},
        'spec': {'backoffLimit': 0, 'activeDeadlineSeconds': 180,
            'template': {'metadata': {'labels': {'app': 'moyai-substrate-test-driver'}}, 'spec': {
                'restartPolicy': 'Never', 'automountServiceAccountToken': False,
                'securityContext': {'runAsNonRoot': True, 'runAsUser': 10001, 'runAsGroup': 10001,
                                    'fsGroup': 10001, 'seccompProfile': {'type': 'RuntimeDefault'}},
                'containers': [{'name': 'cleanup', 'image': driver_image,
                    'command': ['python', '/opt/driver/cleanup.py'],
                    'args': ['--broker', 'https://moyai-substrate-test-broker:8443', '--ca-file', '/run/session/tls.crt',
                             '--token-a-file', '/run/session/session-a-token', '--token-b-file', '/run/session/session-b-token',
                             '--operator-token-file', '/run/session/operator-token'],
                    'securityContext': {'allowPrivilegeEscalation': False, 'readOnlyRootFilesystem': True,
                                        'capabilities': {'drop': ['ALL']}},
                    'resources': {'requests': {'cpu': '100m', 'memory': '128Mi'}, 'limits': {'cpu': '1', 'memory': '512Mi'}},
                    'volumeMounts': [{'name': 'session', 'mountPath': '/run/session', 'readOnly': True}]}],
                'volumes': [{'name': 'session', 'secret': {'secretName': secret_name, 'defaultMode': 288,
                    'items': [{'key': key, 'path': key} for key in keys]}}]
            }}}}


def render(broker_image, guest_image, atespace, actor_a, actor_b, secret_name, *, driver_image=None, existing_space_uid=None):
    for image in (broker_image, guest_image, *([driver_image] if driver_image else [])):
        if not re.fullmatch(r'[^\s@]+@sha256:[0-9a-f]{64}', image):
            raise ValueError('Images must use immutable sha256 digest references')
    if not re.fullmatch(r'moyai-poc-[0-9a-f]{12}', atespace):
        raise ValueError('Atespace must be a unique moyai-poc identifier')
    for name in (actor_a, actor_b, secret_name):
        if not isinstance(name, str) or len(name) > 63 or not re.fullmatch(r'[a-z0-9](?:[a-z0-9-]*[a-z0-9])?', name):
            raise ValueError('Invalid Kubernetes-style name')
    if actor_a == actor_b:
        raise ValueError('Actors must be distinct')
    if driver_image:
        suffix_a = '-' + hashlib.sha256(b'session-a').hexdigest()[:24]
        suffix_b = '-' + hashlib.sha256(b'session-b').hexdigest()[:24]
        if not actor_a.endswith(suffix_a):
            raise ValueError('Actor does not match provider session binding')
        actor_prefix = actor_a[:-len(suffix_a)]
        if not actor_prefix or actor_b != actor_prefix + suffix_b:
            raise ValueError('Actors do not match provider session binding')
    def metadata(name):
        return {'name': name, 'namespace': NAMESPACE}
    labels = {'app': 'moyai-substrate-test-broker'}
    env = {
        'PYTHONDONTWRITEBYTECODE': '1', 'POC_ATESPACE': atespace,
        'POC_GUEST_IMAGE': guest_image, 'POC_SUBSTRATE_API': 'https://api.ate-system.svc:443',
        'POC_ROUTER_URL': 'https://atenet-router.ate-system.svc:443',
        'POC_SUBSTRATE_CA_FILE': '/run/servicedns-ca/trust-bundle.pem',
        'POC_SUBSTRATE_TOKEN_FILE': '/run/ate-token/token',
        'POC_ROUTER_CLIENT_CERT_FILE': '/run/router-identity/credential-bundle.pem',
        'POC_SESSION_CONFIG_FILE': '/run/test-config/sessions.json',
        'POC_OPERATOR_TOKEN_FILE': '/run/test-secrets/operator-token',
        'POC_GUEST_SIGNING_KEY_FILE': '/run/test-secrets/guest-signing.pem',
        'POC_TLS_CERT_FILE': '/run/test-secrets/tls.crt', 'POC_TLS_KEY_FILE': '/run/test-secrets/tls.key',
    }
    if existing_space_uid is not None:
        try:
            if str(UUID(existing_space_uid)) != existing_space_uid:
                raise ValueError
        except (ValueError, AttributeError, TypeError):
            raise ValueError('Existing atespace UID must be a canonical UUID') from None
        env['POC_EXISTING_ATESPACE_UID'] = existing_space_uid
    session_config = {
        'session-a': {'actor': actor_a, 'token_file': '/run/test-secrets/session-a-token'},
        'session-b': {'actor': actor_b, 'token_file': '/run/test-secrets/session-b-token'},
    }
    documents = [
        {'apiVersion': 'v1', 'kind': 'Namespace', 'metadata': {'name': NAMESPACE,
            'labels': {'app.kubernetes.io/part-of': 'moyai-substrate-poc', 'istio-injection': 'disabled',
                       'ate.dev/api-access': 'true'}}},
        {'apiVersion': 'v1', 'kind': 'ServiceAccount', 'metadata': metadata('moyai-substrate-test-broker'),
            'automountServiceAccountToken': False},
        {'apiVersion': 'v1', 'kind': 'ConfigMap', 'metadata': metadata('moyai-substrate-test-config'),
            'data': {'sessions.json': json.dumps(session_config, sort_keys=True),
                     'driver-tokens.json': json.dumps({actor_a: '/run/session/session-a-token',
                                                       actor_b: '/run/session/session-b-token'}, sort_keys=True)}},
        {'apiVersion': 'networking.k8s.io/v1', 'kind': 'NetworkPolicy', 'metadata': metadata('default-deny'),
            'spec': {'podSelector': {}, 'policyTypes': ['Ingress', 'Egress']}},
        {'apiVersion': 'networking.k8s.io/v1', 'kind': 'NetworkPolicy', 'metadata': metadata('broker-egress'),
            'spec': {'podSelector': {'matchLabels': labels}, 'policyTypes': ['Egress'], 'egress': [
                {'to': [{'namespaceSelector': {'matchLabels': {'kubernetes.io/metadata.name': 'ate-system'}},
                         'podSelector': {'matchLabels': {'app': 'ate-api-server'}}}], 'ports': [{'protocol': 'TCP', 'port': 443}]},
                {'to': [{'namespaceSelector': {'matchLabels': {'kubernetes.io/metadata.name': 'ate-system'}},
                         'podSelector': {'matchLabels': {'app': 'atenet-router'}}}], 'ports': [{'protocol': 'TCP', 'port': 8443}]},
                {'to': [{'namespaceSelector': {'matchLabels': {'kubernetes.io/metadata.name': 'kube-system'}},
                         'podSelector': {'matchLabels': {'k8s-app': 'kube-dns'}}}],
                 'ports': [{'protocol': 'UDP', 'port': 53}, {'protocol': 'TCP', 'port': 53}]},
            ]}},
        {'apiVersion': 'networking.k8s.io/v1', 'kind': 'NetworkPolicy', 'metadata': metadata('broker-ingress'),
            'spec': {'podSelector': {'matchLabels': labels}, 'policyTypes': ['Ingress'], 'ingress': [
                {'from': [{'podSelector': {'matchLabels': {'app': 'moyai-substrate-test-driver'}}}],
                 'ports': [{'protocol': 'TCP', 'port': 8443}]}]}},
        {'apiVersion': 'networking.k8s.io/v1', 'kind': 'NetworkPolicy', 'metadata': metadata('driver-egress'),
            'spec': {'podSelector': {'matchLabels': {'app': 'moyai-substrate-test-driver'}}, 'policyTypes': ['Egress'], 'egress': [
                {'to': [{'podSelector': {'matchLabels': labels}}], 'ports': [{'protocol': 'TCP', 'port': 8443}]},
                {'to': [{'namespaceSelector': {'matchLabels': {'kubernetes.io/metadata.name': 'kube-system'}},
                         'podSelector': {'matchLabels': {'k8s-app': 'kube-dns'}}}],
                 'ports': [{'protocol': 'UDP', 'port': 53}, {'protocol': 'TCP', 'port': 53}]},
            ]}},
        {'apiVersion': 'v1', 'kind': 'Service', 'metadata': metadata('moyai-substrate-test-broker'),
            'spec': {'selector': labels, 'ports': [{'name': 'https', 'port': 8443, 'targetPort': 8443}]}},
        {'apiVersion': 'batch/v1', 'kind': 'Job', 'metadata': metadata('moyai-substrate-test-broker'),
         'spec': {'backoffLimit': 0, 'activeDeadlineSeconds': 1800, 'template': {'metadata': {'labels': labels}, 'spec': {
             'restartPolicy': 'Never', 'serviceAccountName': 'moyai-substrate-test-broker',
             'automountServiceAccountToken': False,
             'securityContext': {'runAsNonRoot': True, 'runAsUser': 10001, 'runAsGroup': 10001, 'fsGroup': 10001,
                                 'seccompProfile': {'type': 'RuntimeDefault'}},
             'containers': [{'name': 'broker', 'image': broker_image, 'imagePullPolicy': 'IfNotPresent',
                 'ports': [{'name': 'https', 'containerPort': 8443}],
                 'readinessProbe': {'tcpSocket': {'port': 'https'}, 'periodSeconds': 3},
                 'securityContext': {'allowPrivilegeEscalation': False, 'readOnlyRootFilesystem': True,
                                     'capabilities': {'drop': ['ALL']}},
                 'resources': {'requests': {'cpu': '100m', 'memory': '128Mi'}, 'limits': {'cpu': '1', 'memory': '512Mi'}},
                 'env': [{'name': k, 'value': v} for k, v in env.items()],
                 'volumeMounts': [{'name': 'ate-token', 'mountPath': '/run/ate-token', 'readOnly': True},
                     {'name': 'servicedns-ca', 'mountPath': '/run/servicedns-ca', 'readOnly': True},
                     {'name': 'router-identity', 'mountPath': '/run/router-identity', 'readOnly': True},
                     {'name': 'test-config', 'mountPath': '/run/test-config', 'readOnly': True},
                     {'name': 'test-secrets', 'mountPath': '/run/test-secrets', 'readOnly': True}]}],
             'volumes': [
                 {'name': 'ate-token', 'projected': {'defaultMode': 288, 'sources': [
                     {'serviceAccountToken': {'audience': 'api.ate-system.svc', 'expirationSeconds': 3600, 'path': 'token'}}]}},
                 {'name': 'servicedns-ca', 'projected': {'sources': [{'clusterTrustBundle': {
                     'signerName': 'servicedns.podcert.ate.dev/identity',
                     'labelSelector': {'matchLabels': {'podcert.ate.dev/canarying': 'live'}}, 'path': 'trust-bundle.pem'}}]}},
                 {'name': 'router-identity', 'projected': {'sources': [{'podCertificate': {
                     'signerName': 'podidentity.podcert.ate.dev/identity', 'keyType': 'ECDSAP256',
                     'credentialBundlePath': 'credential-bundle.pem'}}]}},
                 {'name': 'test-config', 'configMap': {'name': 'moyai-substrate-test-config'}},
                 {'name': 'test-secrets', 'secret': {'secretName': secret_name, 'defaultMode': 288}},
             ]}}}},
    ]
    if driver_image:
        documents.append({'apiVersion': 'batch/v1', 'kind': 'Job', 'metadata': metadata('moyai-substrate-test-driver'),
            'spec': {'backoffLimit': 0, 'activeDeadlineSeconds': 1200, 'template': {
                'metadata': {'labels': {'app': 'moyai-substrate-test-driver'}}, 'spec': {
                    'restartPolicy': 'Never', 'automountServiceAccountToken': False,
                    'securityContext': {'runAsNonRoot': True, 'runAsUser': 10001, 'runAsGroup': 10001,
                                        'fsGroup': 10001, 'seccompProfile': {'type': 'RuntimeDefault'}},
                    'containers': [{'name': 'driver', 'image': driver_image,
                        'args': ['--broker', 'https://moyai-substrate-test-broker:8443', '--ca-file', '/run/session/tls.crt',
                                 '--atespace', atespace, '--template', 'guest', '--actor-prefix', actor_prefix,
                                 '--actor-a', actor_a, '--actor-b', actor_b,
                                 '--token-a-file', '/run/session/session-a-token', '--token-b-file', '/run/session/session-b-token',
                                 '--token-map-file', '/run/test-config/driver-tokens.json'],
                        'securityContext': {'allowPrivilegeEscalation': False, 'readOnlyRootFilesystem': True,
                                            'capabilities': {'drop': ['ALL']}},
                        'resources': {'requests': {'cpu': '100m', 'memory': '128Mi'}, 'limits': {'cpu': '1', 'memory': '512Mi'}},
                        'volumeMounts': [{'name': 'session', 'mountPath': '/run/session', 'readOnly': True},
                                         {'name': 'test-config', 'mountPath': '/run/test-config', 'readOnly': True}]}],
                    'volumes': [{'name': 'session', 'secret': {'secretName': secret_name, 'defaultMode': 288,
                        'items': [{'key': x, 'path': x} for x in ('session-a-token', 'session-b-token', 'tls.crt')]}},
                        {'name': 'test-config', 'configMap': {'name': 'moyai-substrate-test-config',
                            'items': [{'key': 'driver-tokens.json', 'path': 'driver-tokens.json'}]}}]
                }}}})
    return documents


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ('broker-image', 'guest-image', 'atespace', 'actor-a', 'actor-b', 'secret-name'):
        parser.add_argument('--' + arg, required=True)
    parser.add_argument('--driver-image', required=True)
    parser.add_argument('--existing-atespace-uid', required=True,
                        help='UID of the preprovisioned test atespace')
    args = parser.parse_args()
    print(json.dumps({'apiVersion': 'v1', 'kind': 'List', 'items': render(
        args.broker_image, args.guest_image, args.atespace, args.actor_a, args.actor_b, args.secret_name,
        driver_image=args.driver_image, existing_space_uid=args.existing_atespace_uid)}, indent=2))


if __name__ == '__main__':
    main()
