"""Ownership contract for the bounded two-session broker."""
from importlib import import_module

import pytest


@pytest.mark.asyncio
async def test_principal_cannot_control_other_principals_actor():
    module = import_module('policy')
    assert hasattr(module, 'MultiActorPolicy'), 'Multi-session policy is not implemented'
    async def upstream(method, request):
        ref = request['actor'].get('metadata', request['actor'])
        return {'metadata': {**ref, 'uid': 'uid-' + ref['name']}}
    policy = module.MultiActorPolicy('space', 'template', {'alice': 'actor-a', 'bob': 'actor-b'}, upstream)
    create = lambda name: {'actor': {'metadata': {'atespace': 'space', 'name': name}, 'actor_template': {'atespace': 'space', 'name': 'template'}}}
    await policy.invoke('alice', 'CreateActor', create('actor-a'))
    await policy.invoke('bob', 'CreateActor', create('actor-b'))
    with pytest.raises(module.Denied):
        await policy.invoke('alice', 'GetActor', {'actor': {'atespace': 'space', 'name': 'actor-b'}})
    with pytest.raises(module.Denied):
        await policy.invoke('bob', 'GetActor', {'actor': {'atespace': 'space', 'name': 'actor-a'}})


@pytest.mark.asyncio
async def test_replaced_actor_is_rejected_before_guest_access():
    from policy import MultiActorPolicy, Denied
    current = {'uid': 'original'}
    async def upstream(method, request):
        ref = request['actor'].get('metadata', request['actor'])
        result = {'metadata': {**ref, 'uid': current['uid']}}
        return {'actor': result} if method == 'ResumeActor' else result
    policy = MultiActorPolicy('space', 'template', {'alice': 'actor-a'}, upstream)
    create = {'actor': {'metadata': {'atespace': 'space', 'name': 'actor-a'}, 'actor_template': {'atespace': 'space', 'name': 'template'}}}
    await policy.invoke('alice', 'CreateActor', create)
    current['uid'] = 'replacement'
    with pytest.raises(Denied):
        await policy.invoke('alice', 'GetActor', {'actor': {'atespace': 'space', 'name': 'actor-a'}})


@pytest.mark.asyncio
async def test_delete_revokes_binding_without_permitting_recreation():
    from policy import MultiActorPolicy, Denied
    async def upstream(method, request):
        ref = request['actor'].get('metadata', request['actor'])
        return {'metadata': {**ref, 'uid': 'original'}}
    policy = MultiActorPolicy('space', 'template', {'alice': 'actor-a'}, upstream)
    create = {'actor': {'metadata': {'atespace': 'space', 'name': 'actor-a'}, 'actor_template': {'atespace': 'space', 'name': 'template'}}}
    await policy.invoke('alice', 'CreateActor', create)
    await policy.invoke('alice', 'DeleteActor', {'actor': {'atespace': 'space', 'name': 'actor-a'}, 'any_state': True, 'options': {'uid': 'original'}})
    assert policy.policies['alice'].uid is None
    with pytest.raises(Denied):
        await policy.invoke('alice', 'CreateActor', create)


@pytest.mark.asyncio
async def test_lost_delete_ack_blocks_retry_and_shared_cleanup():
    from policy import MultiActorPolicy, Denied
    calls = []
    async def upstream(method, request):
        calls.append(method)
        ref = request['actor'].get('metadata', request['actor'])
        if method == 'DeleteActor':
            raise ConnectionError('response lost')
        return {'metadata': {**ref, 'uid': 'original'}}
    policy = MultiActorPolicy('space', 'template', {'alice': 'actor-a'}, upstream)
    create = {'actor': {'metadata': {'atespace': 'space', 'name': 'actor-a'}, 'actor_template': {'atespace': 'space', 'name': 'template'}}}
    delete = {'actor': {'atespace': 'space', 'name': 'actor-a'}, 'any_state': True, 'options': {'uid': 'original'}}
    await policy.invoke('alice', 'CreateActor', create)
    with pytest.raises(ConnectionError):
        await policy.invoke('alice', 'DeleteActor', delete)
    assert policy.policies['alice'].create_uncertain
    with pytest.raises(Denied):
        await policy.invoke('alice', 'DeleteActor', delete)
    assert calls.count('DeleteActor') == 1
