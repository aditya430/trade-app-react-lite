"""Completed-session cash history shared by cash strategies and analysis."""
from __future__ import annotations

import fcntl
import gzip
import json
import threading
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from app.services.pnf_cash_store import ROOT

IST = ZoneInfo("Asia/Kolkata")
LIVE_HISTORY = ROOT / "live-daily-history.json.gz"
_REFRESH_LOCK = threading.Lock()
_REFRESH_STATE: dict = {}
HISTORY_REFRESH_RETRY_SECONDS = 60


def completed_day(now: datetime) -> date:
    local = now.astimezone(IST)
    day = local.date()
    if local.strftime("%H:%M") < "15:30":
        day -= timedelta(days=1)
    while day.weekday() >= 5:
        day -= timedelta(days=1)
    return day


def completed_exchange_session(now: datetime, *, allow_network: bool = True) -> date:
    from app.services.market_hours import is_trading_day

    day = completed_day(now)
    if not allow_network:
        from app.services.market_hours import saved_exchange_holidays
        holidays = saved_exchange_holidays()
    for _ in range(15):
        if (is_trading_day(day) if allow_network else day.weekday()<5 and day.isoformat() not in holidays):
            return day
        day -= timedelta(days=1)
    raise ValueError("A completed exchange session could not be determined")


def request_daily_history_refresh(*, now=None, allow_outside_hours=False) -> dict:
    """Queue a price-history refresh only; never run strategy/position jobs here."""
    now = now or datetime.now(IST)
    local = now.astimezone(IST)
    from app.services.market_hours import is_trading_day

    with _REFRESH_LOCK:
        if _REFRESH_STATE.get("status") == "refreshing":
            return {key: value for key, value in _REFRESH_STATE.items() if key != "attempt_at"}
    if not allow_outside_hours and (not "09:15" <= local.strftime("%H:%M") <= "15:45" or not is_trading_day(local.date())):
        return {"status": "waiting_market_hours", "message": "Latest daily history will refresh during 09:15–15:45 IST on a trading day."}
    expected = completed_exchange_session(now).isoformat()
    with _REFRESH_LOCK:
        if _REFRESH_STATE.get("status") == "refreshing" or (
            _REFRESH_STATE.get("session") == expected
            and time.monotonic() - _REFRESH_STATE.get("attempt_at", 0) < HISTORY_REFRESH_RETRY_SECONDS
        ):
            return {key: value for key, value in _REFRESH_STATE.items() if key != "attempt_at"}
        _REFRESH_STATE.update(status="refreshing", session=expected, attempt_at=time.monotonic(),
                              message=f"Fetching completed stock candles through {expected}.")

    def work():
        try:
            payload = refresh_daily_history(now=now)
            histories = payload.get("histories") or {}
            current = (payload.get("through") == expected and bool(histories)
                       and sum(bool(rows) and str(rows[-1][0])[:10] == expected for rows in histories.values()) / len(histories) >= .95)
            result = {"status": "complete" if current else "waiting", "message": (
                f"Completed stock candles updated through {expected}." if current
                else "Another daily-history refresh is running; waiting for its completed candles.")}
        except Exception as exc:
            # Do not expose raw provider errors, request URLs or tokens.
            login = isinstance(exc, ValueError) and "Upstox login is required" in str(exc)
            result = {"status": "login_required" if login else "retrying", "message": (
                "Connect Upstox on this installation to fetch the latest completed stock candles." if login
                else "Latest completed stock candles are not available yet; retrying during collection hours.")}
        with _REFRESH_LOCK:
            _REFRESH_STATE.update(result)

    threading.Thread(target=work, daemon=True, name="rs-daily-history-refresh").start()
    return {"status": "refreshing", "session": expected, "message": f"Fetching completed stock candles through {expected}."}


def load_daily_history(path: Path = LIVE_HISTORY) -> dict:
    try:
        with gzip.open(path, "rt", encoding="utf-8") as stream:
            return json.load(stream)
    except (OSError, ValueError):
        return {}


def refresh_daily_history(*, now=None, fetcher=None, root=ROOT) -> dict:
    from app.services.pnf_cash_store import load_state
    from app.services.pnf_cash_breadth import fetch_breadth
    now = now or datetime.now(IST)
    cutoff = completed_day(now)
    expected = completed_exchange_session(now)
    path = root / LIVE_HISTORY.name
    root.mkdir(parents=True, exist_ok=True)
    with (root / "daily-history.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return load_daily_history(path)
        saved = load_daily_history(path)
        symbols = sorted(set(load_state(root).get("auto_config", {}).get("symbols") or []))
        if not symbols:
            raise ValueError("Cash universe is not configured")
        saved_histories = saved.get("histories") or {}
        fresh_count = sum(len(rows) >= 253 and str(rows[-1][0])[:10] == expected.isoformat()
                          for symbol in symbols if (rows := saved_histories.get(symbol)))
        if (saved.get("requested_date") == cutoff.isoformat() and saved.get("through") == expected.isoformat()
                and set(saved_histories) == set(symbols) and fresh_count / len(symbols) >= .95):
            return saved
        report = {"date": cutoff.isoformat(), "stocks": [{"symbol": s} for s in symbols]}
        if fetcher:
            market = fetcher(report, include_history=True)
        else:
            from app.services.broker_request_control import DAILY_CLOSE
            market = fetch_breadth(report, include_history=True, budget=DAILY_CLOSE)
        session = market.get("session_date")
        if session != expected.isoformat():
            raise ValueError(f"Waiting for the completed exchange candle for {expected.isoformat()}")
        histories = {s: (market.get("rows", {}).get(s, {}).get("daily_closes") or []) for s in symbols}
        valid = sum(len(bars) >= 253 and str(bars[-1][0])[:10] == session for bars in histories.values())
        if valid / len(symbols) < .95:
            raise ValueError("Less than 95% fresh cash history; previous snapshot preserved")
        payload = {"requested_date": cutoff.isoformat(), "through": session, "histories": histories,
                   "index_history": (market.get("index") or {}).get("daily_closes") or [],
                   "updated_at": now.isoformat()}
        temporary = path.with_suffix(".tmp")
        with gzip.open(temporary, "wt", encoding="utf-8") as stream:
            json.dump(payload, stream, allow_nan=False)
        temporary.replace(path)
        return payload


def asof_market(payload: dict, cutoff: date) -> dict:
    from app.services.pnf_cash_growth_momentum import _ema
    index = [r for r in payload.get("index_history", []) if str(r[0])[:10] <= cutoff.isoformat()]
    dates = [str(r[0])[:10] for bars in payload.get("histories", {}).values() for r in bars if str(r[0])[:10] <= cutoff.isoformat()]
    session = str(index[-1][0])[:10] if index else max(dates, default="")
    rows = {}
    for symbol, history in payload.get("histories", {}).items():
        bars = [r for r in history if str(r[0])[:10] <= session]
        closes = [float(r[1]) for r in bars]
        valid = len(bars) >= 50 and str(bars[-1][0])[:10] == session
        rows[symbol] = {"valid": valid, "session_date": str(bars[-1][0])[:10] if bars else None,
                        "daily_closes": bars, "close": closes[-1] if closes else None,
                        "ema50": _ema(closes, 50) if len(closes) >= 50 else None}
    return {"session_date": session, "report_date": cutoff.isoformat(), "rows": rows, "index": {"daily_closes": index}}


def publish_monthly_watchlists(payload: dict, *, root=ROOT) -> None:
    from app.services.pnf_cash_store import change_state
    from app.services.pnf_cash_growth_momentum import build_growth_momentum_ranking
    cutoff = date.fromisoformat(payload["through"])
    symbols = sorted(payload["histories"])
    for folder, report in (
        ("growth_momentum", build_growth_momentum_ranking(symbols, payload["histories"], cutoff)),
    ):
        selected = set(report["selected_symbols"])
        rows = [dict(r) for r in report["stocks"] if r["symbol"] in selected]
        for row in rows:
            row["last_price"] = row.get("price")
            row["score"] = round(float(row.get("score") or 0) * 100, 2)
            row["data_through"] = row.get("price_date")
        snapshot = {"status": "ok", "rows": rows, "through": payload["through"], "updated_at": payload["updated_at"],
                    "market_gate": report.get("market_gate"), "requested_date": payload["requested_date"]}
        change_state(lambda state, snap=snapshot: state.update(scanner_snapshot=snap), root / folder)
