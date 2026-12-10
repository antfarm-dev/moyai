from types import SimpleNamespace

import httpx
import pytest
from pydantic_ai.workspaces import WorkspaceUnavailableError


class ReceiptStore:
    def __init__(self):
        self.value = None
    async def begin(self, identity):
        if self.value is not None:
            return False
        self.value = {'identity': identity, 'state': 'pending'}
        return True
    async def confirmed(self, identity):
        if self.value and self.value['identity'] == identity and self.value['state'] == 'confirmed':
            return self.value['uid']
        return None
    async def confirm(self, identity, uid):
        assert self.value == {'identity': identity, 'state': 'pending'}
        self.value = {'identity': identity, 'state': 'confirmed', 'uid': uid}


@pytest.mark.asyncio
async def test_uncertain_creation_cannot_repeat_after_worker_restart():
    from moyai.substrate_direct_control import DirectSubstrateControl
    store = ReceiptStore()
    calls = []
    class API:
        async def call(self, method, data):
            calls.append(method)
            raise httpx.ReadTimeout('lost response')
    def control():
        return DirectSubstrateControl('https://api.example', 'space', 'template', 'actor', api=API(), guest_factory=None, receipts=store)
    with pytest.raises(WorkspaceUnavailableError):
        await control().acquire(None)
    with pytest.raises(WorkspaceUnavailableError):
        await control().acquire(None)
    assert calls == ['CreateActor']
    assert store.value['state'] == 'pending'


@pytest.mark.asyncio
async def test_direct_control_confirms_actor_before_resuming():
    from moyai.substrate_direct_control import DirectSubstrateControl
    store = ReceiptStore()
    class API:
        async def call(self, method, data):
            meta = {'atespace': 'space', 'name': 'actor', 'uid': 'uid'}
            if method == 'CreateActor':
                assert store.value['state'] == 'pending'
                return {'metadata': meta}
            assert method == 'ResumeActor'
            assert store.value['state'] == 'confirmed'
            return {'actor': {'metadata': meta}}
    control = DirectSubstrateControl('https://api.example', 'space', 'template', 'actor', api=API(), guest_factory=None, receipts=store)
    result = await control.acquire(None)
    assert result.uid == 'uid'
    assert store.value['uid'] == 'uid'


@pytest.mark.asyncio
async def test_worker_restart_recovers_confirmed_actor_without_recreation():
    from moyai.substrate_direct_control import DirectSubstrateControl
    store = ReceiptStore()
    calls = []
    async def confirmed(identity):
        value = store.value
        return value['uid'] if value and value['identity'] == identity and value['state'] == 'confirmed' else None
    store.confirmed = confirmed
    class API:
        async def call(self, method, data):
            calls.append(method)
            meta = {'atespace': 'space', 'name': 'actor', 'uid': 'uid'}
            return {'actor': {'metadata': meta}} if method == 'ResumeActor' else {'metadata': meta}
    def control():
        return DirectSubstrateControl('https://api.example', 'space', 'template', 'actor', api=API(), guest_factory=None, receipts=store)
    assert (await control().acquire(None)).uid == 'uid'
    calls.clear()
    assert (await control().acquire(None)).uid == 'uid'
    assert calls == ['GetActor', 'ResumeActor']


@pytest.mark.asyncio
async def test_recovery_rejects_replaced_actor_uid():
    from moyai.substrate_direct_control import DirectSubstrateControl
    store = ReceiptStore()
    store.value = {'identity': 'unused', 'state': 'confirmed', 'uid': 'old'}
    async def begin(identity):
        return False
    async def confirmed(identity):
        return 'old'
    store.begin, store.confirmed = begin, confirmed
    class API:
        async def call(self, method, data):
            assert method == 'GetActor'
            return {'metadata': {'atespace': 'space', 'name': 'actor', 'uid': 'replacement'}}
    control = DirectSubstrateControl('https://api.example', 'space', 'template', 'actor', api=API(), guest_factory=None, receipts=store)
    with pytest.raises(WorkspaceUnavailableError):
        await control.acquire(None)


@pytest.mark.asyncio
async def test_guest_transport_failure_becomes_safe_workspace_error():
    from moyai.substrate_direct_control import DirectSubstrateControl
    async def guest(path, payload):
        raise RuntimeError('private transport detail')
    class API:
        async def call(self, method, data):
            return {'metadata': {'atespace': 'space', 'name': 'actor', 'uid': 'uid'}}
    control = DirectSubstrateControl('https://api.example', 'space', 'template', 'actor', api=API(), guest_factory=lambda *args: guest, receipts=None)
    with pytest.raises(WorkspaceUnavailableError) as error:
        await control._guest(SimpleNamespace(uid='uid'), '/file/read', {})
    assert 'private transport detail' not in str(error.value)


@pytest.mark.asyncio
async def test_direct_references_use_new_version_and_reject_broker_references():
    from pydantic_ai.workspaces import WorkspaceRef

    from moyai.substrate_direct_control import DirectSubstrateControl
    class API:
        async def call(self, method, data):
            meta = {'atespace': 'space', 'name': 'actor', 'uid': 'uid'}
            return {'actor': {'metadata': meta}} if method == 'ResumeActor' else {'metadata': meta}
    c = DirectSubstrateControl('https://api.example', 'space', 'template', 'actor', api=API(), guest_factory=None, receipts=ReceiptStore())
    actor = await c.acquire(None)
    assert actor.id.startswith('v2:')
    with pytest.raises(WorkspaceUnavailableError):
        await c.acquire(WorkspaceRef(provider='substrate', id=actor.id.replace('v2:', 'v1:') + ':uid'))


@pytest.mark.asyncio
async def test_guest_rejects_replaced_actor_before_sending_request():
    from moyai.substrate_direct_control import DirectSubstrateControl
    sent = []
    class API:
        async def call(self, method, data):
            assert method == 'GetActor'
            return {'metadata': {'atespace': 'space', 'name': 'actor', 'uid': 'replacement'}}
    async def guest(path, payload):
        sent.append(path)
        return {}
    c = DirectSubstrateControl('https://api.example', 'space', 'template', 'actor', api=API(), guest_factory=lambda *args: guest, receipts=None)
    with pytest.raises(WorkspaceUnavailableError):
        await c._guest(SimpleNamespace(uid='old'), '/file/read', {})
    assert not sent


def test_direct_provider_selects_transport_and_rejects_foreign_session(monkeypatch):
    from pydantic_ai.workspaces import WorkspaceRef

    from moyai import substrate_direct_control
    from moyai.substrate_workspace import SubstrateSandbox
    seen = []
    def direct(settings, actor):
        seen.append(actor)
        return SimpleNamespace(actor=actor)
    monkeypatch.setattr(substrate_direct_control, 'direct_control', direct, raising=False)
    settings = SimpleNamespace(substrate_transport='direct', substrate_atespace='space',
                               substrate_template='template', substrate_actor='actor')
    ctx = SimpleNamespace(deps=SimpleNamespace(workspace_key='scope-a', session_id='session-a'))
    backend = SubstrateSandbox(settings).get_workspace(ctx, ref=None)
    assert backend.control is not None and seen == [backend.control.actor]
    with pytest.raises(WorkspaceUnavailableError):
        SubstrateSandbox(settings).get_workspace(ctx, ref=WorkspaceRef(provider='substrate', id='v2:inst:space/foreign:uid'))
    assert len(seen) == 1


def test_direct_worker_configuration_does_not_require_broker():
    from moyai.settings import Settings
    settings = Settings(_env_file=None, sandbox_provider='substrate', substrate_transport='direct',
        substrate_api_url='https://api.example', substrate_router_url='https://router.example',
        substrate_token_file='/token', substrate_ca_file='/ca', substrate_router_cert_file='/cert',
        substrate_signing_key_file='/key', substrate_atespace='space', substrate_template='guest',
        substrate_actor='actor', substrate_atespace_uid='space-uid', substrate_worker_identity='user:system:serviceaccount:moyai:worker', artifact_bucket='private', gateway_url='https://model.example', gateway_key='key')
    settings.validate_worker()
    settings.substrate_router_url = 'http://router.example'
    with pytest.raises(ValueError, match='(?i)substrate'):
        settings.validate_worker()


def test_direct_product_computer_fails_closed_without_scope():
    from moyai.substrate_workspace import SubstrateProductComputer
    with pytest.raises(WorkspaceUnavailableError, match='(?i)scope|unsupported'):
        SubstrateProductComputer(SimpleNamespace(substrate_transport='direct'), 'v2:untrusted')


@pytest.mark.asyncio
async def test_direct_api_errors_are_redacted_and_fence_creation():
    from grpclib.const import Status
    from grpclib.exceptions import GRPCError

    from moyai.substrate_direct_control import DirectSubstrateControl
    store = ReceiptStore()
    class API:
        async def call(self, method, data):
            raise GRPCError(Status.UNAVAILABLE, 'private diagnostic')
    c = DirectSubstrateControl('https://api.example', 'space', 'template', 'actor', api=API(), guest_factory=None, receipts=store)
    with pytest.raises(WorkspaceUnavailableError) as error:
        await c.acquire(None)
    assert 'private diagnostic' not in str(error.value)
    assert store.value['state'] == 'pending'


def test_direct_actor_binding_separates_sessions_with_same_workspace_scope(monkeypatch):
    from moyai import substrate_direct_control
    from moyai.substrate_workspace import SubstrateSandbox
    monkeypatch.setattr(substrate_direct_control, 'direct_control', lambda settings, actor: SimpleNamespace(actor=actor))
    settings = SimpleNamespace(substrate_transport='direct', substrate_atespace='space', substrate_template='template', substrate_actor='actor')
    a = SimpleNamespace(deps=SimpleNamespace(workspace_key='same-scope', session_id='session-a'))
    b = SimpleNamespace(deps=SimpleNamespace(workspace_key='same-scope', session_id='session-b'))
    sandbox = SubstrateSandbox(settings)
    first = sandbox.get_workspace(a, ref=None)
    second = sandbox.get_workspace(b, ref=None)
    assert first.control.actor != second.control.actor
    assert sandbox.get_workspace(a, ref=None).control.actor == first.control.actor
