"""Trusted session binding and restart preparation; no live Substrate calls."""
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from pydantic_ai.workspaces import WorkspaceRef, WorkspaceUnavailableError

from moyai.contracts import RunScope
from moyai.models import Session


def direct_settings():
    return SimpleNamespace(substrate_transport='direct', substrate_atespace='space',
                           substrate_template='guest', substrate_actor='moyai')


def bind(monkeypatch, scope):
    from moyai import substrate_direct_control
    control = SimpleNamespace(reference_identity=lambda: 'v2:install:space/unused')
    monkeypatch.setattr(substrate_direct_control, 'direct_control', lambda settings, actor: control)
    # Use the actual session name, independently of the mocked control.
    import hashlib
    key = json.dumps(['substrate-session-v2', scope.workspace_key, scope.session_id], separators=(',', ':'))
    name = 'moyai-' + hashlib.sha256(key.encode()).hexdigest()[:24]
    return WorkspaceRef(provider='substrate', id=f'v2:install:space/{name}:uid')


def test_direct_product_adapter_requires_scope_and_checks_it_before_transport(monkeypatch):
    from moyai import substrate_direct_control
    from moyai.remote_providers import product_computer
    scope = RunScope('session-a', 'turn-a', 'actor', 'test')
    reference = bind(monkeypatch, scope)
    seen = []
    monkeypatch.setattr(substrate_direct_control, 'direct_control', lambda settings, actor: seen.append(actor) or SimpleNamespace())
    with pytest.raises(WorkspaceUnavailableError, match='scope'):
        product_computer(direct_settings(), 'substrate', reference.id)
    other = RunScope('session-b', 'turn-b', 'actor', 'test')
    with pytest.raises(WorkspaceUnavailableError, match='session'):
        product_computer(direct_settings(), 'substrate', reference.id, scope=other)
    assert seen == []
    computer = product_computer(direct_settings(), 'substrate', reference.id, scope=scope)
    assert computer.backend.ref == reference
    assert computer.provider == 'substrate'
    assert len(seen) == 1


async def test_direct_preparation_reattaches_saved_actor_without_replacing_reference(runtime, active, monkeypatch):
    from moyai import remote_providers
    from moyai.workspace_recovery import prepare_workspace
    session, _, prepared = active
    ref = bind(monkeypatch, prepared.scope)
    reference = {'provider': ref.provider, 'id': ref.id}
    await runtime.database.save_workspace_reference(prepared.scope, reference)
    prepared.workspace = reference
    backend = SimpleNamespace(working_dir=AsyncMock(return_value='/workspace'))
    factory = []
    monkeypatch.setattr(remote_providers, 'backend', lambda settings, ref, *, scope: factory.append((ref, scope)) or backend)
    result = await prepare_workspace(runtime, prepared)
    assert result.workspace == reference
    assert factory == [(ref, prepared.scope)]
    backend.working_dir.assert_awaited_once()
    async with runtime.database.sessions() as db:
        assert json.loads((await db.get(Session, session.id)).workspace) == reference


async def test_direct_preparation_refuses_changed_scope_before_contact(runtime, active, monkeypatch):
    from moyai import remote_providers
    from moyai.workspace_recovery import prepare_workspace
    session, _, prepared = active
    ref = bind(monkeypatch, prepared.scope)
    prepared.workspace = {'provider': ref.provider, 'id': ref.id}
    await runtime.database.save_workspace_reference(prepared.scope, prepared.workspace)
    async with runtime.database.sessions.begin() as db:
        (await db.get(Session, session.id)).workspace_scope = 'revoked-scope'
    factory = AsyncMock(side_effect=AssertionError('must not contact Substrate'))
    monkeypatch.setattr(remote_providers, 'backend', factory)
    with pytest.raises(PermissionError):
        await prepare_workspace(runtime, prepared)
    factory.assert_not_called()


async def test_direct_preparation_missing_actor_does_not_create_or_discard_reference(runtime, active, monkeypatch):
    from moyai import remote_providers
    from moyai.workspace_recovery import prepare_workspace
    session, _, prepared = active
    ref = bind(monkeypatch, prepared.scope)
    prepared.workspace = {'provider': ref.provider, 'id': ref.id}
    await runtime.database.save_workspace_reference(prepared.scope, prepared.workspace)
    backend = SimpleNamespace(working_dir=AsyncMock(side_effect=WorkspaceUnavailableError('actor missing')))
    monkeypatch.setattr(remote_providers, 'backend', lambda *args, **kwargs: backend)
    with pytest.raises(WorkspaceUnavailableError):
        await prepare_workspace(runtime, prepared)
    async with runtime.database.sessions() as db:
        assert json.loads((await db.get(Session, session.id)).workspace) == prepared.workspace


async def test_substrate_keepalive_passes_locked_scope_without_allocating(runtime, active, monkeypatch):
    from moyai import remote_providers
    from moyai.computer_keepalive import keep_computer_alive
    monkeypatch.setattr('moyai.runtime.current', lambda: runtime)
    _, _, prepared = active
    ref = bind(monkeypatch, prepared.scope)
    await runtime.database.save_workspace_reference(prepared.scope, {'provider': ref.provider, 'id': ref.id})
    backend = SimpleNamespace(run=AsyncMock(return_value=SimpleNamespace(exit_code=0)))
    seen = []
    monkeypatch.setattr(remote_providers, 'backend', lambda settings, reference, *, scope: seen.append((reference, scope)) or backend)
    assert (await keep_computer_alive(prepared.scope)).active
    assert seen == [(ref, prepared.scope)]
    backend.run.assert_awaited_once_with(['/bin/true'], timeout=10)
