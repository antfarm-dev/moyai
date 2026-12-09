import tempfile
import unittest
from pathlib import Path

from upstream import ClientConfig, CONTROL_RPC_PREFIX
import ateapi_pb2 as pb


class ClientConfigTests(unittest.TestCase):
    def test_targets_installed_substrate_v1_control_service(self):
        self.assertEqual(CONTROL_RPC_PREFIX, "/substrate.ateapi.v1.Control/")

    def test_v1_actor_requests_accept_broker_identity_and_uid_preconditions(self):
        ref = {"atespace": "space", "name": "actor"}
        pb.CreateActorRequest(actor={"metadata": ref, "actor_template": {"atespace": "space", "name": "guest"}})
        pb.GetActorRequest(actor=ref)
        pb.ResumeActorRequest(actor=ref)
        request = pb.DeleteActorRequest(actor=ref, options={"uid": "actor-uid"})
        self.assertEqual(request.options.uid, "actor-uid")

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
