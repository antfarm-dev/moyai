"""Render a manual, digest-pinned Antfarm installation; never contact the cluster."""
import argparse
import json
import re
from pathlib import Path

IMAGE = r'[A-Za-z0-9][A-Za-z0-9._/:-]*@sha256:[0-9a-f]{64}'
NAME = r'[a-z0-9](?:[-a-z0-9]{0,61}[a-z0-9])?'


def render(*, revision, image, atespace, atespace_uid, template, model, pull_secret=''):
    if not re.fullmatch(r'[0-9a-f]{40}', revision) or not re.fullmatch(IMAGE, image):
        raise ValueError('Full source revision and digest-pinned application image are required')
    if not all(re.fullmatch(NAME, value) for value in (atespace, template)):
        raise ValueError('Invalid atespace or template name')
    if not re.fullmatch(r'[A-Za-z0-9-]{1,128}', atespace_uid) or not model or any(c.isspace() for c in model):
        raise ValueError('Confirmed atespace UID and Responses-capable model are required')
    if pull_secret and not re.fullmatch(NAME, pull_secret):
        raise ValueError('Invalid image-pull Secret name')
    repository, digest = image.split('@')
    values = {
        'image': {'repository': repository, 'digest': digest},
        'publicUrl': 'https://litellm.antfarm.dev/moyai',
        'installationId': 'moyai', 'runtimeSecret': 'moyai-runtime', 'databaseSecret': 'moyai-database',
        'serviceAccount': {'name': 'moyai-worker'},
        'persistence': {'storageClass': 'longhorn', 'size': '5Gi'},
        'postgresql': {'enabled': True, 'persistence': {'storageClass': 'longhorn', 'size': '20Gi'}},
        'temporal': {'bundled': True, 'namespace': 'moyai', 'tls': False},
        'imagePullSecrets': [{'name': pull_secret}] if pull_secret else [],
        'config': {'LITELLM_API_BASE': 'http://litellm.litellm.svc:4000/v1', 'AGENT_MODEL': model,
                   'OBJECT_STORAGE_ENDPOINT': 'http://minio.minio.svc.cluster.local:9000',
                   'OBJECT_STORAGE_REGION': 'us-east-1', 'OBJECT_STORAGE_PREFIX': 'moyai/product',
                   'MOYAI_NATIVE_OBJECT_PREFIX': 'moyai/native'},
        'substrateSandbox': {'enabled': True, 'atespace': atespace, 'atespaceUid': atespace_uid,
                             'template': template, 'actorPrefix': 'moyai',
                             'receiptPrefix': 'moyai/substrate', 'signingSecret': 'moyai-substrate-signing'},
    }
    namespace = {'apiVersion': 'v1', 'kind': 'Namespace', 'metadata': {'name': 'moyai', 'labels': {
        'ate.dev/api-access': 'true', 'istio-injection': 'disabled'}}}
    secrets = [{'apiVersion': 'onepassword.com/v1', 'kind': 'OnePasswordItem',
                'metadata': {'name': name, 'namespace': 'moyai'},
                'spec': {'itemPath': 'vaults/antfarm.dev/items/' + name}}
               for name in ('moyai-runtime', 'moyai-database', 'moyai-substrate-signing')]
    route = {'apiVersion': 'gateway.networking.k8s.io/v1', 'kind': 'HTTPRoute',
        'metadata': {'name': 'moyai', 'namespace': 'moyai'}, 'spec': {
            'parentRefs': [{'name': 'antfarm-gateway', 'namespace': 'istio-ingress', 'sectionName': 'https-antfarm'}],
            'hostnames': ['litellm.antfarm.dev'],
            'rules': [{'matches': [{'path': {'type': 'PathPrefix', 'value': '/moyai'}}],
                       'backendRefs': [{'name': 'moyai-moyai', 'port': 8080}]}]}}
    # Pod-level policy: these trusted roles share one pod/network namespace.
    # Untrusted actors never run here or inherit these rules/credentials.
    policy = {'apiVersion': 'networking.k8s.io/v1', 'kind': 'NetworkPolicy',
        'metadata': {'name': 'moyai', 'namespace': 'moyai'}, 'spec': {
            'podSelector': {}, 'policyTypes': ['Ingress', 'Egress'],
            'ingress': [
                {'from': [{'podSelector': {}}]},
                {'from': [{'namespaceSelector': {'matchLabels': {'kubernetes.io/metadata.name': 'istio-ingress'}}}],
                 'ports': [{'port': 8080, 'protocol': 'TCP'}]}],
            'egress': [
                {'to': [{'podSelector': {}}]},
                {'to': [{'namespaceSelector': {'matchLabels': {'kubernetes.io/metadata.name': 'kube-system'}},
                         'podSelector': {'matchLabels': {'k8s-app': 'kube-dns'}}}],
                 'ports': [{'port': 53, 'protocol': p} for p in ('UDP', 'TCP')]},
                *[{'to': [{'namespaceSelector': {'matchLabels': {'kubernetes.io/metadata.name': namespace}}}],
                   'ports': [{'port': port, 'protocol': 'TCP'} for port in ports]}
                  for namespace, ports in [('ate-system', [443, 8443]), ('litellm', [4000]), ('minio', [9000])]]],
        }}
    app = {'apiVersion': 'argoproj.io/v1alpha1', 'kind': 'Application',
        'metadata': {'name': 'moyai', 'namespace': 'argocd'}, 'spec': {
            'project': 'default', 'destination': {'server': 'https://kubernetes.default.svc', 'namespace': 'moyai'},
            'sources': [
                {'repoURL': 'https://github.com/antfarm-dev/moyai.git', 'targetRevision': revision,
                 'path': 'charts/moyai', 'helm': {'releaseName': 'moyai', 'valuesObject': values}},
                {'repoURL': 'https://github.com/antfarm-dev/cosmo-fleet.git', 'targetRevision': 'main',
                 'path': 'apps/moyai/resources'}],
            'syncPolicy': {'syncOptions': ['CreateNamespace=true']},
        }}
    return app, [namespace, *secrets, route, policy]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ('revision', 'image', 'atespace', 'atespace-uid', 'template', 'model', 'output'):
        parser.add_argument('--' + arg, required=True)
    parser.add_argument('--pull-secret', default='')
    args = vars(parser.parse_args())
    output = Path(args.pop('output'))
    app, resources = render(**args)
    directory = output / 'resources'
    directory.mkdir(parents=True, exist_ok=True)
    (output / 'application.yaml').write_text(json.dumps(app, indent=2) + '\n')
    (directory / 'resources.json').write_text(json.dumps({'apiVersion': 'v1', 'kind': 'List', 'items': resources}, indent=2) + '\n')
    (directory / 'kustomization.yaml').write_text('resources:\n  - resources.json\n')


if __name__ == '__main__':
    main()
