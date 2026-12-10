"""Authenticated actor-local POC endpoint; do not expose as a public service."""

import base64
import binascii
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from auth import AuthenticationError
from workspace import WorkspaceError


MAX_BODY = 3 * 1024 * 1024


def make_server(address, workspace, authenticator):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def respond(self, status, value):
            body = json.dumps(value, separators=(",", ":")).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            self.respond(200 if self.path == "/health" else 404, {"ready": self.path == "/health"})

        def do_POST(self):
            try:
                length = int(self.headers.get("Content-Length", "-1"))
                if length < 0 or length > MAX_BODY:
                    self.respond(413, {"error": "invalid body size"})
                    return
                body = self.rfile.read(length)
                if len(body) != length:
                    self.respond(400, {"error": "incomplete body"})
                    return
                signature = base64.b64decode(self.headers.get("X-Signature", ""), validate=True)
                authenticator.verify(self.headers.get("X-Actor", ""), self.headers.get("X-Time", ""),
                                     self.headers.get("X-Nonce", ""), "POST", self.path, body, signature)
            except (ValueError, binascii.Error, AuthenticationError):
                self.respond(401, {"error": "unauthorized"})
                return
            try:
                payload = json.loads(body)
                if not isinstance(payload, dict):
                    raise ValueError("object required")
                if self.path == "/command/start" and set(payload) == {"id", "argv", "env", "timeout"}:
                    workspace.start(payload["id"], payload["argv"], payload["env"], payload["timeout"])
                    result = {"accepted": True}
                elif self.path == "/command/read" and set(payload) == {"id"}:
                    result = workspace.read_command(payload["id"])
                elif self.path == "/command/stop" and set(payload) == {"id"}:
                    workspace.stop(payload["id"])
                    result = {"stopped": True}
                elif self.path == "/file/write" and set(payload) == {"path", "data"}:
                    workspace.write_file(payload["path"], payload["data"])
                    result = {"written": True}
                elif self.path == "/file/read" and set(payload) == {"path"}:
                    result = {"data": workspace.read_file(payload["path"])}
                elif self.path == "/file/upload/start" and set(payload) == {"id", "path", "size"}:
                    workspace.begin_upload(payload["id"], payload["path"], payload["size"])
                    result = {"started": True}
                elif self.path == "/file/upload/chunk" and set(payload) == {"id", "offset", "data"}:
                    workspace.upload_chunk(payload["id"], payload["offset"], payload["data"])
                    result = {"written": True}
                elif self.path == "/file/upload/finish" and set(payload) == {"id"}:
                    workspace.finish_upload(payload["id"])
                    result = {"published": True}
                elif self.path == "/file/upload/abort" and set(payload) == {"id"}:
                    workspace.abort_upload(payload["id"])
                    result = {"aborted": True}
                elif self.path == "/file/read/chunk" and set(payload) == {"path", "offset", "limit"}:
                    result = {"data": workspace.read_chunk(payload["path"], payload["offset"], payload["limit"])}
                elif self.path in {"/command/start", "/command/read", "/command/stop", "/file/write", "/file/read",
                                   "/file/upload/start", "/file/upload/chunk", "/file/upload/finish", "/file/upload/abort", "/file/read/chunk"}:
                    raise ValueError("invalid fields")
                else:
                    self.respond(404, {"error": "not found"})
                    return
            except (ValueError, TypeError, KeyError, WorkspaceError):
                self.respond(400, {"error": "invalid request or operation"})
                return
            self.respond(200, result)

    return ThreadingHTTPServer(address, Handler)
