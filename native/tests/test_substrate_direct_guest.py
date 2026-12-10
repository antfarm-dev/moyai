import base64
import hashlib

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey


@pytest.mark.asyncio
async def test_signed_guest_request_binds_uid_and_rejects_redirect():
    from moyai.substrate_guest import SubstrateGuest
    key = Ed25519PrivateKey.generate()
    async def handler(request):
        assert request.headers['ate-target-actor'] == 'space/actor'
        assert request.headers['x-actor'] == 'actor-uid'
        canonical = '\n'.join((request.headers['x-actor'], request.headers['x-time'], request.headers['x-nonce'],
                              'POST', request.url.path, hashlib.sha256(request.content).hexdigest())).encode()
        key.public_key().verify(base64.b64decode(request.headers['x-signature']), canonical)
        return httpx.Response(302, headers={'location': 'https://elsewhere.invalid'})
    guest = SubstrateGuest('https://router.example', 'space/actor', 'actor-uid', key, '/ca', transport=httpx.MockTransport(handler))
    with pytest.raises(RuntimeError):
        await guest('/file/read', {'path': 'file'})


def test_guest_transport_requires_verified_origin_and_client_identity():
    from moyai.substrate_guest import SubstrateGuest
    key = Ed25519PrivateKey.generate()
    with pytest.raises(ValueError):
        SubstrateGuest('http://router.example', 'space/actor', 'uid', key, '/ca')
    with pytest.raises(ValueError):
        SubstrateGuest('https://router.example', 'space/actor', 'uid', key, '/ca')


@pytest.mark.asyncio
async def test_guest_rejects_oversized_response():
    from moyai.substrate_guest import SubstrateGuest
    async def handler(request):
        return httpx.Response(200, content=b'x' * (3 * 1024 * 1024 + 1))
    guest = SubstrateGuest('https://router.example', 'space/actor', 'uid', Ed25519PrivateKey.generate(), '/ca', transport=httpx.MockTransport(handler))
    with pytest.raises(RuntimeError, match='too large'):
        await guest('/file/read', {})


@pytest.mark.asyncio
async def test_guest_loads_projected_client_certificate(monkeypatch):
    from unittest.mock import MagicMock

    from moyai import substrate_guest
    context = MagicMock()
    monkeypatch.setattr(substrate_guest.ssl, 'create_default_context', lambda *, cafile: context)
    def stop(**kwargs):
        raise RuntimeError('stop after TLS setup')
    monkeypatch.setattr(substrate_guest.httpx, 'AsyncClient', stop)
    guest = substrate_guest.SubstrateGuest('https://router.example', 'space/actor', 'uid', Ed25519PrivateKey.generate(), '/ca', client_cert='/identity/bundle.pem')
    with pytest.raises(RuntimeError, match='stop after TLS setup'):
        await guest('/file/read', {})
    context.load_cert_chain.assert_called_once_with('/identity/bundle.pem')
