"""Admin-only connection and execution control; OAuth callbacks bind a single account."""

import secrets
from datetime import timedelta, timezone
from hashlib import sha256

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse

from app.db import SessionLocal
from app.lite_access import RESEARCH

from . import service as s
from .models import Account, OAuthState, Position
from .upstox import Upstox, authorization_url, exchange

router = APIRouter()
PREFIX = "/api/admin/trading-accounts"


def translate(fn, *args, **kw):
    try:
        return fn(*args, **kw)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.get(PREFIX)
def accounts():
    from app.services.strategy_catalog import BY_ID

    return {
        "accounts": s.list_accounts(),
        "max_active_accounts": 3,
        "egress_routes": list(s.egress_routes()),
        "strategies": [
            dict(id=sid, name=BY_ID[sid]["name"], segment=BY_ID[sid]["workspace"], demo=sid in s.supported("demo"))
            for sid in sorted(RESEARCH)
        ],
    }


@router.post(PREFIX)
def create(payload: dict, request: Request):
    return translate(s.save, payload, request.state.user["username"])


@router.patch(PREFIX + "/{aid}")
def update(aid: str, payload: dict, request: Request):
    return translate(s.save, payload, request.state.user["username"], aid)


@router.post(PREFIX + "/{aid}/activation")
def activation(aid: str, payload: dict, request: Request):
    return translate(s.arm, aid, payload.get("enabled"), request.state.user["username"])


@router.post(PREFIX + "/{aid}/verify")
def verify(aid: str, request: Request):
    with SessionLocal() as db:
        a = db.get(Account, aid)
        if not a:
            raise HTTPException(404, "Account not found")
    saved_credentials = a.credentials
    if a.broker == "upstox":
        adapter = Upstox(a)
        try:
            identity = translate(adapter.identity)
        finally:
            adapter.close()
    else:
        from .demo import verify_account

        identity = translate(verify_account, a)
    with SessionLocal.begin() as db:
        a = db.get(Account, aid, with_for_update=True)
        if a.credentials != saved_credentials:
            raise HTTPException(409, "Credentials changed during verification; verify again")
        a.verified_identity = identity
        s.invalidate_data_token()
        a.health = {"state": "verified", "verified_at": s.now().isoformat()}
        s.audit(db, aid, "connection_verified", request.state.user["username"])
        db.flush()
        return s.public(a)


@router.post(PREFIX + "/{aid}/oauth")
def oauth(aid: str, request: Request):
    with SessionLocal.begin() as db:
        a = db.get(Account, aid)
        if not a or a.broker != "upstox":
            raise HTTPException(404, "Upstox account not found")
        state = secrets.token_urlsafe(32)
        url = translate(authorization_url, s.unlock(a), state)
        db.add(
            OAuthState(
                digest=sha256(state.encode()).hexdigest(),
                account_id=aid,
                actor=request.state.user["username"],
                expires_at=s.now() + timedelta(minutes=10),
            )
        )
        return {"url": url}


@router.get("/api/integrations/upstox/callback", response_class=HTMLResponse)
def callback(code: str = "", state: str = ""):
    if len(state) > 200 or not code or len(code) > 2000:
        raise HTTPException(400, "Invalid OAuth callback")
    with SessionLocal.begin() as db:
        pending = db.get(OAuthState, sha256(state.encode()).hexdigest(), with_for_update=True)
        if not pending or pending.expires_at.replace(tzinfo=timezone.utc) < s.now():
            raise HTTPException(400, "OAuth state is missing or expired")
        aid, actor = pending.account_id, pending.actor
        db.delete(pending)  # A one-time callback is consumed even if the broker fails.
        a = db.get(Account, aid)
        from sqlalchemy import select

        from app.models import AppUser

        admin = db.scalar(
            select(AppUser).where(AppUser.username == actor, AppUser.role == "admin", AppUser.is_active.is_(True))
        )
        if not admin:
            raise HTTPException(403, "The administrator who started this login no longer has access")
        credentials = s.unlock(a)
    credentials["access_token"] = translate(exchange, credentials, code)
    with SessionLocal() as db:
        a = db.get(Account, aid)
    a.credentials = s.seal(credentials)
    adapter = Upstox(a)
    try:
        identity = translate(adapter.identity)
    finally:
        adapter.close()
    with SessionLocal.begin() as db:
        a = db.get(Account, aid, with_for_update=True)
        a.credentials = s.seal(credentials)
        a.verified_identity = identity
        s.invalidate_data_token()
        a.armed = False
        a.health = {"state": "verified", "verified_at": s.now().isoformat()}
        s.audit(db, aid, "oauth_connected", actor)
    return "<h1>Trade App Lite</h1><p>Account connected. You can close this window and return to Admin. Trading remains paused.</p>"


@router.get(PREFIX + "/{aid}/{section}")
def page(aid: str, section: str, offset: int = 0, limit: int = 100):
    return {"rows": translate(s.book, aid, section, offset, limit)}


@router.post(PREFIX + "/{aid}/positions/{pid}/approve")
def approve(aid: str, pid: str, request: Request):
    with SessionLocal.begin() as db:
        p = db.get(Position, pid, with_for_update=True)
        if not p or p.account_id != aid:
            raise HTTPException(404, "Position not found")
        if p.status != "awaiting_approval":
            raise HTTPException(409, "This intent is no longer awaiting approval")
        p.status = "pending_entry"
        s.audit(db, aid, "entry_approved", request.state.user["username"], position_id=pid)
    return {
        "status": "approved",
        "message": "The runtime will recheck freshness, risk and current quotes before submitting",
    }


@router.post(PREFIX + "/{aid}/positions/{pid}/exit")
def exit_position(aid: str, pid: str, request: Request):
    with SessionLocal.begin() as db:
        p = db.get(Position, pid, with_for_update=True)
        if not p or p.account_id != aid:
            raise HTTPException(404, "Position not found")
        p.payload = {**p.payload, "pending_exit": "MANUAL_EXIT"}
        if p.status == "awaiting_approval":
            p.status = "skipped"
        s.audit(db, aid, "exit_requested", request.state.user["username"], position_id=pid)
    return {"status": "queued"}
