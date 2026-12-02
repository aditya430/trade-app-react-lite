"""Local app login and scanner permission helpers for the React dashboard."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import base64
import hashlib
import hmac
import json
import os
from pathlib import Path
import secrets
import threading
from typing import Any

from sqlalchemy import select

from app.db import SessionLocal, engine
from app.models import AppUser, Base

ROOT = Path(__file__).resolve().parents[2]
from app.lite_paths import STATE
SECRET_FILE = STATE / 'auth-secret'
TOKEN_TTL_HOURS = int(os.getenv("APP_AUTH_TOKEN_TTL_HOURS", "24"))
from .strategy_catalog import STRATEGIES
ALL_SCANNERS = [row["id"] for row in STRATEGIES if not row["admin_only"]]
# Separate book access from the candidate-analysis grants used by Terminal.
RESEARCH_ACCESS = 'researchAccess'
ALL_SCANNERS.append(RESEARCH_ACCESS)


def can_read_research(user: dict[str, Any] | None) -> bool:
    return bool(user and (user.get('is_admin') or RESEARCH_ACCESS in (user.get('scanner_permissions') or [])))


_SCHEMA_READY = False
_SCHEMA_LOCK = threading.Lock()


def ensure_auth_tables() -> None:
    """Bootstrap once per API process, never once per authenticated request."""
    global _SCHEMA_READY
    if _SCHEMA_READY:
        return
    with _SCHEMA_LOCK:
        if not _SCHEMA_READY:
            Base.metadata.create_all(engine, tables=[AppUser.__table__])
            _SCHEMA_READY = True


def _secret() -> bytes:
    env = os.getenv("APP_AUTH_SECRET")
    if env:
        return env.encode("utf-8")
    try:
        if SECRET_FILE.exists():
            return SECRET_FILE.read_text().strip().encode("utf-8")
        value = secrets.token_urlsafe(48)
        SECRET_FILE.write_text(value)
        SECRET_FILE.chmod(0o600)
        return value.encode("utf-8")
    except OSError:
        raise RuntimeError('Cannot securely persist the app authentication secret')


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def _unb64(data: str) -> bytes:
    return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    rounds = 260_000
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, rounds)
    return f"pbkdf2_sha256${rounds}${_b64(salt)}${_b64(digest)}"


def verify_password(password: str, stored: str | None) -> bool:
    try:
        algo, rounds, salt, expected = str(stored or "").split("$", 3)
        if algo != "pbkdf2_sha256":
            return False
        digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), _unb64(salt), int(rounds))
        return hmac.compare_digest(_b64(digest), expected)
    except Exception:
        return False


def _public(user: AppUser) -> dict[str, Any]:
    permissions = list(user.scanner_permissions or [])
    if user.role == "admin":
        permissions = list(ALL_SCANNERS)
    return {
        "id": user.id,
        "username": user.username,
        "role": user.role,
        "is_admin": user.role == "admin",
        "is_active": bool(user.is_active),
        "scanner_permissions": permissions,
    }


def has_users() -> bool:
    ensure_auth_tables()
    with SessionLocal() as session:
        return bool(session.execute(select(AppUser.id).limit(1)).first())


def setup_status() -> dict[str, Any]:
    return {"status": "ok", "needs_setup": not has_users(), "scanners": ALL_SCANNERS}


def create_user(username: str, password: str, *, role: str = "user", scanner_permissions: list[str] | None = None) -> dict[str, Any]:
    ensure_auth_tables()
    username = str(username or "").strip().lower()
    if not username or len(username) < 3:
        raise ValueError("Username must be at least 3 characters")
    if not password or len(password) < 8:
        raise ValueError("Password must be at least 8 characters")
    role = "admin" if role == "admin" else "user"
    from app.lite_access import SCREENERS
    perms = [p for p in (scanner_permissions if scanner_permissions is not None else ALL_SCANNERS) if p in ALL_SCANNERS and p != RESEARCH_ACCESS]
    if scanner_permissions is not None and RESEARCH_ACCESS in scanner_permissions:perms.append(RESEARCH_ACCESS)
    perms = sorted(set(perms) | SCREENERS)
    if role == "admin":
        perms = list(ALL_SCANNERS)
    with SessionLocal() as session:
        existing = session.execute(select(AppUser).where(AppUser.username == username)).scalar_one_or_none()
        if existing:
            raise ValueError("Username already exists")
        user = AppUser(username=username, password_hash=hash_password(password), role=role, scanner_permissions=perms)
        session.add(user)
        session.commit()
        session.refresh(user)
        return _public(user)


def authenticate(username: str, password: str) -> dict[str, Any] | None:
    ensure_auth_tables()
    with SessionLocal() as session:
        user = session.execute(select(AppUser).where(AppUser.username == str(username or "").strip().lower())).scalar_one_or_none()
        if not user or not user.is_active or not verify_password(password, user.password_hash):
            return None
        user.last_login_at = datetime.now(timezone.utc)
        session.commit()
        return _public(user)


def issue_token(user: dict[str, Any]) -> str:
    payload = {
        "sub": user["username"],
        "role": user["role"],
        "exp": int((datetime.now(timezone.utc) + timedelta(hours=TOKEN_TTL_HOURS)).timestamp()),
    }
    body = _b64(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
    sig = _b64(hmac.new(_secret(), body.encode("ascii"), hashlib.sha256).digest())
    return f"{body}.{sig}"


def verify_token(token: str | None) -> dict[str, Any] | None:
    if not token or "." not in token:
        return None
    body, sig = token.rsplit(".", 1)
    expected = _b64(hmac.new(_secret(), body.encode("ascii"), hashlib.sha256).digest())
    if not hmac.compare_digest(sig, expected):
        return None
    try:
        payload = json.loads(_unb64(body))
    except Exception:
        return None
    if int(payload.get("exp") or 0) < int(datetime.now(timezone.utc).timestamp()):
        return None
    username = str(payload.get("sub") or "").strip().lower()
    if not username:
        return None
    with SessionLocal() as session:
        user = session.execute(select(AppUser).where(AppUser.username == username)).scalar_one_or_none()
        if not user or not user.is_active:
            return None
        return _public(user)


def list_users() -> list[dict[str, Any]]:
    ensure_auth_tables()
    with SessionLocal() as session:
        users = session.execute(select(AppUser).order_by(AppUser.username)).scalars().all()
        return [_public(u) for u in users]


def update_user_permissions(user_id: int, scanner_permissions: list[str], is_active: bool = True) -> dict[str, Any]:
    ensure_auth_tables()
    with SessionLocal() as session:
        user = session.get(AppUser, int(user_id))
        if not user:
            raise ValueError("User not found")
        if user.role == "admin":
            user.scanner_permissions = list(ALL_SCANNERS)
            user.is_active = True
        else:
            user.scanner_permissions = [p for p in scanner_permissions if p in ALL_SCANNERS]
            user.is_active = bool(is_active)
        session.commit()
        session.refresh(user)
        return _public(user)


def can_access_scanner(user: dict[str, Any], scanner_id: str) -> bool:
    from app.lite_access import SCREENERS, RESEARCH
    # Private Leadership state contributes analysis; it is never a public book.
    if not user or scanner_id not in SCREENERS | RESEARCH | {'fnoLeadership'}:return False
    return bool(scanner_id in SCREENERS or scanner_id == 'fnoLeadership' or user.get('is_admin')
                or scanner_id in user.get('scanner_permissions', []))
