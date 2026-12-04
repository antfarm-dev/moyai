"""Stateful test double for the proposed session-bound broker contract.

This is deliberately not the historical single-actor POC and is not evidence
of the deployed broker's authentication, isolation or durability.
"""
from __future__ import annotations

import base64
import json
from dataclasses import dataclass, field
from uuid import uuid4

import httpx


@dataclass
class Actor:
    owner: str
    atespace: str
    name: str
    uid: str = field(default_factory=lambda: uuid4().hex)
    files: dict[str, bytes] = field(default_factory=dict)
    operations: dict[str, dict] = field(default_factory=dict)
    uploads: dict[str, dict] = field(default_factory=dict)


class FakeBroker:
    """In-memory protocol fake with independently authenticated principals.

    Fault flags can model lost acknowledgements and response limits. The fake
    never models upstream Substrate authorization or broker restart recovery.
    """
    def __init__(self, tokens: dict[str, str]):
        self.tokens = tokens  # token -> authenticated principal
        self.actors: dict[tuple[str, str], Actor] = {}
        self.lose_create_ack = False
        self.lose_start_ack = False
        self.oversized_response = False
        self.lose_transfer_ack = False
        self.calls: list[tuple[str, str]] = []
        self.transport = httpx.MockTransport(self.handle)

    def handle(self, request: httpx.Request) -> httpx.Response:
        token = request.headers.get('authorization', '').removeprefix('Bearer ')
        principal = self.tokens.get(token)
        if principal is None:
            return httpx.Response(401, json={'error': 'unauthorized'})
        self.calls.append((principal, request.url.path))
        try:
            payload = json.loads(request.content)
        except (ValueError, TypeError):
            return httpx.Response(400, json={'error': 'invalid request'})
        if self.oversized_response:
            return httpx.Response(200, content=b'x' * (3 * 1024 * 1024 + 1))
        if request.url.path == '/control':
            return self._control(principal, payload, request)
        if request.url.path == '/guest':
            return self._guest(principal, payload, request)
        return httpx.Response(404)

    def _control(self, principal: str, payload: dict, request: httpx.Request) -> httpx.Response:
        method = payload.get('method')
        body = payload.get('request', {})
        if method == 'GetActorTemplate':
            ref = body.get('actor_template', {})
            return httpx.Response(200, json={'metadata': {**ref, 'uid': 'template-uid'}})
        ref = body.get('actor', {})
        ref = ref.get('metadata', ref)
        key = (ref.get('atespace'), ref.get('name'))
        actor = self.actors.get(key)
        if method == 'CreateActor':
            if actor is not None:
                return httpx.Response(409)
            actor = Actor(principal, *key)
            self.actors[key] = actor
            if self.lose_create_ack:
                self.lose_create_ack = False
                raise httpx.ReadError('simulated lost acknowledgement', request=request)
        elif actor is None:
            return httpx.Response(404)
        elif actor.owner != principal:
            return httpx.Response(403)
        metadata = {'atespace': actor.atespace, 'name': actor.name, 'uid': actor.uid}
        if method in ('CreateActor', 'GetActor'):
            return httpx.Response(200, json={'metadata': metadata})
        if method == 'ResumeActor':
            return httpx.Response(200, json={'actor': {'metadata': metadata}})
        return httpx.Response(403)

    def _guest(self, principal: str, payload: dict, request: httpx.Request) -> httpx.Response:
        actor = next((a for a in self.actors.values() if a.uid == payload.get('uid')), None)
        if actor is None or actor.owner != principal:
            return httpx.Response(403)
        path, body = payload.get('path'), payload.get('payload', {})
        if path == '/command/start':
            ident = body['id']
            output = b'moyai-live-check' if body.get('argv') == ['printf', 'moyai-live-check'] else b'fake output'
            actor.operations.setdefault(ident, {'state': 'done', 'exit_code': 0,
                'out': base64.b64encode(output).decode(), 'err': '', 'timed_out': False})
            if self.lose_start_ack:
                self.lose_start_ack = False
                raise httpx.ReadError('simulated lost acknowledgement', request=request)
            return httpx.Response(200, json={'state': 'started'})
        if path == '/command/read':
            operation = actor.operations.get(body.get('id'))
            return httpx.Response(200, json=operation) if operation else httpx.Response(404)
        if path == '/command/stop':
            return httpx.Response(200, json={'state': 'stopped'})
        if path == '/file/upload/start':
            actor.uploads[body['id']] = {'path': body['path'], 'size': body['size'], 'data': bytearray()}
            return httpx.Response(200, json={'started': True})
        if path == '/file/upload/chunk':
            upload = actor.uploads[body['id']]
            if body['offset'] != len(upload['data']):
                return httpx.Response(409)
            upload['data'].extend(base64.b64decode(body['data'], validate=True))
            if self.lose_transfer_ack:
                self.lose_transfer_ack = False
                raise httpx.ReadError('simulated lost transfer acknowledgement', request=request)
            return httpx.Response(200, json={'written': True})
        if path == '/file/upload/finish':
            upload = actor.uploads.pop(body['id'])
            if len(upload['data']) != upload['size']:
                return httpx.Response(409)
            actor.files[upload['path']] = bytes(upload['data'])
            return httpx.Response(200, json={'published': True})
        if path == '/file/read/chunk':
            content = actor.files.get(body['path'])
            if content is None:
                return httpx.Response(404)
            chunk = content[body['offset']:body['offset'] + body['limit']]
            return httpx.Response(200, json={'data': base64.b64encode(chunk).decode()})
        return httpx.Response(404)
