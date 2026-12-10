"""Transport preserves scoped credentials and API identity."""
import pytest


def test_direct_api_requires_verified_https_and_rotates_token(tmp_path):
    from moyai.substrate_api import SubstrateAPI
    token = tmp_path / 'token'
    token.write_text('first\n')
    for endpoint, ca in [('http://api.example', '/ca'), ('https://api.example', '')]:
        with pytest.raises(ValueError):
            SubstrateAPI(endpoint, ca, str(token))
    api = SubstrateAPI('https://api.example', '/ca', str(token))
    assert api.token() == 'first'
    token.write_text('second\n')
    assert api.token() == 'second'
    token.write_text('')
    with pytest.raises(ValueError):
        api.token()


def test_direct_api_targets_pinned_v1_control_service():
    from moyai.substrate_api import CONTROL_RPC_PREFIX, pb
    assert CONTROL_RPC_PREFIX == '/substrate.ateapi.v1.Control/'
    request = pb.DeleteActorRequest(actor={'atespace': 'space', 'name': 'actor'}, options={'uid': 'uid'})
    assert request.options.uid == 'uid'


@pytest.mark.asyncio
async def test_direct_api_uses_token_per_call_and_closes_channel(tmp_path, monkeypatch):
    from moyai import substrate_api
    token = tmp_path / 'token'
    token.write_text('first')
    seen = []
    class Context:
        def set_alpn_protocols(self, protocols):
            assert protocols == ['h2']
    class Channel:
        def __init__(self, host, port, *, ssl):
            assert (host, port) == ('api.example', 443)
        def close(self):
            seen.append('closed')
    class Unary:
        def __init__(self, channel, path, request_type, response_type):
            assert path == '/substrate.ateapi.v1.Control/GetAtespace'
            self.response_type = response_type
        async def __call__(self, request, *, timeout, metadata):
            seen.append(metadata['authorization'])
            return self.response_type()
    monkeypatch.setattr(substrate_api.ssl, 'create_default_context', lambda *, cafile: Context())
    monkeypatch.setattr(substrate_api, 'Channel', Channel)
    monkeypatch.setattr(substrate_api, 'UnaryUnaryMethod', Unary)
    async def bounded(method, request, **kwargs):
        return await method(request, **kwargs)
    monkeypatch.setattr(substrate_api, 'bounded_call', bounded)
    api = substrate_api.SubstrateAPI('https://api.example', '/ca', str(token))
    await api.call('GetAtespace', {'atespace': {'name': 'space'}})
    token.write_text('second')
    await api.call('GetAtespace', {'atespace': {'name': 'space'}})
    assert seen == ['Bearer first', 'closed', 'Bearer second', 'closed']


@pytest.mark.asyncio
async def test_direct_api_propagates_grpc_status_and_closes_channel(tmp_path, monkeypatch):
    from grpclib.const import Status
    from grpclib.exceptions import GRPCError

    from moyai import substrate_api
    token = tmp_path / 'token'
    token.write_text('token')
    closed = []
    class Context:
        def set_alpn_protocols(self, protocols):
            pass
    class Channel:
        def __init__(self, *args, **kwargs):
            pass
        def close(self):
            closed.append(True)
    class Unary:
        def __init__(self, *args):
            pass
        async def __call__(self, *args, **kwargs):
            raise GRPCError(Status.PERMISSION_DENIED)
    monkeypatch.setattr(substrate_api.ssl, 'create_default_context', lambda *, cafile: Context())
    monkeypatch.setattr(substrate_api, 'Channel', Channel)
    monkeypatch.setattr(substrate_api, 'UnaryUnaryMethod', Unary)
    async def bounded(method, request, **kwargs):
        return await method(request, **kwargs)
    monkeypatch.setattr(substrate_api, 'bounded_call', bounded)
    with pytest.raises(GRPCError) as error:
        await substrate_api.SubstrateAPI('https://api.example', '/ca', str(token)).call('GetAtespace', {'atespace': {'name': 'space'}})
    assert error.value.status == Status.PERMISSION_DENIED
    assert closed == [True]


@pytest.mark.asyncio
async def test_grpc_frame_is_rejected_before_reading_oversized_payload():
    import struct

    from moyai.substrate_api import read_bounded_message
    calls = []
    class Raw:
        async def recv_data(self, size):
            calls.append(size)
            assert size == 5
            return b'\x00' + struct.pack('>I', 3 * 1024 * 1024 + 1)
    with pytest.raises(ValueError, match='(?i)limit'):
        await read_bounded_message(Raw(), None, object)
    assert calls == [5]


@pytest.mark.asyncio
async def test_bounded_grpc_call_against_real_loopback_server():
    import asyncio

    from grpclib.client import Channel, UnaryUnaryMethod
    from grpclib.const import Cardinality, Handler
    from grpclib.server import Server

    from moyai.substrate_api import bounded_call, pb

    class Service:
        async def get(self, stream):
            request = await stream.recv_message()
            assert request.atespace.name == 'space'
            await stream.send_message(pb.Atespace(metadata={'name': 'space', 'uid': 'uid'}))
        def __mapping__(self):
            return {'/substrate.ateapi.v1.Control/GetAtespace': Handler(self.get, Cardinality.UNARY_UNARY, pb.GetAtespaceRequest, pb.Atespace)}
    server = Server([Service()])
    await server.start('127.0.0.1', 0)
    port = server._server.sockets[0].getsockname()[1]
    channel = Channel('127.0.0.1', port)
    try:
        method = UnaryUnaryMethod(channel, '/substrate.ateapi.v1.Control/GetAtespace', pb.GetAtespaceRequest, pb.Atespace)
        result = await asyncio.wait_for(bounded_call(method, pb.GetAtespaceRequest(atespace={'name': 'space'}), timeout=5, metadata={}), 5)
        assert result.metadata.uid == 'uid'
    finally:
        channel.close()
        server.close()
        await server.wait_closed()


@pytest.mark.asyncio
async def test_bounded_grpc_call_rejects_oversized_real_server_response():
    import asyncio

    from grpclib.client import Channel, UnaryUnaryMethod
    from grpclib.const import Cardinality, Handler
    from grpclib.server import Server

    from moyai.substrate_api import MAX_GRPC_MESSAGE, bounded_call, pb

    class Service:
        async def get(self, stream):
            await stream.recv_message()
            await stream.send_message(pb.Atespace(metadata={'name': 'x' * (MAX_GRPC_MESSAGE + 1)}))
        def __mapping__(self):
            return {'/substrate.ateapi.v1.Control/GetAtespace': Handler(self.get, Cardinality.UNARY_UNARY, pb.GetAtespaceRequest, pb.Atespace)}
    server = Server([Service()])
    await server.start('127.0.0.1', 0)
    port = server._server.sockets[0].getsockname()[1]
    channel = Channel('127.0.0.1', port)
    try:
        method = UnaryUnaryMethod(channel, '/substrate.ateapi.v1.Control/GetAtespace', pb.GetAtespaceRequest, pb.Atespace)
        with pytest.raises(ValueError, match='(?i)limit'):
            await asyncio.wait_for(bounded_call(method, pb.GetAtespaceRequest(atespace={'name': 'space'}), timeout=5, metadata={}), 5)
    finally:
        channel.close()
        server.close()
        await server.wait_closed()


def test_api_token_rejects_rotated_token_for_another_identity(tmp_path):
    import jwt

    from moyai.substrate_api import SubstrateAPI
    path = tmp_path / 'token'
    expected = 'system:serviceaccount:moyai:worker'
    path.write_text(jwt.encode({'sub': expected}, 'x' * 32, algorithm='HS256'))
    api = SubstrateAPI('https://api.example', '/ca', str(path), expected_subject=expected)
    assert api.token() == path.read_text()
    path.write_text(jwt.encode({'sub': 'system:serviceaccount:other:owner'}, 'x' * 32, algorithm='HS256'))
    with pytest.raises(ValueError, match='(?i)identity'):
        api.token()


@pytest.mark.asyncio
async def test_bounded_grpc_preserves_error_after_initial_metadata():
    import asyncio

    from grpclib.client import Channel, UnaryUnaryMethod
    from grpclib.const import Cardinality, Handler, Status
    from grpclib.exceptions import GRPCError
    from grpclib.server import Server

    from moyai.substrate_api import bounded_call, pb

    class Service:
        async def get(self, stream):
            await stream.recv_message()
            await stream.send_initial_metadata()
            raise GRPCError(Status.PERMISSION_DENIED, 'denied')
        def __mapping__(self):
            return {'/substrate.ateapi.v1.Control/GetAtespace': Handler(self.get, Cardinality.UNARY_UNARY, pb.GetAtespaceRequest, pb.Atespace)}
    server = Server([Service()])
    await server.start('127.0.0.1', 0)
    channel = Channel('127.0.0.1', server._server.sockets[0].getsockname()[1])
    try:
        method = UnaryUnaryMethod(channel, '/substrate.ateapi.v1.Control/GetAtespace', pb.GetAtespaceRequest, pb.Atespace)
        with pytest.raises(GRPCError) as error:
            await asyncio.wait_for(bounded_call(method, pb.GetAtespaceRequest(atespace={'name': 'space'}), timeout=5, metadata={}), 5)
        assert error.value.status == Status.PERMISSION_DENIED
    finally:
        channel.close()
        server.close()
        await server.wait_closed()


@pytest.mark.asyncio
async def test_direct_api_accepts_canonical_protobuf_json_int64_resources(monkeypatch, tmp_path):
    import base64

    from integration.substrate_install.provision import plan

    from moyai import substrate_api
    desired = plan('space', 'user:system:serviceaccount:moyai:worker',
                   'ghcr.io/antfarm-dev/guest@sha256:' + 'a' * 64, base64.b64encode(b'p' * 32).decode())
    token = tmp_path / 'token'
    token.write_text('synthetic')
    class Context:
        def set_alpn_protocols(self, value):
            pass
    class Channel:
        def __init__(self, *args, **kwargs):
            pass
        def close(self):
            pass
    monkeypatch.setattr(substrate_api.ssl, 'create_default_context', lambda **kwargs: Context())
    monkeypatch.setattr(substrate_api, 'Channel', Channel)
    monkeypatch.setattr(substrate_api, 'UnaryUnaryMethod', lambda *args: None)
    async def bounded(method, request, **kwargs):
        assert request.actor_template.resources.limits.memory_bytes == 2 * 1024**3
        assert request.actor_template.volumes[0].system_info.data_sources[0].actor_metadata.items[0].path == 'uid'
        return request.actor_template
    monkeypatch.setattr(substrate_api, 'bounded_call', bounded)
    result = await substrate_api.SubstrateAPI('https://api.example', '/ca', str(token)).call(
        'CreateActorTemplate', {'actor_template': desired['template']})
    assert result == desired['template']
