import json
import unittest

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
