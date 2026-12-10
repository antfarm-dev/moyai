"""Direct Substrate operations with a durable creation fence.

Allocation receipts fence uncertain creation across worker restarts. All callers
must validate the authorized session scope before constructing this adapter.
"""
import hashlib

import httpx
from grpclib.exceptions import GRPCError, StreamTerminatedError
from pydantic_ai.workspaces import WorkspaceUnavailableError

from .substrate_control import SubstrateControl


class DirectSubstrateControl(SubstrateControl):
    def __init__(self, endpoint, atespace, template, actor, *, api, guest_factory, receipts):
        super().__init__(endpoint, lambda: 'unused', atespace, template, actor)
        self.api = api
        self.guest_factory = guest_factory
        self.receipts = receipts
        self.receipt_identity = hashlib.sha256(
            f'{self.url}\0{atespace}\0{actor}'.encode(),
        ).hexdigest()

    def reference_identity(self):
        return super().reference_identity().replace('v1:', 'v2:', 1)

    async def _api_call(self, method, request):
        try:
            return await self.api.call(method, request)
        except (GRPCError, StreamTerminatedError, OSError, TimeoutError):
            raise WorkspaceUnavailableError("Substrate API request failed") from None

    async def _control(self, method, request):
        if method != 'CreateActor':
            return await self._api_call(method, request)
        if not await self.receipts.begin(self.receipt_identity):
            uid = await self.receipts.confirmed(self.receipt_identity)
            if not uid:
                raise WorkspaceUnavailableError('Substrate allocation already attempted; reconciliation required')
            actor = await self._api_call('GetActor', {'actor': {'atespace': self.atespace, 'name': self.actor}})
            metadata = actor.get('metadata', {}) if isinstance(actor, dict) else {}
            if (not isinstance(metadata, dict) or metadata.get('atespace') != self.atespace
                    or metadata.get('name') != self.actor or metadata.get('uid') != uid):
                raise WorkspaceUnavailableError('Substrate actor identity changed')
            return actor
        response = await self._api_call(method, request)
        metadata = response.get('metadata', {}) if isinstance(response, dict) else {}
        if (not isinstance(metadata, dict) or metadata.get('atespace') != self.atespace
                or metadata.get('name') != self.actor or not isinstance(metadata.get('uid'), str)
                or not metadata['uid']):
            raise WorkspaceUnavailableError('Substrate allocation outcome uncertain; reconciliation required')
        await self.receipts.confirm(self.receipt_identity, metadata['uid'])
        return response

    async def _guest(self, actor, path, payload):
        if self.guest_factory is None:
            raise WorkspaceUnavailableError('Substrate guest transport is unavailable')
        current = await self._api_call('GetActor', {'actor': {'atespace': self.atespace, 'name': self.actor}})
        metadata = current.get('metadata', {}) if isinstance(current, dict) else {}
        if (not isinstance(metadata, dict) or metadata.get('atespace') != self.atespace
                or metadata.get('name') != self.actor or metadata.get('uid') != actor.uid):
            raise WorkspaceUnavailableError('Substrate actor identity changed')
        try:
            return await self.guest_factory(self.atespace, self.actor, actor.uid)(path, payload)
        except (httpx.HTTPError, RuntimeError, ValueError, TypeError):
            raise WorkspaceUnavailableError('Substrate guest transport failed') from None


def direct_control(settings, actor):
    """Build a scoped worker control; projected token and key are re-read per use."""
    from pathlib import Path

    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    from .kubernetes_checkpoints import KubernetesCheckpoints
    from .substrate_api import SubstrateAPI
    from .substrate_exclusive_api import ExclusiveSubstrateAPI
    from .substrate_guest import SubstrateGuest
    from .substrate_receipts import SubstrateReceipts

    if not settings.artifact_bucket:
        raise ValueError('Substrate direct mode requires an object storage bucket')
    if not all((settings.substrate_api_url, settings.substrate_router_url, settings.substrate_token_file,
                settings.substrate_ca_file, settings.substrate_router_cert_file, settings.substrate_signing_key_file,
                settings.substrate_worker_identity, settings.substrate_atespace_uid)):
        raise ValueError('Substrate direct transport configuration is incomplete')
    raw_api = SubstrateAPI(settings.substrate_api_url, settings.substrate_ca_file, settings.substrate_token_file,
                           expected_subject=settings.substrate_worker_identity.removeprefix("user:"))
    api = ExclusiveSubstrateAPI(raw_api, settings.substrate_atespace, settings.substrate_worker_identity,
                                atespace_uid=settings.substrate_atespace_uid)
    receipts = SubstrateReceipts(KubernetesCheckpoints(settings), settings.substrate_receipt_prefix)
    def guest(space, name, uid):
        key = serialization.load_pem_private_key(Path(settings.substrate_signing_key_file).read_bytes(), password=None)
        if not isinstance(key, Ed25519PrivateKey):
            raise TypeError('Substrate guest signing key must be Ed25519')
        return SubstrateGuest(settings.substrate_router_url, f'{space}/{name}', uid, key,
                              settings.substrate_ca_file, client_cert=settings.substrate_router_cert_file)
    return DirectSubstrateControl(settings.substrate_api_url, settings.substrate_atespace,
                                  settings.substrate_template, actor, api=api, guest_factory=guest, receipts=receipts)
