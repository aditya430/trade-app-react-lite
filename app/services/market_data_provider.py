"""Optional data-only connection. Upstox execution credentials are independent."""

import base64
import json
import threading
import time
from hashlib import sha256

from cryptography.fernet import Fernet
from sqlalchemy.exc import SQLAlchemyError
from app.db import SessionLocal
from app.models import AppRuntimeState

KEY = "market-data-provider:v1"
_LOCK = threading.RLock()
_CACHE = [0.0, {"provider": "upstox"}]


def cipher():
    from .app_auth import _secret

    return Fernet(base64.urlsafe_b64encode(sha256(b"market-data-provider:" + _secret()).digest()))


def settings():
    with _LOCK:
        if time.monotonic() < _CACHE[0]:
            return dict(_CACHE[1])
        try:
            with SessionLocal() as db:
                row = db.get(AppRuntimeState, KEY)
                value = dict(row.payload) if row else {"provider": "upstox"}
            _CACHE[:] = [time.monotonic() + 5, value]
        except SQLAlchemyError:
            # Keep the last known provider during a database interruption.
            if _CACHE[1].get("provider") != "upstox":
                raise
        return dict(_CACHE[1])


def credentials():
    value = settings().get("credentials")
    return json.loads(cipher().decrypt(value.encode())) if value else {}


def save(values):
    if set(values) - {
        "provider",
        "api_token",
        "api_secret",
        "api_session_key",
        "susertoken",
        "uid",
        "actid",
        "otp_token",
    }:
        raise ValueError("Unsupported data-connection setting")
    provider = values.get("provider", settings().get("provider", "upstox"))
    if provider not in ("upstox", "definedge"):
        raise ValueError("Choose Upstox or DefineEdge")
    secrets = credentials()
    if any(values.get(k) and values[k].strip() != secrets.get(k) for k in ("api_token", "api_secret")):
        for k in ("api_session_key", "susertoken", "uid", "actid", "otp_token"):
            secrets.pop(k, None)
    for key, value in values.items():
        if key == "provider":
            continue
        if not isinstance(value, str) or len(value) > 8192:
            raise ValueError("Invalid connection credential")
        if value.strip():
            secrets[key] = value.strip()
    with SessionLocal.begin() as db:
        row = db.get(AppRuntimeState, KEY, with_for_update=True)
        if not row:
            row = AppRuntimeState(key=KEY, payload={})
            db.add(row)
        row.payload = {
            **row.payload,
            "provider": provider,
            "credentials": cipher().encrypt(json.dumps(secrets).encode()).decode(),
        }
    with _LOCK:
        _CACHE[0] = 0
    return public()


def public():
    value, secret = settings(), credentials()
    from .definedge_data import master_status

    return {
        "provider": value.get("provider", "upstox"),
        "definedge_connected": bool(secret.get("api_session_key")),
        "definedge_stream_ready": all(secret.get(k) for k in ("susertoken", "uid")),
        "credentials_saved": bool(secret.get("api_token") and secret.get("api_secret")),
        "master": master_status(),
        "capabilities": "DefineEdge: quotes, shared stream and candles. Option-chain Greeks and exchange calendar retain Upstox; live orders retain their configured broker.",
    }


def login(payload):
    import requests

    action = payload.get("action")
    secret = credentials()
    try:
        if action == "start":
            if not secret.get("api_token") or not secret.get("api_secret"):
                raise ValueError("Save the DefineEdge API token and secret first")
            from urllib.parse import quote

            response = requests.get(
                "https://signin.definedgesecurities.com/auth/realms/debroking/dsbpkc/login/"
                + quote(secret["api_token"], safe=""),
                headers={"api_secret": secret["api_secret"]},
                timeout=20,
            )
            response.raise_for_status()
            result = response.json()
            if not result.get("otp_token"):
                raise ValueError("DefineEdge did not return an OTP token")
            save({"otp_token": result["otp_token"]})
            return {"message": "OTP sent to your registered phone/email"}
        if action == "finish":
            otp = str(payload.get("otp", ""))
            if not otp.isdigit() or not secret.get("otp_token"):
                raise ValueError("Request an OTP, then enter its digits")
            response = requests.post(
                "https://signin.definedgesecurities.com/auth/realms/debroking/dsbpkc/token",
                json={"otp_token": secret["otp_token"], "otp": otp},
                timeout=20,
            )
            response.raise_for_status()
            result = response.json()
            if not result.get("api_session_key") and result.get("access_token"):
                # Some authentication deployments return the documented JWT
                # envelope first. Exchange it for the data/OMS session key;
                # never persist the intermediate JWT or use an order endpoint.
                response = requests.post('https://integrate.definedgesecurities.com/dart/v1/token',json=result,timeout=20)
                response.raise_for_status()
                result = response.json()
            if not result.get("api_session_key"):
                raise ValueError("DefineEdge login did not return a data session")
            save({k: str(result[k]) for k in ("api_session_key", "susertoken", "uid", "actid") if result.get(k)})
            return {"message": "DefineEdge data session saved", **public()}
        raise ValueError("Unknown login action")
    except requests.RequestException:
        raise ValueError("DefineEdge login unavailable; check credentials and registered IP") from None


def selected():
    return settings().get("provider", "upstox")
