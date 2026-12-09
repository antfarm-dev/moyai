import asyncio
import unittest
from unittest.mock import AsyncMock
from fastapi.testclient import TestClient
import httpx
from grpclib.const import Status
from grpclib.exceptions import GRPCError
from service import create_app

class BrokerServiceTests(unittest.IsolatedAsyncioTestCase):

    def setUp(self):
        self.control = AsyncMock()
        self.control.invoke.return_value = {'metadata': {'atespace': 'test', 'name': 'actor', 'uid': 'uid'}}
        self.guest = AsyncMock(return_value={'data': 'eA=='})
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=create_app(self.control, self.guest, lambda: 'test-token', 'uid')), base_url='https://broker')

    async def test_bearer_is_required_before_upstream_call(self):
        response = await self.client.post('/control', json={'method': 'GetActor', 'request': {}})
        self.assertEqual(response.status_code, 401)
        self.control.invoke.assert_not_awaited()

    async def test_extra_fields_are_denied(self):
        response = await self.client.post('/control', headers={'Authorization': 'Bearer test-token'}, json={'method': 'GetActor', 'request': {}, 'extra': 1})
        self.assertEqual(response.status_code, 422)
        self.control.invoke.assert_not_awaited()

    async def test_missing_actor_returns_not_found_without_leaking_upstream_details(self):
        self.control.invoke.side_effect = GRPCError(Status.NOT_FOUND, 'sensitive upstream detail')
        response = await self.client.post('/control', headers={'Authorization': 'Bearer test-token'}, json={'method': 'GetActor', 'request': {}})
        self.assertEqual(response.status_code, 404)
        self.assertNotIn('sensitive upstream detail', response.text)

    async def test_guest_request_must_match_uid_and_allowed_path(self):
        for uid, path in [('other', '/file/read'), ('uid', '/arbitrary')]:
            response = await self.client.post('/guest', headers={'Authorization': 'Bearer test-token'}, json={'uid': uid, 'path': path, 'payload': {'path': 'x'}})
            self.assertEqual(response.status_code, 403)
        self.guest.assert_not_awaited()

    async def test_guest_read_is_forwarded(self):
        response = await self.client.post('/guest', headers={'Authorization': 'Bearer test-token'}, json={'uid': 'uid', 'path': '/file/read', 'payload': {'path': 'x'}})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {'data': 'eA=='})

    async def test_uid_can_be_bound_after_actor_creation(self):
        current = {'uid': None}
        client = httpx.AsyncClient(transport=httpx.ASGITransport(app=create_app(self.control, self.guest, lambda: 'test-token', lambda: current['uid'])), base_url='https://broker')
        request = {'uid': 'uid', 'path': '/file/read', 'payload': {'path': 'x'}}
        headers = {'Authorization': 'Bearer test-token'}
        self.assertEqual((await client.post('/guest', headers=headers, json=request)).status_code, 403)
        current['uid'] = 'uid'
        self.assertEqual((await client.post('/guest', headers=headers, json=request)).status_code, 200)

    async def test_oversized_request_is_rejected_before_dispatch(self):
        response = await self.client.post('/control', headers={'Authorization': 'Bearer test-token'}, content=b'x' * (3 * 1024 * 1024 + 1))
        self.assertEqual(response.status_code, 413)
        self.control.invoke.assert_not_awaited()

    async def test_cleanup_requires_authentication(self):
        cleanup = AsyncMock(return_value={'deleted': True})
        client = httpx.AsyncClient(transport=httpx.ASGITransport(app=create_app(self.control, self.guest, lambda: 'test-token', 'uid', cleanup=cleanup)), base_url='https://broker')
        self.assertEqual((await client.post('/cleanup', json={})).status_code, 401)
        cleanup.assert_not_awaited()
        response = await client.post('/cleanup', headers={'Authorization': 'Bearer test-token'}, json={})
        self.assertEqual(response.status_code, 200)
        cleanup.assert_awaited_once()

class BrokerConcurrencyTests(unittest.IsolatedAsyncioTestCase):

    async def test_guest_dispatch_limits_concurrent_requests(self):
        active = 0
        peak = 0
        entered = asyncio.Event()
        release = asyncio.Event()

        async def guest(path, payload):
            nonlocal active, peak
            active += 1
            peak = max(peak, active)
            if active >= 8:
                entered.set()
            await release.wait()
            active -= 1
            return {'ok': True}
        app = create_app(AsyncMock(), guest, lambda: 'test-token', 'uid')
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='https://broker') as client:
            request = {'uid': 'uid', 'path': '/file/read', 'payload': {'path': 'x'}}
            tasks = [asyncio.create_task(client.post('/guest', json=request, headers={'Authorization': 'Bearer test-token'})) for _ in range(10)]
            await asyncio.wait_for(entered.wait(), 2)
            await asyncio.sleep(0.05)
            release.set()
            responses = await asyncio.gather(*tasks)
        self.assertEqual(peak, 8)
        self.assertTrue(all((response.status_code == 200 for response in responses)))
