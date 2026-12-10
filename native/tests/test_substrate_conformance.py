"""Pinned contract against local guest primitives, not a live broker test.

The local adapter reports the temporary guest directory instead of /workspace;
real actor working directory and broker authorization require live tests.
"""
import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from pydantic_ai.workspaces.conformance import WorkspaceBackendSuite

from moyai.substrate_control import SubstrateControl
from moyai.substrate_workspace import SubstrateBackend

GUEST = Path(__file__).resolve().parents[2] / 'integration/substrate_poc/guest'
sys.path.insert(0, str(GUEST))
from workspace import Workspace as GuestWorkspace


class LocalGuestControl(SubstrateControl):
    def __init__(self, guest):
        super().__init__('https://local.test', lambda: 'test', 'space', 'template', 'actor')
        self.guest = guest

    async def acquire(self, ref):
        return SimpleNamespace(id='local', uid='uid')

    async def _guest(self, actor, path, payload):
        if path == '/command/start':
            await asyncio.to_thread(self.guest.start, payload['id'], payload['argv'], payload['env'], payload['timeout'])
            return {'accepted': True}
        if path == '/command/read':
            return await asyncio.to_thread(self.guest.read_command, payload['id'])
        if path == '/command/stop':
            await asyncio.to_thread(self.guest.stop, payload['id'])
            return {'stopped': True}
        raise ValueError('unsupported local route')


class LocalBackend(SubstrateBackend):
    async def working_dir(self):
        await self._get()
        return str(self.control.guest.directory.resolve())


@pytest.fixture(scope='session')
def anyio_backend():
    return 'asyncio'


class TestSubstrateLocalConformance(WorkspaceBackendSuite):
    @pytest.fixture
    def backend(self, tmp_path):
        return LocalBackend(LocalGuestControl(GuestWorkspace(tmp_path)))

    @pytest.fixture
    def fresh_backend(self, tmp_path):
        return lambda: LocalBackend(LocalGuestControl(GuestWorkspace(tmp_path / 'fresh')))

    @pytest.fixture
    def attach_backend(self, backend):
        return lambda ref: LocalBackend(backend.control, ref=ref)
