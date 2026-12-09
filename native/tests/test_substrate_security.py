from types import SimpleNamespace

import pytest
from pydantic_ai.workspaces import WorkspaceRef


@pytest.mark.asyncio
async def test_substrate_checkpoint_is_explicitly_rejected():
    from moyai.answer_settlement import ProviderSnapshots
    with pytest.raises(ValueError, match='(?i)substrate.*checkpoint'):
        await ProviderSnapshots(SimpleNamespace()).capture(WorkspaceRef(provider='substrate', id='v1:test'), require_live=True)


@pytest.mark.asyncio
async def test_substrate_default_never_falls_back_to_modal_for_product_restore():
    from moyai.continuations.product_continuation_restore import ModalRecoveryTransport
    runtime = SimpleNamespace(settings=SimpleNamespace(sandbox_provider='substrate'))
    with pytest.raises(ValueError, match='(?i)substrate.*restor'):
        await ModalRecoveryTransport(runtime).native(SimpleNamespace(), {}, None)


@pytest.mark.asyncio
async def test_settlement_warns_when_substrate_cannot_be_checkpointed():
    from unittest.mock import AsyncMock

    from moyai.answer_settlement import SNAPSHOT_WARNING, AnswerSettlement
    settlement = AnswerSettlement(SimpleNamespace())
    settlement.settle = AsyncMock()
    await settlement.save_computer('turn', {'provider': 'substrate', 'id': 'v1:test'}, product=False)
    settlement.settle.assert_awaited_once_with('turn', warning=SNAPSHOT_WARNING)


def test_substrate_worker_rejects_missing_broker_configuration():
    from moyai.settings import Settings
    settings = Settings(_env_file=None, sandbox_provider='substrate', gateway_url='https://model.example', gateway_key='test-key')
    with pytest.raises(ValueError, match='(?i)substrate'):
        settings.validate_worker()


@pytest.mark.asyncio
async def test_substrate_preflight_checks_broker_template(monkeypatch, tmp_path):
    from moyai import deployment_checks
    token = tmp_path / 'token'
    token.write_text('test-token')
    called = []
    class Control:
        def __init__(self, url, token_loader, space, template, actor, *, verify):
            assert token_loader() == 'test-token'
            called.append((url, space, template, actor, verify))
        async def check(self): called.append('checked')
    monkeypatch.setattr('moyai.substrate_control.SubstrateControl', Control)
    settings = SimpleNamespace(substrate_broker_url='https://broker.example', substrate_token_file=str(token), substrate_session_tokens_file='', substrate_atespace='space', substrate_template='guest', substrate_actor='actor', substrate_ca_file='/tmp/ca')
    await deployment_checks.check_substrate(settings)
    assert called[-1] == 'checked'
