"""Exercise provider, broker policy, signed guest HTTP and workspace locally."""
import asyncio
import hashlib
import importlib.util
import json
import threading
from pathlib import Path

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey


@pytest.mark.asyncio
async def test_two_session_driver_through_broker_policy_and_guest(tmp_path, monkeypatch):
    root = Path(__file__).resolve().parents[2]
    monkeypatch.syspath_prepend(str(root / 'integration/substrate_poc/broker'))
    monkeypatch.syspath_prepend(str(root / 'integration/substrate_poc/guest'))
    from auth import Authenticator
    from guest_client import GuestClient
    from policy import MultiActorPolicy
    from server import make_server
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
    key = Ed25519PrivateKey.generate()
    servers = {actor: make_server(('127.0.0.1', 0), Workspace(tmp_path / actor),
                                  Authenticator(key.public_key(), 'uid-' + actor, max_body=3 * 1024 * 1024))
               for actor in actors.values()}
    threads = [threading.Thread(target=server.serve_forever, daemon=True) for server in servers.values()]
    for thread in threads:
        thread.start()

    async def upstream(method, request):
        if method == 'GetActorTemplate':
            return {'metadata': {'atespace': 'space', 'name': 'guest', 'uid': 'template-uid'}}
        ref = request['actor'].get('metadata', request['actor'])
        metadata = {**ref, 'uid': 'uid-' + ref['name']}
        return {'actor': {'metadata': metadata}} if method == 'ResumeActor' else {'metadata': metadata}

    async def guest(space, actor, uid, path, payload):
        async def forward(request):
            assert request.headers['ate-target-actor'] == f'{space}/{actor}'
            async with httpx.AsyncClient(timeout=5) as client:
                response = await client.post(f'http://127.0.0.1:{servers[actor].server_port}{request.url.path}',
                                             headers=dict(request.headers), content=request.content)
                return httpx.Response(response.status_code, content=response.content)
        client = GuestClient('https://router.test', f'{space}/{actor}', uid, key, '/unused',
                             transport=httpx.MockTransport(forward))
        return await client(path, payload)

    policy = MultiActorPolicy('space', 'guest', actors, upstream)
    app = create_multi_app(policy, guest, lambda: credentials)
    try:
        result = await driver.exercise('https://broker.test', 'space', 'guest', *sessions,
            actor_prefix='actor', token_map=str(mapping), verify=True, transport=httpx.ASGITransport(app=app))
        assert result['reattached_data_verified'] == 2
        assert result['cross_control_denied'] == result['cross_guest_denied'] == 2
    finally:
        for server in servers.values():
            await asyncio.to_thread(server.shutdown)
            server.server_close()
        for thread in threads:
            thread.join(timeout=5)
