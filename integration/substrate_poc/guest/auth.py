"""Actor-bound request authentication for the experimental guest."""

import hashlib
import re
import threading
import time

from cryptography.exceptions import InvalidSignature


class AuthenticationError(ValueError):
    pass


def canonical(uid, timestamp, nonce, method, path, body):
    return "\n".join((uid, timestamp, nonce, method, path, hashlib.sha256(body).hexdigest())).encode()


class Authenticator:
    def __init__(self, public_key, actor_uid, *, max_skew=30, max_body=1024, max_nonces=10000):
        self.public_key, self.actor_uid = public_key, actor_uid
        self.max_skew, self.max_body, self.max_nonces = max_skew, max_body, max_nonces
        self._nonces = {}
        self._lock = threading.Lock()

    def verify(self, uid, stamp, nonce, method, path, body, signature):
        now = int(time.time())
        try:
            current_uid = self.actor_uid() if callable(self.actor_uid) else self.actor_uid
        except OSError:
            raise AuthenticationError("Invalid request") from None
        if (not current_uid or uid != current_uid or len(body) > self.max_body or not re.fullmatch(r"[0-9a-f]{32}", nonce)
                or not re.fullmatch(r"[0-9]{1,12}", stamp) or abs(now - int(stamp)) > self.max_skew):
            raise AuthenticationError("Invalid request")
        try:
            self.public_key.verify(signature, canonical(uid, stamp, nonce, method, path, body))
        except (InvalidSignature, ValueError, TypeError):
            raise AuthenticationError("Invalid request") from None
        with self._lock:
            self._nonces = {n: until for n, until in self._nonces.items() if until >= now}
            if nonce in self._nonces or len(self._nonces) >= self.max_nonces:
                raise AuthenticationError("Invalid request")
            self._nonces[nonce] = int(stamp) + self.max_skew
