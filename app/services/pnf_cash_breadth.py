"""Read-only daily EMA-50 breadth across exactly the imported cash universe."""
from __future__ import annotations

import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from app.services.pnf_cash_weekly import _number

IST = ZoneInfo("Asia/Kolkata")


def daily_closes(candles: list, cutoff: date) -> list[tuple[date, float]]:
    values = {}
    for candle in candles:
        try:
            stamp = datetime.fromisoformat(str(candle[0]))
            day = stamp.replace(tzinfo=IST).date() if stamp.tzinfo is None else stamp.astimezone(IST).date()
            close = _number(candle[4])
        except (ValueError, TypeError, IndexError):
            continue
        if day <= cutoff and close is not None and close > 0:
            if day in values and values[day] != close:
                raise ValueError("Conflicting daily candles")
            values[day] = close
    return sorted(values.items())


def ema_observation(candles: list, session: date) -> dict:
    closes = daily_closes(candles, session)
    if len(closes) < 50:
        return {"valid": False, "reason": "Fewer than 50 daily closes"}
    if closes[-1][0] != session:
        return {"valid": False, "reason": "Missing weekly closing session"}
    ema = sum(close for _, close in closes[:50]) / 50
    for _, close in closes[50:]:
        ema += (2 / 51) * (close - ema)
    return {"valid": True, "close": closes[-1][1], "ema50": ema,
            "session_date": session.isoformat(), "bars": len(closes),
            "above_ema50": closes[-1][1] > ema}


def resolve_instruments(symbols: list[str], master: list[dict]) -> dict[str, str]:
    """Exact or unambiguous punctuation-normalized trading-symbol matches only."""
    exact, normalized = {}, {}
    def normalize(symbol):
        return re.sub(r"[^A-Z0-9]", "", symbol.upper())
    for row in master:
        if row.get("segment") != "NSE_EQ" or row.get("instrument_type") not in {"EQ", "BE"}:
            continue
        name, key = str(row.get("trading_symbol") or "").upper(), row.get("instrument_key")
        if name and key:
            exact.setdefault(name, set()).add(key)
            normalized.setdefault(normalize(name), set()).add(key)
    result = {}
    for symbol in symbols:
        matches = exact.get(symbol) or normalized.get(normalize(symbol), set())
        if len(matches) == 1:
            result[symbol] = next(iter(matches))
    return result


def with_quote_session(client, instrument_key: str, candles: list, cutoff: date) -> list:
    """Add the completed cutoff session from the quote when the daily candle lags.

    Upstox can publish index daily candles hours after stock candles. The quote's
    last trade time identifies the session, so only a completed cutoff day is added.
    """
    try:
        if any(str(c[0])[:10] >= cutoff.isoformat() for c in candles):
            return candles
        if datetime.now(IST) < datetime.combine(cutoff, datetime.min.time(), IST) + timedelta(hours=15, minutes=30):
            return candles
        quote = next(iter((client.get_market_quotes([instrument_key]).get("data") or {}).values()), {})
        traded = datetime.fromtimestamp(int(quote.get("last_trade_time")) / 1000, IST).date()
        ohlc, close = quote.get("ohlc") or {}, _number(quote.get("last_price"))
        if traded != cutoff or close is None or close <= 0:
            return candles
        return [*candles, [f"{cutoff.isoformat()}T00:00:00+05:30", ohlc.get("open") or close,
                           ohlc.get("high") or close, ohlc.get("low") or close, close, 0, 0]]
    except Exception:
        return candles


INDEX_KEY = "NSE_INDEX|NIFTY TOTAL MKT"


def fetch_index_observation(report_date: str, session_date: str, *, client=None, include_history=False, index_key=INDEX_KEY) -> dict:
    """Fetch the explicitly selected index; never substitute a constituent or proxy."""
    from app.services.upstox_client import UpstoxClient

    client = client or UpstoxClient()
    cutoff = date.fromisoformat(report_date)
    try:
        payload = client.get_historical_candles(
            index_key, "day", (cutoff - timedelta(days=730 if include_history else 365)).isoformat(), (cutoff + timedelta(days=1)).isoformat())
        candles = with_quote_session(client, index_key, payload.get("data", {}).get("candles", []),
                                     date.fromisoformat(session_date))
        observation = ema_observation(candles, date.fromisoformat(session_date))
        if include_history:
            observation["daily_closes"] = [[d.isoformat(), c] for d, c in daily_closes(candles, date.fromisoformat(session_date))]
    except Exception:
        observation = {"valid": False, "reason": "Index daily history unavailable"}
    return {**observation, "instrument_key": index_key, "name": "Nifty 500" if index_key=='NSE_INDEX|Nifty 500' else "Nifty Total Market"}


def fetch_breadth(report: dict, *, progress=None, include_history: bool = False, budget: str | None = None, index_key=INDEX_KEY) -> dict:
    """Fetch completed daily history, throttled and independent of the F&O scan."""
    from app.services.instrument_master import get_master_rows
    from app.services.upstox_client import UpstoxClient

    cutoff = date.fromisoformat(report["date"])
    current = datetime.now(IST)
    if cutoff > current.date() or (cutoff == current.date() and current.strftime("%H:%M") < "15:30"):
        raise ValueError("Calculate weekly breadth only after the report date has completed.")
    start = (cutoff - timedelta(days=730 if include_history else 365)).isoformat()
    # Upstox can omit the end date's candle; later closes are dropped by daily_closes.
    end = (cutoff + timedelta(days=1)).isoformat()
    client = UpstoxClient()
    client.budget_family = budget
    if not client.is_authenticated():
        raise ValueError("Upstox login is required for daily price history.")
    # Benchmark is used only to identify the last exchange session, not for the gate.
    benchmark = client.get_historical_candles("NSE_INDEX|Nifty 50", "day", start, end)
    benchmark_closes = daily_closes(with_quote_session(
        client, "NSE_INDEX|Nifty 50", benchmark.get("data", {}).get("candles", []), cutoff), cutoff)
    if not benchmark_closes or (cutoff - benchmark_closes[-1][0]).days > 4:
        raise ValueError("Could not establish the completed exchange session for this report.")
    session = benchmark_closes[-1][0]
    symbols = [row["symbol"] for row in report["stocks"]]
    keys = resolve_instruments(symbols, get_master_rows())
    rows = {s: {"valid": False, "reason": "No unambiguous NSE equity instrument"}
            for s in symbols if s not in keys}
    rate_lock = threading.Lock()
    next_request = [0.0]

    def fetch_one(symbol):
        with rate_lock:
            delay = max(0.0, next_request[0] - time.monotonic())
            if delay:
                time.sleep(delay)
            next_request[0] = time.monotonic() + 0.25
        try:
            payload = client.get_historical_candles(keys[symbol], "day", start, end)
            candles = payload.get("data", {}).get("candles", [])
            ema_candles = [c for c in candles if str(c[0])[:10] >= (cutoff - timedelta(days=365)).isoformat()]
            observation = ema_observation(ema_candles, session)
            if include_history:
                observation["daily_closes"] = [[day.isoformat(), close] for day, close in daily_closes(candles, session)]
            return observation
        except Exception:
            # Never persist exception text that might contain credentials or URLs.
            return {"valid": False, "reason": "Daily history request failed"}

    with ThreadPoolExecutor(max_workers=4) as pool:
        pending = {pool.submit(fetch_one, symbol): symbol for symbol in keys}
        for future in as_completed(pending):
            rows[pending[future]] = future.result()
            if progress:
                progress(len(rows), len(symbols))
    return {"report_date": report["date"], "session_date": session.isoformat(),
            "calculated_at": datetime.now(IST).isoformat(), "rows": rows,
            "index": fetch_index_observation(report["date"], session.isoformat(), client=client, include_history=include_history,index_key=index_key),
            "method": "daily EMA50; initial 50-close SMA seed; 365 calendar days of history"}
