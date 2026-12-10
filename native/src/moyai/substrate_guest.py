"""Signed fixed-actor router requests for the isolated POC."""

import base64
import hashlib
import json
import ssl
import time
from urllib.parse import urlsplit
from uuid import uuid4

import httpx


class SubstrateGuest:
    def __init__(self, router, target, uid, key, ca_path, *, client_cert=None, transport=None):
        parsed = urlsplit(router)
        if (parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password
                or parsed.path not in ("", "/") or parsed.query or parsed.fragment or not ca_path):
            raise ValueError("A verified HTTPS router origin and CA are required")
        if transport is None and not client_cert:
            raise ValueError("A router client certificate is required")
        self.router, self.target, self.uid, self.key = router.rstrip("/"), target, uid, key
        self.ca_path, self.client_cert, self.transport = ca_path, client_cert, transport

    async def __call__(self, path, payload):
        body = json.dumps(payload, separators=(",", ":")).encode()
        if len(body) > 3 * 1024 * 1024:
            raise ValueError("payload too large")
        stamp, nonce = str(int(time.time())), uuid4().hex
        canonical = "\n".join((self.uid, stamp, nonce, "POST", path, hashlib.sha256(body).hexdigest())).encode()
        headers = {"ate-target-actor": self.target, "X-Actor": self.uid, "X-Time": stamp, "X-Nonce": nonce,
                   "X-Signature": base64.b64encode(self.key.sign(canonical)).decode(), "Content-Type": "application/json"}
        verify: ssl.SSLContext | bool = True
        if self.transport is None:
            context = ssl.create_default_context(cafile=self.ca_path)
            if not self.client_cert:
                raise ValueError("A router client certificate is required")
            context.load_cert_chain(self.client_cert)
            verify = context
        async with httpx.AsyncClient(verify=verify, transport=self.transport, follow_redirects=False, timeout=65) as client:  # noqa: SIM117
            async with client.stream("POST", self.router + path, content=body, headers=headers) as response:
                if response.status_code != 200:
                    raise RuntimeError(f"guest returned HTTP {response.status_code}")
                data = bytearray()
                async for chunk in response.aiter_bytes():
                    if len(data) + len(chunk) > 3 * 1024 * 1024:
                        raise RuntimeError("guest response too large")
                    data.extend(chunk)
                return json.loads(data)
