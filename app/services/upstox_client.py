"""
Upstox API client and OAuth helper.

This module intentionally keeps the auth/token workflow separate from the rest
of the app so it can evolve from a local Streamlit MVP into a fuller service
later.

Key design choices:
- Access token can come from the environment or from a local token cache file.
- OAuth authorization URL and token exchange are both supported.
- API endpoints are configurable via environment variables so we can adapt to
  any Upstox API version changes without rewriting the app.
"""
from __future__ import annotations

import json
import os
import threading
from dataclasses import dataclass
from datetime import date, datetime, time as dt_time, timezone
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urlencode

import requests
from dotenv import load_dotenv
from requests.adapters import HTTPAdapter

load_dotenv(__import__('pathlib').Path(__import__('app').__file__).resolve().parents[1] / '.env')

# Default endpoints. These can be overridden in .env if Upstox changes paths.
UPSTOX_API_BASE_URL = os.getenv("UPSTOX_API_BASE_URL", "https://api.upstox.com/v2")
UPSTOX_AUTH_URL = os.getenv(
    "UPSTOX_AUTH_URL",
    f"{UPSTOX_API_BASE_URL}/login/authorization/dialog",
)
UPSTOX_TOKEN_URL = os.getenv(
    "UPSTOX_TOKEN_URL",
    f"{UPSTOX_API_BASE_URL}/login/authorization/token",
)
UPSTOX_TOKEN_FILE = Path(os.getenv("UPSTOX_TOKEN_FILE", ".upstox_token.json"))
REQUEST_TIMEOUT = int(os.getenv("UPSTOX_REQUEST_TIMEOUT", "30"))


def _parse_iso_date(value: str) -> date | None:
    try:
        return date.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None


def _range_includes_today(from_date: str, to_date: str) -> bool:
    today = date.today()
    start = _parse_iso_date(from_date)
    end = _parse_iso_date(to_date)
    if start is None or end is None:
        return False
    return start <= today <= end


def _range_is_today_only(from_date: str, to_date: str) -> bool:
    """Return True when both ends of a requested range are the local current date."""
    today = date.today()
    return _parse_iso_date(from_date) == today and _parse_iso_date(to_date) == today


@dataclass
class UpstoxToken:
    """Container for the token payload we persist locally."""

    access_token: str
    token_type: str = "Bearer"
    refresh_token: Optional[str] = None
    expires_at: Optional[str] = None
    raw: Optional[dict[str, Any]] = None

    @classmethod
    def from_response(cls, payload: dict[str, Any]) -> "UpstoxToken":
        data = payload.get("data", payload)
        expires_at = data.get("expires_at")
        if not expires_at and data.get("expires_in"):
            expires_at = datetime.now(timezone.utc).timestamp() + int(data["expires_in"])
        return cls(
            access_token=data["access_token"],
            token_type=data.get("token_type", "Bearer"),
            refresh_token=data.get("refresh_token"),
            expires_at=str(expires_at) if expires_at is not None else None,
            raw=payload,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "access_token": self.access_token,
            "token_type": self.token_type,
            "refresh_token": self.refresh_token,
            "expires_at": self.expires_at,
            "raw": self.raw,
        }


class UpstoxClient:
    """
    Lightweight API wrapper for Upstox.

    You can use this class in two ways:
    1. Provide UPSTOX_ACCESS_TOKEN in .env for direct API access.
    2. Run the OAuth flow once and let this class cache the token locally.
    """

    def __init__(self, access_token: Optional[str] = None):
        self.client_id = os.getenv("UPSTOX_CLIENT_ID", "").strip()
        self.client_secret = os.getenv("UPSTOX_CLIENT_SECRET", "").strip()
        self.redirect_uri = os.getenv("UPSTOX_REDIRECT_URI", "").strip()
        self.access_token = access_token or self._load_access_token()
        self._upstox_access_token = self.access_token
        self.data_provider = "upstox"
        if access_token is None:
            from .market_data_provider import selected, credentials
            if selected() == "definedge":
                self.data_provider = "definedge"
                session = credentials().get("api_session_key")
                self.access_token = "DE:" + session if session else None
        self._market_quote_cache: dict[str, dict[str, Any]] = {}
        # A requests.Session is not guaranteed to be safe when shared by worker
        # threads. Give each polling thread its own reusable keep-alive pool.
        self._thread_local = threading.local()
        # Optional dedicated request-budget pool (see broker_request_control).
        self.budget_family: Optional[str] = None

    # ------------------------------------------------------------------
    # OAuth helpers
    # ------------------------------------------------------------------
    def authorization_url(self, state: Optional[str] = None) -> str:
        """Return the browser URL the user should open to authorize the app."""
        if not self.client_id or not self.redirect_uri:
            raise ValueError("UPSTOX_CLIENT_ID and UPSTOX_REDIRECT_URI must be set")

        params = {
            "client_id": self.client_id,
            "redirect_uri": self.redirect_uri,
            "response_type": "code",
        }
        if state:
            params["state"] = state
        return f"{UPSTOX_AUTH_URL}?{urlencode(params)}"

    def exchange_code_for_token(self, auth_code: str) -> UpstoxToken:
        """Exchange the OAuth authorization code for an access token."""
        if not self.client_id or not self.client_secret or not self.redirect_uri:
            raise ValueError("Upstox credentials are incomplete in .env")

        payload = {
            "code": auth_code.strip(),
            "client_id": self.client_id,
            "client_secret": self.client_secret,
            "redirect_uri": self.redirect_uri,
            "grant_type": "authorization_code",
        }
        headers = {
            "Accept": "application/json",
            "Content-Type": "application/x-www-form-urlencoded",
        }
        response = requests.post(
            UPSTOX_TOKEN_URL,
            data=payload,
            headers=headers,
            timeout=REQUEST_TIMEOUT,
        )
        response.raise_for_status()
        token = UpstoxToken.from_response(response.json())
        self._save_access_token(token)
        self.access_token = token.access_token
        return token

    def refresh_access_token(self, refresh_token: str) -> UpstoxToken:
        """Refresh an expired token when Upstox returns a refresh token."""
        if not self.client_id or not self.client_secret:
            raise ValueError("Upstox client credentials are incomplete")

        payload = {
            "refresh_token": refresh_token,
            "client_id": self.client_id,
            "client_secret": self.client_secret,
            "grant_type": "refresh_token",
        }
        response = requests.post(
            UPSTOX_TOKEN_URL,
            data=payload,
            headers={"Accept": "application/json", "Content-Type": "application/x-www-form-urlencoded"},
            timeout=REQUEST_TIMEOUT,
        )
        response.raise_for_status()
        token = UpstoxToken.from_response(response.json())
        self._save_access_token(token)
        self.access_token = token.access_token
        return token

    # ------------------------------------------------------------------
    # API helpers
    # ------------------------------------------------------------------
    def _headers(self) -> dict[str, str]:
        if not self.access_token:
            raise ValueError(
                "No Upstox access token found. Set UPSTOX_ACCESS_TOKEN or run OAuth flow."
            )
        return {
            "Authorization": f"Bearer {self.access_token}",
            "Accept": "application/json",
            "Content-Type": "application/json",
        }

    def _http_session(self) -> requests.Session:
        session = getattr(self._thread_local, "http_session", None)
        if session is None:
            session = requests.Session()
            adapter = HTTPAdapter(pool_connections=4, pool_maxsize=4, max_retries=0)
            session.mount("http://", adapter)
            session.mount("https://", adapter)
            self._thread_local.http_session = session
        return session

    def _request(self, method: str, path: str, **kwargs) -> dict[str, Any]:
        if getattr(self, "data_provider", "upstox") == "definedge" and method.upper() != "GET":
            raise ValueError("DefineEdge is a read-only market data connection")
        if getattr(self, "data_provider", "upstox") == "definedge" and 'historical-candle/' not in path and 'market-quote/' not in path:
            if method.upper() != 'GET' or not self._upstox_access_token:
                raise ValueError("This capability requires the configured Upstox connection")
            fallback = UpstoxClient(self._upstox_access_token)
            fallback.budget_family = getattr(self, 'budget_family', None)
            return fallback._request(method, path, **kwargs)
        if getattr(self, "data_provider", "upstox") == "definedge" and 'market-quote/' in path:
            from .definedge_data import quotes
            return quotes(self, str(kwargs.get('params', {}).get('instrument_key', '')).split(','))
        from app.services.broker_request_control import CONTROL
        from app.services.candle_requests import request_plans
        plans=request_plans(path) if method.upper()=='GET' else [(path,None)]
        result=None
        for request_path,version in plans:
            options={**kwargs,**({'_api_version':version} if version else {})}
            payload=CONTROL.get(self.access_token, method, request_path, options,
                               lambda:self._request_uncached(method,request_path,**options),
                               budget=getattr(self, "budget_family", None),
                               refresh_history=bool(getattr(self,'_force_history_refresh',False) and 'historical-candle/' in request_path),
                               **({'history_resolution_seconds':self.history_resolution_seconds} if getattr(self,'history_resolution_seconds',None) else {}))
            if result is None:result=payload
            else:
                from app.services.candle_cache import merge_candle_payloads
                result=merge_candle_payloads(result,payload)
        return result

    def _request_uncached(self, method: str, path: str, **kwargs) -> dict[str, Any]:
        if getattr(self, "data_provider", "upstox") == "definedge" and method.upper() != "GET":
            raise ValueError("DefineEdge is a read-only market data connection")
        if getattr(self, "data_provider", "upstox") == "definedge":
            if 'historical-candle/' in path:
                from .definedge_data import history
                return history(self, path)
            # Chain Greeks/calendar are explicitly supplied by the existing
            # Upstox connection; a DefineEdge token never reaches Upstox.
            if not self._upstox_access_token:
                raise ValueError("This data capability requires the saved Upstox connection")
            return UpstoxClient(self._upstox_access_token)._request_uncached(method, path, **kwargs)
        api_version = kwargs.pop('_api_version', 'v2')
        archive_capture = kwargs.pop('_archive_capture', True)
        base = UPSTOX_API_BASE_URL.rstrip('/')
        if api_version == 'v3':
            import re
            base = os.getenv('UPSTOX_API_V3_BASE_URL') or re.sub(r'/v[0-9]+$', '', base) + '/v3'
        url = f"{base}/{path.lstrip('/')}"
        try:
            import time as _time
            observed_at=_time.time()
            response = self._http_session().request(
                method=method,
                url=url,
                headers=self._headers(),
                timeout=REQUEST_TIMEOUT,
                **kwargs,
            )
            if response.status_code == 401:
                from app.services.market_data_health import record_auth_health
                record_auth_health(True)
            response.raise_for_status()
            payload = response.json()
            if method.upper()=='GET' and 'historical-candle/' in path:
                from app.services.candle_requests import CandleResponseError
                if isinstance(payload,dict) and (payload.get('status')=='error' or payload.get('errors')):
                    # Some gateways return a provider error inside HTTP 200.
                    # Preserve its code for the shared limiter and diagnostics.
                    codes={str(row.get('errorCode') or row.get('code')) for row in payload.get('errors',[]) if isinstance(row,dict)}
                    response.status_code=429 if 'UDAPI10005' in codes else 401 if 'UDAPI100050' in codes else 403 if 'UDAPI1149' in codes else 400
                    raise requests.HTTPError('Candle provider rejected the request',response=response)
                if not isinstance(payload,dict) or not isinstance(payload.get('data'),dict) or not isinstance(payload['data'].get('candles'),list):
                    raise CandleResponseError('Provider candle response has no valid candle list. Collection will retry; check provider availability.')
            if archive_capture and method.upper()=='GET' and isinstance(payload,dict) and payload.get('status')!='error' and not payload.get('errors'):
                from app.services.market_archive import capture_rest
                capture_rest(('/v3'+path if api_version=='v3' and path.startswith('/historical-candle/') else path),payload,kwargs.get('params'),observed_at=observed_at,received_at=_time.time())
            if "market-quote/quotes" in path and isinstance(payload, dict) and payload.get("data"):
                from app.services.market_data_health import record_auth_health
                record_auth_health(False)
            return payload
        except requests.exceptions.HTTPError as e:
            # Log detailed error info for debugging
            print(f"[UpstoxClient] HTTP Error {e.response.status_code} for {method} {url}")
            if kwargs.get("params"):
                print(f"[UpstoxClient] Params sent: {kwargs.get('params')}")
            try:
                error_body = e.response.text
                print(f"[UpstoxClient] Response body: {error_body}")
            except Exception:
                pass
            raise

    def get_quote(self, instrument_key: str) -> dict[str, Any]:
        """Fetch the latest quote/ltp information for one instrument."""
        # The full shared node also contains LTP; use the same stream/cache for
        # display marks, scanners and executable quote consumers.
        return self.get_market_quotes(instrument_key)

    def get_archive_history(self, instrument_key, interval, first, last):
        """Bounded V3 history with the existing account-wide request limiter.

        The caller commits originals, candles and its checkpoint atomically to
        PostgreSQL; do not duplicate the backfill in the local cache/outbox.
        """
        from urllib.parse import quote
        from app.services.broker_request_control import CONTROL, HISTORY_BACKFILL
        # Multi-day archive history is daily or 5-minute; 1-minute is no longer persisted.
        unit = {'day': ('days', 1), '5minute': ('minutes', 5)}.get(interval)
        if not unit:raise ValueError('Archive history supports daily and five-minute candles')
        path = f'/historical-candle/{quote(instrument_key, safe="")}/{unit[0]}/{unit[1]}/{last}/{first}'
        return CONTROL.get(self.access_token, 'GET', '/v3' + path, {},
            lambda: self._request_uncached('GET', path, _api_version='v3', _archive_capture=False),
            budget=HISTORY_BACKFILL, cache_response=False)

    def clear_market_quote_cache(self) -> None:
        self._market_quote_cache.clear()

    def prime_market_quote_cache(self, nodes: dict[str, dict[str, Any]]) -> None:
        """Seed full-quote lookups from an equivalent live WebSocket snapshot."""
        for instrument_key, node in nodes.items():
            if not instrument_key or not isinstance(node, dict):
                continue
            cached = dict(node)
            cached.setdefault("instrument_token", instrument_key)
            self._market_quote_cache[str(instrument_key)] = cached

    def get_market_quotes(self, instrument_keys: list[str] | str) -> dict[str, Any]:
        """Fetch full market quotes (includes OI/volume) for one or more instruments."""
        key_param = instrument_keys if isinstance(instrument_keys, str) else ",".join(instrument_keys)
        from app.services.shared_market_quotes import read_quotes
        return read_quotes(self,key_param.split(','))

    def prefetch_market_quotes(self, instrument_keys: list[str], *, chunk_size: int = 50) -> None:
        """Batch-load quotes into an in-memory cache keyed by instrument_token."""
        keys = list(dict.fromkeys(key for key in instrument_keys if key))
        for index in range(0, len(keys), chunk_size):
            chunk = keys[index : index + chunk_size]
            try:
                payload = self.get_market_quotes(chunk)
            except Exception:
                continue
            for node in (payload.get("data") or {}).values():
                if not isinstance(node, dict):
                    continue
                token = str(node.get("instrument_token") or "").strip()
                if token:
                    self._market_quote_cache[token] = node

    def get_market_quote_payload(self, instrument_key: str) -> dict[str, Any]:
        """Return a quote payload for one instrument, preferring the prefetch cache."""
        cached = self._market_quote_cache.get(instrument_key)
        if cached is not None:
            return {"data": {instrument_key: cached}}
        payload = self.get_market_quotes([instrument_key])
        for node in (payload.get("data") or {}).values():
            if not isinstance(node, dict):
                continue
            token = str(node.get("instrument_token") or "").strip()
            if token:
                self._market_quote_cache[token] = node
        cached = self._market_quote_cache.get(instrument_key)
        if cached is not None:
            return {"data": {instrument_key: cached}}
        return payload

    def get_historical_candles(self, instrument_key, interval, from_date, to_date):
        from app.services.market_candles import enabled, history
        if enabled(self):
            return history(self, instrument_key, interval, from_date, to_date,
                lambda first,last:self._get_historical_candles_direct(instrument_key,interval,str(first),str(last)))
        return self._get_historical_candles_direct(instrument_key,interval,from_date,to_date)

    def _get_historical_candles_direct(
        self,
        instrument_key: str,
        interval: str,
        from_date: str,
        to_date: str,
    ) -> dict[str, Any]:
        """
        Fetch historical candles for one instrument.
        Date strings should be in YYYY-MM-DD format.
        Interval should be: 1minute, 5minute, 15minute, 30minute, 1hourly, daily, weekly, monthly
        """
        # _request translates this logical interface to the canonical V3 path.
        # Reversing dates is not a recovery action and only spends more calls.
        historical_paths: list[str] = [
            f"/historical-candle/{instrument_key}/{interval}/{to_date}/{from_date}",
        ]
        intraday_path = (
            f"/historical-candle/intraday/{instrument_key}/{interval}"
            if interval.endswith("minute")
            else None
        )

        def stop_if_blocked(error):
            status = getattr(getattr(error, 'response', None), 'status_code', None)
            if status in (401, 403, 429) or status is not None and status >= 500:
                # Endpoint variants cannot fix an account denial or cooldown.
                # Surface the cause rather than spending calls then returning empty candles.
                raise error

        result: dict[str, Any] = {"data": {"candles": []}}
        last_error: Optional[Exception] = None
        intraday_attempted = False

        # Incremental minute refreshes normally request only the current date.
        # The intraday endpoint already supplies that complete session, so avoid
        # an overlapping historical request. Historical remains a fallback if
        # intraday is unavailable or empty.
        if intraday_path and _range_is_today_only(from_date, to_date):
            intraday_attempted = True
            try:
                intraday_payload = self._request("GET", intraday_path)
                if isinstance(intraday_payload, dict):
                    result = intraday_payload
                if result.get("data", {}).get("candles"):
                    return result
            except requests.exceptions.RequestException as err:
                stop_if_blocked(err)
                last_error = err

        for path in historical_paths:
            try:
                payload = self._request("GET", path)
                if isinstance(payload, dict):
                    result = payload
                break
            except requests.exceptions.HTTPError as err:
                stop_if_blocked(err)
                last_error = err
                continue
            except requests.exceptions.RequestException as err:
                stop_if_blocked(err)
                last_error = err
                break

        # Historical minute candles often stop at the prior session; merge today's
        # live session bars from the intraday endpoint when the range includes today.
        if (
            intraday_path
            and not intraday_attempted
            and _range_includes_today(from_date, to_date)
        ):
            try:
                intraday_payload = self._request("GET", intraday_path)
                if isinstance(intraday_payload, dict):
                    from app.services.candle_cache import merge_candle_payloads

                    result = merge_candle_payloads(result, intraday_payload)
            except requests.exceptions.RequestException as err:
                stop_if_blocked(err)
                last_error = err
        elif intraday_path and not result.get("data", {}).get("candles"):
            try:
                result = self._request("GET", intraday_path)
            except requests.exceptions.RequestException as err:
                stop_if_blocked(err)
                last_error = err

        if not result.get("data", {}).get("candles") and last_error is not None:
            # A failed request is not a successful, empty trading session.
            raise last_error

        if str(interval).lower() in {"day", "1d", "daily"} and not getattr(self,'_official_daily_only',False):
            result = self._with_provisional_session_bar(result, instrument_key, from_date, to_date)

        return result

    def session_bar_from_intraday(self, instrument_key: str, session: date) -> Optional[list]:
        """Aggregate today's 5-minute bars into a daily candle row (Upstox list format)."""
        from urllib.parse import unquote
        key=unquote(instrument_key)
        from app.services.market_candles import history as shared_history
        payload=shared_history(self,key,'5minute',session,session,
            lambda first,last:self._get_historical_candles_direct(key,'5minute',str(first),str(last)))
        rows=(payload.get('data') or {}).get('candles') or []
        from app.services.market_data_store import epoch,IST
        start=datetime.combine(session,datetime.min.time(),IST).replace(hour=9,minute=15).timestamp()
        slots={int(epoch(r[0])) for r in rows if epoch(r[0]) is not None}
        if any(int(start+i*300) not in slots for i in range(75)):return None  # 75 five-minute slots
        bars = sorted(
            (c for c in ((payload or {}).get("data") or {}).get("candles") or [] if str(c[0])[:10] == session.isoformat()),
            key=lambda c: str(c[0]),
        )
        if not bars:
            return None
        return [
            f"{session.isoformat()}T00:00:00+05:30",
            float(bars[0][1]),
            max(float(c[2]) for c in bars),
            min(float(c[3]) for c in bars),
            float(bars[-1][4]),
            sum(float(c[5] or 0) for c in bars),
            None,  # Current stream OI is not historical daily OI.
        ]

    def _with_provisional_session_bar(self, result: dict, instrument_key: str, from_date: str, to_date: str) -> dict:
        """Upstox publishes the daily candle hours after the close; until then,
        fill the just-completed session from intraday bars. The official candle
        replaces it on a later fetch."""
        try:
            from app.services.cash_daily_history import IST, completed_exchange_session

            now = datetime.now(IST)
            session = now.date()
            if (
                now.time() < dt_time(15, 30)
                or not (_parse_iso_date(from_date) or session) <= session <= (_parse_iso_date(to_date) or date.min)
                or completed_exchange_session(now) != session
            ):
                return result
            candles = ((result or {}).get("data") or {}).get("candles") or []
            if any(str(c[0])[:10] == session.isoformat() for c in candles):
                return result
            bar = self.session_bar_from_intraday(instrument_key, session)
            if not bar:
                return result
            # Upstox returns newest first.
            return {**result, "data": {**(result.get("data") or {}), "candles": [bar, *candles]}}
        except Exception as err:  # never let the fallback break the primary fetch
            print(f"[UpstoxClient] Provisional daily bar unavailable for {instrument_key}: {err}")
            return result

    def get_option_chain(self, instrument_key: str, expiry_date: Optional[str] = None) -> dict[str, Any]:
        """
        Fetch the put/call option chain for an underlying index.

        Note: Upstox API response formats can differ by product/version.
        This method returns the raw JSON so the fetcher can normalize it.
        """
        params = {"instrument_key": instrument_key}
        if expiry_date:
            params["expiry_date"] = expiry_date
        return self._request("GET", "/option/chain", params=params)

    def is_authenticated(self) -> bool:
        """Return True if a token is available locally or via .env."""
        return bool(self.access_token)

    def set_access_token(self, token_value: str) -> None:
        """
        Persist a manually provided access token and use it for subsequent calls.
        Useful as a fallback when OAuth redirect/code exchange is performed outside
        this app or when testing quickly.
        """
        token_value = (token_value or "").strip()
        if not token_value:
            raise ValueError("Access token cannot be empty")
        token = UpstoxToken(access_token=token_value, token_type="Bearer")
        self._save_access_token(token)
        self.access_token = token_value

    # ------------------------------------------------------------------
    # Token persistence
    # ------------------------------------------------------------------
    def _load_access_token(self) -> Optional[str]:
        """Load an access token from .env or from the local token cache file."""
        from app.lite_accounts.service import data_token
        return data_token()

    def _load_token(self) -> Optional[UpstoxToken]:
        """Load the full token object (not just access_token string) from cache or .env."""
        token=self._load_access_token()
        return UpstoxToken(access_token=token) if token else None

    def _save_access_token(self, token: UpstoxToken) -> None:
        """Persist token details locally so we don't need to log in every run."""
        payload = {
            "access_token": token.access_token,
            "token_type": token.token_type,
            "refresh_token": token.refresh_token,
            "expires_at": token.expires_at,
        }
        UPSTOX_TOKEN_FILE.write_text(json.dumps(payload, indent=2))
        try:
            UPSTOX_TOKEN_FILE.chmod(0o600)
        except OSError:
            pass


def build_upstox_authorization_url() -> str:
    """Convenience wrapper for building the OAuth login URL."""
    return UpstoxClient().authorization_url()
