"""Start the synthetic guest using its projected Substrate actor identity."""
import base64
import os
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from auth import Authenticator
from server import make_server
from workspace import Workspace


def main():
    identity = Path("/run/moyai/uid")
    if not identity.read_text().strip():
        raise ValueError("projected actor UID is empty")
    raw_key = base64.b64decode(os.environ["MOYAI_GUEST_PUBLIC_KEY"], validate=True)
    public_key = Ed25519PublicKey.from_public_bytes(raw_key)
    make_server(("0.0.0.0", 80), Workspace(Path("/var/lib/moyai"), directory=Path("/workspace")),
                Authenticator(public_key, lambda: identity.read_text().strip(), max_body=3 * 1024 * 1024)).serve_forever()


if __name__ == "__main__":
    main()
