"""Daily VCP scan for the Nifty Total Market universe.

This is a candidate scanner, not an order generator. It requires price above
₹100 and uses only completed OHLCV bars available through the latest date.

History rows may be ``[date, close]`` (legacy cache) or
``[date, open, high, low, close, volume]``/mapping-shaped OHLCV rows.  Volume
is used when present for relative-volume confirmation; legacy close-only rows
remain eligible but are explicitly marked as awaiting volume confirmation.
"""
from __future__ import annotations

from app.services.paper_execution import paper_cycle
import gzip
import json
import math
import logging
import threading
import time
from pathlib import Path
from functools import lru_cache
from datetime import date, datetime, timedelta, timezone
from app.services.cash_daily_history import completed_day
from app.services.market_hours import now_ist
from concurrent.futures import ThreadPoolExecutor, as_completed

from app.services.pnf_cash_store import ROOT as CASH_ROOT, change_state, load_state

VCP_ROOT = CASH_ROOT / "vcp"
VCP_INITIAL_CAPITAL = 2_000_000.0
VCP_POSITION_BUDGET = 100_000.0
VCP_MAX_POSITIONS = 20
VCP_RVOL_MIN = 1.5

ROOT = Path(__file__).resolve().parents[2]
HISTORY = ROOT / ".pnf_cash" / "cash-optimization-history-through-2026.json.gz"
OHLCV_HISTORY = ROOT / ".pnf_cash" / "cash-ohlcv-history-through-2026.json.gz"
VCP_REFRESH_INTERVAL_SECONDS = 30 * 60
_refresh_lock = threading.Lock()
_refresh_in_progress = False
_last_refresh_attempt = 0.0
_last_refresh_result = {"status": "not_started", "updated_at": None, "through": None}


def _ema(values, period):
    if not values:
        return None
    alpha = 2 / (period + 1)
    value = float(values[0])
    for item in values[1:]:
        value = alpha * float(item) + (1 - alpha) * value
    return value


def _atr_pct(rows, period=14):
    if len(rows) < period + 1:
        return None
    true_ranges = []
    for i in range(1, len(rows)):
        previous = _close(rows[i - 1])
        high = _high(rows[i])
        low = _low(rows[i])
        true_ranges.append(max(high - low, abs(high - previous), abs(low - previous)))
    atr = sum(true_ranges[:period]) / period
    for value in true_ranges[period:]:
        atr = (atr * (period - 1) + value) / period
    close = _close(rows[-1])
    return atr / close * 100 if close > 0 else None


def _range_pct(rows):
    if not rows:
        return None
    high = max(_high(row) for row in rows)
    low = min(_low(row) for row in rows)
    close = _close(rows[-1])
    return (high - low) / close * 100 if close > 0 else None


def _close(row):
    return float(row.get("close") if isinstance(row, dict) else (row[4] if len(row) >= 5 else row[1]))


def _high(row):
    return float(row.get("high") if isinstance(row, dict) else (row[2] if len(row) >= 5 else row[1]))


def _low(row):
    return float(row.get("low") if isinstance(row, dict) else (row[3] if len(row) >= 5 else row[1]))


def _volume(row):
    value = row.get("volume") if isinstance(row, dict) else (row[5] if len(row) >= 6 else None)
    try:
        return float(value) if value is not None and float(value) > 0 else None
    except (TypeError, ValueError):
        return None


def _weekly_closes(rows):
    """Build week-ending closes from daily rows without inventing OHLC data."""
    buckets = {}
    for row in rows:
        date_value = _date(row)
        # ISO week is stable for the date strings used by the cache.
        try:
            parsed = date.fromisoformat(str(date_value))
            key = parsed.isocalendar()[:2]
        except (IndexError, TypeError, ValueError):
            continue
        buckets.setdefault(key, _close(row))
        buckets[key] = _close(row)
    return list(buckets.values())


def _date(row):
    return str(row.get("date") or row.get("ts") if isinstance(row, dict) else row[0])


def _candle_date(value):
    """Normalize Upstox candle timestamps to the date format used by VCP."""
    if isinstance(value, (int, float)):
        try:
            return datetime.fromtimestamp(float(value) / 1000, timezone.utc).date().isoformat()
        except (OverflowError, OSError, ValueError):
            return None
    text = str(value or "").strip()
    if not text:
        return None
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).date().isoformat()
    except ValueError:
        return text[:10] if len(text) >= 10 else None


def _normalise_ohlcv_candles(candles):
    """Convert broker candles into stable [date, O, H, L, C, volume] rows."""
    result = []
    for candle in candles or []:
        if isinstance(candle, dict):
            when = candle.get("date") or candle.get("timestamp") or candle.get("ts")
            values = [candle.get(k) for k in ("open", "high", "low", "close", "volume")]
        elif isinstance(candle, (list, tuple)) and len(candle) >= 5:
            when, *values = candle[:6]
            values = values + [None] * (5 - len(values))
        else:
            continue
        day = _candle_date(when)
        if not day:
            continue
        try:
            open_, high, low, close = (float(values[i]) for i in range(4))
        except (TypeError, ValueError, IndexError):
            continue
        volume = values[4] if len(values) > 4 else None
        try:
            volume = float(volume) if volume is not None else None
        except (TypeError, ValueError):
            volume = None
        result.append([day, open_, high, low, close, volume])
    result.sort(key=lambda row: row[0])
    return result


def _refresh_vcp_ohlcv_history():
    """Refresh the VCP daily OHLCV universe from the configured broker.

    The legacy cash cache contains closes only, which can never satisfy the
    VCP relative-volume trigger. This refresh is deliberately separate from
    the scanner: failed broker calls leave the last good cache intact and do
    not turn a volume-pending setup into a trade.
    """
    global _last_refresh_result
    try:
        from app.services.upstox_client import UpstoxClient
        from app.services.candle_cache import get_historical_candles_cached
        from app.services.instrument_master import get_master_rows
        from app.services.pnf_cash_breadth import resolve_instruments

        if not HISTORY.exists():
            return {"status": "history_unavailable", "updated_at": None, "through": None}
        with gzip.open(HISTORY, "rt", encoding="utf-8") as handle:
            source = json.load(handle)
        symbols = sorted((source.get("histories") or {}).keys())
        client = UpstoxClient()
        if not client.is_authenticated():
            return {"status": "broker_not_authenticated", "updated_at": None, "through": source.get("through")}
        resolved = resolve_instruments(symbols, get_master_rows())
        if not resolved:
            return {"status": "instrument_master_unavailable", "updated_at": None, "through": source.get("through")}
        today = completed_day(now_ist())
        from_date = today - timedelta(days=460)
        fetched = {}

        def fetch(item):
            symbol, instrument_key = item
            payload = get_historical_candles_cached(client, instrument_key, "day", from_date.isoformat(), today.isoformat())
            rows = _normalise_ohlcv_candles(((payload or {}).get("data") or {}).get("candles") or [])
            return symbol, [r for r in rows if r[0] <= today.isoformat()]

        with ThreadPoolExecutor(max_workers=8, thread_name_prefix="vcp-ohlcv") as pool:
            jobs = [pool.submit(fetch, item) for item in resolved.items()]
            for job in as_completed(jobs):
                try:
                    symbol, rows = job.result()
                    if len(rows) >= 220:
                        fetched[symbol] = rows
                except Exception:
                    continue
        if not fetched:
            return {"status": "volume_refresh_empty", "updated_at": None, "through": source.get("through")}

        # Keep symbols that could not be refreshed as legacy rows. They remain
        # visible as volume-pending candidates rather than disappearing.
        previous = load_vcp_history()
        for symbol, rows in (source.get("histories") or {}).items():
            fetched.setdefault(symbol, (previous.get("histories") or {}).get(symbol) or rows)
        through_values = [rows[-1][0] for rows in fetched.values() if rows]
        through = max(through_values) if through_values else source.get("through")
        temporary = OHLCV_HISTORY.with_suffix(OHLCV_HISTORY.suffix + ".tmp")
        OHLCV_HISTORY.parent.mkdir(parents=True, exist_ok=True)
        with gzip.open(temporary, "wt", encoding="utf-8") as handle:
            json.dump({"through": through, "histories": fetched}, handle, separators=(",", ":"))
        temporary.replace(OHLCV_HISTORY)
        _scan_vcp_cached.cache_clear()
        return {"status": "ok", "updated_at": datetime.now(timezone.utc).isoformat(), "through": through, "symbols": len(fetched), "volume_symbols": len(resolved)}
    except Exception as exc:
        return {"status": "refresh_failed", "error": str(exc), "updated_at": None, "through": None}


def refresh_vcp_ohlcv_history_async(force=False):
    """Start one guarded refresh; return current refresh diagnostics immediately."""
    global _refresh_in_progress, _last_refresh_attempt, _last_refresh_result
    now = time.monotonic()
    with _refresh_lock:
        if _refresh_in_progress or (not force and now - _last_refresh_attempt < VCP_REFRESH_INTERVAL_SECONDS):
            return {**_last_refresh_result, "refreshing": _refresh_in_progress}
        _refresh_in_progress = True
        _last_refresh_attempt = now

    def run():
        global _refresh_in_progress, _last_refresh_result
        try:
            _last_refresh_result = _refresh_vcp_ohlcv_history()
        finally:
            with _refresh_lock:
                _refresh_in_progress = False

    threading.Thread(target=run, name="vcp-ohlcv-refresh", daemon=True).start()
    return {**_last_refresh_result, "refreshing": True}


def vcp_refresh_status():
    with _refresh_lock:
        return {**_last_refresh_result, "refreshing": _refresh_in_progress}


def _scan_symbol(symbol, rows, *, rvol_min=None):
    # Read the current admin override at call time, not at module import.
    rvol_min = VCP_RVOL_MIN if rvol_min is None else rvol_min
    if len(rows) < 220:
        return None
    close = _close(rows[-1])
    if close <= 100:
        return None
    closes = [_close(row) for row in rows]
    ranges = [_range_pct(rows[-n:]) for n in (5, 10, 20)]
    if any(value is None for value in ranges):
        return None
    contraction = ranges[0] <= ranges[1] * 1.05 and ranges[1] <= ranges[2] * 1.05
    atr = _atr_pct(rows)
    if atr is None:
        return None
    # Volatility bucket inferred from the reference screenshots. This keeps
    # the assignment deterministic and avoids per-symbol backtest overfit.
    if atr <= 2.0:
        dma_period = 25
    elif atr <= 4.0:
        dma_period = 50
    else:
        dma_period = 100
    dma_value = sum(closes[-dma_period:]) / dma_period if len(closes) >= dma_period else None
    ema20, ema50, ema200 = (_ema(closes, n) for n in (20, 50, 200))
    trend = close > ema20 > ema50 > ema200
    daily_sma50 = sum(closes[-50:]) / 50
    weekly = _weekly_closes(rows)
    weekly_ema13 = _ema(weekly, 13) if len(weekly) >= 13 else None
    weekly_ema26 = _ema(weekly, 26) if len(weekly) >= 26 else None
    weekly_sma50 = sum(weekly[-50:]) / 50 if len(weekly) >= 50 else None
    weekly_sma40 = sum(weekly[-40:]) / 40 if len(weekly) >= 40 else None
    weekly_sma40_prev = sum(weekly[-45:-5]) / 40 if len(weekly) >= 45 else None
    weekly_trend = bool(
        weekly_ema13 is not None and weekly_ema26 is not None and weekly_sma50 is not None
        and weekly_ema13 > weekly_ema26 > weekly_sma50
    )
    weekly_slope = bool(weekly_sma40 is not None and weekly_sma40_prev is not None and weekly_sma40 > weekly_sma40_prev)
    daily_above_sma50 = close >= daily_sma50
    range_50w = weekly[-50:] if len(weekly) >= 50 else weekly
    range_low = min(range_50w) if range_50w else close
    range_high = max(range_50w) if range_50w else close
    range_position = (close - range_low) / (range_high - range_low) if range_high > range_low else 0.5
    upper_50w = range_position >= 0.75
    pivot = max(_close(row) for row in rows[-21:-1])
    volumes = [_volume(row) for row in rows]
    prior_volumes = [v for v in volumes[-21:-1] if v is not None]
    current_volume = volumes[-1]
    rvol = current_volume / (sum(prior_volumes) / len(prior_volumes)) if current_volume and prior_volumes else None
    distance = (pivot - close) / close * 100
    breakout = bool(rvol is not None and rvol >= rvol_min and close >= pivot)
    near_pivot = -0.5 <= distance <= 3.0
    if not contraction or not trend or not near_pivot or not weekly_trend or not weekly_slope or not daily_above_sma50 or not upper_50w:
        # Keep only near candidates that can be reviewed; hide unrelated names.
        return None
    score = 0
    score += 35 if contraction else 0
    score += 20 if trend else 0
    score += 15 if weekly_trend and weekly_slope else 0
    score += 10 if daily_above_sma50 and upper_50w else 0
    score += 20 if breakout else (10 if rvol is None else 4)
    score += 15 if atr is not None and atr < 4 else 5
    if breakout:
        status = "Breakout confirmed"
    elif rvol is None:
        status = "Volume pending"
    elif rvol < rvol_min:
        status = "Volume below trigger"
    else:
        status = "Pivot not broken"
    return {
        "Symbol": symbol,
        "Price": round(close, 2),
        "VCP score": score,
        "Status": status,
        "Pivot": round(pivot, 2),
        "Distance to pivot %": round(distance, 2),
        "RVOL": round(rvol, 2) if rvol is not None else None,
        "ATR %": round(atr, 2) if atr is not None else None,
        "5d range %": round(ranges[0], 2),
        "10d range %": round(ranges[1], 2),
        "20d range %": round(ranges[2], 2),
        "EMA trend": "20 > 50 > 200",
        "Weekly trend": "13 > 26 > 50" if weekly_trend else "—",
        "Weekly SMA-40 rising": "Yes" if weekly_slope else "No",
        "50-week range position %": round(range_position * 100, 1),
        "Entry reference": round(pivot * 1.001, 2),
        "Set": str(dma_period),
        "dma_period": dma_period,
        "fresh_breakout": len(closes) >= 22 and closes[-2] < max(closes[-22:-2]),
        "setup_id": f"{symbol}:{_date(max(rows[-21:-1], key=_close))}:{pivot:.8f}",
        "DMA value": round(dma_value, 2) if dma_value is not None else None,
        "DMA exit rule": f"Close below {dma_period}-day DMA",
        "Volume": round(current_volume, 0) if current_volume is not None else None,
        "Data through": _date(rows[-1]),
    }


@lru_cache(maxsize=4)
def _scan_vcp_cached(path_string: str, modified_ns: int, rvol_min: float):
    return _scan_vcp_uncached(Path(path_string))


def _scan_vcp_uncached(path: Path):
    # Prefer the volume-enabled cache when the collector has produced it.
    if path == HISTORY and OHLCV_HISTORY.exists():
        path = OHLCV_HISTORY
    if not path.exists():
        return {"rows": [], "status": "History cache unavailable", "through": None}
    try:
        with gzip.open(path, "rt", encoding="utf-8") as handle:
            payload = json.load(handle)
    except (OSError, ValueError, TypeError):
        return {"rows": [], "status": "History cache could not be read", "through": None}
    cutoff = completed_day(now_ist()).isoformat()
    rows = [_scan_symbol(symbol, [b for b in bars if _date(b)[:10] <= cutoff]) for symbol, bars in (payload.get("histories") or {}).items()]
    rows = sorted((row for row in rows if row), key=lambda row: (-row["VCP score"], row["Distance to pivot %"], row["Symbol"]))
    confirmed = [row for row in rows if row.get("Status") == "Breakout confirmed"]
    volume_pending = sum(1 for row in rows if row.get("RVOL") is None)
    return {
        "rows": rows,
        "new_entries": confirmed,
        "status": "ok",
        "through": payload.get("through") or (rows[0]["Data through"] if rows else None),
        "universe": len(payload.get("histories") or {}),
        "candidate_count": len(rows),
        "confirmed_count": len(confirmed),
        "volume_pending_count": volume_pending,
        "volume_available": bool(rows) and volume_pending < len(rows),
        "refresh": vcp_refresh_status(),
    }


def scan_vcp(path: Path = HISTORY):
    """Scan once per cache-file version so Streamlit reruns stay responsive."""
    if path == HISTORY and OHLCV_HISTORY.exists():
        path = OHLCV_HISTORY
    try:
        modified_ns = path.stat().st_mtime_ns
    except OSError:
        modified_ns = 0
    return _scan_vcp_cached(str(path), modified_ns, VCP_RVOL_MIN)


def load_vcp_history():
    path = OHLCV_HISTORY if OHLCV_HISTORY.exists() else HISTORY
    try:
        with gzip.open(path, "rt", encoding="utf-8") as stream:
            return json.load(stream)
    except (OSError, ValueError):
        return {}


def sync_vcp_portfolio(rows, live_prices=None, *, now=None, histories=None, quotes=None, session_date=None):
    """Evaluate completed-bar signals, then fill at actual timestamped session quotes."""
    from app.services.pnf_cash_performance import exit_record, mark_prices
    now = now or now_ist()
    cutoff = completed_day(now).isoformat()
    histories = histories if histories is not None else load_vcp_history().get("histories", {})
    quotes = quotes or {}
    opened, closed, blocked = [], [], []
    bars_by_symbol = {symbol: [b for b in bars if _date(b)[:10] <= cutoff] for symbol, bars in histories.items()}
    actual_through = max((_date(b[-1])[:10] for b in bars_by_symbol.values() if b), default="")
    session_date = session_date or actual_through
    fresh = bool(session_date) and 0 <= (date.fromisoformat(cutoff) - date.fromisoformat(session_date)).days <= 4

    def mutate(state):
        portfolio = state.setdefault("portfolio", {})
        holdings = portfolio.setdefault("holdings", {})
        ledger = portfolio.setdefault("closed_trades", [])
        processed = set(portfolio.get("processed_signals", []))
        exited = set()
        for symbol, holding in list(holdings.items()):
            bars = bars_by_symbol.get(symbol, [])
            if not fresh or not bars or _date(bars[-1])[:10] != session_date:
                continue
            if not holding.get("entry_price"):
                if holding.get("signal_date", session_date) < session_date:
                    ledger.append(exit_record(symbol, holdings.pop(symbol), signal_at=now.isoformat(), reason="VCP entry signal expired"))
                continue
            try:
                period = int(holding.get("dma_period"))
            except (TypeError, ValueError):
                holding["exit_data_error"] = "Assigned DMA period unavailable; manual review required"
                continue
            if period not in (25, 50, 100) or len(bars) < period:
                continue
            dma = sum(_close(b) for b in bars[-period:]) / period
            holding.update(assigned_dma=dma, dma_as_of=session_date)
            if session_date < str(holding.get("entry_at") or "")[:10] or holding.get("exit_checked_for") == session_date:
                continue
            holding["exit_checked_for"] = session_date
            if _close(bars[-1]) < dma:
                record = exit_record(symbol, holdings.pop(symbol), signal_at=now.isoformat(), reason=f"Daily close below {period}-day DMA")
                record["exit_signal_session"] = session_date
                ledger.append(record)
                closed.append(record)
                exited.add(symbol)
        for row in rows:
            if row.get("Status") != "Breakout confirmed" or not row.get("fresh_breakout"):
                continue
            symbol = str(row.get("Symbol") or "").upper()
            day = str(row.get("Data through") or "")[:10]
            key = row.get("setup_id") or f"{symbol}:{day}"
            if not fresh or day != session_date or key in processed or f"{symbol}:{day}" in processed or symbol in holdings:
                continue
            # A skipped trigger cannot fill later merely because capacity frees up.
            processed.add(key)
            occupied = len(holdings) + sum(bool(t.get("entry_price")) and not t.get("exit_price") for t in ledger)
            if symbol in exited or any(t.get("symbol") == symbol and not t.get("exit_price") and t.get("entry_price") for t in ledger) or occupied >= VCP_MAX_POSITIONS:
                blocked.append({"symbol": symbol, "signal_date": day, "reason": "Capacity occupied or exit pending; wait for a fresh breakout"})
                continue
            holdings[symbol] = {"symbol": symbol, "entry_signal_at": now.isoformat(), "signal_date": day,
                                "entry_price": None, "entry_at": None, "side": "LONG", "status": "Pending entry quote",
                                "entry_reason": "Daily VCP breakout with RVOL confirmation", "setup_id": key,
                                "entry_pivot": row.get("Pivot"), "dma_period": row.get("dma_period") or str(row.get("Set", "")).split("/")[0],
                                "dma_exit_rule": row.get("DMA exit rule"), "allocation_budget": VCP_POSITION_BUDGET}
        fill_quotes = dict(quotes)
        for symbol, holding in holdings.items():
            if not holding.get("entry_price") and symbol in fill_quotes:
                if not fresh or holding.get("signal_date") != session_date:
                    fill_quotes.pop(symbol)
                    holding["quote_status"] = "Waiting for a fresh completed-session signal"
                    continue
                price = float(fill_quotes[symbol].get("price") or 0)
                pivot = float(holding.get("entry_pivot") or 0)
                if not pivot or not pivot <= price <= pivot / .995:
                    fill_quotes.pop(symbol)
                    holding["quote_status"] = "Price outside the qualified pivot range"
        prior_filled = {s for s, h in holdings.items() if h.get("entry_price")}
        mark_prices(portfolio, fill_quotes, now=now, initial_capital=VCP_INITIAL_CAPITAL,
                    position_budget=VCP_POSITION_BUDGET, max_positions=VCP_MAX_POSITIONS)
        for symbol, holding in holdings.items():
            if holding.get("entry_price"):
                holding["status"] = "Open"
                if symbol not in prior_filled:
                    opened.append(dict(holding))
            if holding.get("entry_price") and holding.get("last_price") and holding.get("quantity"):
                holding["pnl_inr"] = round((holding["last_price"] - holding["entry_price"]) * holding["quantity"], 2)
        portfolio.update(processed_signals=sorted(processed), blocked_entries=(portfolio.get("blocked_entries", []) + blocked)[-200:], updated_at=now.isoformat())
        state.update(version="vcp-daily-close-ledger-v2", scanner_snapshot={"rows": rows, "through": actual_through,
                     "expected_session": session_date, "status": "ok" if fresh and actual_through == session_date else "stale",
                     "updated_at": now.isoformat()})
    state = change_state(mutate, root=VCP_ROOT)
    return {"state": state, "portfolio": state.get("portfolio", {}), "opened": opened, "closed": closed, "blocked": blocked}


@paper_cycle('vcp')
def run_vcp_cycle(*, now=None, session_date=None):
    from app.services.pnf_cash_performance import fetch_quotes
    from app.services.market_hours import is_market_hours
    now = now or now_ist()
    refresh_vcp_ohlcv_history_async()
    payload = load_vcp_history()
    histories = payload.get("histories", {})
    cutoff = completed_day(now).isoformat()
    rows = [r for symbol, bars in histories.items() if (r := _scan_symbol(symbol, [b for b in bars if _date(b)[:10] <= cutoff]))]
    rows.sort(key=lambda r: (-r["VCP score"], r["Symbol"]))
    portfolio = load_state(VCP_ROOT).get("portfolio", {})
    symbols = {r["Symbol"] for r in rows} | set(portfolio.get("holdings", {}))
    symbols |= {t["symbol"] for t in portfolio.get("closed_trades", []) if t.get("entry_price") and not t.get("exit_price")}
    try:
        quotes = fetch_quotes(sorted(symbols), now=now) if symbols and is_market_hours(now) else {}
    except Exception:
        logging.getLogger(__name__).warning("VCP quotes unavailable; completed-bar review continues", exc_info=True)
        quotes = {}
    now=now_ist()
    return sync_vcp_portfolio(rows, now=now, histories=histories, quotes=quotes, session_date=session_date)
