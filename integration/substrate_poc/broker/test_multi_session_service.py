"""Authenticate each principal before enforcing actor ownership."""
import importlib
from unittest.mock import AsyncMock
import pytest
import httpx
from grpclib.const import Status
from grpclib.exceptions import GRPCError

async def test_guest_routing_is_authorized_for_each_principal():
    service = importlib.import_module('service')
    assert hasattr(service, 'create_multi_app'), 'multi-session service missing'
    from policy import MultiActorPolicy

    async def upstream(method, request):
        ref = request['actor'].get('metadata', request['actor'])
        return {'metadata': {**ref, 'uid': 'uid-' + ref['name']}}
    policy = MultiActorPolicy('space', 'template', {'alice': 'actor-a', 'bob': 'actor-b'}, upstream)
    guest = AsyncMock(return_value={'ok': True})
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=service.create_multi_app(policy, guest, lambda: {'alice': 'token-a', 'bob': 'token-b'})), base_url='https://broker')

    def headers(token):
        return {'Authorization': 'Bearer ' + token}

    def actor(name):
        return {'actor': {'metadata': {'atespace': 'space', 'name': name}, 'actor_template': {'atespace': 'space', 'name': 'template'}}}
    for token, name in [('token-a', 'actor-a'), ('token-b', 'actor-b')]:
        response = await client.post('/control', headers=headers(token), json={'method': 'CreateActor', 'request': actor(name)})
        assert response.status_code == 200
    for token, own, other in [('token-a', 'uid-actor-a', 'uid-actor-b'), ('token-b', 'uid-actor-b', 'uid-actor-a')]:
        assert (await client.post('/guest', headers=headers(token), json={'uid': own, 'path': '/file/read', 'payload': {}})).status_code == 200
        assert (await client.post('/guest', headers=headers(token), json={'uid': other, 'path': '/file/read', 'payload': {}})).status_code == 403
    assert (await client.post('/guest', headers=headers('bad'), json={'uid': 'uid-actor-a', 'path': '/file/read', 'payload': {}})).status_code == 401
    assert guest.await_count == 2

async def test_guest_request_rejects_replaced_upstream_actor():
    from policy import MultiActorPolicy
    from service import create_multi_app
    current = {'uid': 'uid-original'}

    async def upstream(method, request):
        ref = request['actor'].get('metadata', request['actor'])
        return {'metadata': {**ref, 'uid': current['uid']}}
    policy = MultiActorPolicy('space', 'template', {'alice': 'actor-a'}, upstream)
    guest = AsyncMock(return_value={'ok': True})
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=create_multi_app(policy, guest, lambda: {'alice': 'token-a'})), base_url='https://broker')
    headers = {'Authorization': 'Bearer token-a'}
    create = {'actor': {'metadata': {'atespace': 'space', 'name': 'actor-a'}, 'actor_template': {'atespace': 'space', 'name': 'template'}}}
    assert (await client.post('/control', headers=headers, json={'method': 'CreateActor', 'request': create})).status_code == 200
    current['uid'] = 'uid-replacement'
    assert (await client.post('/guest', headers=headers, json={'uid': 'uid-original', 'path': '/file/read', 'payload': {}})).status_code == 403
    guest.assert_not_awaited()

async def test_cleanup_deletes_only_the_authenticated_principals_uid():
    from policy import MultiActorPolicy
    from service import create_multi_app
    calls = []
    deleted = False

    async def upstream(method, request):
        nonlocal deleted
        calls.append((method, request))
        if method == 'DeleteActor':
            deleted = True
        if method == 'GetActor' and deleted:
            raise GRPCError(Status.NOT_FOUND)
        ref = request['actor'].get('metadata', request['actor'])
        return {'metadata': {**ref, 'uid': 'uid-' + ref['name']}}
    policy = MultiActorPolicy('space', 'template', {'alice': 'actor-a', 'bob': 'actor-b'}, upstream)
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=create_multi_app(policy, AsyncMock(), lambda: {'alice': 'token-a', 'bob': 'token-b'})), base_url='https://broker')
    headers = {'Authorization': 'Bearer token-a'}
    create = {'actor': {'metadata': {'atespace': 'space', 'name': 'actor-a'}, 'actor_template': {'atespace': 'space', 'name': 'template'}}}
    assert (await client.post('/control', headers=headers, json={'method': 'CreateActor', 'request': create})).status_code == 200
    assert (await client.post('/cleanup', headers=headers, json={})).status_code == 200
    assert calls[-2] == ('DeleteActor', {'actor': {'atespace': 'space', 'name': 'actor-a'}, 'options': {'uid': 'uid-actor-a'}})
    assert calls[-1] == ('GetActor', {'actor': {'atespace': 'space', 'name': 'actor-a'}})

async def test_operator_cannot_delete_shared_resources_before_all_actors_are_cleaned():
    from policy import MultiActorPolicy
    from service import create_multi_app
    deleted = False

    async def upstream(method, request):
        nonlocal deleted
        if method == 'DeleteActor':
            deleted = True
        if method == 'GetActor' and deleted:
            raise GRPCError(Status.NOT_FOUND)
        ref = request['actor'].get('metadata', request['actor'])
        return {'metadata': {**ref, 'uid': 'uid-' + ref['name']}}
    policy = MultiActorPolicy('space', 'template', {'alice': 'actor-a', 'bob': 'actor-b'}, upstream)
    cleanup = AsyncMock(return_value={'deleted': True})
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=create_multi_app(policy, AsyncMock(), lambda: {'alice': 'token-a', 'bob': 'token-b'}, operator_token_loader=lambda: 'operator', cleanup=cleanup)), base_url='https://broker')
    headers = {'Authorization': 'Bearer token-a'}
    create = {'actor': {'metadata': {'atespace': 'space', 'name': 'actor-a'}, 'actor_template': {'atespace': 'space', 'name': 'template'}}}
    assert (await client.post('/control', headers=headers, json={'method': 'CreateActor', 'request': create})).status_code == 200
    assert (await client.post('/admin/cleanup', headers={'Authorization': 'Bearer operator'}, json={})).status_code == 409
    cleanup.assert_not_awaited()
    assert (await client.post('/cleanup', headers=headers, json={})).status_code == 200
    assert (await client.post('/admin/cleanup', headers={'Authorization': 'Bearer token-a'}, json={})).status_code == 401
    assert (await client.post('/admin/cleanup', headers={'Authorization': 'Bearer operator'}, json={})).status_code == 200
    cleanup.assert_awaited_once()

@pytest.mark.parametrize('verification', ['present', 'unavailable'])
async def test_cleanup_refuses_success_until_actor_absence_is_confirmed(verification):
    from policy import MultiActorPolicy
    from service import create_multi_app
    calls = []

    async def upstream(method, request):
        calls.append(method)
        if method == 'GetActor' and verification == 'unavailable':
            raise GRPCError(Status.UNAVAILABLE)
        ref = request['actor'].get('metadata', request['actor'])
        return {'metadata': {**ref, 'uid': 'uid-' + ref['name']}}
    policy = MultiActorPolicy('space', 'template', {'alice': 'actor-a'}, upstream)
    cleanup = AsyncMock()
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=create_multi_app(policy, AsyncMock(), lambda: {'alice': 'token-a'}, operator_token_loader=lambda: 'operator', cleanup=cleanup)), base_url='https://broker')
    headers = {'Authorization': 'Bearer token-a'}
    create = {'actor': {'metadata': {'atespace': 'space', 'name': 'actor-a'}, 'actor_template': {'atespace': 'space', 'name': 'template'}}}
    assert (await client.post('/control', headers=headers, json={'method': 'CreateActor', 'request': create})).status_code == 200
    assert (await client.post('/cleanup', headers=headers, json={})).status_code == 502
    assert (await client.post('/admin/cleanup', headers={'Authorization': 'Bearer operator'}, json={})).status_code == 409
    assert calls.count('DeleteActor') == 1
    cleanup.assert_not_awaited()
