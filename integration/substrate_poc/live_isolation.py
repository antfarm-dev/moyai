"""Authorized two-principal live broker isolation check; no Kubernetes writes.

Inputs are credential file paths, not bearer values on the command line.
The broker creates actors; teardown must follow the operator's reviewed runbook.
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import httpx
from moyai.substrate_workspace import SubstrateSandbox
from pydantic_ai.workspaces import WorkspaceUnavailableError


async def wait_ready(control, *, timeout=120, interval=2):
    """Wait for an authenticated, identity-checked template before creating actors."""
    async with asyncio.timeout(timeout):
        while True:
            try:
                await control.check()
                return
            except (httpx.TransportError, WorkspaceUnavailableError):
                await asyncio.sleep(interval)


async def exercise(url, space, template, session_a, session_b, *, actor_prefix, token_map, verify, transport=None):
    sessions = (session_a, session_b)
    for session in sessions:
        expected = actor_prefix + '-' + hashlib.sha256(session['key'].encode()).hexdigest()[:24]
        if session['actor'] != expected:
            raise ValueError('Actor does not match provider session binding')
        session['token'] = Path(session['token_file']).read_text().strip()
    if session_a['actor'] == session_b['actor'] or not session_a['token'] or session_a['token'] == session_b['token']:
        raise ValueError('Distinct principals and actors are required')
    backends = []
    for session in sessions:
        settings = SimpleNamespace(substrate_broker_url=url, substrate_ca_file=verify,
            substrate_atespace=space, substrate_template=template, substrate_actor=actor_prefix,
            substrate_session_tokens_file=token_map, substrate_token_file='')
        ctx = SimpleNamespace(deps=SimpleNamespace(workspace_key=session['key']))
        sandbox = SubstrateSandbox(settings)
        backend = sandbox.get_workspace(ctx, ref=None)
        backend.control.transport = transport
        backends.append((backend, sandbox, ctx))
    controls = [entry[0].control for entry in backends]
    await wait_ready(controls[0])
    actors = []
    for control, (backend, sandbox, ctx) in zip(controls, backends, strict=True):
        await control.check()
        actor = await backend._get()
        actors.append(actor)
        reference = backend.ref
        command = await backend.run(['printf', 'moyai-live-check'], timeout=10)
        if command.exit_code != 0 or command.stdout != 'moyai-live-check':
            raise RuntimeError('Own actor command failed')
        marker = b'moyai-isolation-test'
        await control.write_file(actor, 'isolation-marker', marker)
        if await control.read_file(actor, 'isolation-marker') != marker:
            raise RuntimeError('Own actor file access failed')
        restored = sandbox.get_workspace(ctx, ref=reference)
        restored.control.transport = transport
        restored_actor = await restored._get()
        if restored_actor.uid != actor.uid:
            raise RuntimeError('Actor reattachment failed')
        if await restored.control.read_file(restored_actor, 'isolation-marker') != marker:
            raise RuntimeError('Reattached actor data was not preserved')
    if actors[0].uid == actors[1].uid:
        raise RuntimeError('Actor UIDs are not distinct')
    denied_control = denied_guest = 0
    async with httpx.AsyncClient(verify=verify, transport=transport, follow_redirects=False, timeout=30) as client:
        for owner, other in ((0, 1), (1, 0)):
            headers = {'Authorization': 'Bearer ' + sessions[owner]['token']}
            response = await client.post(url.rstrip('/') + '/control', headers=headers,
                json={'method': 'GetActor', 'request': {'actor': {'atespace': space, 'name': sessions[other]['actor']}}})
            if response.status_code != 403:
                raise RuntimeError('Cross-session control denial was not verified')
            denied_control += 1
            response = await client.post(url.rstrip('/') + '/guest', headers=headers,
                json={'uid': actors[other].uid, 'path': '/file/read', 'payload': {'path': 'isolation-marker'}})
            if response.status_code != 403:
                raise RuntimeError('Cross-session guest denial was not verified')
            denied_guest += 1
            response = await client.post(url.rstrip('/') + '/guest', headers=headers,
                json={'uid': actors[owner].uid + '-stale', 'path': '/file/read', 'payload': {'path': 'isolation-marker'}})
            if response.status_code != 403:
                raise RuntimeError('Stale actor identity denial was not verified')
    return {'provider_sessions': 2, 'distinct_actor_uids': True, 'own_actor_access': 2, 'own_command_success': 2, 'reattached': 2,
            'reattached_data_verified': 2,
            'cross_control_denied': denied_control, 'cross_guest_denied': denied_guest, 'stale_uid_denied': 2}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('broker', 'ca-file', 'atespace', 'template', 'actor-prefix', 'actor-a', 'actor-b', 'token-a-file', 'token-b-file', 'token-map-file'):
        parser.add_argument('--' + name, required=True)
    args = parser.parse_args()
    sessions = [{'key': 'session-a', 'actor': args.actor_a, 'token_file': args.token_a_file},
                {'key': 'session-b', 'actor': args.actor_b, 'token_file': args.token_b_file}]
    print(json.dumps(asyncio.run(exercise(args.broker, args.atespace, args.template, *sessions, actor_prefix=args.actor_prefix, token_map=args.token_map_file, verify=args.ca_file)), sort_keys=True))


if __name__ == '__main__':
    main()
