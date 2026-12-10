import base64
import json
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from auth import Authenticator, canonical
from server import make_server
from workspace import Workspace


class ServerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.key = Ed25519PrivateKey.generate()
        self.server = make_server(("127.0.0.1", 0), Workspace(Path(self.temp.name)),
                                  Authenticator(self.key.public_key(), "actor-uid", max_body=3 * 1024 * 1024))
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def post(self, path, obj, nonce, sign=True):
        body = json.dumps(obj, separators=(",", ":")).encode()
        stamp = str(int(time.time()))
        signature = self.key.sign(canonical("actor-uid", stamp, nonce, "POST", path, body)) if sign else b"invalid"
        request = urllib.request.Request(f"http://127.0.0.1:{self.server.server_port}{path}", body,
            {"Content-Type": "application/json", "X-Actor": "actor-uid", "X-Time": stamp,
             "X-Nonce": nonce, "X-Signature": base64.b64encode(signature).decode()})
        try:
            with urllib.request.urlopen(request, timeout=2) as response:
                return response.status, json.load(response)
        except urllib.error.HTTPError as error:
            return error.code, json.load(error)

    def test_authenticated_binary_roundtrip(self):
        payload = base64.b64encode(b"\x00abc\xff").decode()
        status, _ = self.post("/file/write", {"path": "x", "data": payload}, "a" * 32)
        self.assertEqual(status, 200)
        status, result = self.post("/file/read", {"path": "x"}, "b" * 32)
        self.assertEqual((status, result["data"]), (200, payload))

    def test_authenticated_chunk_upload_and_read(self):
        upload = "1" * 32
        status, _ = self.post("/file/upload/start", {"id": upload, "path": "chunked", "size": 3}, "1" * 32)
        self.assertEqual(status, 200)
        status, _ = self.post("/file/upload/chunk", {"id": upload, "offset": 0, "data": "AP8="}, "2" * 32)
        self.assertEqual(status, 200)
        status, _ = self.post("/file/upload/chunk", {"id": upload, "offset": 2, "data": "eA=="}, "3" * 32)
        self.assertEqual(status, 200)
        status, _ = self.post("/file/upload/finish", {"id": upload}, "4" * 32)
        self.assertEqual(status, 200)
        status, result = self.post("/file/read/chunk", {"path": "chunked", "offset": 1, "limit": 2}, "5" * 32)
        self.assertEqual((status, result["data"]), (200, "/3g="))

    def test_bad_signature_is_denied_before_write(self):
        status, _ = self.post("/file/write", {"path": "x", "data": "eA=="}, "c" * 32, sign=False)
        self.assertEqual(status, 401)
        self.assertFalse((Path(self.temp.name) / "workspace" / "x").exists())

    def test_unknown_fields_and_routes_are_rejected(self):
        status, _ = self.post("/file/read", {"path": "x", "extra": "ignored"}, "d" * 32)
        self.assertEqual(status, 400)
        status, _ = self.post("/arbitrary", {}, "e" * 32)
        self.assertEqual(status, 404)
