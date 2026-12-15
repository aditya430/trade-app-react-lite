"""Daily EMA proximity/support bounces from bounded saved cash candles only."""

import hashlib
import json
import math
from collections import Counter
from datetime import datetime, time, timedelta

from sqlalchemy import select, text

from app.db import SessionLocal
from app.models import AppRuntimeState, StrategyReadModel

from .cash_analysis_calendar import build
from .market_data_store import IST

IDENTITY = "emaScanner"
PERIODS = (10, 20, 50)
MAX_BARS = 251
RULE_VERSION = "ema-support-v2-below-reclaim"
TOLERANCE = 1.0


def bullish_bounce(previous_close, previous_ema, low, close, current_ema):
    # With a provisional daily EMA, price at the session low is below its
    # contemporaneous EMA iff that low is below the prior completed EMA.
    # Comparing only to the later, rising EMA can invent a cross from above.
    return (
        previous_close > previous_ema
        and low < previous_ema
        and abs(low / current_ema - 1) * 100 <= TOLERANCE + 1e-9
        and close > current_ema
        and close > previous_close
    )


def signal_fields(stamp):
    at = datetime.fromisoformat(stamp)
    if at.tzinfo is None:
        at = at.replace(tzinfo=IST)
    return {
        "Signal time": stamp if len(stamp) == 10 else at.astimezone(IST).isoformat(),
        "signal_order": int(at.timestamp()),
        "ema_rules_version": RULE_VERSION,
    }


def state_label(period, close, value, near, bounce):
    if bounce:
        return f"EMA {period} Bounce"
    side = "At" if math.isclose(close, value, rel_tol=1e-12) else "Below" if close < value else "Above"
    return f"{side} EMA {period}" + (" (near)" if near else "")


def ema(values, period):
    """Conventional SMA seed then alpha=2/(period+1), matching chart studies."""
    result, total, previous = [], 0.0, None
    for i, value in enumerate(values):
        if i < period:
            total += value
            if i == period - 1:
                previous = total / period
        else:
            previous += (value - previous) * 2 / (period + 1)
        result.append(previous)
    return result


def screen(bars, *, include_non_matches=False):
    """Return one stock row, retaining separate Near/Bounce flags for each EMA."""
    if len(bars) < 2:
        return None
    bars = bars[-MAX_BARS:]
    if any(
        type(b.get(k)) not in (int, float) or not math.isfinite(b[k]) or b[k] <= 0
        for b in bars
        for k in ("close", "low", "high")
    ):
        return None
    if any(not b["low"] <= b["close"] <= b["high"] for b in bars):
        return None
    if any(a["date"] >= b["date"] for a, b in zip(bars, bars[1:])):
        return None
    last, prior = bars[-1], bars[-2]
    result, matches = {}, {}
    for period in PERIODS:
        # Five periods plus a previous reading bounds seed influence. New
        # listings can still qualify against the shorter available EMAs.
        if len(bars) < period * 5 + 1:
            result[f"EMA {period}"] = result[f"Distance {period} %"] = None
            result[f"EMA {period} state"] = "Unavailable"
            continue
        values = ema([b["close"] for b in bars], period)
        value, previous = values[-1], values[-2]
        distance = (last["close"] / value - 1) * 100
        near = abs(distance) <= TOLERANCE + 1e-9
        bounce = bullish_bounce(prior["close"], previous, last["low"], last["close"], value)
        result.update(
            {
                f"EMA {period}": value,
                f"Distance {period} %": distance,
                f"EMA {period} state": state_label(period, last["close"], value, near, bounce),
            }
        )
        if near or bounce:
            matches[str(period)] = {"near": near, "bounce": bounce}
    if not matches and not include_non_matches:
        return None
    return {
        **result,
        **signal_fields(last["date"]),
        "ema_matches": matches,
        "EMA matches": " · ".join(result[f"EMA {p} state"] for p in matches),
        "Signal date": last["date"],
        "price": last["close"],
        "signal_at": last["date"],
    }


def matches_filter(row, period=0, state="all"):
    if row.get("ema_rules_version") != RULE_VERSION:
        return False
    matches = row.get("ema_matches") or {}
    return any(
        (not period or key == str(period)) and (state == "all" or value.get(state) is True)
        for key, value in matches.items()
        if isinstance(value, dict)
    )


def prepare(now=None):
    """Saved daily references: 20 keys × at most 251 bars per SQL batch."""
    from .market_hours import saved_exchange_holidays
    from .screener_terminal import passive_instruments, rs_record
    from .ema_screener_revision import recent_daily_revision
    from .terminal_snapshots import publish
    from .terminal_universes import constituents

    now = now or datetime.now(IST)
    calendar = build(saved_exchange_holidays())
    cutoff = calendar.completed(now)
    symbols, universe_version = constituents("nifty500")
    cash, _, _ = passive_instruments()
    end = datetime.combine(cutoff + timedelta(days=1), time.min, IST)
    first = end - timedelta(days=600)
    sessions = [str(day) for day in calendar.sessions(first.date(), cutoff + timedelta(days=1))]
    with SessionLocal() as db:
        ref = rs_record(db)
        signature = hashlib.sha256(
            json.dumps(
                [
                    RULE_VERSION,
                    str(cutoff),
                    universe_version,
                    str(recent_daily_revision(db)),
                    [ref.key, str(ref.updated_at)] if ref else None,
                    sessions,
                    [
                        (
                            s,
                            (cash.get(s) or {}).get("instrument_key"),
                            (cash.get(s) or {}).get("listing_date"),
                            (cash.get(s) or {}).get("date_of_listing"),
                        )
                        for s in symbols
                    ],
                ],
                default=str,
            ).encode()
        ).hexdigest()
        previous = (
            db.scalar(select(StrategyReadModel.metadata_json).where(StrategyReadModel.strategy_id == IDENTITY)) or {}
        )
        if previous.get("input_signature") == signature:
            return False  # Old ten-year backfill cannot rebuild this recent-only calculation.
        ratings = (
            (db.scalar(select(AppRuntimeState.payload).where(AppRuntimeState.key == ref.key)) or {}).get("ratings", {})
            if ref
            else {}
        )
    pending, explanations, matches, prepared, references = {}, {}, [], 0, {}
    items = [(symbol, cash[symbol]["instrument_key"]) for symbol in symbols if symbol in cash]
    pending.update({s: "cash instrument mapping missing" for s in symbols if s not in cash})
    for offset in range(0, len(items), 20):
        batch = items[offset : offset + 20]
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
                {
                    "keys": list({key for _, key in batch}),
                    "first": first,
                    "last": end,
                    "sessions": sessions,
                    "limit": MAX_BARS,
                },
            ).all()
        grouped = {}
        for row in rows:
            stamp = (row.bar_time if row.bar_time.tzinfo else row.bar_time.replace(tzinfo=IST)).astimezone(IST)
            grouped.setdefault(row.key, []).append(
                {
                    "date": stamp.date().isoformat(),
                    "high": float(row.high),
                    "low": float(row.low),
                    "close": float(row.close),
                }
            )
        for symbol, key in batch:
            bars = grouped.get(key, [])
            if not bars or bars[-1]["date"] != str(cutoff):
                pending[symbol] = "latest completed daily candle missing"
                continue
            listing = (cash.get(symbol) or {}).get("listing_date") or (cash.get(symbol) or {}).get("date_of_listing")
            expected = [d for d in sessions if not listing or d >= str(listing)[:10]][-MAX_BARS:]
            if [bar["date"] for bar in bars] != expected:
                pending[symbol] = "daily EMA warm-up history incomplete"
                # Current matches from any fully covered shorter window remain
                # valid, but missing earlier data never becomes a false Dropped.
                contiguous = []
                for bar, day in zip(reversed(bars), reversed(expected)):
                    if bar["date"] != day:
                        break
                    contiguous.append(bar)
                bars = list(reversed(contiguous))
            if any(
                not math.isfinite(b[field]) or b[field] <= 0 for b in bars for field in ("high", "low", "close")
            ) or any(not b["low"] <= b["close"] <= b["high"] for b in bars):
                pending[symbol] = "daily OHLC invalid"
                continue
            prepared += 1
            reading = screen(bars, include_non_matches=True)
            if bars:
                references[symbol] = {
                    "instrument_key": key,
                    "close": bars[-1]["close"],
                    "emas": {
                        str(p): (reading or {}).get(f"EMA {p}")
                        or (ema([b["close"] for b in bars], p)[-1] if len(bars) >= p * 5 else None)
                        for p in PERIODS
                    },
                }
            found = reading if reading and reading["ema_matches"] else None
            explanations[symbol] = (
                found["EMA matches"]
                if found
                else "No available EMA has a ±1% close or a confirmed bullish support bounce"
            )
            if found:
                rating = ratings.get(symbol)
                matches.append(
                    {
                        "symbol": symbol,
                        "setup_id": f"{symbol}:{cutoff}",
                        **found,
                        "Signal basis": "Daily close",
                        "rs_rating": rating if type(rating) in (int, float) and 1 <= rating <= 99 else None,
                    }
                )
    matches.sort(key=lambda row: (-row["signal_order"], row["symbol"]))
    explanations.update(pending)
    complete = not pending
    publish(
        IDENTITY,
        {
            "watchlist": matches,
            "source_at": now.isoformat(),
            "as_of": str(cutoff),
            "rules_version": RULE_VERSION,
            "input_signature": signature,
            "reference_session": str(cutoff),
            "ema_reference": references,
            "status": "ok" if complete else "partial",
            "stock_explanations": explanations,
            "screener_diagnostics": {
                "as_of": str(cutoff),
                "universe_total": len(symbols),
                "eligible": len(symbols),
                "evaluated": len(symbols) - len(pending),
                "pattern_evaluated": prepared,
                "current_candidates": len(matches),
                "pending_count": len(pending),
                "pending": dict(sorted(pending.items())[:5]),
                "counts": dict(Counter(pending.values())),
                "complete": complete,
            },
        },
    )
    return True
