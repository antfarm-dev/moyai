"""Pinned Substrate gRPC client for the fixed-resource POC broker."""

import ssl
from pathlib import Path
from urllib.parse import urlsplit

from grpclib.client import Channel, UnaryUnaryMethod
from google.protobuf.json_format import MessageToDict

import ateapi_pb2 as pb

CONTROL_RPC_PREFIX = f"/{pb.DESCRIPTOR.package}.Control/"


class ClientConfig:
    def __init__(self, endpoint, ca_path, token_path):
        self.url = urlsplit(endpoint)
        if (self.url.scheme != "https" or not self.url.hostname or self.url.username or self.url.password
                or self.url.path not in ("", "/") or self.url.query or self.url.fragment or not ca_path or not token_path):
            raise ValueError("An HTTPS API endpoint, CA and projected token file are required")
        self.ca_path, self.token_path = ca_path, token_path

    def token(self):
        value = Path(self.token_path).read_text().strip()
        if not value:
            raise ValueError("Projected token is empty")
        return value

    async def call(self, method, data):
        descriptor = pb.DESCRIPTOR.services_by_name["Control"].methods_by_name[method]
        request = getattr(pb, descriptor.input_type.name)(**data)
        response_type = getattr(pb, descriptor.output_type.name)
        context = ssl.create_default_context(cafile=self.ca_path)
        context.set_alpn_protocols(["h2"])
        channel = Channel(self.url.hostname, self.url.port or 443, ssl=context)
        try:
            result = await UnaryUnaryMethod(channel, CONTROL_RPC_PREFIX + method, type(request), response_type)(
                request, timeout=60, metadata={"authorization": "Bearer " + self.token()},
            )
            return MessageToDict(result, preserving_proto_field_name=True)
        finally:
            channel.close()
