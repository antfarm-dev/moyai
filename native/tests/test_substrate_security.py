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


@pytest.mark.asyncio
async def test_direct_preflight_checks_template_signing_key(monkeypatch, tmp_path):
    import base64

    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    from moyai import deployment_checks
    key = Ed25519PrivateKey.generate()
    path = tmp_path / 'key.pem'
    path.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    public = base64.b64encode(key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)).decode()
    class API:
        def token(self):
            import jwt
            return jwt.encode({'sub': 'system:serviceaccount:moyai:worker'}, 'x' * 32, algorithm='HS256')
        async def call(self, method, request):
            if method == 'GetAtespace':
                return {'metadata': {'name': 'space', 'uid': 'space-uid'}}
            if method == 'GetAtespaceAccessPolicy':
                return {'bindings': [{'role': 'editor', 'members': ['user:system:serviceaccount:moyai:worker']}]}
            return {'metadata': {'atespace': 'space', 'name': 'guest', 'uid': 'template-uid'},
                    'containers': [{'name': 'workspace', 'env': [{'name': 'MOYAI_GUEST_PUBLIC_KEY', 'value': public}]}]}
    monkeypatch.setattr('moyai.substrate_api.SubstrateAPI', lambda *args, **kwargs: API())
    settings = SimpleNamespace(substrate_transport='direct', substrate_api_url='https://api.example', substrate_ca_file='/ca',
        substrate_token_file='/token', substrate_atespace='space', substrate_atespace_uid='space-uid', substrate_template='guest', substrate_signing_key_file=str(path), substrate_worker_identity='user:system:serviceaccount:moyai:worker')
    await deployment_checks.check_substrate(settings)
    public = 'wrong'
    with pytest.raises(Exception, match='(?i)signing'):
        await deployment_checks.check_substrate(settings)


@pytest.mark.asyncio
async def test_direct_preflight_rejects_additional_atespace_editor(monkeypatch, tmp_path):
    import base64

    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    from moyai import deployment_checks
    key = Ed25519PrivateKey.generate()
    path = tmp_path / 'key.pem'
    path.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    public = base64.b64encode(key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)).decode()
    class API:
        def token(self):
            import jwt
            return jwt.encode({'sub': 'system:serviceaccount:moyai:worker'}, 'x' * 32, algorithm='HS256')
        async def call(self, method, request):
            if method == 'GetAtespace':
                return {'metadata': {'name': 'space', 'uid': 'space-uid'}}
            if method == 'GetAtespaceAccessPolicy':
                return {'bindings': [{'role': 'editor', 'members': ['user:system:serviceaccount:moyai:worker', 'user:other']}]}
            return {'metadata': {'atespace': 'space', 'name': 'guest', 'uid': 'template-uid'},
                    'containers': [{'name': 'workspace', 'env': [{'name': 'MOYAI_GUEST_PUBLIC_KEY', 'value': public}]}]}
    monkeypatch.setattr('moyai.substrate_api.SubstrateAPI', lambda *args, **kwargs: API())
    settings = SimpleNamespace(substrate_transport='direct', substrate_api_url='https://api.example', substrate_ca_file='/ca',
        substrate_token_file='/token', substrate_atespace='space', substrate_atespace_uid='space-uid', substrate_template='guest', substrate_signing_key_file=str(path),
        substrate_worker_identity='user:system:serviceaccount:moyai:worker')
    with pytest.raises(Exception, match='(?i)exclusive'):
        await deployment_checks.check_substrate(settings)
