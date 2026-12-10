"""Operator-run creation of an exclusive Moyai atespace and versioned guest template.

Never overwrite, adopt, delete, or automatically retry uncertain mutations.
The elevated provisioning identity is never included in the Moyai deployment.
"""
import argparse
import asyncio
import base64
import hashlib
import json
import re

from grpclib.const import Status
from grpclib.exceptions import GRPCError

from .render_fleet import IMAGE, NAME


def plan(atespace, worker_identity, guest_image, public_key):
    if not re.fullmatch(NAME, atespace) or not re.fullmatch(IMAGE, guest_image):
        raise ValueError('Valid atespace and digest-pinned guest image are required')
    if not re.fullmatch(r'user:system:serviceaccount:' + NAME + ':' + NAME, worker_identity):
        raise ValueError('An explicit worker service-account identity is required')
    try:
        if len(base64.b64decode(public_key, validate=True)) != 32:
            raise ValueError
    except (ValueError, TypeError):
        raise ValueError('An Ed25519 public key encoded as base64 raw bytes is required') from None
    template = {
        'metadata': {'atespace': atespace},
        'worker_selector': {'match_labels': {'substrate.worker.sandbox_class': 'gvisor',
                                            'substrate.worker.name': 'gvisor-large'}},
        'containers': [{'name': 'workspace', 'image': guest_image,
                        'command': ['python', '/opt/guest/main.py'], 'workdir': '/workspace',
                        'env': [{'name': 'MOYAI_GUEST_PUBLIC_KEY', 'value': public_key}]}],
        'resources': {'memory': '768Mi', 'cpu': '1000m'},
        # Synthetic public-network coding tasks only. No metadata, LAN, pod/service
        # CIDRs, or credential-bearing access to LiteLLM/MinIO from the actor.
        'golden_egress_policy': {'rules': [{'to': {'cidr': '0.0.0.0/0', 'except': [
            '0.0.0.0/8', '10.0.0.0/8', '100.64.0.0/10', '127.0.0.0/8', '169.254.0.0/16',
            '172.16.0.0/12', '192.168.0.0/16', '198.18.0.0/15', '224.0.0.0/4', '240.0.0.0/4']},
            'ports': [{'protocol': 'TCP', 'port': 443}, {'protocol': 'TCP', 'port': 80}]}]},
    }
    # New image or signing key means a new immutable template. Never edit the
    # old template while sessions still refer to its actor/key generation.
    version = hashlib.sha256(json.dumps(template, sort_keys=True).encode()).hexdigest()[:16]
    template['metadata']['name'] = 'moyai-guest-' + version
    return {'atespace': atespace, 'policy': {'metadata': {'name': 'default'},
            'bindings': [{'role': 'editor', 'members': [worker_identity]}]}, 'template': template}


def identity(value, *, name, atespace=None, uid=None):
    metadata = value.get('metadata', {}) if isinstance(value, dict) else {}
    if (metadata.get('name') != name or not metadata.get('uid')
            or atespace is not None and metadata.get('atespace') != atespace
            or uid is not None and metadata['uid'] != uid):
        raise ValueError('Unexpected Substrate resource identity; reconcile manually')
    return metadata['uid']


async def provision(api, desired, *, expected_uid=None):
    space = desired['atespace']
    created = False
    try:
        result = await api.call('GetAtespace', {'atespace': {'name': space}})
    except GRPCError as error:
        if error.status != Status.NOT_FOUND or expected_uid:
            raise
        result = await api.call('CreateAtespace', {'atespace': {'metadata': {'name': space}}})
        created = True
    uid = identity(result, name=space, uid=expected_uid)
    if not created and not expected_uid:
        raise ValueError('Existing atespace requires an explicit expected UID; refusing adoption')
    if created:
        policy = await api.call('CreateAtespaceAccessPolicy', {
            'atespace': {'name': space}, 'access_policy': desired['policy']})
    else:
        policy = await api.call('GetAtespaceAccessPolicy', {'atespace': {'name': space}, 'name': 'default'})
    if policy.get('bindings') != desired['policy']['bindings']:
        raise ValueError('Atespace policy differs; refusing to overwrite it')
    name = desired['template']['metadata']['name']
    try:
        template = await api.call('GetActorTemplate', {'actor_template': {'atespace': space, 'name': name}})
    except GRPCError as error:
        if error.status != Status.NOT_FOUND:
            raise
        template = await api.call('CreateActorTemplate', {'actor_template': desired['template']})
    template_uid = identity(template, atespace=space, name=name)
    # UID/name alone is not proof of the intended executable/key/egress definition.
    for field in ('containers', 'worker_selector', 'resources', 'golden_egress_policy'):
        if template.get(field) != desired['template'][field]:
            raise ValueError('Template definition differs; reconcile manually')
    return {'atespace': space, 'atespace_uid': uid, 'template': name, 'template_uid': template_uid}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('atespace', 'worker-identity', 'guest-image', 'public-key'):
        parser.add_argument('--' + name, required=True)
    parser.add_argument('--apply', action='store_true', help='Explicitly create resources (operator only)')
    parser.add_argument('--expected-uid', help='Required to verify an already provisioned atespace')
    parser.add_argument('--api-url')
    parser.add_argument('--ca-file')
    parser.add_argument('--token-file')
    args = parser.parse_args()
    desired = plan(args.atespace, args.worker_identity, args.guest_image, args.public_key)
    if not args.apply:
        print(json.dumps(desired, indent=2))
        return
    if not all((args.api_url, args.ca_file, args.token_file)):
        parser.error('--apply requires --api-url, --ca-file and --token-file')
    from moyai.substrate_api import SubstrateAPI
    api = SubstrateAPI(args.api_url, args.ca_file, args.token_file)
    print(json.dumps(asyncio.run(provision(api, desired, expected_uid=args.expected_uid)), indent=2))


if __name__ == '__main__':
    main()
