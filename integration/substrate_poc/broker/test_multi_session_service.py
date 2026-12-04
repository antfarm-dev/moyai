"""Authenticate each principal before enforcing actor ownership."""
import importlib
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient


def test_guest_routing_is_authorized_for_each_principal():
    service = importlib.import_module('service')
    assert hasattr(service, 'create_multi_app'), 'multi-session service missing'
    from policy import MultiActorPolicy
    async def upstream(method, request):
        ref = request['actor'].get('metadata', request['actor'])
        return {'metadata': {**ref, 'uid': 'uid-' + ref['name']}}
    policy = MultiActorPolicy('space', 'template', {'alice': 'actor-a', 'bob': 'actor-b'}, upstream)
    guest = AsyncMock(return_value={'ok': True})
    client = TestClient(service.create_multi_app(policy, guest, lambda: {'alice': 'token-a', 'bob': 'token-b'}))
    def headers(token): return {'Authorization': 'Bearer ' + token}
    def actor(name): return {'actor': {'metadata': {'atespace': 'space', 'name': name}, 'actor_template': {'atespace': 'space', 'name': 'template'}}}
    for token, name in [('token-a', 'actor-a'), ('token-b', 'actor-b')]:
        response = client.post('/control', headers=headers(token), json={'method': 'CreateActor', 'request': actor(name)})
        assert response.status_code == 200
    for token, own, other in [('token-a', 'uid-actor-a', 'uid-actor-b'), ('token-b', 'uid-actor-b', 'uid-actor-a')]:
        assert client.post('/guest', headers=headers(token), json={'uid': own, 'path': '/file/read', 'payload': {}}).status_code == 200
        assert client.post('/guest', headers=headers(token), json={'uid': other, 'path': '/file/read', 'payload': {}}).status_code == 403
    assert client.post('/guest', headers=headers('bad'), json={'uid': 'uid-actor-a', 'path': '/file/read', 'payload': {}}).status_code == 401
    assert guest.await_count == 2


def test_guest_request_rejects_replaced_upstream_actor():
    from service import create_multi_app
    from policy import MultiActorPolicy
    current = {'uid': 'uid-original'}
    async def upstream(method, request):
        ref = request['actor'].get('metadata', request['actor'])
        return {'metadata': {**ref, 'uid': current['uid']}}
    policy = MultiActorPolicy('space', 'template', {'alice': 'actor-a'}, upstream)
    guest = AsyncMock(return_value={'ok': True})
    client = TestClient(create_multi_app(policy, guest, lambda: {'alice': 'token-a'}))
    headers = {'Authorization': 'Bearer token-a'}
    create = {'actor': {'metadata': {'atespace': 'space', 'name': 'actor-a'}, 'actor_template': {'atespace': 'space', 'name': 'template'}}}
    assert client.post('/control', headers=headers, json={'method': 'CreateActor', 'request': create}).status_code == 200
    current['uid'] = 'uid-replacement'
    assert client.post('/guest', headers=headers, json={'uid': 'uid-original', 'path': '/file/read', 'payload': {}}).status_code == 403
    guest.assert_not_awaited()


def test_cleanup_deletes_only_the_authenticated_principals_uid():
    from service import create_multi_app
    from policy import MultiActorPolicy
    calls = []
    async def upstream(method, request):
        calls.append((method, request))
        ref = request['actor'].get('metadata', request['actor'])
        return {'metadata': {**ref, 'uid': 'uid-' + ref['name']}}
    policy = MultiActorPolicy('space', 'template', {'alice': 'actor-a', 'bob': 'actor-b'}, upstream)
    client = TestClient(create_multi_app(policy, AsyncMock(), lambda: {'alice': 'token-a', 'bob': 'token-b'}))
    headers = {'Authorization': 'Bearer token-a'}
    create = {'actor': {'metadata': {'atespace': 'space', 'name': 'actor-a'}, 'actor_template': {'atespace': 'space', 'name': 'template'}}}
    assert client.post('/control', headers=headers, json={'method': 'CreateActor', 'request': create}).status_code == 200
    assert client.post('/cleanup', headers=headers, json={}).status_code == 200
    assert calls[-1] == ('DeleteActor', {'actor': {'atespace': 'space', 'name': 'actor-a'}, 'any_state': True, 'options': {'uid': 'uid-actor-a'}})


def test_operator_cannot_delete_shared_resources_before_all_actors_are_cleaned():
    from service import create_multi_app
    from policy import MultiActorPolicy
    async def upstream(method, request):
        ref = request['actor'].get('metadata', request['actor'])
        return {'metadata': {**ref, 'uid': 'uid-' + ref['name']}}
    policy = MultiActorPolicy('space', 'template', {'alice': 'actor-a', 'bob': 'actor-b'}, upstream)
    cleanup = AsyncMock(return_value={'deleted': True})
    client = TestClient(create_multi_app(policy, AsyncMock(), lambda: {'alice': 'token-a', 'bob': 'token-b'}, operator_token_loader=lambda: 'operator', cleanup=cleanup))
    headers = {'Authorization': 'Bearer token-a'}
    create = {'actor': {'metadata': {'atespace': 'space', 'name': 'actor-a'}, 'actor_template': {'atespace': 'space', 'name': 'template'}}}
    assert client.post('/control', headers=headers, json={'method': 'CreateActor', 'request': create}).status_code == 200
    assert client.post('/admin/cleanup', headers={'Authorization': 'Bearer operator'}, json={}).status_code == 409
    cleanup.assert_not_awaited()
    assert client.post('/cleanup', headers=headers, json={}).status_code == 200
    assert client.post('/admin/cleanup', headers={'Authorization': 'Bearer token-a'}, json={}).status_code == 401
    assert client.post('/admin/cleanup', headers={'Authorization': 'Bearer operator'}, json={}).status_code == 200
    cleanup.assert_awaited_once()
