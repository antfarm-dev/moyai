"""Operator-only, read-only flag inspection; does not prove policy enforcement."""
import base64
import json
import subprocess

FLAG = 'ATE_API_EXPERIMENTAL_ENABLE_AUTHZ'


def classify(value):
    value = value.lower()
    if value in ('true', '1'):
        return 'enabled'
    if value in ('false', '0', ''):
        return 'disabled'
    return 'unknown'


def effective(container, read_source):
    for arg in reversed(container.get('command', []) + container.get('args', [])):
        if arg == '--experimental-enable-authz':
            return 'enabled'
        if arg.startswith('--experimental-enable-authz='):
            return classify(arg.partition('=')[2])
    for entry in reversed(container.get('env', [])):
        if entry.get('name') == FLAG:
            return classify(entry['value']) if isinstance(entry.get('value'), str) else 'unknown'
    value = ''
    for entry in container.get('envFrom', []):
        prefix = entry.get('prefix', '')
        kind = 'configmap' if 'configMapRef' in entry else 'secret' if 'secretRef' in entry else None
        if kind is None or not isinstance(prefix, str):
            return 'unknown'
        if not FLAG.startswith(prefix):
            continue
        reference = entry['configMapRef' if kind == 'configmap' else 'secretRef']
        key = FLAG[len(prefix):]
        data = read_source(kind, reference['name'], reference.get('optional', False), key)
        if data is None:
            return 'unknown'
        if key in data:
            value = data[key]
    return classify(value) if isinstance(value, str) else 'unknown'


def kubectl(*args):
    result = subprocess.run(['kubectl', '-n', 'ate-system', *args, '-o', 'json'],
                            capture_output=True, text=True, check=False)
    if result.returncode:
        return None
    if not result.stdout.strip():
        return {}
    try:
        return json.loads(result.stdout)
    except ValueError:
        return None


def read_source(kind, name, optional, key):
    obj = kubectl('get', kind, name, *(['--ignore-not-found'] if optional else []))
    if obj is None:
        # Inaccessible or malformed sources must never imply disabled.
        return None
    data = obj.get('data', {})
    if kind == 'secret':
        try:
            # Decode only the relevant key; never print or return unrelated secret values.
            return {k: base64.b64decode(value, validate=True).decode() for k, value in data.items() if k == key}
        except (ValueError, UnicodeDecodeError):
            return None
    return {k: value for k, value in data.items() if k == key}


def main():
    deployment = kubectl('get', 'deployment', 'ate-api-server')
    try:
        container = next(c for c in deployment['spec']['template']['spec']['containers'] if c['name'] == 'ate-api-server')
        status = effective(container, read_source)
    except (KeyError, TypeError, StopIteration):
        status = 'unknown'
    print(f'Authorization flag: {status}. This does not verify atespace policy enforcement.')
    return {'enabled': 0, 'disabled': 1, 'unknown': 2}[status]


if __name__ == '__main__':
    raise SystemExit(main())
