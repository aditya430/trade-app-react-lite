"""Read-only Flag & Pole screening over saved, completed daily cash candles."""

import math
import time
from datetime import datetime, timedelta
from datetime import time as day_time

from sqlalchemy import select, text

from app.db import SessionLocal
from app.models import AppRuntimeState

from .market_data_store import IST

RULES = dict(
    pole_sessions=40,
    minimum_pole_pct=25,
    minimum_peak_age=4,
    maximum_peak_age=20,
    maximum_pullback_pct=12,
    minimum_rs=60,
)
_SOURCE = None
_NEXT = 0


def pattern(rows, rating):
    """Newest local high must follow a 25% pole and retain its whole flag range.

    The pole starts at the lowest low in the 40 sessions strictly before the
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
    if len(rows) < 45:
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
    for age in range(4, min(20, len(rows) - 41) + 1):
        at = len(rows) - 1 - age
        window = rows[at - 40 :]
        # Most recent occurrence of the high defines age; no fresh breakout
        # or lower local bounce beneath an earlier window high is labelled flag.
        peak = max(range(len(window)), key=lambda i: (window[i]["high"], i))
        if peak != 40:
            continue
        high = rows[at]["high"]
        pole = rows[at - 40 : at]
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


def prepare(now=None):
    """One bounded preparation lane, at most once per five minutes/input change.

    No broker client, new worker, candle download, trading state or raw-history
    copy. A batch contains at most 100 symbols × 61 existing bars.
    """
    global _SOURCE, _NEXT
    from .cash_daily_history import LIVE_HISTORY
    from .market_hours import saved_exchange_holidays
    from .screener_terminal import passive_instruments, rs_record
    from .terminal_research import completed_session
    from .terminal_universes import constituents

    now = now or datetime.now(IST)
    cutoff = completed_session(now.astimezone(IST), saved_exchange_holidays())
    try:
        history_version = LIVE_HISTORY.stat().st_mtime_ns
    except OSError:
        history_version = None
    with SessionLocal() as db:
        ref = rs_record(db)
        if ref is None:
            return False
        signature = (str(cutoff), ref.key, str(ref.updated_at), history_version)
        if signature == _SOURCE and time.monotonic() < _NEXT:
            return False
        snapshot = db.scalar(select(AppRuntimeState.payload).where(AppRuntimeState.key == ref.key)) or {}
    ratings = snapshot.get("ratings") or {}
    if not ratings:
        return False
    _NEXT = time.monotonic() + 300
    # Missing history also needs a backoff. A changed RS/history input still
    # invalidates this signature immediately; otherwise retry in five minutes.
    _SOURCE = signature
    symbols, _ = constituents("nifty500")
    cash, _, _ = passive_instruments()
    wanted = {
        symbol: cash[symbol]["instrument_key"]
        for symbol in symbols
        if symbol in cash
        and isinstance(ratings.get(symbol), (int, float))
        and not isinstance(ratings.get(symbol), bool)
        and 60 <= ratings[symbol] <= 99
    }
    end = datetime.combine(cutoff + timedelta(days=1), day_time.min, IST)
    first = end - timedelta(days=150)
    matches = []
    prepared = 0
    items = list(wanted.items())
    for offset in range(0, len(items), 100):
        batch = items[offset : offset + 100]
        by_key = {key: symbol for symbol, key in batch}
        with SessionLocal() as db:
            rows = db.execute(
                text("""SELECT k.key,c.bar_time,c.high,c.low,c.close
                FROM unnest(CAST(:keys AS text[])) k(key)
                CROSS JOIN LATERAL (SELECT bar_time,high,low,close FROM queryable_candles
                    WHERE instrument_key=k.key AND interval='day' AND bar_time>=:first AND bar_time<:last
                    ORDER BY bar_time DESC LIMIT 61) c ORDER BY k.key,c.bar_time"""),
                {"keys": list(by_key), "first": first, "last": end},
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
        for key, bars in grouped.items():
            if not bars or bars[-1]["date"] != cutoff.isoformat():
                continue
            prepared += 1
            symbol = by_key[key]
            found = pattern(bars, ratings[symbol])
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
    if wanted and not prepared:
        return False
    matches.sort(key=lambda r: (-r["rs_rating"], r["Pullback %"], r["symbol"]))
    from .strategy_read_models import publish

    publish(
        "flagPole",
        {
            "status": "ok",
            "watchlist": matches,
            "source_at": now.isoformat(),
            "updated_at": now.isoformat(),
            "as_of": str(cutoff),
            "rs_as_of": snapshot.get("as_of"),
            "rules": RULES,
            "symbols_prepared": prepared,
        },
    )
    _SOURCE = signature
    return True
