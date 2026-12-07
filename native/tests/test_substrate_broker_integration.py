"""Exercise the provider through real broker authorization and guest primitives locally."""
import hashlib
import importlib.util
import json
from pathlib import Path

import httpx
import pytest


@pytest.mark.asyncio
async def test_two_session_driver_through_broker_policy_and_guest(tmp_path, monkeypatch):
    root = Path(__file__).resolve().parents[2]
    monkeypatch.syspath_prepend(str(root / 'integration/substrate_poc/broker'))
    monkeypatch.syspath_prepend(str(root / 'integration/substrate_poc/guest'))
    from policy import MultiActorPolicy
    from service import create_multi_app
    from workspace import Workspace

    path = root / 'integration/substrate_poc/live_isolation.py'
    spec = importlib.util.spec_from_file_location('integration_live_driver', path)
    driver = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(driver)
    sessions, actors, credentials = [], {}, {}
    for name, token in [('session-a', 'token-a'), ('session-b', 'token-b')]:
        actor = 'actor-' + hashlib.sha256(name.encode()).hexdigest()[:24]
        token_path = tmp_path / f'{name}.token'
        token_path.write_text(token)
        sessions.append({'key': name, 'actor': actor, 'token_file': str(token_path)})
        actors[name] = actor
        credentials[name] = token
    mapping = tmp_path / 'tokens.json'
    mapping.write_text(json.dumps({s['actor']: s['token_file'] for s in sessions}))
    guests = {actor: Workspace(tmp_path / actor) for actor in actors.values()}

    async def upstream(method, request):
        if method == 'GetActorTemplate':
            return {'metadata': {'atespace': 'space', 'name': 'guest', 'uid': 'template-uid'}}
        ref = request['actor'].get('metadata', request['actor'])
        metadata = {**ref, 'uid': 'uid-' + ref['name']}
        return {'actor': {'metadata': metadata}} if method == 'ResumeActor' else {'metadata': metadata}

    async def guest(space, actor, uid, path, payload):
        workspace = guests[actor]
        if path == '/command/start':
            workspace.start(payload['id'], payload['argv'], payload['env'], payload['timeout'])
            return {'accepted': True}
        if path == '/command/read':
            return workspace.read_command(payload['id'])
        if path == '/file/upload/start':
            workspace.begin_upload(payload['id'], payload['path'], payload['size'])
            return {'started': True}
        if path == '/file/upload/chunk':
            workspace.upload_chunk(payload['id'], payload['offset'], payload['data'])
            return {'written': True}
        if path == '/file/upload/finish':
            workspace.finish_upload(payload['id'])
            return {'published': True}
        if path == '/file/read/chunk':
            return {'data': workspace.read_chunk(payload['path'], payload['offset'], payload['limit'])}
        raise AssertionError(path)

    policy = MultiActorPolicy('space', 'guest', actors, upstream)
    app = create_multi_app(policy, guest, lambda: credentials)
    result = await driver.exercise('https://broker.test', 'space', 'guest', *sessions,
        actor_prefix='actor', token_map=str(mapping), verify=True, transport=httpx.ASGITransport(app=app))
    assert result['reattached_data_verified'] == 2
    assert result['cross_control_denied'] == result['cross_guest_denied'] == 2
