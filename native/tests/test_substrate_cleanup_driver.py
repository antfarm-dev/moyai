"""Cleanup must never advance after an uncertain actor deletion."""
import importlib.util
from pathlib import Path

import httpx
import pytest


@pytest.fixture
def cleanup():
    path = Path(__file__).resolve().parents[2] / 'integration/substrate_poc/cleanup.py'
    spec = importlib.util.spec_from_file_location('cleanup_driver', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.asyncio
async def test_cleanup_runs_actor_deletes_before_shared_cleanup(cleanup):
    calls = []
    def handler(request):
        calls.append((request.url.path, request.headers['authorization']))
        return httpx.Response(200, json={'deleted': True})
    result = await cleanup.cleanup('https://broker.test', ['a', 'b'], 'operator', verify=True,
                                   transport=httpx.MockTransport(handler))
    assert result == {'actors_deleted': 2, 'shared_deleted': True}
    assert calls == [('/cleanup', 'Bearer a'), ('/cleanup', 'Bearer b'), ('/admin/cleanup', 'Bearer operator')]


@pytest.mark.asyncio
async def test_cleanup_stops_without_retry_on_uncertain_delete(cleanup):
    calls = []
    def handler(request):
        calls.append(request.url.path)
        raise httpx.ReadTimeout('uncertain')
    with pytest.raises(RuntimeError, match='reconciliation'):
        await cleanup.cleanup('https://broker.test', ['a', 'b'], 'operator', verify=True,
                              transport=httpx.MockTransport(handler))
    assert calls == ['/cleanup']
