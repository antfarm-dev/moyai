import json
import unittest
from unittest.mock import patch

import httpx
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from guest_client import GuestClient


class GuestClientTests(unittest.IsolatedAsyncioTestCase):
    async def test_signs_target_and_rejects_redirects(self):
        key = Ed25519PrivateKey.generate()
        async def handler(request):
            self.assertEqual(request.headers["ate-target-actor"], "moyai-poc/actor")
            self.assertEqual(request.headers["x-actor"], "uid")
            self.assertEqual(json.loads(request.content), {"path": "x"})
            return httpx.Response(302, headers={"location": "https://elsewhere.invalid"})
        client = GuestClient("https://router.example", "moyai-poc/actor", "uid", key, "/unused", transport=httpx.MockTransport(handler))
        with self.assertRaises(RuntimeError):
            await client("/file/read", {"path": "x"})

    async def test_requires_https(self):
        with self.assertRaises(ValueError):
            GuestClient("http://router.example", "moyai-poc/actor", "uid", Ed25519PrivateKey.generate(), "/unused")

    async def test_requires_client_identity_for_real_router(self):
        with self.assertRaisesRegex(ValueError, "client certificate"):
            GuestClient("https://router.example", "poc/actor", "uid", Ed25519PrivateKey.generate(), "/ca")

    async def test_router_tls_loads_projected_client_identity(self):
        from unittest.mock import MagicMock
        context = MagicMock()
        key = Ed25519PrivateKey.generate()
        client = GuestClient("https://router.example", "poc/actor", "uid", key, "/ca",
                             client_cert="/identity/bundle.pem")
        with patch('guest_client.ssl.create_default_context', return_value=context), \
             patch('guest_client.httpx.AsyncClient', side_effect=RuntimeError('stop after TLS setup')):
            with self.assertRaisesRegex(RuntimeError, 'stop after TLS setup'):
                await client('/file/read', {'path': 'x'})
        context.load_cert_chain.assert_called_once_with('/identity/bundle.pem')
