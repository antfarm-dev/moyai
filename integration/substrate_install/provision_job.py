"""Privileged one-shot GitOps provisioning with durable mutation fences.

Runs in ate-system as the existing bootstrap owner, never the application worker.
Private signing material stays in memory. Only public identities enter the receipt.
"""
import argparse
import asyncio
import base64
import hashlib
import json
import time

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from .provision import plan, provision
from .sync_registry_secret import KubernetesAPI, KubernetesHTTPError

STATE_NAME = 'moyai-substrate-state'
STATE_NAMESPACE = 'ate-system'
STATE_MARKER = 'moyai.dev/provisioning-state'


class Receipt:
    def __init__(self, kube):
        self.kube = kube
        value = kube('GET', STATE_NAMESPACE, STATE_NAME, resource='configmaps')
        metadata = value.get('metadata', {})
        if (metadata.get('annotations', {}).get(STATE_MARKER) != 'v1'
                or not metadata.get('uid') or not metadata.get('resourceVersion')):
            raise ValueError('Missing or unmarked provisioning receipt')
        self.uid, self.version = metadata['uid'], metadata['resourceVersion']
        self.state = json.loads(value['data']['state.json'])
        if not isinstance(self.state, dict) or self.state.get('version') != 1:
            raise ValueError('Invalid provisioning receipt schema')

    def write(self, state):
        value = self.kube('PATCH', STATE_NAMESPACE, STATE_NAME, {
            'metadata': {'resourceVersion': self.version},
            'data': {'state.json': json.dumps(state, sort_keys=True)},
        }, resource='configmaps')
        metadata = value.get('metadata', {})
        if metadata.get('uid') != self.uid or not metadata.get('resourceVersion'):
            raise ValueError('Provisioning receipt was replaced or its write was not confirmed')
        self.version, self.state = metadata['resourceVersion'], state


def public_key(secret):
    raw = base64.b64decode(secret['data']['signing-key.pem'], validate=True)
    key = serialization.load_pem_private_key(raw, password=None)
    if not isinstance(key, Ed25519PrivateKey):
        raise TypeError('The configured signing item is not Ed25519')
    return base64.b64encode(key.public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw)).decode()


async def wait_inputs(kube, mirror_name, *, timeout=300):
    deadline = time.monotonic() + timeout
    while True:
        try:
            mirror = kube('GET', 'antfarm', mirror_name, resource='jobs')
            conditions = mirror.get('status', {}).get('conditions', [])
            if any(c.get('type') == 'Failed' and c.get('status') == 'True' for c in conditions):
                raise ValueError('Guest mirror failed; provisioning is blocked')
            if any(c.get('type') == 'Complete' and c.get('status') == 'True' for c in conditions):
                secret = kube('GET', 'moyai', 'moyai-substrate-signing')
                return public_key(secret)
        except KubernetesHTTPError as error:
            if error.status != 404:
                raise
        if time.monotonic() >= deadline:
            raise ValueError('Timed out waiting for the mirror and signing item')
        await asyncio.sleep(3)


async def reconcile(api, desired, receipt, *, recovery_uid=None):
    fingerprint = hashlib.sha256(json.dumps(desired, sort_keys=True).encode()).hexdigest()
    state = receipt.state
    phase = state.get('phase')
    if phase not in {'empty', 'pending', 'complete'}:
        raise ValueError('Unknown provisioning receipt phase')
    if phase != 'empty' and state.get('plan_sha256') != fingerprint:
        raise ValueError('Provisioning generation changed; approve a separate key/image rotation')
    if phase == 'pending' and not recovery_uid:
        raise ValueError('An earlier mutation is uncertain; reconcile identity before an explicit recovery')
    pinned_uid = state.get('atespace_uid')
    if recovery_uid and pinned_uid and recovery_uid != pinned_uid:
        raise ValueError('Recovery UID differs from the recorded atespace')
    if phase == 'complete':
        if not pinned_uid:
            raise ValueError('Completed receipt lacks atespace identity')
        result = await provision(api, desired, expected_uid=pinned_uid, verify_only=True)
        if result != state.get('result'):
            raise ValueError('Previously provisioned resource identity changed')
        return result

    async def before_mutation(method, uid):
        receipt.write({'version': 1, 'phase': 'pending', 'operation': method,
                       'plan_sha256': fingerprint, 'atespace_uid': uid})

    result = await provision(api, desired, expected_uid=recovery_uid,
                             on_mutation=before_mutation)
    receipt.write({'version': 1, 'phase': 'complete', 'plan_sha256': fingerprint,
                   'atespace_uid': result['atespace_uid'], 'result': result})
    return result


async def run(args):
    from moyai.substrate_api import SubstrateAPI
    kube = KubernetesAPI()
    key = await wait_inputs(kube, args.mirror_name)
    desired = plan('moyai-local', 'user:system:serviceaccount:moyai:moyai-worker', args.guest_image, key)
    api = SubstrateAPI('https://api.ate-system.svc:443', '/run/substrate-ca/trust-bundle.pem',
                       '/run/substrate/token',
                       expected_subject='system:serviceaccount:ate-system:substrate-bootstrap-owner')
    result = await reconcile(api, desired, Receipt(kube), recovery_uid=args.recovery_uid)
    print(json.dumps(result, sort_keys=True))  # Public resource identities only.


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--guest-image', required=True)
    parser.add_argument('--mirror-name', required=True)
    parser.add_argument('--recovery-uid', help='Explicit reviewed recovery only; never set automatically')
    args = parser.parse_args()
    try:
        asyncio.run(run(args))
    except Exception:  # noqa: BLE001 -- provider errors may echo private input; do not print exception bodies.
        raise SystemExit('Substrate provisioning stopped; inspect public receipt/Job status and reconcile before retrying') from None


if __name__ == '__main__':
    main()
