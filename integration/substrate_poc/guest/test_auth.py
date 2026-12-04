import unittest
from unittest.mock import patch

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from auth import Authenticator, AuthenticationError, canonical


class AuthenticationTests(unittest.TestCase):
    def setUp(self):
        self.key = Ed25519PrivateKey.generate()
        self.auth = Authenticator(self.key.public_key(), "actor-uid", max_skew=30)

    def signed(self, uid="actor-uid", stamp="1000", nonce="a" * 32, method="POST", path="/command", body=b"{}"):
        return self.key.sign(canonical(uid, stamp, nonce, method, path, body))

    @patch("auth.time.time", return_value=1000)
    def test_valid_request_then_replay_is_denied(self, _clock):
        sig = self.signed()
        self.auth.verify("actor-uid", "1000", "a" * 32, "POST", "/command", b"{}", sig)
        with self.assertRaises(AuthenticationError):
            self.auth.verify("actor-uid", "1000", "a" * 32, "POST", "/command", b"{}", sig)

    @patch("auth.time.time", return_value=1000)
    def test_wrong_actor_expiry_and_tampered_body_are_denied(self, _clock):
        sig = self.signed()
        for uid, stamp, body in [("wrong", "1000", b"{}"), ("actor-uid", "900", b"{}"), ("actor-uid", "1000", b"changed")]:
            with self.assertRaises(AuthenticationError):
                self.auth.verify(uid, stamp, "a" * 32, "POST", "/command", body, sig)

    @patch("auth.time.time", return_value=1000)
    def test_oversized_body_and_invalid_nonce_are_denied(self, _clock):
        for nonce, body in [("x", b"{}"), ("a" * 32, b"x" * 1025)]:
            with self.assertRaises(AuthenticationError):
                self.auth.verify("actor-uid", "1000", nonce, "POST", "/command", body, b"bad")

    @patch("auth.time.time", return_value=1000)
    def test_restored_actor_uses_current_projected_identity(self, _clock):
        current = ["golden-uid"]
        auth = Authenticator(self.key.public_key(), lambda: current[0])
        current[0] = "restored-uid"
        nonce = "b" * 32
        signature = self.signed(uid="restored-uid", nonce=nonce)
        auth.verify("restored-uid", "1000", nonce, "POST", "/command", b"{}", signature)
        with self.assertRaises(AuthenticationError):
            auth.verify("golden-uid", "1000", "c" * 32, "POST", "/command", b"{}",
                        self.signed(uid="golden-uid", nonce="c" * 32))
