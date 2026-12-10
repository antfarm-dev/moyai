"""Render an automatically reconciled, digest-pinned Antfarm installation; never contact the cluster."""
import argparse
import ipaddress
import json
import re
from pathlib import Path

from .cnpg import resources as cnpg_resources
from .contracts import IMAGE, NAME
from .private_registry import PULL_SECRET, SYNC_NAME, application_options
from .private_registry import resources as registry_resources
from .substrate_bootstrap import application_options as bootstrap_options
from .substrate_bootstrap import resources as bootstrap_resources


def render(*, revision, image, atespace, atespace_uid, template, model, pull_secret=PULL_SECRET, broker_egress_ip='192.168.2.245'):
    if not re.fullmatch(r'[0-9a-f]{40}', revision) or not re.fullmatch(IMAGE, image):
        raise ValueError('Full source revision and digest-pinned application image are required')
    if not all(re.fullmatch(NAME, value) for value in (atespace, template)):
        raise ValueError('Invalid atespace or template name')
    if not re.fullmatch(r'[A-Za-z0-9-]{1,128}', atespace_uid) or not model or any(c.isspace() for c in model):
        raise ValueError('Confirmed atespace UID and Responses-capable model are required')
    if pull_secret and not re.fullmatch(NAME, pull_secret):
        raise ValueError('Invalid image-pull Secret name')
    gateway = ipaddress.IPv4Address(broker_egress_ip)
    if gateway.is_unspecified or gateway.is_multicast or gateway.is_loopback or gateway.is_link_local:
        raise ValueError('An explicit reachable broker gateway IPv4 address is required')
    repository, digest = image.split('@')
    values = {
        'image': {'repository': repository, 'digest': digest},
        'publicUrl': 'https://litellm.antfarm.dev/moyai',
        'installationId': 'moyai', 'runtimeSecret': 'moyai-runtime', 'objectStorageSecret': 'moyai-s3', 'databaseSecret': 'pg-app',
        'databaseSecretKey': 'uri', 'databaseCASecret': 'pg-ca',
        'serviceAccount': {'name': 'moyai-worker'},
        'persistence': {'storageClass': 'longhorn', 'size': '5Gi'},
        'postgresql': {'enabled': False},
        'temporal': {'bundled': True, 'namespace': 'moyai', 'tls': False,
                     'database': {'host': 'pg-rw.moyai.svc.cluster.local', 'port': 5432, 'user': 'temporal',
                                  'existingSecret': 'moyai-temporal', 'passwordKey': 'password',
                                  'maxConnections': 5, 'maxIdleConnections': 2}},
        'imagePullSecrets': [{'name': pull_secret}] if pull_secret else [],
        'config': {'LITELLM_API_BASE': 'http://litellm.litellm.svc:4000/v1', 'AGENT_MODEL': model,
                   'OBJECT_STORAGE_ENDPOINT': 'https://s3.antfarm.dev', 'OBJECT_STORAGE_BUCKET': 'moyai',
                   'OBJECT_STORAGE_REGION': 'us-east-1', 'OBJECT_STORAGE_PREFIX': 'moyai/product',
                   'MOYAI_NATIVE_OBJECT_PREFIX': 'moyai/native', 'MOYAI_DATABASE_POOL_SIZE': '4'},
        'substrateSandbox': {'enabled': True, 'atespace': atespace, 'atespaceUid': atespace_uid,
                             'template': template, 'actorPrefix': 'moyai',
                             'receiptPrefix': 'moyai/substrate', 'signingSecret': 'moyai-substrate-signing'},
    }
    namespace = {'apiVersion': 'v1', 'kind': 'Namespace', 'metadata': {'name': 'moyai', 'labels': {
        'ate.dev/api-access': 'true', 'istio-injection': 'disabled'},
        'annotations': {'argocd.argoproj.io/sync-options': 'Prune=false,Delete=false'}}}
    secrets = [{'apiVersion': 'onepassword.com/v1', 'kind': 'OnePasswordItem',
                'metadata': {'name': name, 'namespace': 'moyai',
                             'annotations': {'argocd.argoproj.io/sync-options': 'Prune=false,Delete=false'}},
                'spec': {'itemPath': 'vaults/antfarm.dev/items/' + name}}
               for name in ('moyai-runtime', 'moyai-s3', 'moyai-temporal', 'moyai-substrate-signing', 'moyai-pg-backups')]
    # Reuse the fleet's existing backup identity, with a new Moyai-only prefix.
    next(item for item in secrets if item['metadata']['name'] == 'moyai-pg-backups')['spec']['itemPath'] = (
        'vaults/antfarm.dev/items/langfuse-pg-backups')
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
            'podSelector': {'matchExpressions': [{'key': 'app', 'operator': 'NotIn', 'values': [SYNC_NAME]}]},
            'policyTypes': ['Ingress', 'Egress'],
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
                  for namespace, ports in [('ate-system', [443, 8443]), ('litellm', [4000]), ('minio', [9000]), ('istio-ingress', [443, 8443])]]],
        }}
    # Activation verifies the real public broker owner before enabling admission.
    # Allow only its observed LAN gateway /32 on TLS, not the whole LAN.
    policy['spec']['egress'].append({'to': [{'ipBlock': {'cidr': str(gateway) + '/32'}}],
                                      'ports': [{'port': 443, 'protocol': 'TCP'}]})
    app = {'apiVersion': 'argoproj.io/v1alpha1', 'kind': 'Application',
        'metadata': {'name': 'moyai', 'namespace': 'argocd'}, 'spec': {
            'project': 'default', 'destination': {'server': 'https://kubernetes.default.svc', 'namespace': 'moyai'},
            'sources': [
                {'repoURL': 'https://github.com/antfarm-dev/moyai.git', 'targetRevision': revision,
                 'path': 'charts/moyai', 'helm': {'releaseName': 'moyai', 'valuesObject': values}},
                {'repoURL': 'https://github.com/antfarm-dev/cosmo-fleet.git', 'targetRevision': 'main',
                 'path': 'apps/moyai/resources'}],
            'syncPolicy': {'automated': {'prune': True, 'selfHeal': True},
                           'syncOptions': ['CreateNamespace=true', 'ServerSideApply=true', 'PruneLast=true', 'RespectIgnoreDifferences=true']},
        }}
    app['spec'].update(application_options())
    app['spec']['ignoreDifferences'].append(bootstrap_options())
    return app, [namespace, *secrets, *cnpg_resources(), *registry_resources(), *bootstrap_resources(), route, policy]



def write_resources(output, resources):
    """Keep shared secret references reusable by prerequisite and full app stages."""
    output = Path(output)
    groups = {'secrets': [], 'database': [], 'registry-access': [], 'substrate-provisioning': [], 'resources': []}
    for obj in resources:
        kind, name = obj['kind'], obj['metadata']['name']
        if obj['metadata'].get('labels', {}).get('moyai.dev/substrate-bootstrap') == 'true':
            group = 'substrate-provisioning'
        elif obj['metadata'].get('labels', {}).get('moyai.dev/registry-access') == 'true':
            group = 'registry-access'
        elif kind in {'Namespace', 'OnePasswordItem'}:
            group = 'secrets'
        elif obj['apiVersion'] == 'postgresql.cnpg.io/v1' or name == 'moyai-postgres-management':
            group = 'database'
        else:
            group = 'resources'
        groups[group].append(obj)
    for group, objects in groups.items():
        path = output / group
        path.mkdir(parents=True, exist_ok=True)
        (path / 'resources.json').write_text(json.dumps({'apiVersion': 'v1', 'kind': 'List', 'items': objects}, indent=2) + '\n')
        bases = '  - ../secrets\n  - ../database\n  - ../registry-access\n  - ../substrate-provisioning\n' if group == 'resources' else ''
        (path / 'kustomization.yaml').write_text('resources:\n' + bases + '  - resources.json\n')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ('revision', 'image', 'atespace', 'atespace-uid', 'template', 'model', 'output'):
        parser.add_argument('--' + arg, required=True)
    parser.add_argument('--pull-secret', default=PULL_SECRET)
    parser.add_argument('--broker-egress-ip', default='192.168.2.245',
                        help='Current local DNS / Gateway address for the public broker-origin activation check')
    args = vars(parser.parse_args())
    output = Path(args.pop('output'))
    app, resources = render(**args)
    write_resources(output, resources)
    (output / 'moyai-app.yaml').write_text(json.dumps(app, indent=2) + '\n')


if __name__ == '__main__':
    main()
