"""Exercise actual broker signing against an actual local guest HTTP server."""
import asyncio
import threading
from pathlib import Path

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey


@pytest.mark.asyncio
async def test_broker_signatures_are_accepted_by_guest_and_wrong_uid_denied(tmp_path, monkeypatch):
    root = Path(__file__).resolve().parents[2] / 'integration/substrate_poc'
    monkeypatch.syspath_prepend(str(root / 'broker'))
    monkeypatch.syspath_prepend(str(root / 'guest'))
    from auth import Authenticator
    from guest_client import GuestClient
    from server import make_server
    from workspace import Workspace

    key = Ed25519PrivateKey.generate()
    server = make_server(('127.0.0.1', 0), Workspace(tmp_path), Authenticator(key.public_key(), 'uid-a', max_body=3 * 1024 * 1024))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    async def forward(request):
        async with httpx.AsyncClient(timeout=5) as client:
            response = await client.post(f'http://127.0.0.1:{server.server_port}{request.url.path}',
                                         headers=dict(request.headers), content=request.content)
            return httpx.Response(response.status_code, content=response.content)
    transport = httpx.MockTransport(forward)
    try:
        client = GuestClient('https://router.test', 'space/actor-a', 'uid-a', key, '/unused', transport=transport)
        assert await client('/file/write', {'path': 'marker', 'data': 'aGVsbG8='}) == {'written': True}
        assert await client('/file/read', {'path': 'marker'}) == {'data': 'aGVsbG8='}
        wrong = GuestClient('https://router.test', 'space/actor-a', 'uid-b', key, '/unused', transport=transport)
        with pytest.raises(RuntimeError, match='HTTP 401'):
            await wrong('/file/read', {'path': 'marker'})
    finally:
        await asyncio.to_thread(server.shutdown)
        server.server_close()
        thread.join(timeout=5)
