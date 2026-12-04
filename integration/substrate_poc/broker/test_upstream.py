import tempfile
import unittest
from pathlib import Path

from upstream import ClientConfig


class ClientConfigTests(unittest.TestCase):
    def test_requires_https_and_explicit_ca(self):
        with self.assertRaises(ValueError):
            ClientConfig("http://api.example", "/tmp/ca", "/tmp/token")
        with self.assertRaises(ValueError):
            ClientConfig("https://api.example", "", "/tmp/token")

    def test_reads_rotated_token_without_caching(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "token"
            path.write_text("first\n")
            config = ClientConfig("https://api.example:443", "/tmp/ca", str(path))
            self.assertEqual(config.token(), "first")
            path.write_text("second\n")
            self.assertEqual(config.token(), "second")

    def test_empty_token_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "token"
            path.write_text("")
            with self.assertRaises(ValueError):
                ClientConfig("https://api.example", "/tmp/ca", str(path)).token()
