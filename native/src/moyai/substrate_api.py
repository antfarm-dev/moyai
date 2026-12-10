"""Scoped direct Substrate v1 gRPC transport for the trusted worker."""

import ssl
import struct
import time
from pathlib import Path
from urllib.parse import urlsplit

import jwt
from google.protobuf.json_format import MessageToDict, ParseDict
from grpclib.client import Channel, UnaryUnaryMethod

from . import substrate_ateapi_pb2 as pb

CONTROL_RPC_PREFIX = f"/{pb.DESCRIPTOR.package}.Control/"
MAX_GRPC_MESSAGE = 3 * 1024 * 1024


async def read_bounded_message(stream, codec, message_type):
    """Read the gRPC header before permitting a bounded payload allocation."""
    header = await stream.recv_data(5)
    if not header:
        return None
    if len(header) != 5 or header[0] != 0:
        raise ValueError("Invalid or compressed Substrate gRPC frame")
    size = struct.unpack(">I", header[1:])[0]
    if size > MAX_GRPC_MESSAGE:
        raise ValueError("Substrate gRPC response exceeds limit")
    data = await stream.recv_data(size)
    if len(data) != size:
        raise ValueError("Incomplete Substrate gRPC frame")
    return codec.decode(data, message_type)


async def bounded_call(method, request, *, timeout, metadata):
    # grpclib 0.4.x has no public receive-size limit. Read the frame header
    # before the payload, preserving its metadata, dispatcher and accounting.
    async with method.open(timeout=timeout, metadata=metadata) as stream:
        await stream.send_message(request, end=True)
        await stream.recv_initial_metadata()
        with stream._wrapper:
            result = await read_bounded_message(stream._stream, stream._codec, stream._recv_type)
            if result is None:
                await stream.recv_trailing_metadata()
                raise ValueError("Substrate gRPC response has no message")
            result, = await stream._dispatch.recv_message(result)
            stream._messages_received += 1
            stream._stream.connection.messages_received += 1
            stream._stream.connection.last_message_received = time.monotonic()
            return result


class SubstrateAPI:
    def __init__(self, endpoint, ca_path, token_path, *, expected_subject=None):
        self.url = urlsplit(endpoint)
        if (self.url.scheme != "https" or not self.url.hostname or self.url.username or self.url.password
                or self.url.path not in ("", "/") or self.url.query or self.url.fragment or not ca_path or not token_path):
            raise ValueError("An HTTPS API endpoint, CA and projected token file are required")
        self.ca_path, self.token_path, self.expected_subject = ca_path, token_path, expected_subject

    def token(self):
        value = Path(self.token_path).read_text().strip()
        if not value:
            raise ValueError("Projected token is empty")
        if self.expected_subject is not None:
            try:
                subject = jwt.decode(value, options={"verify_signature": False, "verify_exp": False}).get("sub")
            except (jwt.PyJWTError, ValueError, TypeError):
                raise ValueError("Projected token identity is invalid") from None
            if subject != self.expected_subject:
                raise ValueError("Projected token identity does not match the configured worker")
        return value

    async def call(self, method, data):
        descriptor = pb.DESCRIPTOR.services_by_name["Control"].methods_by_name[method]
        request = ParseDict(data, getattr(pb, descriptor.input_type.name)())
        response_type = getattr(pb, descriptor.output_type.name)
        context = ssl.create_default_context(cafile=self.ca_path)
        context.set_alpn_protocols(["h2"])
        channel = Channel(self.url.hostname, self.url.port or 443, ssl=context)
        try:
            rpc = UnaryUnaryMethod(channel, CONTROL_RPC_PREFIX + method, type(request), response_type)
            result = await bounded_call(rpc, request, timeout=60, metadata={"authorization": "Bearer " + self.token()})
            return MessageToDict(result, preserving_proto_field_name=True)
        finally:
            channel.close()
