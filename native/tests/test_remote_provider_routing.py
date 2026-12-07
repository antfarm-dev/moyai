from types import SimpleNamespace


def test_substrate_product_computer_preserves_provider_identity(monkeypatch):
    from moyai import remote_providers, substrate_workspace
    identity = 'v1:abc:space/moyai-0123:uid'
    captured = []
    class Computer:
        def __init__(self, settings, ref):
            captured.append((settings, ref))
    monkeypatch.setattr(substrate_workspace, 'SubstrateProductComputer', Computer, raising=False)
    settings = SimpleNamespace()
    result = remote_providers.product_computer(settings, 'substrate', identity)
    assert isinstance(result, Computer)
    assert captured == [(settings, identity)]


def test_real_substrate_product_computer_uses_reference_and_session_credential(tmp_path):
    import json
    from hashlib import sha256

    from moyai.remote_providers import product_computer
    token = tmp_path / 'token'
    token.write_text('secret')
    mapping = tmp_path / 'sessions.json'
    mapping.write_text(json.dumps({'moyai-0123': str(token)}))
    install = sha256(b'https://broker.example').hexdigest()[:16]
    ref = f'v1:{install}:space/moyai-0123:uid'
    settings = SimpleNamespace(substrate_broker_url='https://broker.example', substrate_ca_file='/tmp/ca', substrate_session_tokens_file=str(mapping), substrate_token_file='', substrate_atespace='space', substrate_template='guest', substrate_actor='moyai')
    computer = product_computer(settings, 'substrate', ref)
    assert computer.backend.ref.id == ref
    assert computer.backend.control.actor == 'moyai-0123'
    assert computer.backend.control.token_loader() == 'secret'


async def test_product_computer_uses_chunked_upload_path(tmp_path, monkeypatch):
    import json
    from hashlib import sha256
    from unittest.mock import AsyncMock

    from moyai.remote_providers import product_computer
    token, mapping = tmp_path / 'token', tmp_path / 'sessions.json'
    token.write_text('token')
    mapping.write_text(json.dumps({'moyai-0123': str(token)}))
    ref = f"v1:{sha256(b'https://broker.example').hexdigest()[:16]}:space/moyai-0123:uid"
    settings = SimpleNamespace(substrate_broker_url='https://broker.example', substrate_ca_file='/tmp/ca', substrate_session_tokens_file=str(mapping), substrate_token_file='', substrate_atespace='space', substrate_template='guest', substrate_actor='moyai')
    computer = product_computer(settings, 'substrate', ref)
    actor = SimpleNamespace(uid='uid')
    computer.backend._get = AsyncMock(return_value=actor)
    computer.backend.control.write_file = AsyncMock()
    await computer.filesystem.write_bytes.aio(b'data', '/workspace/file')
    computer.backend.control.write_file.assert_awaited_once_with(actor, '/workspace/file', b'data')


def test_substrate_saved_reference_routes_to_backend(tmp_path):
    import json
    from hashlib import sha256

    from pydantic_ai.workspaces import WorkspaceRef

    from moyai.remote_providers import backend
    token = tmp_path / 'token'
    token.write_text('secret')
    mapping = tmp_path / 'mapping'
    mapping.write_text(json.dumps({'moyai-0123': str(token)}))
    install = sha256(b'https://broker.example').hexdigest()[:16]
    ref = WorkspaceRef(provider='substrate', id=f'v1:{install}:space/moyai-0123:uid')
    settings = SimpleNamespace(substrate_broker_url='https://broker.example', substrate_ca_file='/tmp/ca', substrate_session_tokens_file=str(mapping), substrate_token_file='', substrate_atespace='space', substrate_template='guest', substrate_actor='moyai')
    result = backend(settings, ref)
    assert result.ref == ref
    assert result.control.actor == 'moyai-0123'
