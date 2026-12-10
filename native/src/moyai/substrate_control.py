"""Experimental single-actor broker client for the in-cluster POC."""

import asyncio
import base64
import hashlib
import json
import logging
import re
import ssl
from types import SimpleNamespace
from urllib.parse import urlsplit
from uuid import uuid4

import httpx
from pydantic_ai.workspaces import WorkspaceTimeoutError, WorkspaceUnavailableError

logger = logging.getLogger(__name__)
POLL_GRACE_SECONDS = 10


def validate_actor_prefix(prefix):
    # The broker accepts Kubernetes-style names up to 63 characters; the
    # session suffix consumes one hyphen and 24 hexadecimal characters.
    if (not isinstance(prefix, str) or len(prefix) > 38
            or not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]*[a-z0-9])?", prefix)):
        raise ValueError("Invalid Substrate actor prefix")


class SubstrateControl:
    def __init__(self, broker_url, token_loader, atespace, template, actor, *, verify: ssl.SSLContext | bool | str = True, transport=None):
        parsed = urlsplit(broker_url)
        if (parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password
                or parsed.path not in ("", "/") or parsed.query or parsed.fragment or verify is False):
            raise ValueError("Broker requires a verified HTTPS origin")
        self.url, self.token_loader = broker_url.rstrip("/"), token_loader
        self.atespace, self.template, self.actor = atespace, template, actor
        self.verify, self.transport = verify, transport

    async def _post(self, path, data):
        token = self.token_loader()
        if not token:
            raise ValueError("Broker token is empty")
        async with httpx.AsyncClient(verify=self.verify, transport=self.transport, follow_redirects=False, timeout=65) as client:  # noqa: SIM117
            async with client.stream("POST", self.url + path, json=data, headers={"Authorization": "Bearer " + token}) as response:
                if response.status_code != 200:
                    raise WorkspaceUnavailableError(f"Substrate broker returned HTTP {response.status_code}")
                content = bytearray()
                async for chunk in response.aiter_bytes():
                    if len(content) + len(chunk) > 3 * 1024 * 1024:
                        raise WorkspaceUnavailableError("Substrate broker response exceeds limit")
                    content.extend(chunk)
                try:
                    result = json.loads(content)
                except (ValueError, UnicodeDecodeError):
                    raise WorkspaceUnavailableError("Invalid Substrate broker response") from None
                if not isinstance(result, dict):
                    raise WorkspaceUnavailableError("Invalid Substrate broker response")
                return result

    async def _control(self, method, request):
        return await self._post("/control", {"method": method, "request": request})

    async def _guest(self, actor, path, payload):
        return await self._post("/guest", {"uid": actor.uid, "path": path, "payload": payload})

    async def check(self):
        data = await self._control("GetActorTemplate", {"actor_template": {"atespace": self.atespace, "name": self.template}})
        metadata = data.get("metadata", {})
        if (metadata.get("atespace") != self.atespace or metadata.get("name") != self.template
                or not isinstance(metadata.get("uid"), str) or not metadata["uid"]):
            raise WorkspaceUnavailableError("Substrate template identity changed")

    def reference_identity(self):
        installation = hashlib.sha256(self.url.encode()).hexdigest()[:16]
        return f"v1:{installation}:{self.atespace}/{self.actor}"

    async def acquire(self, ref):
        actor_ref = {"atespace": self.atespace, "name": self.actor}
        identity = self.reference_identity()
        if ref is not None and (ref.provider != "substrate" or not ref.id.startswith(identity + ":")
                                or not ref.id[len(identity) + 1:]):
            raise WorkspaceUnavailableError("Substrate workspace belongs to another installation")
        if ref is None:
            try:
                data = await self._control("CreateActor", {"actor": {"metadata": actor_ref,
                    "actor_template": {"atespace": self.atespace, "name": self.template}}})
            except (httpx.TransportError, WorkspaceUnavailableError):
                raise WorkspaceUnavailableError("Substrate actor creation outcome is uncertain; reconciliation is required") from None
        else:
            data = await self._control("GetActor", {"actor": actor_ref})
        metadata = data.get("metadata", {})
        uid = metadata.get("uid") if isinstance(metadata, dict) else None
        if (not isinstance(metadata, dict) or metadata.get("atespace") != self.atespace or metadata.get("name") != self.actor
                or not isinstance(uid, str) or not uid or (ref is not None and ref.id != f"{identity}:{uid}")):
            message = ("Substrate actor creation outcome is uncertain; reconciliation is required"
                       if ref is None else "Substrate actor identity changed")
            raise WorkspaceUnavailableError(message)
        resumed = await self._control("ResumeActor", {"actor": actor_ref})
        resumed_metadata = resumed.get("actor", {}).get("metadata", {})
        if (resumed_metadata.get("atespace") != self.atespace or resumed_metadata.get("name") != self.actor
                or resumed_metadata.get("uid") != uid):
            raise WorkspaceUnavailableError("Substrate actor identity changed during resume")
        return SimpleNamespace(id=identity, uid=uid)

    @staticmethod
    def _file_path(path):
        if not isinstance(path, str):
            raise TypeError("Invalid workspace path")
        path = path.removeprefix('/workspace/')
        if not path or path.startswith('/') or any(part in ('', '.', '..') for part in path.split('/')) or '\0' in path:
            raise ValueError("Invalid workspace path")
        return path

    async def write_file(self, actor, path, content):
        path = self._file_path(path)
        if not isinstance(content, bytes) or len(content) > 16 * 1024 * 1024:
            raise ValueError("Substrate file exceeds the 16 MiB limit")
        ident = uuid4().hex
        def confirmed(response, field):
            return isinstance(response, dict) and set(response) == {field} and response[field] is True
        try:
            if not confirmed(await self._guest(actor, "/file/upload/start", {"id": ident, "path": path, "size": len(content)}), "started"):
                raise WorkspaceUnavailableError("Unconfirmed upload start")
            for offset in range(0, len(content), 65536):
                encoded = base64.b64encode(content[offset:offset + 65536]).decode()
                if not confirmed(await self._guest(actor, "/file/upload/chunk", {"id": ident, "offset": offset, "data": encoded}), "written"):
                    raise WorkspaceUnavailableError("Unconfirmed upload chunk")
            if not confirmed(await self._guest(actor, "/file/upload/finish", {"id": ident}), "published"):
                raise WorkspaceUnavailableError("Unconfirmed upload publication")
        except (httpx.TransportError, WorkspaceUnavailableError):
            raise WorkspaceUnavailableError("Substrate file upload outcome is uncertain") from None

    async def read_file(self, actor, path):
        path = self._file_path(path)
        content = bytearray()
        while True:
            data = await self._guest(actor, "/file/read/chunk", {"path": path, "offset": len(content), "limit": 65536})
            try:
                chunk = base64.b64decode(data["data"], validate=True)
            except (KeyError, TypeError, ValueError):
                raise WorkspaceUnavailableError("Invalid Substrate file response") from None
            if len(chunk) > 65536 or len(content) + len(chunk) > 16 * 1024 * 1024:
                raise WorkspaceUnavailableError("Substrate file exceeds the 16 MiB limit")
            content.extend(chunk)
            if len(chunk) < 65536:
                return bytes(content)

    async def run(self, actor, argv, *, env, timeout):
        ident = uuid4().hex
        try:
            try:
                await self._guest(actor, "/command/start", {"id": ident, "argv": argv, "env": env, "timeout": timeout or 60})
            except (httpx.TransportError, WorkspaceUnavailableError):
                pass  # An uncertain acknowledgement must never cause resubmission.
            deadline = asyncio.get_running_loop().time() + (timeout or 60) + POLL_GRACE_SECONDS
            while True:
                remaining = deadline - asyncio.get_running_loop().time()
                if remaining <= 0:
                    raise WorkspaceUnavailableError("Substrate command outcome is uncertain")
                try:
                    async with asyncio.timeout(remaining):
                        result = await self._guest(actor, "/command/read", {"id": ident})
                except (TimeoutError, httpx.TransportError, WorkspaceUnavailableError):
                    raise WorkspaceUnavailableError("Substrate command outcome is uncertain") from None
                if result.get("state") == "done":
                    if type(result.get("exit_code")) is not int or type(result.get("timed_out")) is not bool:
                        raise WorkspaceUnavailableError("Invalid Substrate command result; outcome is uncertain")
                    try:
                        stdout_bytes = base64.b64decode(result["out"], validate=True)
                        stderr_bytes = base64.b64decode(result["err"], validate=True)
                    except (KeyError, TypeError, ValueError):
                        raise WorkspaceUnavailableError("Invalid Substrate command result; outcome is uncertain") from None
                    if len(stdout_bytes) > 1024 * 1024 or len(stderr_bytes) > 1024 * 1024:
                        raise WorkspaceUnavailableError("Substrate command output exceeds limit; outcome is uncertain")
                    stdout = stdout_bytes.decode("utf-8", "replace")
                    stderr = stderr_bytes.decode("utf-8", "replace")
                    if result["timed_out"]:
                        raise WorkspaceTimeoutError("Substrate command timed out", stdout=stdout, stderr=stderr)
                    return SimpleNamespace(exit_code=result["exit_code"], stdout=stdout, stderr=stderr)
                await asyncio.sleep(min(.15, max(0, deadline - asyncio.get_running_loop().time())))
        except asyncio.CancelledError:
            try:
                await asyncio.shield(self._guest(actor, "/command/stop", {"id": ident}))
            except Exception:  # noqa: BLE001
                logger.warning("Substrate command cancellation could not be confirmed")
            raise
