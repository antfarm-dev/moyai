"""The entrypoint must use per-session ownership and per-actor guest routes."""
from importlib import import_module
from unittest.mock import AsyncMock


async def test_broker_factory_wires_authenticated_principals_to_distinct_actors():
    main = import_module('main')
    assert hasattr(main, 'build_multi_app'), 'entrypoint has no multi-session wiring'
    async def upstream(method, request):
        ref = request['actor'].get('metadata', request['actor'])
        return {'metadata': {**ref, 'uid': 'uid-' + ref['name']}}
    guest = AsyncMock(return_value={'ok': True})
    app = main.build_multi_app('space', 'guest', {'alice': 'actor-a', 'bob': 'actor-b'}, upstream, guest, lambda: {'alice': 'token-a', 'bob': 'token-b'})
    import httpx
    create = lambda name: {'actor': {'metadata': {'atespace': 'space', 'name': name}, 'actor_template': {'atespace': 'space', 'name': 'guest'}}}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='https://broker') as client:
        for token, name in [('token-a', 'actor-a'), ('token-b', 'actor-b')]:
            assert (await client.post('/control', headers={'Authorization': 'Bearer '+token}, json={'method': 'CreateActor', 'request': create(name)})).status_code == 200
        response = await client.post('/guest', headers={'Authorization': 'Bearer token-a'}, json={'uid': 'uid-actor-b', 'path': '/file/read', 'payload': {}})
    assert response.status_code == 403
    guest.assert_not_awaited()


async def test_prepare_uses_configured_principals_and_tokens(monkeypatch, tmp_path):
    import json
    main = import_module('main')
    token_a, token_b = tmp_path / 'a', tmp_path / 'b'
    operator = tmp_path / 'operator'
    operator.write_text('operator-token')
    token_a.write_text('token-a')
    token_b.write_text('token-b')
    config = tmp_path / 'principals.json'
    config.write_text(json.dumps({'alice': {'actor': 'actor-a', 'token_file': str(token_a)}, 'bob': {'actor': 'actor-b', 'token_file': str(token_b)}}))
    for key, value in {'POC_ATESPACE': 'moyai-poc-123456789abc', 'POC_EXISTING_ATESPACE_UID': 'space-uid', 'POC_GUEST_IMAGE': 'example@sha256:'+'a'*64, 'POC_SESSION_CONFIG_FILE': str(config), 'POC_OPERATOR_TOKEN_FILE': str(operator), 'POC_GUEST_SIGNING_KEY_FILE': '/unused', 'POC_SUBSTRATE_API': 'https://upstream', 'POC_SUBSTRATE_CA_FILE': '/unused', 'POC_SUBSTRATE_TOKEN_FILE': '/unused', 'POC_ROUTER_URL': 'https://router'}.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr(main, 'load_key', lambda path: (object(), 'public'))
    class Upstream:
        def __init__(self, *args): self.deleted = False
        async def call(self, method, request):
            from grpclib.const import Status
            from grpclib.exceptions import GRPCError
            if method == 'DeleteActor':
                self.deleted = True
            if method == 'GetActor' and self.deleted:
                raise GRPCError(Status.NOT_FOUND)
            ref = request['actor'].get('metadata', request['actor'])
            return {'metadata': {**ref, 'uid': 'uid-'+ref['name']}}
    class Resources:
        def __init__(self, *args, **kwargs): pass
        async def create(self): pass
        async def delete(self): pass
    monkeypatch.setattr(main, 'ClientConfig', Upstream)
    monkeypatch.setattr(main, 'TestResources', Resources)
    app = await main.prepare()
    import httpx
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='https://broker') as client:
        create = {'actor': {'metadata': {'atespace': 'moyai-poc-123456789abc', 'name': 'actor-a'}, 'actor_template': {'atespace': 'moyai-poc-123456789abc', 'name': 'guest'}}}
        response = await client.post('/control', headers={'Authorization': 'Bearer token-a'}, json={'method': 'CreateActor', 'request': create})
        assert response.status_code == 200
        denied = await client.post('/control', headers={'Authorization': 'Bearer token-b'}, json={'method': 'GetActor', 'request': {'actor': {'atespace': 'moyai-poc-123456789abc', 'name': 'actor-a'}}})
        assert denied.status_code == 403
        assert (await client.post('/cleanup', headers={'Authorization': 'Bearer token-a'}, json={})).status_code == 200
        assert (await client.post('/admin/cleanup', headers={'Authorization': 'Bearer operator-token'}, json={})).status_code == 200


async def test_missing_operator_credential_does_not_create_resources(monkeypatch, tmp_path):
    import json
    import pytest
    main = import_module('main')
    a, b = tmp_path / 'a', tmp_path / 'b'
    a.write_text('a')
    b.write_text('b')
    config = tmp_path / 'config'
    config.write_text(json.dumps({'a': {'actor': 'actor-a', 'token_file': str(a)}, 'b': {'actor': 'actor-b', 'token_file': str(b)}}))
    for key, value in {'POC_ATESPACE': 'moyai-poc-123456789abc', 'POC_GUEST_IMAGE': 'example@sha256:'+'a'*64, 'POC_SESSION_CONFIG_FILE': str(config), 'POC_GUEST_SIGNING_KEY_FILE': '/unused', 'POC_SUBSTRATE_API': 'https://upstream', 'POC_SUBSTRATE_CA_FILE': '/unused', 'POC_SUBSTRATE_TOKEN_FILE': '/unused'}.items():
        monkeypatch.setenv(key, value)
    monkeypatch.delenv('POC_OPERATOR_TOKEN_FILE', raising=False)
    monkeypatch.setattr(main, 'load_key', lambda path: (object(), 'public'))
    created = AsyncMock()
    class Upstream:
        def __init__(self, *args): pass
        async def call(self, *args): pass
    class Resources:
        def __init__(self, *args): pass
        create = created
    monkeypatch.setattr(main, 'ClientConfig', Upstream)
    monkeypatch.setattr(main, 'TestResources', Resources)
    with pytest.raises((KeyError, ValueError)):
        await main.prepare()
    created.assert_not_awaited()
