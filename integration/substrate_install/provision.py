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

from .contracts import IMAGE, NAME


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
    from google.protobuf.json_format import MessageToDict
    from moyai import substrate_ateapi_pb2 as pb

    from integration.substrate_poc.broker.bootstrap import actor_template

    # Reuse the live-tested template: projected actor UID and wakeup probe are
    # required by the signed guest. Validate against the pinned wire schema,
    # including protobuf's canonical int64-as-string JSON representation.
    template = actor_template(atespace, 'pending', guest_image, public_key, None,
                              'substrate.worker.name', 'gvisor-large')
    del template['metadata']['name']
    template = MessageToDict(pb.ActorTemplate(**template), preserving_proto_field_name=True)
    # No actor egress policy is granted in this initial synthetic-shell rollout.
    # Substrate egress rules are hostname policies, NOT Kubernetes CIDR rules.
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


async def provision(api, desired, *, expected_uid=None, on_mutation=None, verify_only=False):
    space = desired['atespace']
    created = False
    try:
        result = await api.call('GetAtespace', {'atespace': {'name': space}})
    except GRPCError as error:
        if error.status != Status.NOT_FOUND or expected_uid:
            raise
        if verify_only:
            raise ValueError('Verification cannot create an atespace')
        if on_mutation:
            await on_mutation('CreateAtespace', None)
        result = await api.call('CreateAtespace', {'atespace': {'metadata': {'name': space}}})
        created = True
    uid = identity(result, name=space, uid=expected_uid)
    if not created and not expected_uid:
        raise ValueError('Existing atespace requires an explicit expected UID; refusing adoption')
    if created:
        if on_mutation:
            await on_mutation('CreateAtespaceAccessPolicy', uid)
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
        if verify_only:
            raise ValueError('Previously provisioned template is missing; refusing recreation')
        if on_mutation:
            await on_mutation('CreateActorTemplate', uid)
        template = await api.call('CreateActorTemplate', {'actor_template': desired['template']})
    template_uid = identity(template, atespace=space, name=name)
    # UID/name alone is not proof of the intended executable/key/egress definition.
    for field in ('containers', 'worker_selector', 'resources', 'volumes', 'snapshot_config'):
        if template.get(field) != desired['template'][field]:
            raise ValueError('Template definition differs; reconcile manually')
    if template.get('golden_egress_policy') != desired['template'].get('golden_egress_policy'):
        raise ValueError('Unexpected template egress policy; reconcile manually')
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
