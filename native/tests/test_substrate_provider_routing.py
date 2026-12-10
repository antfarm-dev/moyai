from types import SimpleNamespace

import pytest
from pydantic_ai.workspaces import WorkspaceRef

from moyai.lambda_workspace import WorkspaceProviders
from moyai.settings import Settings


def test_substrate_selection_and_existing_modal_reference(monkeypatch):
    settings = Settings(_env_file=None, sandbox_provider='substrate')
    modal = SimpleNamespace(get_workspace=lambda ctx, *, ref: 'modal')
    providers = WorkspaceProviders(settings, modal)
    providers.substrate = SimpleNamespace(get_workspace=lambda ctx, *, ref: 'substrate')
    assert providers.get_workspace(SimpleNamespace(), ref=None) == 'substrate'
    assert providers.get_workspace(SimpleNamespace(), ref=WorkspaceRef(provider='modal', id='old')) == 'modal'
    with pytest.raises(ValueError):
        providers.get_workspace(SimpleNamespace(), ref=WorkspaceRef(provider='unknown', id='bad'))


def test_substrate_configuration_produces_session_scoped_backend():
    settings = Settings(_env_file=None, sandbox_provider='substrate', substrate_broker_url='https://broker.example', substrate_token_file='/tmp/token', substrate_ca_file='/tmp/ca', substrate_atespace='space', substrate_template='template', substrate_actor='moyai')
    providers = WorkspaceProviders(settings, SimpleNamespace())
    ctx = SimpleNamespace(deps=SimpleNamespace(workspace_key='session-a'), run_id='one')
    backend = providers.get_workspace(ctx, ref=None)
    assert backend.control.actor.startswith('moyai-')


def test_modal_factory_is_lazy_and_existing_reference_still_routes():
    from moyai.lambda_workspace import WorkspaceProviders
    calls = []
    modal = SimpleNamespace(get_workspace=lambda ctx, *, ref: 'modal')
    def factory():
        calls.append('created')
        return modal
    providers = WorkspaceProviders(SimpleNamespace(sandbox_provider='substrate'), factory)
    providers.substrate = SimpleNamespace(get_workspace=lambda ctx, *, ref: 'substrate')
    assert providers.get_workspace(SimpleNamespace(), ref=None) == 'substrate'
    assert not calls
    assert providers.get_workspace(SimpleNamespace(), ref=WorkspaceRef(provider='modal', id='old')) == 'modal'
    assert calls == ['created']
