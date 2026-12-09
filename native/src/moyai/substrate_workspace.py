"""Experimental workspace contract; requires a separately supplied control client.

This module does not establish a secure connection or register a provider. It
must not be used with untrusted workloads until transport and lifecycle are
implemented and validated against a real Substrate installation.
"""

import asyncio
import hashlib
import json
from collections.abc import Mapping

from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.workspaces import CommandResult, WorkspaceCommand, WorkspaceRef, WorkspaceUnavailableError
from pydantic_ai.workspaces.protocol import validate_timeout

from .substrate_control import SubstrateControl, validate_actor_prefix


class SubstrateSandbox(AbstractCapability):
    """Session-scoped capability; broker authorization is required."""
    def __init__(self, settings):
        self.settings = settings

    def get_workspace(self, ctx, *, ref):
        from pathlib import Path
        settings = self.settings
        if ref is not None and ref.provider != "substrate":
            return None
        if not all((settings.substrate_broker_url, settings.substrate_ca_file,
                    settings.substrate_atespace, settings.substrate_template, settings.substrate_actor)):
            raise ValueError("Substrate POC broker configuration is incomplete")
        validate_actor_prefix(settings.substrate_actor)
        token_map = getattr(settings, "substrate_session_tokens_file", "")
        if not token_map and not settings.substrate_token_file:
            raise ValueError("Substrate broker credentials are not configured")
        session_key = ctx.deps.workspace_key
        if not isinstance(session_key, str) or not session_key:
            raise ValueError("Substrate workspace session is required")
        actor = f"{settings.substrate_actor}-{hashlib.sha256(session_key.encode()).hexdigest()[:24]}"
        if ref is not None:
            expected = f":{settings.substrate_atespace}/{actor}:"
            if expected not in ref.id:
                raise WorkspaceUnavailableError("Substrate workspace belongs to another session")
        def token_loader():
            if token_map:
                try:
                    token_path = json.loads(Path(token_map).read_text())[actor]
                    if not isinstance(token_path, str) or not token_path:
                        raise ValueError
                    return Path(token_path).read_text().strip()
                except (OSError, ValueError, KeyError, TypeError):
                    raise WorkspaceUnavailableError("Substrate session credentials are unavailable") from None
            return Path(settings.substrate_token_file).read_text().strip()
        control = SubstrateControl(settings.substrate_broker_url,
            token_loader, settings.substrate_atespace,
            settings.substrate_template, actor, verify=settings.substrate_ca_file)
        return SubstrateBackend(control, ref=ref)


class SubstrateBackend:
    def __init__(self, control, *, ref: WorkspaceRef | None = None):
        if ref is not None and ref.provider != "substrate":
            raise ValueError("Expected a Substrate workspace")
        self.control, self._ref = control, ref
        self._actor = None
        self._creation_uncertain = False
        self._lock = asyncio.Lock()

    @property
    def ref(self) -> WorkspaceRef | None:
        return self._ref

    async def _get(self):
        async with self._lock:
            if self._actor is None:
                if self._creation_uncertain:
                    raise WorkspaceUnavailableError("Substrate actor creation outcome is uncertain; reconciliation is required")
                creating = self._ref is None
                task = asyncio.create_task(self.control.acquire(self._ref))
                try:
                    actor = await asyncio.shield(task)
                except asyncio.CancelledError:
                    try:
                        actor = await asyncio.shield(task)
                        identity = f"{actor.id}:{actor.uid}"
                        if self._ref is not None and self._ref.id != identity:
                            raise WorkspaceUnavailableError("Substrate actor identity changed")
                        self._ref = WorkspaceRef(provider="substrate", id=identity)
                        self._actor = actor
                    except (Exception, asyncio.CancelledError):  # noqa: BLE001
                        if creating:
                            self._creation_uncertain = True
                    raise
                except Exception:
                    if creating:
                        self._creation_uncertain = True
                    raise
                identity = f"{actor.id}:{actor.uid}"
                if self._ref is not None and self._ref.id != identity:
                    raise WorkspaceUnavailableError("Substrate actor identity changed")
                self._ref = WorkspaceRef(provider="substrate", id=identity)
                self._actor = actor
            return self._actor

    async def working_dir(self) -> str:
        await self._get()
        return "/workspace"

    async def run(self, command: WorkspaceCommand, *, shell: bool = False,
                  env: Mapping[str, str] | None = None, timeout: float | None = None) -> CommandResult:
        validate_timeout(timeout)
        if isinstance(command, str):
            if not shell:
                raise TypeError("String commands require shell=True")
            argv = ["/bin/sh", "-c", command]
        else:
            if shell:
                raise TypeError("Argument sequences require shell=False")
            argv = list(command)
            if not argv or any(not isinstance(arg, str) for arg in argv):
                raise ValueError("Command must be a nonempty string sequence")
        result = await self.control.run(await self._get(), argv, env=dict(env or {}), timeout=timeout)
        return CommandResult(exit_code=result.exit_code, stdout=result.stdout, stderr=result.stderr)


class SubstrateProductComputer:
    """Product adapter for an already authorized, existing Substrate reference."""
    def __new__(cls, settings, identity):
        from pathlib import Path

        from .remote_workspace import RemoteProductComputer

        installation = hashlib.sha256(settings.substrate_broker_url.rstrip('/').encode()).hexdigest()[:16]
        prefix = f'v1:{installation}:{settings.substrate_atespace}/'
        if not identity.startswith(prefix):
            raise WorkspaceUnavailableError('Invalid Substrate workspace reference')
        parts = identity[len(prefix):].split(':')
        if len(parts) != 2 or not all(parts) or not parts[0].startswith(settings.substrate_actor + '-'):
            raise WorkspaceUnavailableError('Invalid Substrate workspace reference')
        actor = parts[0]
        def token_loader():
            try:
                if settings.substrate_session_tokens_file:
                    path = json.loads(Path(settings.substrate_session_tokens_file).read_text())[actor]
                else:
                    path = settings.substrate_token_file
                if not isinstance(path, str) or not path:
                    raise ValueError
                return Path(path).read_text().strip()
            except (OSError, KeyError, ValueError, TypeError):
                raise WorkspaceUnavailableError('Substrate session credentials are unavailable') from None
        control = SubstrateControl(settings.substrate_broker_url, token_loader, settings.substrate_atespace,
                                   settings.substrate_template, actor, verify=settings.substrate_ca_file)
        backend = SubstrateBackend(control, ref=WorkspaceRef(provider='substrate', id=identity))
        backend.provider = 'substrate'
        computer = RemoteProductComputer(backend, identity)
        async def write_bytes(raw, path):
            await control.write_file(await backend._get(), path, raw)
        async def copy_from_local(source, destination):
            def read_bounded():
                with Path(source).open('rb') as stream:
                    return stream.read(16 * 1024 * 1024 + 1)
            await write_bytes(await asyncio.to_thread(read_bounded), destination)
        from types import SimpleNamespace
        computer.filesystem = SimpleNamespace(write_bytes=SimpleNamespace(aio=write_bytes),
                                              copy_from_local=SimpleNamespace(aio=copy_from_local))
        return computer
