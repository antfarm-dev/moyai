"""Immutable object-store creation fences for Substrate actor allocations."""
import json
import re

from pydantic_ai.workspaces import WorkspaceUnavailableError

from .kubernetes_checkpoints import CheckpointConflict


class SubstrateReceipts:
    def __init__(self, store, prefix):
        if not isinstance(prefix, str) or not re.fullmatch(r'[A-Za-z0-9_-]+(?:/[A-Za-z0-9_-]+)*', prefix):
            raise ValueError('Invalid Substrate receipt prefix')
        self.store = store
        self.prefix = prefix

    def key(self, identity, state):
        if not isinstance(identity, str) or not re.fullmatch(r'[0-9a-f]{64}', identity):
            raise ValueError('Invalid Substrate receipt identity')
        if state not in {'pending', 'confirmed'}:
            raise ValueError('Invalid Substrate receipt state')
        return f'{self.prefix}/substrate-allocations/{identity}/{state}.json'

    async def _write(self, identity, state, value):
        await self.store.s3('put_object', Bucket=self.store.bucket, Key=self.key(identity, state),
                            Body=json.dumps(value).encode(), ContentType='application/json',
                            ServerSideEncryption='AES256', IfNoneMatch='*')

    async def begin(self, identity):
        try:
            await self._write(identity, 'pending', {'version': 1, 'identity': identity})
        except CheckpointConflict:
            return False
        return True

    async def confirm(self, identity, uid):
        if not isinstance(uid, str) or not uid:
            raise ValueError('Invalid Substrate actor UID')
        await self._write(identity, 'confirmed', {'version': 1, 'identity': identity, 'uid': uid})

    async def confirmed(self, identity):
        try:
            value = await self.store.s3('get_object', Bucket=self.store.bucket, Key=self.key(identity, 'confirmed'))
        except WorkspaceUnavailableError:
            return None
        if (not isinstance(value, dict) or value.get('version') != 1 or value.get('identity') != identity
                or not isinstance(value.get('uid'), str) or not value['uid']):
            raise WorkspaceUnavailableError('Invalid Substrate allocation receipt')
        return value['uid']
