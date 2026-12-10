"""Copy only GHCR pull auth from an approved named Secret; never log credentials.

Runs as a narrow Kubernetes ServiceAccount, not as Moyai. The target is an empty
GitOps-owned placeholder; this helper can get/patch it, but cannot create Secrets.
"""
from __future__ import annotations

import base64
import json
import ssl
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, HTTPSHandler, Request, build_opener

SOURCE_NAMESPACE = 'antfarm'
SOURCE_NAME = 'ghcr-pull-secret'
TARGET_NAMESPACE = 'moyai'
TARGET_NAME = 'ghcr-pull-secret'
TARGETS = {'moyai': TARGET_NAME, 'ate-system': 'moyai-ghcr-pull'}
SOURCE_ANNOTATION = 'moyai.dev/registry-source'
SOURCE_PATH = f'{SOURCE_NAMESPACE}/{SOURCE_NAME}'
SECRET_TYPE = 'kubernetes.io/dockerconfigjson'


def ghcr_config(source):
    if source.get('type') != SECRET_TYPE:
        raise ValueError('Source registry Secret has an unexpected type')
    try:
        raw = base64.b64decode(source['data']['.dockerconfigjson'], validate=True)
        config = json.loads(raw)
        matches = [v for k, v in config['auths'].items()
                   if k.rstrip('/') in {'ghcr.io', 'https://ghcr.io', 'https://ghcr.io/v1'}]
        if len(matches) != 1 or not isinstance(matches[0], dict):
            raise ValueError
        auth = matches[0]
        if auth.get('auth'):
            user, password = base64.b64decode(auth['auth'], validate=True).decode().split(':', 1)
        else:
            user, password = auth['username'], auth['password']
        if not isinstance(user, str) or not isinstance(password, str) or not user or not password:
            raise ValueError
        # Strip other registries, credential helpers and unrelated source fields.
        basic = base64.b64encode(f'{user}:{password}'.encode()).decode()
        payload = json.dumps({'auths': {'ghcr.io': {'auth': basic}}}, sort_keys=True).encode()
        return base64.b64encode(payload).decode()
    except (KeyError, TypeError, ValueError, AttributeError):
        raise ValueError('Source Secret does not contain one valid GHCR credential') from None


def synchronize(api, *, target_namespace=TARGET_NAMESPACE):
    if target_namespace not in TARGETS:
        raise ValueError('Unapproved registry Secret destination')
    target_name = TARGETS[target_namespace]
    source = api('GET', SOURCE_NAMESPACE, SOURCE_NAME)
    encoded = ghcr_config(source)
    target = api('GET', target_namespace, target_name)
    metadata = target.get('metadata', {})
    if (target.get('type') != SECRET_TYPE
            or metadata.get('annotations', {}).get(SOURCE_ANNOTATION) != SOURCE_PATH
            or not metadata.get('resourceVersion')):
        raise ValueError('Target must be the explicitly marked GitOps-owned registry Secret')
    if target.get('data', {}).get('.dockerconfigjson') == encoded:
        return False
    api('PATCH', target_namespace, target_name, {
        'metadata': {'resourceVersion': metadata['resourceVersion']},
        'data': {'.dockerconfigjson': encoded},
    })
    return True


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise RuntimeError('Refusing Kubernetes API redirect')


class KubernetesHTTPError(RuntimeError):
    def __init__(self, status):
        super().__init__(f'Kubernetes HTTP status {status}')
        self.status = status


class KubernetesAPI:
    def __init__(self):
        self.directory = Path('/var/run/kube')
        context = ssl.create_default_context(cafile=str(self.directory / 'ca.crt'))
        self.opener = build_opener(HTTPSHandler(context=context), NoRedirect())

    def __call__(self, method, namespace, name, body=None, *, resource='secrets'):
        # Fixed endpoint/path inputs: no redirected/external token forwarding.
        if resource not in {'secrets', 'configmaps', 'jobs'}:
            raise ValueError('Unsupported Kubernetes resource')
        prefix = 'apis/batch/v1' if resource == 'jobs' else 'api/v1'
        endpoint = f'https://kubernetes.default.svc/{prefix}/namespaces/{namespace}/{resource}/{name}'
        token = (self.directory / 'token').read_text().strip()
        request = Request(endpoint, method=method, headers={
            'Authorization': f'Bearer {token}', 'Accept': 'application/json',
            'Content-Type': 'application/merge-patch+json',
        }, data=json.dumps(body).encode() if body is not None else None)
        try:
            with self.opener.open(request, timeout=15) as response:
                raw = response.read(2 * 1024 * 1024 + 1)
                if len(raw) > 2 * 1024 * 1024:
                    raise ValueError('Kubernetes Secret response exceeds size limit')
                return json.loads(raw)
        except HTTPError as error:
            # Error bodies can echo Secret fields. Never log them or the request.
            raise KubernetesHTTPError(error.code) from None


def main():
    try:
        api = KubernetesAPI()
        changes = [synchronize(api, target_namespace=namespace) for namespace in TARGETS]
        changed = any(changes)
    except (OSError, RuntimeError, ValueError, TypeError, KeyError, AttributeError):
        # Do not reveal Secret/API/transport response bodies or exception text.
        raise SystemExit('Registry Secret synchronization failed; check source/target existence, type and scoped RBAC') from None
    print('GHCR pull credential synchronized' if changed else 'GHCR pull credential unchanged')


if __name__ == '__main__':
    main()
