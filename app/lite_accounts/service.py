"""Administrative configuration; no endpoint silently arms trading."""

import base64
import json
import os
import threading
import time
from copy import deepcopy
from datetime import datetime, timezone
from hashlib import sha256
from uuid import uuid4

from cryptography.fernet import Fernet
from sqlalchemy import delete, select, text

from app.db import SessionLocal
from app.lite_access import RESEARCH

from .domain import CASH, FUTURES, STRATEGY_DEFAULT
from .models import Account, Audit, Intent, Position

DEFAULTS = dict(
    capital=500000.0,
    daily_loss_limit=7500.0,
    max_positions=10,
    signal_age_seconds=90,
    spread_pct=2.0,
    entry_drift_pct=0.5,
    limit_timeout_seconds=20,
    static_ip_verified=False,
    egress_route="default",
    data_account=False,
    prevent_duplicate_stocks=True,
    new_trades_only=False,
    strategies={},
)
TERMINAL = {"closed", "rejected", "expired", "skipped"}


def now():
    return datetime.now(timezone.utc)


def cipher():
    key = os.getenv("LITE_CREDENTIAL_KEY")
    if key:
        return Fernet(key.encode())
    from app.services.app_auth import _secret

    return Fernet(base64.urlsafe_b64encode(sha256(b"lite-credentials-v1:" + _secret()).digest()))


def unlock(account):
    return json.loads(cipher().decrypt(account.credentials.encode())) if account.credentials else {}


def seal(value):
    return cipher().encrypt(json.dumps(value).encode()).decode()


def audit(db, account_id, event, actor="runtime", **details):
    db.add(Audit(id=str(uuid4()), account_id=account_id, event=event, actor=str(actor)[:80], details=details))


def public(a):
    return dict(
        id=a.id,
        name=a.name,
        broker=a.broker,
        expected_identity=a.expected_identity,
        verified_identity=a.verified_identity,
        armed=a.armed,
        config=a.config,
        health=a.health,
        credentials_saved=bool(a.credentials),
        updated_at=a.updated_at.isoformat(),
    )


def supported(broker):
    if broker == "upstox":
        return RESEARCH
    return frozenset(CASH) | frozenset(FUTURES) if broker == "demo" else frozenset()


def list_accounts():
    with SessionLocal() as db:
        return [public(a) for a in db.scalars(select(Account).order_by(Account.created_at))]


def active_book(db, aid):
    return bool(
        db.scalar(select(Position.id).where(Position.account_id == aid, Position.status.not_in(TERMINAL)).limit(1))
    )


def save(payload, actor, aid=None):
    if not isinstance(payload, dict) or set(payload) - {"name", "broker", "expected_identity", "config", "credentials"}:
        raise ValueError("Invalid account settings")
    with SessionLocal.begin() as db:
        a = db.get(Account, aid, with_for_update=True) if aid else None
        if aid and not a:
            raise ValueError("Account not found")
        fresh = a is None
        if fresh:
            if payload.get("broker") not in ("demo", "upstox"):
                raise ValueError("Choose Demo or Upstox")
            identity = str(payload.get("expected_identity", "")).strip().upper()
            if not identity:
                raise ValueError("Expected broker account identity is required")
            if db.bind.dialect.name == "postgresql":
                db.execute(
                    text("SELECT pg_advisory_xact_lock(hashtext(:key))"),
                    {"key": "lite-account-identity:" + payload["broker"] + ":" + identity},
                )
            if db.scalar(
                select(Account.id)
                .where(Account.broker == payload["broker"], Account.expected_identity == identity)
                .limit(1)
            ):
                raise ValueError("This broker account is already configured")
            a = Account(
                id=str(uuid4()),
                name="",
                broker=payload["broker"],
                expected_identity=identity,
                config=deepcopy(DEFAULTS),
                credentials="",
                health={},
            )
            db.add(a)
        elif (
            payload.get("broker", a.broker) != a.broker
            or str(payload.get("expected_identity", a.expected_identity)).upper() != a.expected_identity
        ):
            raise ValueError("Create a separate account for a different broker identity")
        name = str(payload.get("name", a.name)).strip()
        if not name or len(name) > 80:
            raise ValueError("Account name is required (maximum 80 characters)")
        cfg = {**deepcopy(DEFAULTS), **a.config}
        changes = payload.get("config", {})
        if not isinstance(changes, dict) or set(changes) - set(DEFAULTS):
            raise ValueError("Unsupported execution setting")
        for key, (low, high) in {
            "capital": (1000, 1e8),
            "daily_loss_limit": (1, 1e7),
            "max_positions": (1, 50),
            "signal_age_seconds": (5, 90),
            "spread_pct": (0.01, 10),
            "entry_drift_pct": (0.01, 1),
            "limit_timeout_seconds": (5, 60),
        }.items():
            if key in changes:
                v = changes[key]
                if isinstance(v, bool) or not isinstance(v, (float, int)) or not low <= v <= high:
                    raise ValueError("Invalid " + key)
                if key in {"max_positions", "signal_age_seconds", "limit_timeout_seconds"} and v != int(v):
                    raise ValueError("Counts and durations must be whole numbers")
                cfg[key] = v
        for key in ("static_ip_verified", "data_account", "prevent_duplicate_stocks", "new_trades_only"):
            if key in changes:
                if type(changes[key]) is not bool:
                    raise ValueError("Confirmation must be true or false")
                cfg[key] = changes[key]
        if "egress_route" in changes:
            route = str(changes["egress_route"])
            if route not in egress_routes():
                raise ValueError("Egress route must be configured by the server operator")
            cfg["egress_route"] = route
        strategies = deepcopy(cfg["strategies"])
        if not isinstance(changes.get("strategies", {}), dict):
            raise ValueError("Strategy settings must be an object")
        for sid, value in changes.get("strategies", {}).items():
            if sid not in supported(a.broker) or not isinstance(value, dict) or set(value) - set(STRATEGY_DEFAULT):
                raise ValueError("Strategy is unavailable for this connection")
            prior = {**STRATEGY_DEFAULT, **strategies.get(sid, {})}
            merged = {**prior, **value}
            if type(merged["enabled"]) is not bool or merged["mode"] not in {"approval", "automatic"}:
                raise ValueError("Invalid strategy mode")
            for field, cap in [
                ("amount", 1e7),
                ("lots", 20),
                ("max_positions", 10 if sid == "monthlyOptionBuying" else 5 if sid == "weeklyOptionBuying" else 20),
                ("cost_per_roundtrip", 1e5),
            ]:
                v = merged[field]
                if type(v) not in (float, int) or not (0 if field == "cost_per_roundtrip" else 0.01) <= v <= cap:
                    raise ValueError("Invalid strategy sizing")
                if field in {"lots", "max_positions"} and v != int(v):
                    raise ValueError("Lots and positions must be whole numbers")
            if merged["sizing_mode"] not in {"amount", "lots", "lot_fraction"}:
                raise ValueError("Choose amount, whole lots or lot fraction")
            fraction = merged["lot_fraction"]
            if type(fraction) not in (int, float) or not 0 < fraction <= 20:
                raise ValueError("Lot fraction must be greater than zero and at most 20")
            if (a.broker != "demo" or sid not in FUTURES) and merged["sizing_mode"] != "lots":
                raise ValueError("Flexible futures sizing is available for demo futures only")
            if merged["enabled"] and not prior["enabled"]:
                merged["enabled_at"] = now().isoformat()
            strategies[sid] = merged
        cfg["strategies"] = strategies
        creds = payload.get("credentials")
        if creds is not None:
            allowed = (
                {"username", "password", "app_url"}
                if a.broker == "demo"
                else {"client_id", "client_secret", "redirect_uri", "access_token"}
            )
            if (
                not isinstance(creds, dict)
                or set(creds) - allowed
                or any(not isinstance(v, str) or len(v) > 8192 for v in creds.values())
            ):
                raise ValueError("Invalid connection credentials")
            old = unlock(a)
            changed = any(v and v != old.get(k) for k, v in creds.items())
            if changed and active_book(db, a.id) and set(creds) - {"access_token"}:
                raise ValueError("Application identity cannot change with active orders or positions")
            old.update({k: v for k, v in creds.items() if v})
            if a.broker == "demo":
                from app.services.demo_browser import validated_demo_url

                old["app_url"] = validated_demo_url(old.get("app_url"))
                if str(old.get("username", "")).upper() != a.expected_identity:
                    raise ValueError("Demo username must match expected account identity")
            a.credentials = seal(old)
            if changed:
                from .models import OAuthState

                db.execute(delete(OAuthState).where(OAuthState.account_id == a.id))
                a.verified_identity = None
        # A new data account supersedes the old one without arming either book.
        if cfg["data_account"]:
            if a.broker != "upstox":
                raise ValueError("Shared data requires an Upstox connection")
            for other in db.scalars(select(Account).where(Account.id != a.id)):
                if other.config.get("data_account"):
                    other.config = {**other.config, "data_account": False}
        a.name, a.config, a.armed = name, cfg, False
        invalidate_data_token()
        audit(db, a.id, "created" if fresh else "settings_saved", actor)
        db.flush()
        return public(a)


def egress_routes():
    routes = json.loads((os.getenv("LITE_EGRESS_ROUTES_JSON") or '{"default":null}'))
    if not isinstance(routes, dict):
        raise ValueError("Invalid server egress configuration")
    return routes


def arm(aid, enabled, actor):
    if type(enabled) is not bool:
        raise ValueError("Activation must be true or false")
    with SessionLocal.begin() as db:
        # Serialize activations so concurrent requests cannot exceed three slots.
        if db.bind.dialect.name == "postgresql":
            db.execute(text("SELECT pg_advisory_xact_lock(hashtext('lite-activation'))"))
        a = db.get(Account, aid, with_for_update=True)
        if not a:
            raise ValueError("Account not found")
        if enabled:
            occupied = set(db.scalars(select(Account.id).where(Account.armed.is_(True))))
            occupied.update(db.scalars(select(Position.account_id).where(Position.status.not_in(TERMINAL))))
            if len(occupied | {aid}) > 3:
                raise ValueError("This deployment supports at most three active accounts")
            if not a.verified_identity or a.verified_identity != a.expected_identity:
                raise ValueError("Verify the broker account before activation")
            if a.broker == "upstox" and not a.config["static_ip_verified"]:
                raise ValueError("Confirm the registered static IP for this account egress route")
            if not any(v.get("enabled") for v in a.config["strategies"].values()):
                raise ValueError("Select at least one supported strategy")
            cfg = deepcopy(a.config)
            for value in cfg["strategies"].values():
                if value.get("enabled"):
                    value["enabled_at"] = now().isoformat()
            a.config = cfg
        a.armed = enabled
        audit(db, aid, "entries_armed" if enabled else "entries_paused", actor)
        db.flush()
        return public(a)


_TOKEN_CACHE = [0.0, None]
_TOKEN_LOCK = threading.Lock()


def invalidate_data_token():
    with _TOKEN_LOCK:
        _TOKEN_CACHE[:] = [0.0, None]


def data_token():
    with _TOKEN_LOCK:
        if time.monotonic() < _TOKEN_CACHE[0]:
            return _TOKEN_CACHE[1]
    value = _read_data_token()
    with _TOKEN_LOCK:
        _TOKEN_CACHE[:] = [time.monotonic() + 15, value]
    return value


def _read_data_token():
    with SessionLocal() as db:
        for a in db.scalars(select(Account).where(Account.broker == "upstox")):
            if a.config.get("data_account") and a.verified_identity == a.expected_identity:
                return unlock(a).get("access_token")
    return None


def book(aid, section, offset=0, limit=100):
    model = {"positions": Position, "orders": Intent, "audit": Audit}.get(section)
    if model is None:
        raise ValueError("Invalid account page")
    with SessionLocal() as db:
        rows = db.scalars(
            select(model)
            .where(model.account_id == aid)
            .order_by(model.created_at.desc())
            .offset(max(0, offset))
            .limit(max(1, min(limit, 100)))
        )
        return [{k: v for k, v in vars(row).items() if not k.startswith("_")} for row in rows]
