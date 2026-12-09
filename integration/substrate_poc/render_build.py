"""Render draft Kaniko build resources; never apply them to a cluster."""
import argparse
import hashlib
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
KANIKO = 'ghcr.io/osscontainertools/kaniko@sha256:2fa20b0a4b40c7db72b479d57e55c2cf79f2178533b2d3bcbd129d6bd3c087ed'
PYTHON = 'python:3.13-slim@sha256:e48f59cdba69a3cbd9ed2cf0f348d90d45a8d350d98134cf1070bc106ee9ed90'
BROKER = ['Dockerfile', 'requirements.lock', 'ateapi_pb2.py', 'bootstrap.py', 'guest_client.py', 'main.py', 'policy.py', 'service.py', 'upstream.py']
GUEST = ['Dockerfile', 'requirements.lock', 'auth.py', 'main.py', 'server.py', 'workspace.py']
DRIVER = {
    'Dockerfile': 'integration/substrate_poc/driver.Dockerfile',
    'native/src/moyai/substrate_control.py': 'native/src/moyai/substrate_control.py',
    'native/src/moyai/substrate_workspace.py': 'native/src/moyai/substrate_workspace.py',
    'integration/substrate_poc/live_isolation.py': 'integration/substrate_poc/live_isolation.py',
    'integration/substrate_poc/cleanup.py': 'integration/substrate_poc/cleanup.py',
}


def render(registry, tag):
    if registry != '10.43.250.50:5000' or not re.fullmatch(r'test-[0-9a-f]{6,32}', tag):
        raise ValueError('Expected the fleet registry service and a unique test-hex tag')
    resources = []
    for name, files in [('broker', {p: 'integration/substrate_poc/broker/' + p for p in BROKER}),
                        ('guest', {p: 'integration/substrate_poc/guest/' + p for p in GUEST}), ('driver', DRIVER)]:
        contents = {path: (ROOT / source).read_text() for path, source in files.items()}
        source_hash = hashlib.sha256(json.dumps(contents, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
        data = {f'f{i}': contents[path] for i, path in enumerate(files)}
        items = [{'key': f'f{i}', 'path': path} for i, path in enumerate(files)]
        objname = f'moyai-{name}-{tag}'
        metadata = {'name': objname, 'namespace': 'ax-build', 'annotations': {'moyai.dev/source-sha256': source_hash}}
        copy_script = ('from pathlib import Path; import shutil; paths=' + repr(list(files)) + '\n'
                       'for p in paths:\n'
                       ' d=Path("/build-context")/p; d.parent.mkdir(parents=True, exist_ok=True); '
                       'shutil.copyfile(Path("/projected")/p, d, follow_symlinks=True)')
        resources.append({'apiVersion': 'v1', 'kind': 'ConfigMap', 'metadata': metadata, 'data': data})
        resources.append({'apiVersion': 'batch/v1', 'kind': 'Job', 'metadata': metadata,
            'spec': {'backoffLimit': 0, 'activeDeadlineSeconds': 1800, 'template': {
                'metadata': {'labels': {'app': 'image-build'}}, 'spec': {'restartPolicy': 'Never',
                    'automountServiceAccountToken': False,
                    'nodeSelector': {'kubernetes.io/arch': 'amd64'},
                    'initContainers': [{'name': 'materialize-context', 'image': PYTHON,
                        'command': ['python', '-c'], 'args': [copy_script],
                        'securityContext': {'allowPrivilegeEscalation': False, 'capabilities': {'drop': ['ALL']}},
                        'resources': {'requests': {'cpu': '10m', 'memory': '32Mi'}, 'limits': {'cpu': '100m', 'memory': '128Mi'}},
                        'volumeMounts': [{'name': 'source', 'mountPath': '/projected', 'readOnly': True},
                                         {'name': 'context', 'mountPath': '/build-context'}]}],
                    'containers': [{'name': 'kaniko', 'image': KANIKO,
                        'args': ['--context=dir:///build-context', '--dockerfile=Dockerfile',
                                 f'--destination={registry}/moyai-poc/{name}:{tag}', '--insecure',
                                 '--custom-platform=linux/amd64'],
                        'resources': {'requests': {'cpu': '1', 'memory': '2Gi', 'ephemeral-storage': '5Gi'},
                                      'limits': {'cpu': '2', 'memory': '4Gi', 'ephemeral-storage': '10Gi'}},
                        'volumeMounts': [{'name': 'context', 'mountPath': '/build-context', 'readOnly': True}]}],
                    'volumes': [{'name': 'source', 'configMap': {'name': objname, 'items': items}},
                                {'name': 'context', 'emptyDir': {'sizeLimit': '10Mi'}}]
                }}}})
    return resources


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--registry', required=True)
    parser.add_argument('--tag', required=True)
    args = parser.parse_args()
    print(json.dumps({'apiVersion': 'v1', 'kind': 'List', 'items': render(args.registry, args.tag)}, indent=2))


if __name__ == '__main__':
    main()
