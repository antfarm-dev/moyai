import asyncio
import base64
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from pydantic_ai.workspaces import WorkspaceUnavailableError

from moyai.substrate_control import SubstrateControl


@pytest.mark.asyncio
async def test_pending_command_has_bounded_unknown_outcome(monkeypatch):
    control = SubstrateControl('https://broker.example', lambda: 'token', 'space', 'template', 'actor')
    control._guest = AsyncMock(side_effect=lambda actor, path, payload: {'state': 'running'})
    monkeypatch.setattr('moyai.substrate_control.POLL_GRACE_SECONDS', 0.05, raising=False)
    with pytest.raises(WorkspaceUnavailableError, match='(?i)uncertain'):
        await asyncio.wait_for(control.run(SimpleNamespace(uid='uid'), ['echo'], env={}, timeout=0.05), timeout=1)
    assert [call.args[1] for call in control._guest.await_args_list].count('/command/start') == 1


@pytest.mark.asyncio
async def test_lost_upload_chunk_ack_is_not_retried():
    from substrate_fakes import FakeBroker
    fake = FakeBroker({'token-a': 'alice'})
    control = SubstrateControl('https://broker.example', lambda: 'token-a', 'space', 'template', 'actor', transport=fake.transport)
    actor = await control.acquire(None)
    fake.lose_transfer_ack = True
    with pytest.raises(WorkspaceUnavailableError, match='(?i)uncertain'):
        await control.write_file(actor, 'target', b'data')
    assert 'target' not in fake.actors[('space', 'actor')].files


@pytest.mark.asyncio
async def test_lost_creation_ack_is_reported_as_uncertain_without_retry():
    from substrate_fakes import FakeBroker
    fake = FakeBroker({'token-a': 'alice'})
    fake.lose_create_ack = True
    control = SubstrateControl('https://broker.example', lambda: 'token-a', 'space', 'template', 'actor', transport=fake.transport)
    with pytest.raises(WorkspaceUnavailableError, match='(?i)uncertain'):
        await control.acquire(None)
    assert len(fake.actors) == 1
    assert fake.calls.count(('alice', '/control')) == 1


@pytest.mark.asyncio
async def test_lost_command_ack_is_observed_without_resubmission():
    from substrate_fakes import FakeBroker
    fake = FakeBroker({'token-a': 'alice'})
    control = SubstrateControl('https://broker.example', lambda: 'token-a', 'space', 'template', 'actor', transport=fake.transport)
    actor = await control.acquire(None)
    fake.lose_start_ack = True
    result = await control.run(actor, ['printf', 'moyai-live-check'], env={}, timeout=1)
    assert result.exit_code == 0 and result.stdout == 'moyai-live-check'
    assert len(fake.actors[('space', 'actor')].operations) == 1


@pytest.mark.asyncio
async def test_broker_error_after_command_start_is_observed_without_repeating():
    control = SubstrateControl('https://broker.example', lambda: 'token', 'space', 'template', 'actor')
    async def guest(actor, path, payload):
        if path == '/command/start':
            raise WorkspaceUnavailableError('Substrate broker returned HTTP 502')
        return {'state': 'done', 'out': '', 'err': '', 'exit_code': 0, 'timed_out': False}
    control._guest = AsyncMock(side_effect=guest)
    result = await control.run(SimpleNamespace(uid='uid'), ['true'], env={}, timeout=1)
    assert result.exit_code == 0
    assert [call.args[1] for call in control._guest.await_args_list] == ['/command/start', '/command/read']


@pytest.mark.asyncio
async def test_broker_error_on_upload_is_reported_as_uncertain_without_retry():
    control = SubstrateControl('https://broker.example', lambda: 'token', 'space', 'template', 'actor')
    control._guest = AsyncMock(side_effect=WorkspaceUnavailableError('Substrate broker returned HTTP 502'))
    with pytest.raises(WorkspaceUnavailableError, match='uncertain'):
        await control.write_file(SimpleNamespace(uid='uid'), 'target', b'data')
    assert control._guest.await_count == 1


@pytest.mark.asyncio
@pytest.mark.parametrize('body', [b'not json', b'[]', b'null'])
async def test_malformed_create_response_is_uncertain_and_never_retried(body):
    calls = []
    def handler(request):
        calls.append(request.url.path)
        return httpx.Response(200, content=body)
    control = SubstrateControl('https://broker.example', lambda: 'token', 'space', 'template', 'actor',
                               transport=httpx.MockTransport(handler))
    with pytest.raises(WorkspaceUnavailableError, match='uncertain'):
        await control.acquire(None)
    assert calls == ['/control']


@pytest.mark.asyncio
async def test_upload_requires_explicit_publication_confirmation():
    control = SubstrateControl('https://broker.example', lambda: 'token', 'space', 'template', 'actor')
    control._guest = AsyncMock(side_effect=[{'started': True}, {'written': True}, {}])
    with pytest.raises(WorkspaceUnavailableError, match='uncertain'):
        await control.write_file(SimpleNamespace(uid='uid'), 'target', b'data')
    assert [c.args[1] for c in control._guest.await_args_list] == [
        '/file/upload/start', '/file/upload/chunk', '/file/upload/finish']


@pytest.mark.asyncio
@pytest.mark.parametrize('result', [
    {'state': 'done', 'out': '', 'err': '', 'exit_code': True, 'timed_out': False},
    {'state': 'done', 'out': '', 'err': '', 'exit_code': 0, 'timed_out': 'false'},
    {'state': 'done', 'out': base64.b64encode(b'x' * (1024 * 1024 + 1)).decode(),
     'err': '', 'exit_code': 0, 'timed_out': False},
])
async def test_command_rejects_invalid_or_oversized_completion(result):
    control = SubstrateControl('https://broker.example', lambda: 'token', 'space', 'template', 'actor')
    control._guest = AsyncMock(side_effect=[{'accepted': True}, result])
    with pytest.raises(WorkspaceUnavailableError):
        await control.run(SimpleNamespace(uid='uid'), ['true'], env={}, timeout=1)
