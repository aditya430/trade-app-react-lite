"""Read-only Flag & Pole screening over saved, completed daily cash candles."""

import math
import time
from datetime import datetime, timedelta
from datetime import time as day_time

from sqlalchemy import select, text

from app.db import SessionLocal
from app.models import AppRuntimeState, StrategyReadModel

from .cash_analysis_calendar import build as build_calendar
from .market_data_store import IST

RULES = dict(
    pole_sessions=20,
    minimum_pole_pct=25,
    minimum_peak_age=4,
    maximum_peak_age=20,
    maximum_pullback_pct=12,
    minimum_rs=60,
)
MIN_FLAG_BARS = RULES["pole_sessions"] + RULES["minimum_peak_age"] + 1
FLAG_WINDOW = RULES["pole_sessions"] + RULES["maximum_peak_age"] + 1
SCAN_WINDOW = FLAG_WINDOW + 1  # One extra completed session confirms a breakout.
_SOURCE = None
_NEXT = 0


def pattern(rows, rating):
    """Newest local high must follow a 25% pole and retain its whole flag range.

    The pole starts at the lowest low in the 20 sessions strictly before the
    high. A later equal/higher high resets peak age. Pullback uses the lowest
    subsequent low, so a deep dip followed by a recovery cannot qualify.
    """
    if (
        isinstance(rating, bool)
        or not isinstance(rating, (int, float))
        or not math.isfinite(rating)
        or not 60 <= rating <= 99
    ):
        return None
    if len(rows) < MIN_FLAG_BARS:
        return None
    if len({r.get("date") for r in rows}) != len(rows) or any(
        rows[i]["date"] >= rows[i + 1]["date"] for i in range(len(rows) - 1)
    ):
        return None
    for row in rows:
        values = [row.get(k) for k in ("high", "low", "close")]
        if any(
            isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or v <= 0 for v in values
        ):
            return None
        if not row["low"] <= row["close"] <= row["high"]:
            return None
    pole_sessions = RULES["pole_sessions"]
    for age in range(4, min(20, len(rows) - pole_sessions - 1) + 1):
        at = len(rows) - 1 - age
        window = rows[at - pole_sessions :]
        # Most recent occurrence of the high defines age; no fresh breakout
        # or lower local bounce beneath an earlier window high is labelled flag.
        peak = max(range(len(window)), key=lambda i: (window[i]["high"], i))
        if peak != pole_sessions:
            continue
        high = rows[at]["high"]
        pole = rows[at - pole_sessions : at]
        flag = rows[at + 1 :]
        low = min(r["low"] for r in pole)
        flag_low = min(r["low"] for r in flag)
        gain = (high / low - 1) * 100
        pullback = (high - flag_low) / high * 100
        if gain + 1e-9 < 25 or pullback > 12 + 1e-9:
            continue
        start = next(r["date"] for r in reversed(pole) if r["low"] == low)
        return {
            "Pole gain %": gain,
            "Pullback %": pullback,
            "Peak age": age,
            "Pole low": low,
            "Flag high": high,
            "Flag low": flag_low,
            "High date": rows[at]["date"],
            "Pole start": start,
            "Data through": rows[-1]["date"],
        }
    return None


def screen(rows, rating):
    """Keep forming candidates and the first confirmed daily flag breakout.

    Previous-session price-pattern checks use the current saved RS >= 60 gate;
    this does not claim a historical RS value or introduce an execution signal.
    """
    found = pattern(rows[-FLAG_WINDOW:], rating)
    if found:
        return {**found, "Flag status": "Forming flag", "Breakout date": None, "Flag as of": rows[-1]["date"]}
    if len(rows) < MIN_FLAG_BARS + 1:
        return None
    previous = pattern(rows[-SCAN_WINDOW:-1], rating)
    last = rows[-1]
    if previous is None or any(
        isinstance(last.get(key), bool)
        or not isinstance(last.get(key), (int, float))
        or not math.isfinite(last[key])
        or last[key] <= 0
        for key in ("high", "low", "close")
    ):
        return None
    if (
        not last["low"] <= last["close"] <= last["high"]
        or last["date"] <= rows[-2]["date"]
        or last["close"] <= previous["Flag high"]
    ):
        return None
    return {
        **previous,
        "Flag status": "Flag breakout",
        "Flag as of": rows[-2]["date"],
        "Breakout date": last["date"],
        "Breakout close": last["close"],
        "Above flag %": (last["close"] / previous["Flag high"] - 1) * 100,
        "Peak age": previous["Peak age"] + 1,
        "Data through": last["date"],
    }


def prepare(now=None):
    """One bounded preparation lane, at most once per five minutes/input change.

    No broker client, new worker, candle download, trading state or raw-history
    copy. A batch contains at most 100 symbols × 42 existing bars.
    """
    global _SOURCE, _NEXT
    from .cash_daily_history import LIVE_HISTORY
    from .market_hours import saved_exchange_holidays
    from .screener_terminal import passive_instruments, rs_record
    from .terminal_universes import constituents

    now = now or datetime.now(IST)
    calendar = build_calendar(saved_exchange_holidays())
    cutoff = calendar.completed(now)
    try:
        history_version = LIVE_HISTORY.stat().st_mtime_ns
    except OSError:
        history_version = None
    with SessionLocal() as db:
        ref = rs_record(db)
        if ref is None:
            return False
        signature = (str(cutoff), ref.key, str(ref.updated_at), history_version, tuple(RULES.items()))
        if signature == _SOURCE and time.monotonic() < _NEXT:
            return False
        snapshot = db.scalar(select(AppRuntimeState.payload).where(AppRuntimeState.key == ref.key)) or {}
        previous = db.execute(
            select(
                StrategyReadModel.watchlist_rows, StrategyReadModel.metadata_json, StrategyReadModel.source_at
            ).where(StrategyReadModel.strategy_id == "flagPole")
        ).first()
    ratings = snapshot.get("ratings") or {}
    if not ratings:
        return False
    _NEXT = time.monotonic() + 300
    # Missing history also needs a backoff. A changed RS/history input still
    # invalidates this signature immediately; otherwise retry in five minutes.
    _SOURCE = signature
    symbols, _ = constituents("nifty500")
    cash, _, _ = passive_instruments()
    eligible = {
        symbol
        for symbol in symbols
        if isinstance(ratings.get(symbol), (int, float))
        and not isinstance(ratings.get(symbol), bool)
        and 60 <= ratings[symbol] <= 99
    }
    wanted = {symbol: cash[symbol]["instrument_key"] for symbol in eligible if symbol in cash}
    end = datetime.combine(cutoff + timedelta(days=1), day_time.min, IST)
    first = end - timedelta(days=150)
    matches = []
    prepared = 0
    pending = {symbol: "cash instrument mapping missing" for symbol in eligible if symbol not in cash}
    previous_rows = previous.watchlist_rows if previous and (previous.metadata_json or {}).get("rules") == RULES else []
    for row in previous_rows:
        symbol = row.get("symbol")
        if symbol in symbols and (
            not isinstance(ratings.get(symbol), (int, float))
            or isinstance(ratings.get(symbol), bool)
            or not 1 <= ratings[symbol] <= 99
        ):
            pending[symbol] = "RS rating missing"
    sessions = [str(day) for day in calendar.sessions(first.date(), cutoff + timedelta(days=1))]
    items = list(wanted.items())
    for offset in range(0, len(items), 100):
        batch = items[offset : offset + 100]
        by_key = {key: symbol for symbol, key in batch}
        with SessionLocal() as db:
            rows = db.execute(
                text("""SELECT k.key,c.bar_time,c.high,c.low,c.close
                FROM unnest(CAST(:keys AS text[])) k(key)
                CROSS JOIN LATERAL (SELECT DISTINCT ON ((bar_time AT TIME ZONE 'Asia/Kolkata')::date)
                    bar_time,high,low,close FROM queryable_candles
                    WHERE instrument_key=k.key AND interval='day' AND bar_time>=:first AND bar_time<:last
                      AND (bar_time AT TIME ZONE 'Asia/Kolkata')::date=ANY(CAST(:sessions AS date[]))
                    ORDER BY (bar_time AT TIME ZONE 'Asia/Kolkata')::date DESC,
                        observed_at DESC,received_at DESC,source_event_id DESC
                    LIMIT :limit) c ORDER BY k.key,c.bar_time"""),
                {"keys": list(by_key), "first": first, "last": end, "sessions": sessions, "limit": SCAN_WINDOW},
            ).all()
        grouped = {}
        for row in rows:
            stamp = row.bar_time.replace(tzinfo=IST) if row.bar_time.tzinfo is None else row.bar_time.astimezone(IST)
            grouped.setdefault(row.key, []).append(
                {
                    "date": stamp.date().isoformat(),
                    "high": float(row.high),
                    "low": float(row.low),
                    "close": float(row.close),
                }
            )
        for key, symbol in by_key.items():
            bars = grouped.get(key, [])
            if not bars or bars[-1]["date"] != cutoff.isoformat():
                pending[symbol] = "latest completed daily candle missing"
                continue
            if len(bars) < MIN_FLAG_BARS or [bar["date"] for bar in bars] != sessions[-len(bars) :]:
                pending[symbol] = "daily history incomplete"
                continue
            if any(
                not math.isfinite(bar[field]) or bar[field] <= 0 for bar in bars for field in ("high", "low", "close")
            ) or any(not bar["low"] <= bar["close"] <= bar["high"] for bar in bars):
                pending[symbol] = "daily OHLC invalid"
                continue
            prepared += 1
            found = screen(bars, ratings[symbol])
            if found:
                matches.append(
                    {
                        "symbol": symbol,
                        "price": bars[-1]["close"],
                        "rs_rating": ratings[symbol],
                        "signal_at": found["High date"],
                        "setup_id": symbol + ":" + found["High date"],
                        **found,
                    }
                )
    # An absent/failed data source must not erase a previous prepared list.
    if wanted and not prepared and not previous:
        return False
    matches.sort(key=lambda r: (-r["rs_rating"], r["Pullback %"], r["symbol"]))
    from .strategy_read_models import publish

    rs_current = snapshot.get("as_of") == str(cutoff)
    complete = not pending and rs_current
    retained = not complete and bool(previous_rows)
    diagnostics = {
        "as_of": str(cutoff),
        "rs_as_of": snapshot.get("as_of"),
        "complete": complete,
        "retained_previous": retained,
        "evaluated": prepared,
        "eligible": len(eligible),
        "current_candidates": len(matches),
        "pending_count": len(pending),
        "pending": dict(sorted(pending.items())[:5]),
    }
    publish(
        "flagPole",
        {
            "status": "ok" if complete else "partial",
            "watchlist": previous_rows if retained else matches,
            "source_at": previous.source_at.isoformat() if retained else now.isoformat(),
            "updated_at": now.isoformat(),
            "as_of": (previous.metadata_json or {}).get("as_of") if retained else str(cutoff),
            "rs_as_of": snapshot.get("as_of"),
            "rules": RULES,
            "symbols_prepared": prepared,
            "screener_diagnostics": diagnostics,
        },
    )
    _SOURCE = signature
    return True
