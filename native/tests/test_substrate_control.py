"""Contract checks for the Substrate control client using a fake broker."""
import importlib.util

import pytest
from substrate_fakes import FakeBroker


@pytest.mark.asyncio
async def test_acquire_reconnects_to_the_same_actor():
    spec = importlib.util.find_spec('moyai.substrate_control')
    assert spec is not None, 'Substrate control client is not implemented'
    from pydantic_ai.workspaces import WorkspaceRef

    from moyai.substrate_control import SubstrateControl

    fake = FakeBroker({'token-a': 'session-a'})
    control = SubstrateControl('https://broker.test', lambda: 'token-a', 'test-space', 'template', 'actor-a', transport=fake.transport)
    actor = await control.acquire(None)
    ref = WorkspaceRef(provider='substrate', id=f'{actor.id}:{actor.uid}')
    attached = await control.acquire(ref)
    assert attached.uid == actor.uid
    assert len(fake.actors) == 1


@pytest.mark.asyncio
async def test_other_session_cannot_attach_to_another_actors_reference():
    from pydantic_ai.workspaces import WorkspaceRef, WorkspaceUnavailableError

    from moyai.substrate_control import SubstrateControl

    fake = FakeBroker({'token-a': 'session-a', 'token-b': 'session-b'})
    first = SubstrateControl('https://broker.test', lambda: 'token-a', 'test-space', 'template', 'actor-a', transport=fake.transport)
    second = SubstrateControl('https://broker.test', lambda: 'token-b', 'test-space', 'template', 'actor-a', transport=fake.transport)
    actor = await first.acquire(None)
    with pytest.raises(WorkspaceUnavailableError):
        await second.acquire(WorkspaceRef(provider='substrate', id=f'{actor.id}:{actor.uid}'))


@pytest.mark.asyncio
async def test_replaced_actor_fails_without_allocating_replacement():
    from pydantic_ai.workspaces import WorkspaceRef, WorkspaceUnavailableError

    from moyai.substrate_control import SubstrateControl

    fake = FakeBroker({'token-a': 'session-a'})
    control = SubstrateControl('https://broker.test', lambda: 'token-a', 'test-space', 'template', 'actor-a', transport=fake.transport)
    actor = await control.acquire(None)
    ref = WorkspaceRef(provider='substrate', id=f'{actor.id}:{actor.uid}')
    fake.actors[('test-space', 'actor-a')].uid = 'replacement'
    with pytest.raises(WorkspaceUnavailableError):
        await control.acquire(ref)
    assert len(fake.actors) == 1


@pytest.mark.asyncio
async def test_chunked_transfer_round_trips_eight_megabytes():
    from moyai.substrate_control import SubstrateControl
    fake = FakeBroker({'token-a': 'session-a'})
    control = SubstrateControl('https://broker.test', lambda: 'token-a', 'test-space', 'template', 'actor-a', transport=fake.transport)
    actor = await control.acquire(None)
    content = b'0123456789abcdef' * (8 * 1024 * 1024 // 16)
    assert hasattr(control, 'write_file'), 'chunked transfer is not implemented'
    await control.write_file(actor, 'large.bin', content)
    assert await control.read_file(actor, 'large.bin') == content


@pytest.mark.asyncio
async def test_chunked_upload_to_absolute_workspace_path_works_with_actual_guest(tmp_path, monkeypatch):
    from pathlib import Path
    from types import SimpleNamespace
    guest_dir = Path(__file__).resolve().parents[2] / 'integration/substrate_poc/guest'
    monkeypatch.syspath_prepend(str(guest_dir))
    from workspace import Workspace

    from moyai.substrate_control import SubstrateControl
    guest = Workspace(tmp_path)
    control = SubstrateControl('https://broker.test', lambda: 'token', 'space', 'template', 'actor')
    async def request(actor, path, body):
        if path == '/file/upload/start': guest.begin_upload(body['id'], body['path'], body['size'])
        elif path == '/file/upload/chunk': guest.upload_chunk(body['id'], body['offset'], body['data'])
        elif path == '/file/upload/finish': guest.finish_upload(body['id'])
        elif path == '/file/read/chunk': return {'data': guest.read_chunk(body['path'], body['offset'], body['limit'])}
        else: raise AssertionError(path)
        return {'/file/upload/start': {'started': True}, '/file/upload/chunk': {'written': True},
                '/file/upload/finish': {'published': True}}[path]
    control._guest = request
    content = b'0123456789abcdef' * (8 * 1024 * 1024 // 16)
    await control.write_file(SimpleNamespace(uid='uid'), '/workspace/dir/file', content)
    assert await control.read_file(SimpleNamespace(uid='uid'), '/workspace/dir/file') == content


@pytest.mark.parametrize('path', ['/etc/passwd', '../secret', '/workspace/../secret', '/workspace//bad', 'a/./b'])
async def test_file_transfer_rejects_paths_outside_workspace(path):
    from moyai.substrate_control import SubstrateControl
    control = SubstrateControl('https://broker.test', lambda: 'token', 'space', 'template', 'actor')
    with pytest.raises(ValueError, match='workspace path'):
        await control.write_file(None, path, b'data')
