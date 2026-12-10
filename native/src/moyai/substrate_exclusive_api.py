"""Require the configured worker to be the only explicit atespace principal.

Global Substrate owners inherit access and remain trusted administrators.
"""
import re

import jwt
from pydantic_ai.workspaces import WorkspaceUnavailableError


class ExclusiveSubstrateAPI:
    def __init__(self, api, atespace, worker_identity, *, atespace_uid):
        if not isinstance(worker_identity, str) or not re.fullmatch(
            r'user:system:serviceaccount:[a-z0-9]([-a-z0-9]*[a-z0-9])?:[a-z0-9]([-a-z0-9]*[a-z0-9])?', worker_identity,
        ):
            raise ValueError('Invalid Substrate worker identity')
        if not isinstance(atespace_uid, str) or not atespace_uid:
            raise ValueError('Substrate atespace UID is required')
        self.api, self.atespace, self.worker_identity = api, atespace, worker_identity
        self.atespace_uid = atespace_uid

    async def call(self, method, request):
        try:
            claims = jwt.decode(self.api.token(), options={'verify_signature': False, 'verify_exp': False})
        except (jwt.PyJWTError, ValueError, TypeError):
            raise WorkspaceUnavailableError('Substrate worker token identity is invalid') from None
        if claims.get('sub') != self.worker_identity.removeprefix('user:'):
            raise WorkspaceUnavailableError('Substrate worker token identity does not match')
        space = await self.api.call('GetAtespace', {'atespace': {'name': self.atespace}})
        metadata = space.get('metadata', {}) if isinstance(space, dict) else {}
        if (not isinstance(metadata, dict) or metadata.get('name') != self.atespace
                or metadata.get('uid') != self.atespace_uid):
            raise WorkspaceUnavailableError('Substrate atespace identity changed')
        policy = await self.api.call('GetAtespaceAccessPolicy', {'atespace': {'name': self.atespace}, 'name': 'default'})
        bindings = policy.get('bindings') if isinstance(policy, dict) else None
        if bindings != [{'role': 'editor', 'members': [self.worker_identity]}]:
            raise WorkspaceUnavailableError('Substrate atespace policy is not exclusive')
        return await self.api.call(method, request)
