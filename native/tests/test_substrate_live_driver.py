"""The live driver must exercise both positive and negative session controls."""
import asyncio
import hashlib
import json
import importlib.util
from pathlib import Path

import pytest
from substrate_fakes import FakeBroker


@pytest.mark.asyncio
async def test_driver_waits_for_broker_without_creating_actors():
    path = Path(__file__).resolve().parents[2] / 'integration/substrate_poc/live_isolation.py'
    spec = importlib.util.spec_from_file_location('live_isolation_readiness', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    class Control:
        calls = 0
        async def check(self):
            self.calls += 1
            if self.calls == 1:
                raise module.httpx.ConnectError('not ready')
    control = Control()
    await module.wait_ready(control, timeout=1, interval=0)
    assert control.calls == 2


@pytest.mark.asyncio
async def test_driver_readiness_has_deadline():
    path = Path(__file__).resolve().parents[2] / 'integration/substrate_poc/live_isolation.py'
    spec = importlib.util.spec_from_file_location('live_isolation_timeout', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    class Control:
        async def check(self):
            await asyncio.sleep(10)
    with pytest.raises(TimeoutError):
        await module.wait_ready(Control(), timeout=0.01, interval=0)


@pytest.mark.asyncio
async def test_driver_checks_both_cross_session_guest_boundaries(tmp_path):
    path = Path(__file__).resolve().parents[2] / 'integration/substrate_poc/live_isolation.py'
    assert path.is_file(), 'real isolation driver is missing'
    spec = importlib.util.spec_from_file_location('live_isolation', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    fake = FakeBroker({'token-a': 'alice', 'token-b': 'bob'})
    tokens = []
    for key, token in [('session-a', 'token-a'), ('session-b', 'token-b')]:
        path = tmp_path / key
        path.write_text(token)
        tokens.append({'key': key, 'actor': 'actor-' + hashlib.sha256(key.encode()).hexdigest()[:24], 'token_file': str(path)})
    mapping = tmp_path / 'tokens.json'
    mapping.write_text(json.dumps({s['actor']: s['token_file'] for s in tokens}))
    result = await module.exercise('https://broker.test', 'space', 'template',
        *tokens, actor_prefix='actor', token_map=str(mapping), verify=True, transport=fake.transport)
    assert result['own_command_success'] == 2
    assert result['distinct_actor_uids'] is True
    assert result['cross_control_denied'] == 2
    assert result['cross_guest_denied'] == 2
    assert result['provider_sessions'] == 2
    assert result['reattached_data_verified'] == 2
