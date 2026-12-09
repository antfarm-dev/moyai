from importlib.util import find_spec
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from pydantic_ai.workspaces import WorkspaceRef, WorkspaceUnavailableError


@pytest.mark.asyncio
async def test_workspace_lazily_acquires_and_preserves_identity():
    assert find_spec('moyai.substrate_workspace') is not None
    from moyai.substrate_workspace import SubstrateBackend
    actor = SimpleNamespace(id='v1:installation:space/actor', uid='uid')
    control = SimpleNamespace(acquire=AsyncMock(return_value=actor))
    backend = SubstrateBackend(control)
    assert backend.ref is None
    assert await backend.working_dir() == '/workspace'
    assert backend.ref == WorkspaceRef(provider='substrate', id=f'{actor.id}:{actor.uid}')
    assert await backend.working_dir() == '/workspace'
    assert control.acquire.await_count == 1


@pytest.mark.asyncio
async def test_workspace_never_attaches_replaced_actor():
    assert find_spec('moyai.substrate_workspace') is not None
    from moyai.substrate_workspace import SubstrateBackend
    actor = SimpleNamespace(id='v1:installation:space/actor', uid='new')
    backend = SubstrateBackend(SimpleNamespace(acquire=AsyncMock(return_value=actor)), ref=WorkspaceRef(provider='substrate', id=f'{actor.id}:old'))
    with pytest.raises(WorkspaceUnavailableError):
        await backend.working_dir()


def test_distinct_sessions_use_distinct_actor_names_and_reattach(monkeypatch):
    from moyai.substrate_workspace import SubstrateSandbox
    settings = SimpleNamespace(substrate_broker_url='https://broker.example', substrate_token_file='/tmp/token', substrate_ca_file='/tmp/ca', substrate_atespace='space', substrate_template='template', substrate_actor='moyai')
    sandbox = SubstrateSandbox(settings)
    session_a = SimpleNamespace(deps=SimpleNamespace(workspace_key='session-a'), run_id='a')
    session_b = SimpleNamespace(deps=SimpleNamespace(workspace_key='session-b'), run_id='b')
    a = sandbox.get_workspace(session_a, ref=None)
    b = sandbox.get_workspace(session_b, ref=None)
    assert a.control.actor != b.control.actor
    from hashlib import sha256
    installation = sha256(b'https://broker.example').hexdigest()[:16]
    ref = WorkspaceRef(provider='substrate', id=f'v1:{installation}:space/{a.control.actor}:uid')
    assert sandbox.get_workspace(session_a, ref=ref).control.actor == a.control.actor
    with pytest.raises(WorkspaceUnavailableError):
        sandbox.get_workspace(session_b, ref=ref)


def test_session_uses_its_own_configured_broker_credential(tmp_path):
    import json
    from hashlib import sha256

    from moyai.substrate_workspace import SubstrateSandbox
    def actor(key): return 'moyai-' + sha256(key.encode()).hexdigest()[:24]
    a, b = tmp_path / 'a', tmp_path / 'b'
    a.write_text('token-a')
    b.write_text('token-b')
    config = tmp_path / 'sessions.json'
    config.write_text(json.dumps({actor('session-a'): str(a), actor('session-b'): str(b)}))
    settings = SimpleNamespace(substrate_broker_url='https://broker.example', substrate_token_file='', substrate_session_tokens_file=str(config), substrate_ca_file='/tmp/ca', substrate_atespace='space', substrate_template='template', substrate_actor='moyai')
    sandbox = SubstrateSandbox(settings)
    ca = SimpleNamespace(deps=SimpleNamespace(workspace_key='session-a'), run_id='a')
    cb = SimpleNamespace(deps=SimpleNamespace(workspace_key='session-b'), run_id='b')
    assert sandbox.get_workspace(ca, ref=None).control.token_loader() == 'token-a'
    assert sandbox.get_workspace(cb, ref=None).control.token_loader() == 'token-b'


@pytest.mark.asyncio
async def test_cancellation_during_creation_preserves_confirmed_reference():
    import asyncio

    from moyai.substrate_workspace import SubstrateBackend
    entered, finish = asyncio.Event(), asyncio.Event()
    async def acquire(ref):
        entered.set()
        await finish.wait()
        return SimpleNamespace(id='v1:installation:space/actor', uid='uid')
    control = SimpleNamespace(acquire=AsyncMock(side_effect=acquire))
    backend = SubstrateBackend(control)
    task = asyncio.create_task(backend.working_dir())
    await entered.wait()
    task.cancel()
    await asyncio.sleep(0)
    finish.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert backend.ref == WorkspaceRef(provider='substrate', id='v1:installation:space/actor:uid')
    assert await backend.working_dir() == '/workspace'
    assert control.acquire.await_count == 1


@pytest.mark.asyncio
async def test_uncertain_creation_is_not_retried_by_same_backend():
    from moyai.substrate_workspace import SubstrateBackend
    control = SimpleNamespace(acquire=AsyncMock(side_effect=WorkspaceUnavailableError('creation outcome uncertain')))
    backend = SubstrateBackend(control)
    for _ in range(2):
        with pytest.raises(WorkspaceUnavailableError):
            await backend.working_dir()
    assert control.acquire.await_count == 1
@pytest.mark.parametrize('prefix', ['Bad', 'bad_name', '-bad', 'bad-', 'x' * 39])
def test_rejects_invalid_session_actor_prefix_before_creating_backend(prefix):
    from moyai.substrate_workspace import SubstrateSandbox
    settings = SimpleNamespace(substrate_broker_url='https://broker.example', substrate_token_file='/tmp/token',
        substrate_ca_file='/tmp/ca', substrate_atespace='space', substrate_template='template', substrate_actor=prefix)
    ctx = SimpleNamespace(deps=SimpleNamespace(workspace_key='session'))
    with pytest.raises(ValueError, match='actor prefix'):
        SubstrateSandbox(settings).get_workspace(ctx, ref=None)

