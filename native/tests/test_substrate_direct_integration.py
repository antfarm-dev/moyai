"""Direct provider and real local signed guest, with simulated Substrate API."""
import asyncio
import threading
from pathlib import Path

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from test_substrate_direct_control import ReceiptStore

from moyai.substrate_direct_control import DirectSubstrateControl
from moyai.substrate_guest import SubstrateGuest
from moyai.substrate_workspace import SubstrateBackend


@pytest.mark.asyncio
async def test_direct_backend_signed_guest_and_worker_restart(tmp_path, monkeypatch):
    root = Path(__file__).resolve().parents[2] / 'integration/substrate_poc/guest'
    monkeypatch.syspath_prepend(str(root))
    from auth import Authenticator
    from server import make_server
    from workspace import Workspace
    key = Ed25519PrivateKey.generate()
    server = make_server(('127.0.0.1', 0), Workspace(tmp_path), Authenticator(key.public_key(), 'uid', max_body=3 * 1024 * 1024))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    async def forward(request):
        async with httpx.AsyncClient(timeout=5) as client:
            response = await client.post(f'http://127.0.0.1:{server.server_port}{request.url.path}', headers=dict(request.headers), content=request.content)
            return httpx.Response(response.status_code, content=response.content)
    class API:
        async def call(self, method, data):
            meta = {'atespace': 'space', 'name': 'actor', 'uid': 'uid'}
            return {'actor': {'metadata': meta}} if method == 'ResumeActor' else {'metadata': meta}
    receipts = ReceiptStore()
    transport = httpx.MockTransport(forward)
    def control():
        return DirectSubstrateControl('https://api.example', 'space', 'guest', 'actor', api=API(), receipts=receipts,
            guest_factory=lambda space, actor, uid: SubstrateGuest('https://router.test', f'{space}/{actor}', uid, key, '/ca', transport=transport))
    try:
        backend = SubstrateBackend(control())
        actor = await backend._get()
        await backend.control.write_file(actor, 'marker', b'hello')
        result = await backend.run(['printf', 'direct-ok'])
        # The local guest root is a temporary directory, so use its file API for content.
        assert await backend.control.read_file(actor, 'marker') == b'hello'
        restored = SubstrateBackend(control(), ref=backend.ref)
        assert (await restored._get()).uid == 'uid'
        assert await restored.control.read_file(await restored._get(), 'marker') == b'hello'
        assert (result.exit_code, result.stdout) == (0, 'direct-ok')
    finally:
        await asyncio.to_thread(server.shutdown)
        server.server_close()
        thread.join(timeout=5)
