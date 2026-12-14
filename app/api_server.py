from __future__ import annotations

from app.lite_runtime import lifespan


from datetime import datetime, timedelta, timezone


from typing import Any


import logging


import os


import threading


import time


from functools import wraps


import json


from pathlib import Path


from app.services.instrument_master import display_read


from app.services import operations_monitor as operations


from fastapi import FastAPI, Request, HTTPException


from fastapi.responses import JSONResponse


from app.services.pnf_cash_store import load_state


from app.services.pnf_cash_vcp import vcp_refresh_status


from app.services.pnf_cash_v2 import load_v2_state


from app.services.runtime_state import get_runtime_state


from app.services.upstox_client import UpstoxClient


from app.services.candle_cache import get_historical_candles_cached


from app.services.chart_history import chart_client


from app.services.instrument_master import get_master_rows


from app.services.market_hours import now_ist


from app.services.pnf_cash_breadth import resolve_instruments


from app.services.futures_dashboard import fno_monthly_momentum_payload, resolve_stock_future



from app.services.pnf_index_scanner import build_pnf_index_entry_chart, build_pnf_index_htf_chart, compute_pnf_index_indicators, get_pnf_index_settings


from app.services.chart_timeframes import TIMEFRAMES, candles_from_payload, chart_overlays, merge_session_bar, resample


app = FastAPI(title='Trade App Lite', version='1.0.0', lifespan=lifespan)


from app.services.strategy_catalog import ROUTES


SCANNER_ROUTE_IDS = ROUTES


@app.middleware("http")
async def measure_requests(request: Request, call_next):
    from app.db import _WORKLOAD
    token = _WORKLOAD.set('screens')
    from app.services.chart_history import DISPLAY_PAGE
    chart_token=None
    if request.method=='GET' and ('/charts/' in request.url.path or '/chart' in request.url.path):
        before=request.query_params.get('before')
        try:
            if before:
                parsed=datetime.fromisoformat(before.replace('Z','+00:00'))
                if parsed.tzinfo is None:raise ValueError('Timezone required')
            years=request.query_params.get('years')
            if years is not None and years not in ('1','3','5','10'):raise ValueError('Invalid cash history range')
            chart_token=DISPLAY_PAGE.set({'tf':request.query_params.get('tf'),'before':before,'coarse':request.url.path.startswith('/api/charts/'),
                'years':int(years) if years and request.query_params.get('instrument','cash')=='cash' else None})
        except (ValueError,TypeError):
            _WORKLOAD.reset(token)
            return JSONResponse({'status':'error','message':'Invalid chart cursor'},status_code=400)
    started = time.monotonic()
    status = 500
    try:
        response = await call_next(request)
        status = response.status_code
        return response
    except Exception as exc:
        route = getattr(request.scope.get('route'), 'path', 'unmatched')
        operations.error('api:'+route, type(exc).__name__, 'Request failed; see service log for the exception')
        raise
    finally:
        _WORKLOAD.reset(token)
        if chart_token is not None:DISPLAY_PAGE.reset(chart_token)
        if request.url.path.startswith('/api'):
            route = getattr(request.scope.get('route'), 'path', 'unmatched')
            operations.timing(f'api:{request.method} {route}', time.monotonic()-started, status >= 500)


def _require_admin(request: Request) -> dict:
    user = getattr(request.state, "user", None)
    if not user or not user.get("is_admin"):
        raise PermissionError("Admin access required")
    return user


@app.get('/api/strategies/catalog')
def strategy_catalog(request: Request):
    from app.services.strategy_catalog import visible
    return visible(request.state.user)


@app.get('/api/strategies/{scanner_id}/positions')
def strategy_position_page(scanner_id: str, request: Request, state: str='open', offset: int=0, limit: int=100):
    from app.services.app_auth import can_access_scanner
    from app.services.strategy_read_models import state_page, strategy_id
    scanner=strategy_id(scanner_id)
    if not can_access_scanner(request.state.user,scanner):raise HTTPException(403,'Strategy access required')
    try:
        page=state_page(scanner,state,offset,limit)
        return page or {'status':'unavailable','reason':'Stored positions are preparing'}
    except ValueError as exc:raise HTTPException(400,str(exc))


@app.post('/api/operations/client-error')
async def client_error(request: Request):
    # Authenticated reports are bounded and deduplicated. Only Admin can read them.
    if not getattr(request.state, 'user', None):
        raise HTTPException(401, 'Login required')
    raw = await request.body()
    if len(raw) > 4096:
        raise HTTPException(413, 'Report too large')
    try:
        data = json.loads(raw)
    except ValueError:
        raise HTTPException(400, 'Invalid report')
    if not isinstance(data, dict):
        raise HTTPException(400, 'Invalid report')
    source = str(data.get('source') or 'workspace')[:120]
    operations.error('browser:'+source, str(data.get('kind') or 'UI error')[:80], data.get('detail', ''))
    return {'status': 'recorded'}


@app.get("/api/strategies/activity")
def strategy_activity(request: Request) -> dict:
    from app.services.app_auth import can_access_scanner
    from app.services.admin_system_health import SCANNER_HEALTH_KEY
    from app.services.strategy_navigation import activity_summary
    # Counts were already published by the workers/snapshot endpoints. Reading
    # them must not call a scanner endpoint, refresh a quote or run a backtest.
    routes = {route: sid for route, sid in SCANNER_ROUTE_IDS.items()
              if sid}
    return activity_summary(get_runtime_state(SCANNER_HEALTH_KEY, default={}), request.state.user, routes, can_access_scanner)


def _queue_analysis_health(scanner, payload=None):
    return None


def _track_scanner_snapshot(scanner_id: str, *, background: bool = False):
    """Record scanner health and state transitions without affecting the API response."""
    def decorate(endpoint):
        @wraps(endpoint)
        def wrapped(*args, **kwargs):
            payload = endpoint(*args, **kwargs)
            from app.services.strategy_display import overlay
            payload = overlay(payload, SCANNER_ROUTE_IDS.get(scanner_id,scanner_id))
            try:
                from app.services.admin_system_health import record_scanner_snapshot
                _queue_analysis_health(scanner_id, payload)
            except Exception:
                logging.getLogger(__name__).exception("Could not record %s scanner snapshot", scanner_id)
            return payload
        return wrapped
    return decorate


@app.get("/api/display-names")
def display_names():
    from app.services.display_names import read_names
    return read_names()


@app.get("/api/auth/setup-status")
def auth_setup_status() -> dict:
    from app.services.app_auth import setup_status
    return setup_status()


@app.post("/api/auth/setup")
def auth_setup(payload: dict[str, Any]) -> dict:
    from app.services.app_auth import create_user,has_users,issue_token
    from app.db import coordination_engine
    from sqlalchemy import text
    with coordination_engine.connect() as owner:
        owner.execute(text("SELECT pg_advisory_lock(hashtext('lite-initial-admin'))"))
        try:
            if has_users():return JSONResponse({'message':'Administrator already exists'},status_code=409)
            try:user=create_user(str(payload.get('username') or 'admin'),str(payload.get('password') or ''),role='admin')
            except ValueError as exc:raise HTTPException(400,str(exc)) from exc
            return {'status':'ok','user':user,'token':issue_token(user)}
        finally:owner.execute(text("SELECT pg_advisory_unlock(hashtext('lite-initial-admin'))"))



@app.post("/api/auth/login")
def auth_login(payload: dict[str, Any]) -> dict:
    from app.services.app_auth import authenticate, issue_token
    user = authenticate(str((payload or {}).get("username") or ""), str((payload or {}).get("password") or ""))
    if not user:
        return JSONResponse({"status": "error", "message": "Invalid username or password"}, status_code=401)
    return {"status": "ok", "user": user, "token": issue_token(user)}


@app.get("/api/auth/me")
def auth_me(request: Request) -> dict:
    return {"status": "ok", "user": request.state.user}


@app.get("/api/me/ui-preferences")
def ui_preferences_get(request: Request) -> dict:
    from app.services.ui_preferences import read_preferences
    return read_preferences(request.state.user["id"])


@app.patch("/api/me/ui-preferences")
def ui_preferences_patch(request: Request, payload: dict[str, Any]) -> dict:
    from app.services.ui_preferences import save_preference
    try:
        return save_preference(request.state.user["id"], payload)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/api/admin/users")
def admin_users(request: Request) -> dict:
    _require_admin(request)
    from app.services.app_auth import ALL_SCANNERS, list_users
    return {"status": "ok", "users": list_users(), "scanners": ALL_SCANNERS}


@app.post("/api/admin/users")
def admin_create_user(payload: dict[str, Any], request: Request) -> dict:
    _require_admin(request)
    from app.services.app_auth import create_user, list_users
    try:
        create_user(str((payload or {}).get("username") or ""), str((payload or {}).get("password") or ""), role=str((payload or {}).get("role") or "user"), scanner_permissions=list((payload or {}).get("scanner_permissions") or []))
    except ValueError as exc:
        return {"status": "error", "message": str(exc), "users": list_users()}
    return {"status": "ok", "users": list_users(), "message": "User created"}


@app.post("/api/admin/users/{user_id}/permissions")
def admin_update_user_permissions(user_id: int, payload: dict[str, Any], request: Request) -> dict:
    _require_admin(request)
    from app.services.app_auth import list_users, update_user_permissions
    try:
        update_user_permissions(user_id, list((payload or {}).get("scanner_permissions") or []), bool((payload or {}).get("is_active", True)))
    except ValueError as exc:
        return {"status": "error", "message": str(exc), "users": list_users()}
    return {"status": "ok", "users": list_users(), "message": "Permissions saved"}


ROOT = Path(__file__).resolve().parents[1]


from app.services.pnf_cash_store import ROOT as STATE_ROOT


def _cash_payload(state: dict, scanner: str | None = None) -> dict:
    from app.services.cash_payload import cash_payload
    from app.services.cash_scanner_freshness import scanner_freshness
    payload = cash_payload(state, fallback_market=_latest_market_snapshot)
    if scanner:
        payload["scanner_freshness"] = scanner_freshness(state, scanner, payload.get("report_date"))
    return payload


def _latest_market_snapshot() -> tuple[str | None, dict]:
    """Fall back to the weekly cycle's cached 750-stock snapshot when no breadth report is stored."""
    for path in sorted(STATE_ROOT.glob("market-history-*.json"), reverse=True):
        try:
            snapshot = json.loads(path.read_text()).get("snapshot") or {}
        except (OSError, ValueError):
            continue
        if snapshot.get("rows"):
            return snapshot.get("report_date") or path.stem.removeprefix("market-history-"), snapshot
    return None, {}


def pnf_gate(column, ltp, ema, supertrend, *, updated_at=None) -> dict:
    """Card status from the current PnF column and where price sits against the PnF EMA and Supertrend.

    The scanner's own ema_gate/supertrend_gate flags are only evaluated on a fresh
    column trigger (False otherwise), so they cannot describe the standing trend.
    """
    price, ema, supertrend = (float(v) if isinstance(v, (int, float)) else None for v in (ltp, ema, supertrend))
    above = price is not None and ema is not None and supertrend is not None and price > ema and price > supertrend
    below = price is not None and ema is not None and supertrend is not None and price < ema and price < supertrend
    if column == "X" and above:
        status = "Strong bullish"
    elif column == "X":
        status = "Bullish"
    elif column == "O" and below:
        status = "Strong bearish"
    elif column == "O":
        status = "Bearish"
    else:
        status = "Unavailable"
    return {"status": status, "column": column, "ltp": price, "pnf_ema": ema, "pnf_supertrend": supertrend,
            "updated_at": updated_at}


INDEX_PNF_KEYS = {"nifty50": "NSE_INDEX|Nifty 50", "banknifty": "NSE_INDEX|Nifty Bank", "nifty500": "NSE_INDEX|Nifty 500", "sensex": "BSE_INDEX|SENSEX"}


_INDEX_PNF_CACHE: dict[str, tuple[float, dict]] = {}


UNAVAILABLE_GATE = {"status": "Unavailable", "column": None, "updated_at": None}


def _index_candles(key: str, interval: str, days: int) -> list[dict]:
    from app.services.market_context_reads import index_candles
    return index_candles(key, interval, days, now=now_ist())


def _gate_from_closes(candles: list[dict], build_chart, settings) -> dict:
    closes = [c["close"] for c in candles]
    if len(closes) < 5:
        return dict(UNAVAILABLE_GATE)
    chart = build_chart(closes, settings)
    indicators = compute_pnf_index_indicators(chart, settings)
    return pnf_gate(chart.column_type, closes[-1], indicators.get("pnf_ema"), indicators.get("pnf_supertrend"),
                    updated_at=candles[-1]["time"])


def _cached(name: str, compute) -> dict:
    hit = _INDEX_PNF_CACHE.get(name)
    if hit and time.monotonic() - hit[0] < 60:
        return hit[1]
    try:
        value = compute()
    except Exception:
        logging.getLogger(__name__).warning("Index PnF %s unavailable", name, exc_info=True)
        value = dict(UNAVAILABLE_GATE)
    _INDEX_PNF_CACHE[name] = (time.monotonic(), value)
    return value


def _index_pnf_gates(name: str, collector_snapshot: dict | None = None) -> dict:
    """LTF (entry 0.03% PnF on 1-minute closes) and HTF (0.25% PnF on completed daily closes) for one index.

    Uses the scanner's own settings and chart builders. For NIFTY/BANKNIFTY the LTF comes
    from the collector's live snapshot when it has one; Nifty 500 is not in the collector.
    """
    settings = get_pnf_index_settings()
    key = INDEX_PNF_KEYS[name]
    extra: dict = {}
    if collector_snapshot and collector_snapshot.get("status") == "ok":
        ltf = pnf_gate(collector_snapshot.get("pnf_column"), collector_snapshot.get("ltp"), collector_snapshot.get("pnf_ema"),
                       collector_snapshot.get("pnf_supertrend"), updated_at=collector_snapshot.get("analyzed_at"))
        # Carry through all the rich detail fields from the collector snapshot for the popup.
        extra = {
            "pnf_active_boxes": collector_snapshot.get("pnf_active_boxes"),
            "htf_column": collector_snapshot.get("htf_column"),
            "htf_match": collector_snapshot.get("htf_match"),
            "ema_gate": collector_snapshot.get("ema_gate"),
            "supertrend_gate": collector_snapshot.get("supertrend_gate"),
            "price_gate": collector_snapshot.get("price_gate"),
            "session_open": collector_snapshot.get("session_open"),
            "qualified": collector_snapshot.get("qualified"),
            "side": collector_snapshot.get("side"),
            "lot_size": collector_snapshot.get("lot_size"),
            "lots": collector_snapshot.get("lots"),
            "entry_price": collector_snapshot.get("entry_price"),
            "sl": collector_snapshot.get("sl"),
            "t1": collector_snapshot.get("t1"),
            "t2": collector_snapshot.get("t2"),
            "dtb_level": collector_snapshot.get("dtb_level"),
            "dbs_level": collector_snapshot.get("dbs_level"),
            "rsi_11_5m": collector_snapshot.get("rsi_11_5m"),
            "intraday_bars": collector_snapshot.get("intraday_bars"),
            "completed_daily_bars": collector_snapshot.get("completed_daily_bars"),
        }
    else:
        ltf = _cached(f"{name}:ltf", lambda: _gate_from_closes(_index_candles(key, "5minute", 28), build_pnf_index_entry_chart, settings))

    def htf_gate() -> dict:
        today = now_ist().date().isoformat()
        # Today's daily bar only counts once the configured HTF close time has passed.
        session_closed = now_ist().strftime("%H:%M") >= settings.htf_close_time
        daily = [c for c in _index_candles(key, "day", 420) if c["time"][:10] < today or session_closed]
        return _gate_from_closes(daily, build_pnf_index_htf_chart, settings)

    htf = _cached(f"{name}:htf", htf_gate)
    return {**ltf, **extra, "timeframe": f"PnF {settings.entry_box_pct:g}% × {settings.entry_reversal_boxes}",
            "htf": {**htf, "timeframe": f"PnF {settings.htf_box_pct:g}% × {settings.htf_reversal_boxes} · daily"}}


from app.services.snapshot_cache import Snapshot as _Snapshot


QUOTE_TTL_SECONDS = 30


_quote_details: dict[str, dict] = {}


_QUOTE_CACHE_MAX = 2000


_quote_cache: dict[str, tuple[float, float]] = {}


_quote_lock = threading.Lock()


WATCHLIST_PRICE_KEYS = ("weekly_close", "Price", "price", "last_price")


POSITION_PRICE_KEYS = ("last_price", "current_price", "cmp")


def _symbol(row: dict) -> str | None:
    value = row.get("symbol") or row.get("Symbol")
    return str(value).strip().upper() if value else None


_quote_pending: set[str] = set()


_quote_retry_after: dict[str, float] = {}


def _refresh_live_prices(wanted: list[str]) -> None:
    """Fetch quotes once per missing symbol without blocking a dashboard read."""
    try:
        client = UpstoxClient()
        if not client.is_authenticated():
            return
        keys = resolve_instruments(wanted, get_master_rows())
        by_key = {key: symbol for symbol, key in keys.items()}
        for start in range(0, len(by_key), 400):
            batch = list(by_key)[start:start + 400]
            payload = client.get_quote(",".join(batch)) or {}
            for node in (payload.get("data") or {}).values():
                symbol = by_key.get(str(node.get("instrument_token")))
                price = node.get("last_price")
                if symbol and isinstance(price, (int, float)) and price > 0:
                    with _quote_lock:
                        _quote_cache[symbol] = (time.monotonic(), float(price))
                        _quote_details[symbol] = {"previous_close": (node.get("ohlc") or {}).get("close"),
                                                  "last_trade_time": node.get("last_trade_time"),
                                                  "received_at": datetime.now(timezone.utc).isoformat()}
                        if len(_quote_cache) > _QUOTE_CACHE_MAX:
                            oldest = min(_quote_cache, key=lambda k: _quote_cache[k][0])
                            del _quote_cache[oldest]
                            _quote_details.pop(oldest, None)
    except Exception:
        logging.getLogger(__name__).warning("Live price fill failed for %d symbols", len(wanted), exc_info=True)
    finally:
        with _quote_lock:
            _quote_pending.difference_update(wanted)
            for symbol in wanted:
                _quote_retry_after[symbol] = time.monotonic() + 15


def _live_prices(symbols: set[str]) -> dict[str, float]:
    """Return known marks immediately and refresh expired marks in background.

    Their original timestamps remain intact so cached marks cannot masquerade
    as fresh execution prices. This helper is used by read-only API views.
    """
    now = time.monotonic()
    with _quote_lock:
        prices = {symbol: price for symbol, (_, price) in _quote_cache.items() if symbol in symbols}
        wanted = sorted(symbol for symbol in symbols
                        if symbol not in _quote_pending and now >= _quote_retry_after.get(symbol, 0)
                        and (symbol not in _quote_cache or now - _quote_cache[symbol][0] >= QUOTE_TTL_SECONDS))
        _quote_pending.update(wanted)
    if wanted:
        threading.Thread(target=_refresh_live_prices, args=(wanted,), name="dashboard-quotes", daemon=True).start()
    return prices


def _fill_missing_prices(payload: dict) -> dict:
    """Enrich every displayed group; quotes never mutate a persisted trade ledger."""
    from app.services.cash_payload import normalize_position
    from app.services.pnf_cash_performance import timestamp
    groups = [(payload.get(k) or [], WATCHLIST_PRICE_KEYS) for k in ("watchlist", "rows")]
    groups += [(payload.get(k) or [], POSITION_PRICE_KEYS) for k in ("holdings", "open_trades", "new_entries")]
    wanted = {_symbol(row) for rows, _ in groups for row in rows if _symbol(row)}
    prices = _live_prices(wanted) if wanted else {}
    checked = datetime.now(timezone.utc)
    for rows, _ in groups:
        for row in rows:
            symbol = _symbol(row)
            if symbol in prices:
                detail = _quote_details.get(symbol, {})
                try:
                    at = datetime.fromtimestamp(float(detail["last_trade_time"]) / 1000, tz=timezone.utc)
                except (KeyError, TypeError, ValueError, OverflowError, OSError):
                    at = None
                previous = timestamp(row.get("last_price_at"))
                # Keep receipt time when the broker omits trade time. A cached
                # response must not acquire a new timestamp on every page read.
                stamp = at or timestamp(detail.get("received_at")) or checked
                # A slow/cached response cannot roll a persisted mark backwards.
                if stamp <= checked and (previous is None or stamp >= previous):
                    row["last_price"] = prices[symbol]
                    row["previous_close"] = detail.get("previous_close") or row.get("previous_close")
                    row["price_stale"] = at is None or (checked - at).total_seconds() > 900
                    row["price_source"] = "broker quote" if row["price_stale"] else "live"
                    row["last_price_at"] = stamp.isoformat()
            if payload.get("cash_portfolio"):
                row.update(normalize_position(row))
            else:
                entry, last = row.get("entry_price"), row.get("last_price")
                if entry not in (None, "", 0) and last not in (None, "", 0):
                    row["unrealized_return_pct"] = round((float(last) / float(entry) - 1) * 100, 2)
    pending = sorted({_symbol(row) for rows, keys in groups for row in rows
                      if all(row.get(key) in (None, "", 0) for key in keys) and _symbol(row)})
    with _quote_lock:
        refreshing = sorted(wanted & _quote_pending)
    return {**payload, "price_pending": pending, "quote_refresh_pending": refreshing}


@app.get("/api/scanners/cash")
@_track_scanner_snapshot("cash")
def cash() -> dict:
    return _fill_missing_prices(_cash_payload(load_state(STATE_ROOT), "cash"))


@app.get("/api/scanners/cash-v2")
@_track_scanner_snapshot("cash-v2")
def cash_v2() -> dict:
    return _fill_missing_prices(_cash_payload(load_v2_state(STATE_ROOT / "cash_v2"), "cashv2"))


@app.get("/api/backtests/cash")
def cash_backtest(mode: str = "compounded") -> dict:
    from app.lite_saved_research import read
    return read('cash',locals().get('mode','compounded'))


@app.get("/api/backtests/cash-v2")
def cash_v2_backtest(mode: str = "compounded") -> dict:
    from app.lite_saved_research import read
    return read('cashv2',locals().get('mode','compounded'))


@app.get("/api/backtests/vcp")
def vcp_backtest(mode: str = "compounded") -> dict:
    from app.lite_saved_research import read
    return read('vcp',locals().get('mode','compounded'))


@app.get("/api/backtests/growth-momentum-15")
def growth_momentum_15_backtest(mode: str = "compounded") -> dict:
    from app.lite_saved_research import read
    return read('momentum15',locals().get('mode','compounded'))


def _index_instrument_key(symbol: str) -> str | None:
    """Indices (NIFTY, BANKNIFTY, ...) are not in the equity master; use the collector's index keys."""
    from app.services.fetcher import SYMBOL_TO_INSTRUMENT_KEY

    key = SYMBOL_TO_INSTRUMENT_KEY.get(symbol)
    return key if key and key.split("|")[0] in {"NSE_INDEX", "BSE_INDEX"} else None


@app.get("/api/charts/{symbol}")
@display_read
def chart(symbol: str, tf: str = "1D", instrument: str = "cash", overlays: str = "") -> dict:
    """OHLC candles plus pivot, swing and auto-trendline overlays for one stock or index.

    ``instrument=futures`` charts the current-month future instead of the cash/spot price
    (history then starts at that contract's listing).

    Charts deliberately load only after a user selects a stock; this keeps the
    scanner pages fast and reuses the same local candle cache as Streamlit.
    """
    clean_symbol = symbol.strip().upper()
    tf = tf if tf in TIMEFRAMES else "1D"
    instrument = "futures" if instrument == "futures" else "cash"
    empty = {"status": "unavailable", "symbol": clean_symbol, "tf": tf, "instrument": instrument, "candles": []}
    if not clean_symbol or len(clean_symbol) > 40:
        return empty
    try:
        contract = None
        if instrument == "futures":
            today_date = now_ist().date()
            # Current-month contract; after this month's expiry, the next listed one.
            contract = resolve_stock_future(clean_symbol, today_date) or resolve_stock_future(
                clean_symbol, today_date, after_expiry=today_date - timedelta(days=1))
            if not contract:
                return {**empty, "reason": f"No listed futures contract for {clean_symbol}."}
            instrument_key = contract["instrument_key"]
        else:
            instrument_key = _index_instrument_key(clean_symbol) or resolve_instruments([clean_symbol], get_master_rows()).get(clean_symbol)
        if not instrument_key:
            operations.error('chart:'+clean_symbol,'Instrument unavailable','Saved/reference catalogue could not resolve this symbol')
            return {**empty,'reason':'Instrument mapping is preparing. Retry the chart shortly.'}
        interval, days, bucket = TIMEFRAMES[tf]
        today = now_ist().date()
        payload = get_historical_candles_cached(
            chart_client(), instrument_key, interval, (today - timedelta(days=days)).isoformat(), today.isoformat(),
        )
        candles = candles_from_payload(((payload or {}).get("data") or {}).get("candles") or [])
        if bucket:
            candles = resample(candles, bucket)
        intraday = []
        if tf in {"1D", "1W", "1M"} and today.weekday() < 5 and not payload.get("_chart_history"):
            # Upstox publishes the day candle after the close; build today's bar from 30m data meanwhile.
            session = get_historical_candles_cached(chart_client(), instrument_key, "30minute", today.isoformat(), today.isoformat())
            intraday = [c for c in candles_from_payload(((session or {}).get("data") or {}).get("candles") or [])
                        if c["time"][:10] == today.isoformat()]
            candles = merge_session_bar(candles, intraday, tf)
        if not candles:
            return {**empty,"history":payload.get("_chart_history",{}),"reason":"Loading stored chart history…" if payload.get("_chart_history",{}).get("pending") else payload.get("_chart_warning") or 'Chart history is unavailable. Retry or check Admin → Upstox accounts.'}
        basis = None
        if tf == "1W":
            monthly = get_historical_candles_cached(chart_client(), instrument_key, "month",
                                                    (today - timedelta(days=days)).isoformat(), today.isoformat())
            basis = candles_from_payload(((monthly or {}).get("data") or {}).get("candles") or [])
            basis = merge_session_bar(basis, intraday, "1M") if basis else None
        extra = {}
        if overlays == "mtf":
            from app.services.mtf_chart_overlays import channel_overlays
            extra["mtf_channels"] = channel_overlays(candles, tf)
        return {"status": "ok", "symbol": clean_symbol, "tf": tf, "instrument": instrument,
                "instrument_key":instrument_key,
                "contract": contract["contract"] if contract else None, "candles": candles,
                "history": payload.get("_chart_history"), "warning": payload.get("_chart_warning"), **chart_overlays(candles, tf, basis), **extra}
    except Exception as exc:
        # A chart is optional. Do not make a selected row fail the dashboard if
        # a particular instrument has no cached or broker history yet.
        logging.getLogger(__name__).exception('Stored chart read unavailable for %s',clean_symbol)
        operations.error('chart:'+clean_symbol,type(exc).__name__,str(exc))
        return {**empty,'reason':'Chart loading is temporarily unavailable. Retry or check Admin → Upstox accounts.'}


@app.get("/api/charts/daily/{symbol}")
def daily_chart(symbol: str) -> dict:
    return chart(symbol, "1D")


@app.get("/api/scanners/futures-momentum")
@_track_scanner_snapshot("futures-momentum")
def futures_momentum() -> dict:
    return SNAPSHOTS["futures-momentum"].get()


@app.get("/api/scanners/monthly-option-buying")
@_track_scanner_snapshot("monthlyOptionBuying")
def monthly_option_buying() -> dict:
    from app.services.monthly_options_data import read_payload
    return read_payload("monthlyOptionBuying")


@app.get("/api/backtests/futures-momentum")
def futures_momentum_backtest() -> dict:
    from app.lite_saved_research import read
    return read('futuresMomentum',locals().get('mode','compounded'))


@app.get("/api/scanners/divergence")
@_track_scanner_snapshot("divergence", background=True)
def divergence_scanner() -> dict:
    from app.services.analysis_cache import chain_snapshot
    return chain_snapshot('divergence')


@app.get("/api/backtests/divergence")
def divergence_backtest(mode: str = "compounded") -> dict:
    return {
        "status": "not_run",
        "reason": "No standalone historical divergence backtest has been configured.",
        "modes": [],
        "mode": mode,
    }


@app.get("/api/scanners/vcp")
@_track_scanner_snapshot("vcp")
def vcp() -> dict:
    from app.services.pnf_cash_vcp import VCP_ROOT
    state = load_state(VCP_ROOT)
    portfolio = _cash_payload(state, "vcp")
    snapshot = state.get("scanner_snapshot") or {"status": "not_started", "rows": [], "reason": "Waiting for the cash portfolio worker"}
    occupied = {r["symbol"] for r in portfolio["holdings"] + portfolio["new_entries"]}
    rows = [dict(row) for row in snapshot.get("rows", []) if row.get("Symbol") not in occupied]
    return _fill_missing_prices({**portfolio, **snapshot, "rows": rows, "watchlist": rows,
                                 "refresh": vcp_refresh_status()})


def _saved_strategy(scanner):
    from app.services.strategy_read_models import saved_payload
    return saved_payload(scanner)


SNAPSHOTS = {'futures-momentum': _Snapshot('futures-momentum',lambda:fno_monthly_momentum_payload(refresh=False),max_age=30,nonblocking=True,restore=lambda:_saved_strategy('futuresMomentum'))}


@app.get("/api/scanners/growth-momentum-15")
@_track_scanner_snapshot("growth-momentum-15")
def growth_momentum_15() -> dict:
    state = load_state(STATE_ROOT / "growth_momentum")
    portfolio = _cash_payload(state, "momentum15")
    snapshot = state.get("scanner_snapshot")
    if not snapshot:
        reports = state.get("generated_reports") or {}
        report = reports[max(reports)] if reports else {}
        selected = set(report.get("selected_symbols") or [])
        rows = [dict(row, score=round(float(row.get("score") or 0) * 100, 2)) for row in report.get("stocks", []) if row.get("symbol") in selected]
        snapshot = {"status": "ok" if rows else "not_started", "rows": rows, "through": report.get("session_date") or report.get("date")}
    rows = [dict(row) for row in snapshot.get("rows", [])]
    return _fill_missing_prices({**portfolio, **snapshot, "rows": rows, "watchlist": rows,
                                 "portfolio_report_date": portfolio["report_date"], "initial_capital": 1500000})


@app.get("/api/index-detail/{symbol}")
@display_read
def index_detail(symbol: str) -> dict:
    """Shared index-card and Screeners analysis; no trade execution side effects."""
    sym = symbol.upper()
    if sym not in ("NIFTY", "BANKNIFTY", "SENSEX"):
        return {"status": "not_found"}
    chain_cache = get_runtime_state("chain_results_cache", default={}) or {}
    from app.services.index_display_snapshots import select as display_index_chain,usable as usable_index_observation
    result,captured_at,last_captured=display_index_chain(sym,chain_cache)
    ov = result.get("chain_overview") or {}
    if not ov:
        try:
            from app.services.index_display_recovery import read as recover_index_display
            result=recover_index_display(sym)
            ov=result.get('chain_overview') or {}
            if ov:captured_at=result.get('captured_at');last_captured=True
        except Exception:
            logging.getLogger(__name__).warning('Stored index display recovery unavailable for %s',sym,exc_info=True)
    try:
        from app.services.index_gann_reference import read as read_gann_reference
        gann_reference=read_gann_reference(sym)
    except Exception:
        gann_reference={'status':'unavailable','reason':'Stored Gann references are unavailable.'}
    if not ov:
        failed=next((row for row in chain_cache.get('results',[]) if str(row.get('symbol') or '').upper()==sym),{})
        issue=' The latest collector attempt returned no option-chain rows.' if failed.get('status')=='no_rows' else ' The latest collector attempt failed; check the collector in Admin → System Health.' if failed.get('status') in {'error','rate_limited'} else ''
        return {"status": "not_started", "gann":gann_reference,"reason": f"No captured chain data for {sym} is stored yet.{issue} The existing collector will populate this view."}

    tech = ov.get("technicals") or {}
    fs = ov.get("futures_snapshot") or {}
    from app.services.index_details import index_futures_values
    futures_values = index_futures_values(fs)
    div = ov.get("divergence_report") or {}
    div_entries = div.get("entries") or []
    support_levels = ov.get("support_levels") or []
    resistance_levels = ov.get("resistance_levels") or []
    nearest_sup = ov.get("nearest_support") or {}
    nearest_res = ov.get("nearest_resistance") or {}
    mtf = ov.get("mtf_entry") or {}
    # Sensex is an analysis choice only. Reuse the PnF builders without adding
    # it to either index strategy's tradable universe or paper ledger.
    sensex_pnf = None
    if sym == "SENSEX":
        try:
            sensex_pnf = _index_pnf_gates("sensex", ov.get("pnf_index_scanner") or None)
        except Exception:
            logging.getLogger(__name__).exception("Sensex analysis PnF unavailable")
            sensex_pnf = dict(UNAVAILABLE_GATE)

    def _n(v):
        from math import isfinite
        try:
            number=float(v)
            return round(number,2) if not isinstance(v,bool) and isfinite(number) else None
        except (TypeError,ValueError):return None

    return {
        "status": "ok",
        "symbol": sym,
        "updated_at": captured_at,
        "chain_updated_at": result.get('chain_observed_at') if result.get('recovered') else (captured_at if usable_index_observation({key:ov.get(key) for key in ('spot_price','pcr','total_call_oi','total_put_oi')}) else None),
        "technicals_updated_at": ov.get('technicals_observed_at') or (captured_at if usable_index_observation({'technicals':tech}) else None),
        "recovered": bool(result.get('recovered')),
        "last_captured": last_captured,
        "gann":gann_reference,
        **({"pnf": sensex_pnf} if sensex_pnf is not None else {}),
        "chain": {
            "spot_price": _n(ov.get("spot_price")),
            **futures_values,
            "expiry": ov.get("expiry"),
            "total_call_oi": ov.get("total_call_oi"),
            "total_put_oi": ov.get("total_put_oi"),
            "total_call_oi_change": ov.get("total_call_oi_change"),
            "total_put_oi_change": ov.get("total_put_oi_change"),
            "pcr": _n(ov.get("pcr")),
            "pcr_bias": ov.get("pcr_bias"),
            "market_bias": ov.get("market_bias"),
            "pressure_score": _n(ov.get("pressure_score")),
            "oi_narrative": ov.get("oi_narrative"),
            "top_put_strike": (ov.get("top_put_strike") or {}).get("strike_price"),
            "top_call_strike": (ov.get("top_call_strike") or {}).get("strike_price"),
            "nearest_support": nearest_sup.get("strike_price"),
            "nearest_resistance": nearest_res.get("strike_price"),
            "support_levels": [s.get("strike_price") for s in support_levels[:5] if s.get("strike_price")],
            "resistance_levels": [r.get("strike_price") for r in resistance_levels[:5] if r.get("strike_price")],
        },
        "technicals": {
            "status": tech.get('status'),
            "timeframe": tech.get("timeframe"),
            "current_price": _n(tech.get("current_price")),
            "vwap": _n(tech.get("vwap")),
            "ema_9": _n(tech.get("ema_9")),
            "ema_21": _n(tech.get("ema_21")),
            "ema_50": _n(tech.get("ema_50")),
            "ema_100": _n(tech.get("ema_100")),
            "ema_200": _n(tech.get("ema_200")),
            "rsi_14": _n(tech.get("rsi_14")),
            "adx_14": _n(tech.get("adx_14")),
            "rsi_breakout": tech.get("rsi_breakout"),
            "adx_breakout": tech.get("adx_breakout"),
            "trend_score": _n(tech.get("trend_score")),
            "trend_label": tech.get("trend_label"),
            "momentum_pct": _n(tech.get("momentum_pct")),
            "momentum_label": tech.get("momentum_label"),
            "ema_crossovers": tech.get("ema_crossovers") or [],
            "rsi_crossovers": tech.get("rsi_crossovers") or [],
            "reasons": tech.get("reasons") or [],
        },
        "divergence": [
            {
                "timeframe": e.get("timeframe"),
                "price_trend": e.get("price_trend"),
                "chain_bias": e.get("chain_bias"),
                "divergence_label": e.get("divergence_label"),
                "volume_confirmation": e.get("volume_confirmation"),
            }
            for e in div_entries if e.get("status") == "ok"
        ],
        "oi_buildup": {
            "support": [
                {"strike": s.get("strike_price"), "put_oi": s.get("put_oi"), "oi_change": s.get("put_oi_change")}
                for s in support_levels[:5] if s.get("strike_price")
            ],
            "resistance": [
                {"strike": r.get("strike_price"), "call_oi": r.get("call_oi"), "oi_change": r.get("call_oi_change")}
                for r in resistance_levels[:5] if r.get("strike_price")
            ],
        },
        "confidence": {
            "signal": mtf.get("entry_trigger"),
            "quality": mtf.get("entry_quality"),
            "confidence": mtf.get("confidence"),
            "reasons": mtf.get("reasons") or [],
        },
    }


DASHBOARD_DIST = ROOT / "react-dashboard" / "dist"


@app.get("/api/scanners/weekly-leadership-option-buying")
def weekly_leadership_option_buying():
    from app.services.weekly_leadership_options import payload
    return payload("weeklyOptionBuying")


@app.get("/api/scanners/weekly-leadership-option-buying/export")
def weekly_leadership_option_buying_export():
    from app.services.weekly_leadership_options import export
    return export("weeklyOptionBuying")


@app.post("/api/scanners/weekly-leadership-option-buying/manual-exit")
def weekly_leadership_option_buying_manual_exit(payload:dict,request:Request):
    from app.services.weekly_leadership_options import request_manual_exit
    try:return request_manual_exit(str(payload.get('trade_id','')),str(request.state.user.get('username') or request.state.user['id']))
    except ValueError as exc:raise HTTPException(404,str(exc))


@app.get("/api/scanners/nifty-ema-otm")
def nifty_ema_otm_snapshot():
    from app.services.nifty_ema_option_service import read_payload
    return read_payload()


@app.get("/api/scanners/nifty-ema-otm/chart")
@display_read
def nifty_ema_otm_chart(trade_id: str | None = None, tf: str = "5m", instrument: str = "futures"):
    from app.services.nifty_ema_chart import read_chart
    from fastapi import HTTPException
    try:
        return read_chart(trade_id=trade_id, tf=tf, instrument=instrument)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.get('/api/admin/nifty-ema-otm/closed-exit/{trade_id}')
def nifty_ema_closed_exit_detail(trade_id:str,request:Request):
    if not request.state.user.get('is_admin'):raise HTTPException(403,'Admin access required for exit corrections')
    from app.services.nifty_ema_option_service import read_closed_exit
    try:return read_closed_exit(trade_id)
    except LookupError as exc:raise HTTPException(404,str(exc))
    except ValueError as exc:raise HTTPException(400,str(exc))


@app.post('/api/admin/nifty-ema-otm/closed-exit')
@app.post('/api/scanners/nifty-ema-otm/closed-exit')
def nifty_ema_closed_exit(payload:dict,request:Request):
    if not request.state.user.get('is_admin'):raise HTTPException(403,'Admin access required for exit corrections')
    from app.services.nifty_ema_option_service import correct_closed_exit
    from app.services.accounting_write import AccountingBusy
    try:
        return correct_closed_exit(str(payload.get('trade_id','')),payload.get('price'),payload.get('exit_time'),
            actor=request.state.user.get('username') or request.state.user['id'],note=payload.get('note'),expected_version=payload.get('expected_version'),request_id=payload.get('request_id'))
    except AccountingBusy as exc:raise HTTPException(503,str(exc),headers={'Retry-After':'2'})
    except LookupError as exc:raise HTTPException(404,str(exc))
    except (ValueError,TypeError) as exc:raise HTTPException(400,str(exc))
    except RuntimeError as exc:raise HTTPException(409,str(exc))


def _option_book_routes(scanner, slug):
    # The permission target is captured in a closure, never accepted as a query
    # parameter. A positional sub-book cannot be used to read another strategy.
    def snapshot(book: str | None = None):
        from app.services.option_buying_books.service import read_payload
        try:return read_payload(scanner,book)
        except ValueError as exc:raise HTTPException(status_code=400,detail=str(exc))
    def export(book: str | None = None, format: str = 'csv'):
        from app.services.option_buying_books.service import ledger_rows,csv_text
        from fastapi.responses import Response
        try:content=csv_text(ledger_rows(scanner,book))
        except ValueError as exc:raise HTTPException(status_code=400,detail=str(exc))
        if format=='json':return {'csv':content}
        return Response(content,media_type='text/csv',headers={'Content-Disposition':f'attachment; filename="{slug}_paper_ledger.csv"'})
    def signal(key: str):
        from app.services.option_buying_books.service import detail
        row=detail(scanner,key)
        if not row:raise HTTPException(status_code=404,detail='Saved signal or trade not found in this strategy')
        return row
    @display_read
    def chart(symbol: str, tf: str = '5m', identity: str = '', book: str | None = None,preview_side: str = '',instrument: str = 'futures'):
        from app.services.option_buying_books.charts import chart as read_chart
        try:return read_chart(scanner,symbol.upper(),tf,identity,book,preview_side,instrument)
        except ValueError as exc:raise HTTPException(status_code=400,detail=str(exc))
        except LookupError as exc:raise HTTPException(status_code=404,detail=str(exc))
    for suffix,fn in [('',snapshot),('/export',export),('/signals/{key}',signal),('/charts/{symbol}',chart)]:
        app.add_api_route(f'/api/scanners/{slug}'+suffix,fn,methods=['GET'],name=slug+'_'+fn.__name__)


from app.lite_access import install
install(app)
from app.terminal_api import router as terminal_router
from app.relative_strength_api import router as rs_router
from app.lite_accounts.api import router as accounts_router
app.include_router(terminal_router)
app.include_router(rs_router)
app.include_router(accounts_router)
from app.services.weekly_momentum.api import register as register_weekly
from app.services.leader_daily.api import register as register_leader
from app.services.option_buying_books.price_action_api import register as register_price_action
from app.services.paper_execution_api import register as register_paper
register_weekly(app)
register_leader(app)
register_price_action(app)
register_paper(app)
for scanner,slug in [('priceActionOptions','price-action-options'),('niftySupertrend','nifty-supertrend')]:
    _option_book_routes(scanner,slug)


from app.market_data_api import router as market_data_settings_router
app.include_router(market_data_settings_router)

from app.lite_telegram_api import router as lite_telegram_router
app.include_router(lite_telegram_router)

from app.research_trade_alerts_api import router as research_trade_alerts_router
app.include_router(research_trade_alerts_router)

@app.get("/{path:path}", include_in_schema=False)
def dashboard(path: str):
    from fastapi import HTTPException
    from fastapi.responses import FileResponse

    if path.startswith("api/"):
        raise HTTPException(status_code=404)
    target = (DASHBOARD_DIST / path).resolve()
    if path and target.is_file() and DASHBOARD_DIST.resolve() in target.parents:
        return FileResponse(target)
    index = DASHBOARD_DIST / "index.html"
    if not index.is_file():
        raise HTTPException(status_code=503, detail="Dashboard not built; run: npm --prefix react-dashboard run build")
    # Single-page app: every other path renders the dashboard.
    return FileResponse(index, headers={"Cache-Control": "no-cache"})
