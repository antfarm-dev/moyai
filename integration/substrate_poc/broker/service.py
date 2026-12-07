"""Narrow experimental broker API. It is not a general Substrate proxy."""

import asyncio
import hmac
from typing import Any

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import JSONResponse
from grpclib.const import Status
from grpclib.exceptions import GRPCError
from policy import Denied
from pydantic import BaseModel, ConfigDict

GUEST_PATHS = frozenset({"/command/start", "/command/read", "/command/stop", "/file/read", "/file/write",
                         "/file/upload/start", "/file/upload/chunk", "/file/upload/finish", "/file/upload/abort", "/file/read/chunk"})


class ControlRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    method: str
    request: dict[str, Any]


class GuestRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    uid: str
    path: str
    payload: dict[str, Any]


def create_app(control, guest, token_loader, uid, *, cleanup=None):
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    guest_limit = asyncio.Semaphore(8)
    control_limit = asyncio.Semaphore(8)

    @app.middleware("http")
    async def bound_body(request: Request, call_next):
        length = request.headers.get("content-length", "")
        if not length.isdecimal() or int(length) > 3 * 1024 * 1024:
            return JSONResponse({"detail": "invalid body size"}, status_code=413)
        return await call_next(request)

    def authenticate(authorization):
        expected = token_loader()
        if not expected or not hmac.compare_digest(authorization or "", "Bearer " + expected):
            raise HTTPException(status_code=401, detail="unauthorized")

    @app.post("/control")
    async def call_control(body: ControlRequest, authorization: str | None = Header(default=None)):
        authenticate(authorization)
        try:
            async with control_limit:
                return await control.invoke(body.method, body.request)
        except Denied:
            raise HTTPException(status_code=403, detail="denied") from None
        except GRPCError as exc:
            if exc.status == Status.NOT_FOUND:
                raise HTTPException(status_code=404, detail="not found") from None
            raise HTTPException(status_code=502, detail="upstream unavailable") from None

    @app.post("/guest")
    async def call_guest(body: GuestRequest, authorization: str | None = Header(default=None)):
        authenticate(authorization)
        current_uid = uid() if callable(uid) else uid
        if not current_uid or body.uid != current_uid or body.path not in GUEST_PATHS:
            raise HTTPException(status_code=403, detail="denied")
        async with guest_limit:
            return await guest(body.path, body.payload)

    @app.post("/cleanup")
    async def clean(body: dict[str, Any], authorization: str | None = Header(default=None)):
        authenticate(authorization)
        if body or cleanup is None:
            raise HTTPException(status_code=403, detail="denied")
        return await cleanup()

    return app


def create_multi_app(control, guest, token_loader, *, operator_token_loader=None, cleanup=None):
    """Create a bounded broker for distinct authenticated session principals.

    The caller must supply unique principal credentials and a guest router that
    accepts only the identity established by the ownership policy.
    """
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    guest_limit, control_limit = asyncio.Semaphore(8), asyncio.Semaphore(8)
    lifecycle_lock = asyncio.Lock()
    closed = False

    @app.middleware('http')
    async def bound_body(request: Request, call_next):
        length = request.headers.get('content-length', '')
        if not length.isdecimal() or int(length) > 3 * 1024 * 1024:
            return JSONResponse({'detail': 'invalid body size'}, status_code=413)
        return await call_next(request)

    def authenticate(authorization):
        credentials = token_loader()
        if not credentials or any(not token for token in credentials.values()) or len(set(credentials.values())) != len(credentials):
            raise HTTPException(status_code=503, detail='authentication unavailable')
        matched = [principal for principal, token in credentials.items()
                   if hmac.compare_digest(authorization or '', 'Bearer ' + token)]
        if len(matched) != 1:
            raise HTTPException(status_code=401, detail='unauthorized')
        return matched[0]

    @app.post('/control')
    async def call_control(body: ControlRequest, authorization: str | None = Header(default=None)):
        principal = authenticate(authorization)
        try:
            async with control_limit, lifecycle_lock:
                if closed:
                    raise HTTPException(status_code=410, detail='test closed')
                return await control.invoke(principal, body.method, body.request)
        except Denied:
            raise HTTPException(status_code=403, detail='denied') from None
        except GRPCError as exc:
            raise HTTPException(status_code=404 if exc.status == Status.NOT_FOUND else 502,
                                detail='upstream unavailable') from None

    @app.post('/guest')
    async def call_guest(body: GuestRequest, authorization: str | None = Header(default=None)):
        principal = authenticate(authorization)
        policy = control.policies.get(principal)
        if (policy is None or policy.create_uncertain or not policy.uid or body.uid != policy.uid
                or body.path not in GUEST_PATHS):
            raise HTTPException(status_code=403, detail='denied')
        try:
            async with guest_limit:
                await control.invoke(principal, 'GetActor', {'actor': {'atespace': policy.atespace, 'name': policy.actor}})
                return await guest(policy.atespace, policy.actor, policy.uid, body.path, body.payload)
        except Denied:
            raise HTTPException(status_code=403, detail='denied') from None
        except GRPCError:
            raise HTTPException(status_code=502, detail='upstream unavailable') from None

    @app.post('/cleanup')
    async def clean(body: dict[str, Any], authorization: str | None = Header(default=None)):
        principal = authenticate(authorization)
        policy = control.policies.get(principal)
        if body or policy is None or policy.create_uncertain or not policy.uid:
            raise HTTPException(status_code=403, detail='denied')
        uid = policy.uid
        request = {'actor': {'atespace': policy.atespace, 'name': policy.actor},
                   'any_state': True, 'options': {'uid': uid}}
        try:
            async with control_limit, lifecycle_lock:
                if closed:
                    raise HTTPException(status_code=410, detail='test closed')
                await control.invoke(principal, 'DeleteActor', request)
                # Ownership remains unresolved until a fixed-name lookup confirms
                # absence. A replacement or lost lookup must block shared cleanup.
                policy.create_uncertain = True
                try:
                    await policy.send('GetActor', {'actor': {'atespace': policy.atespace, 'name': policy.actor}})
                except GRPCError as exc:
                    if exc.status != Status.NOT_FOUND:
                        raise
                else:
                    raise HTTPException(status_code=502, detail='actor absence not confirmed; reconciliation required')
                policy.create_uncertain = False
                return {'deleted': True}
        except Denied:
            raise HTTPException(status_code=403, detail='denied') from None
        except GRPCError:
            raise HTTPException(status_code=502, detail='upstream unavailable') from None

    @app.post('/admin/cleanup')
    async def clean_shared(body: dict[str, Any], authorization: str | None = Header(default=None)):
        nonlocal closed
        operator_token = operator_token_loader() if operator_token_loader else ''
        session_tokens = token_loader()
        if (not operator_token or operator_token in session_tokens.values()
                or not hmac.compare_digest(authorization or '', 'Bearer ' + operator_token)):
            raise HTTPException(status_code=401, detail='unauthorized')
        if body or cleanup is None:
            raise HTTPException(status_code=403, detail='denied')
        async with lifecycle_lock:
            if closed:
                raise HTTPException(status_code=410, detail='test closed')
            if any(policy.uid or policy.create_uncertain for policy in control.policies.values()):
                raise HTTPException(status_code=409, detail='actor cleanup or reconciliation required')
            closed = True
            try:
                await cleanup()
            except Exception:  # noqa: BLE001  # fail closed if deletion is uncertain
                raise HTTPException(status_code=502, detail='cleanup requires reconciliation') from None
            return {'deleted': True}

    return app
