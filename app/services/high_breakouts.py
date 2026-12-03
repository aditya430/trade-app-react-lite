"""Saved-candle high breakouts, prepared once in the existing analytical lane.

Only compact high/count/date summaries are cached. No provider I/O, subscriptions,
raw candle copies, execution books or strategy rules are involved.
"""

import math
import time
from datetime import date, datetime, timedelta
from datetime import time as day_time

from sqlalchemy import text

from app.db import SessionLocal
from app.models import AppRuntimeState

from .cash_analysis_calendar import build as build_calendar
from .market_data_store import IST

IDS = ("high52Breakout", "athBreakout")
STATE = "terminal:high-breakouts:v1"
_NEXT = 0
_CUTOFF = None
CACHE_VERSION = 2
RULE_VERSION = 2
NEAR_HIGH_PCT = 3

# The existing (instrument_key, interval, updated_at) index makes unchanged
# instruments cheap. A correction/backfill at an old date forces a full rebuild.
REVISIONS = text("""
    SELECT k.key, v.updated_at, c.first_changed, latest.bar_time AS latest_bar, today.high AS current_high
    FROM jsonb_to_recordset(CAST(:items AS jsonb)) k(key text, revision timestamptz)
    LEFT JOIN LATERAL (
        SELECT updated_at FROM queryable_candles
        WHERE instrument_key=k.key AND interval='day' AND bar_time<:end
        ORDER BY updated_at DESC LIMIT 1
    ) v ON true
    LEFT JOIN LATERAL (
        SELECT bar_time FROM queryable_candles
        WHERE instrument_key=k.key AND interval='day' AND bar_time<:end
        ORDER BY bar_time DESC LIMIT 1
    ) latest ON true
    LEFT JOIN LATERAL (
        SELECT high FROM queryable_candles
        WHERE instrument_key=k.key AND interval='day' AND bar_time>=:current_start AND bar_time<:end
        ORDER BY observed_at DESC,received_at DESC,source_event_id DESC LIMIT 1
    ) today ON true
    LEFT JOIN LATERAL (
        SELECT min(bar_time) AS first_changed FROM queryable_candles
        WHERE k.revision IS NOT NULL AND instrument_key=k.key AND interval='day'
          AND updated_at>k.revision AND bar_time<:end
    ) c ON true
""")

# Aggregates stay in PostgreSQL. DISTINCT ON resolves midnight/open duplicates
# using the same observation/receipt precedence as the shared candle readers.
SUMMARY = text("""
    WITH daily AS (
        SELECT DISTINCT ON ((bar_time AT TIME ZONE 'Asia/Kolkata')::date)
            (bar_time AT TIME ZONE 'Asia/Kolkata')::date AS day, open, high, low, close
        FROM queryable_candles
        WHERE instrument_key=:key AND interval='day' AND bar_time<:end
          AND (CAST(:first AS timestamptz) IS NULL OR bar_time>=:first)
        ORDER BY (bar_time AT TIME ZONE 'Asia/Kolkata')::date DESC,
                 observed_at DESC,received_at DESC,source_event_id DESC
    ), checked AS (
        SELECT *, (open>0 AND low>0 AND low<=least(open,close)
            AND greatest(open,close)<=high
            AND open::text NOT IN ('NaN','Infinity','-Infinity')
            AND high::text NOT IN ('NaN','Infinity','-Infinity')
            AND low::text NOT IN ('NaN','Infinity','-Infinity')
            AND close::text NOT IN ('NaN','Infinity','-Infinity')) AS valid
        FROM daily
    ), base AS (
        SELECT count(*) FILTER (WHERE day>CAST(:after AS date)) AS added_count,
            count(*) FILTER (WHERE day>CAST(:after AS date) AND NOT valid) AS added_invalid,
            min(day) FILTER (WHERE day>CAST(:after AS date)) AS added_from,
            max(day) AS history_through,
            max(high) FILTER (WHERE day>CAST(:after AS date) AND valid) AS inclusive_high,
            max(high) FILTER (WHERE day>CAST(:after AS date) AND day<:cutoff AND valid) AS prior_high,
            max(high) FILTER (WHERE day=ANY(CAST(:sessions AS date[])) AND valid) AS year_high,
            count(*) FILTER (WHERE day=ANY(CAST(:sessions AS date[])) AND NOT valid) AS year_invalid,
            count(*) FILTER (WHERE day=ANY(CAST(:sessions AS date[])) AND valid) AS covered,
            max(close) FILTER (WHERE day=:cutoff AND valid) AS close
        FROM checked
    ) SELECT base.*,
        (SELECT max(day) FROM checked WHERE day>CAST(:after AS date) AND valid
            AND high=base.inclusive_high) AS inclusive_high_date,
        (SELECT max(day) FROM checked WHERE day>CAST(:after AS date) AND day<:cutoff
            AND valid AND high=base.prior_high) AS prior_high_date,
        (SELECT max(day) FROM checked WHERE day=ANY(CAST(:sessions AS date[]))
            AND valid AND high=base.year_high) AS year_high_date
    FROM base
""")


def day(value):
    return value.astimezone(IST).date() if isinstance(value, datetime) else value


def maximum(first, second):
    """Retain the most recent occurrence when equal highs tie."""
    options = [p for p in (first, second) if p[0] is not None]
    return max(options, key=lambda p: (p[0], p[1] or "")) if options else (None, None)


def summarize(db, key, cutoff, sessions, cached, revision, first_changed):
    previous = (cached or {}).get("summary") or {}
    through = previous.get("history_through")
    append = bool(through and first_changed and str(day(first_changed)) > through and str(cutoff) > through)
    window = cutoff - timedelta(weeks=52)
    first = (
        datetime.combine(min(window, date.fromisoformat(through) + timedelta(days=1)), day_time.min, IST)
        if append
        else None
    )
    raw = (
        db.execute(
            SUMMARY,
            dict(
                key=key,
                first=first,
                end=datetime.combine(cutoff + timedelta(days=1), day_time.min, IST),
                after=through if append else "0001-01-01",
                cutoff=cutoff,
                window=window,
                sessions=sessions,
            ),
        )
        .mappings()
        .one()
    )

    def number(key):
        return float(raw[key]) if raw[key] is not None else None

    def stamp(key):
        return str(raw[key]) if raw[key] is not None else None

    inclusive = maximum(
        (previous.get("inclusive_high"), previous.get("inclusive_high_date")) if append else (None, None),
        (number("inclusive_high"), stamp("inclusive_high_date")),
    )
    prior = maximum(
        (previous.get("inclusive_high"), previous.get("inclusive_high_date")) if append else (None, None),
        (number("prior_high"), stamp("prior_high_date")),
    )
    return dict(
        revision=revision.isoformat(),
        summary=dict(
            history_from=previous["history_from"] if append else stamp("added_from"),
            history_through=stamp("history_through"),
            history_count=(previous["history_count"] if append else 0) + raw["added_count"],
            invalid=(previous["invalid"] if append else 0) + raw["added_invalid"],
            inclusive_high=inclusive[0],
            inclusive_high_date=inclusive[1],
            prior_high=prior[0],
            prior_high_date=prior[1],
            year_high=number("year_high"),
            year_high_date=stamp("year_high_date"),
            year_ready=bool(sessions) and raw["covered"] == len(sessions) and raw["year_invalid"] == 0,
            year_expected=len(sessions),
            year_covered=raw["covered"],
            year_invalid=raw["year_invalid"],
            close=number("close"),
            window_start=str(window),
        ),
        full_rebuild=not append,
    )


def candidate(value, identity, cutoff):
    """Confirmed close breakout, or within 3% below the saved high."""
    close = value.get("close")
    if (
        value.get("history_through") != str(cutoff)
        or not isinstance(close, (int, float))
        or not math.isfinite(close)
        or close <= 0
    ):
        return None
    year = identity == "high52Breakout"
    if year and not value.get("year_ready"):
        return None
    if not year and (value.get("invalid") or value.get("history_count", 0) < 2):
        return None
    level = value.get("year_high" if year else "prior_high")
    if not isinstance(level, (int, float)) or not math.isfinite(level) or level <= 0:
        return None
    breakout = close > level
    current_high = value.get("current_high")
    reference = (
        level
        if breakout
        else max(
            level, current_high if isinstance(current_high, (int, float)) and math.isfinite(current_high) else level
        )
    )
    boundary = reference * (1 - NEAR_HIGH_PCT / 100)
    if not breakout and close < boundary and not math.isclose(close, boundary, rel_tol=1e-12):
        return None
    return {
        "price": close,
        "High status": "Breakout" if breakout else "Near 52W" if year else "Near ATH",
        "Screening high": reference,
        "Prior 52-week high" if year else "Prior saved high": level,
        "Above high %": (close / reference - 1) * 100,
        "High date": str(cutoff) if reference > level else value.get("year_high_date" if year else "prior_high_date"),
        "Breakout date": str(cutoff) if breakout else None,
        "Scan date": str(cutoff),
        "History from": value.get("history_from"),
        "History sessions": value.get("history_count"),
        "Window start": value.get("window_start"),
        "History coverage": "Prior 52 weeks complete" if year else "Saved history only; lifetime unverified",
    }


def expected_sessions(first, cutoff, holidays):
    return build_calendar(holidays).sessions(first, cutoff)


def eligibility(value, identity, cutoff, calendar_ready=True):
    """Compact saved-data explanation shared by preparation and stock search."""
    if not value or not value.get("history_count"):
        return "missing_history"
    if value.get("history_through") != str(cutoff) or value.get("close") is None:
        return "missing_latest"
    if identity == "high52Breakout":
        if not calendar_ready:
            return "calendar_unavailable"
        if value.get("year_invalid"):
            return "invalid_history"
        if not value.get("year_ready"):
            return "incomplete_history"
    elif value.get("invalid") or value.get("history_count", 0) < 2:
        return "invalid_history" if value.get("invalid") else "incomplete_history"
    found = candidate(value, identity, cutoff)
    return ("matches" if found["High status"] == "Breakout" else "near_high") if found else "below_high"


def coverage_message(identity, diagnostics):
    if not diagnostics:
        return None
    counts = diagnostics["counts"]
    return (
        f"Completed session {diagnostics['as_of']} · "
        f"{counts.get('matches', 0)} confirmed close breakouts · "
        f"{counts.get('near_high', 0)} within 3% of the high · "
        f"{counts.get('missing_history', 0) + counts.get('missing_latest', 0)} missing saved daily data"
        + (f" · {counts.get('incomplete_history', 0)} incomplete histories" if counts.get("incomplete_history") else "")
        + (" · calendar coverage unavailable" if counts.get("calendar_unavailable") else "")
    )


def empty_reason(identity, diagnostics):
    if not diagnostics:
        return "Waiting for saved daily history to be checked by the existing background worker."
    counts = diagnostics["counts"]
    if counts.get("matches") or counts.get("near_high"):
        return "Saved breakout or near-high candidates exist; none match the selected index, RS filter and search."
    label = "52-week high" if identity == "high52Breakout" else "saved-history high"
    return (
        f"No saved close breakout or stock within 3% of the {label} on {diagnostics['as_of']}. "
        "Missing or incomplete history is excluded."
    )


def inspect_saved(db, query, identities, symbols, universe_label, ratings, minimum_rs=0, rs_above=None):
    """Project one compact summary for an exact ticker; never read raw candles."""
    from .screener_terminal import passive_instruments

    symbol = query.strip().upper()
    if not symbol:
        return {}
    cash, _, _ = passive_instruments()
    if symbol not in symbols:
        if symbol in cash:
            return dict.fromkeys(identities, f"{symbol} is outside the saved {universe_label} universe.")
        return {}
    if symbol not in cash:
        return dict.fromkeys(identities, f"{symbol}: saved cash instrument mapping is unavailable.")
    saved = db.execute(
        text("""
        SELECT payload->>'cutoff' AS cutoff,
            payload #> ARRAY['instruments',:key,'summary'] AS summary,
            payload->>'calendar_ready' AS calendar_ready
        FROM app_runtime_state WHERE key=:state AND payload->>'version'=:version
    """),
        {"key": cash[symbol]["instrument_key"], "state": STATE, "version": str(CACHE_VERSION)},
    ).first()
    if not saved:
        return dict.fromkeys(identities, f"{symbol}: awaiting the next saved-history check.")
    value = saved.summary or {}
    result = {}
    for identity in identities:
        reason = eligibility(value, identity, date.fromisoformat(saved.cutoff), saved.calendar_ready == "true")
        level = value.get("year_high" if identity == "high52Breakout" else "prior_high")
        details = {
            "missing_history": "no saved daily OHLC history",
            "missing_latest": f"saved daily close for {saved.cutoff} is missing (latest {value.get('history_through') or 'unavailable'})",
            "calendar_unavailable": "the saved exchange calendar does not cover the entire 52-week window",
            "invalid_history": "saved OHLC history contains invalid bars",
            "incomplete_history": (
                f"incomplete prior 52-week history ({value.get('year_covered', 0)}/{value.get('year_expected', 0)} sessions)"
                if identity == "high52Breakout"
                else "at least two saved daily sessions are required"
            ),
            "below_high": "completed close is more than 3% below the saved high",
            "matches": "confirmed close breakout",
            "near_high": "completed close is within 3% below the saved high",
        }[reason]
        if reason in ("matches", "near_high", "below_high") and level:
            details += f" (close {value['close']:,.2f}; prior high {level:,.2f})"
        rating = ratings.get(symbol)
        if reason in ("matches", "near_high") and (
            (minimum_rs and (rating is None or rating < minimum_rs))
            or rs_above is not None
            and (rating is None or rating <= rs_above)
        ):
            details += f"; excluded by the selected RS filter (RS {rating if rating is not None else 'unavailable'})"
        result[identity] = f"{symbol} · {saved.cutoff}: {details}."
    return result


def prepare(now=None):
    """Five-minute version checks, bounded batches, atomic compact publication."""
    global _NEXT, _CUTOFF
    import json

    from .market_hours import HOLIDAY_STATE_KEY, saved_exchange_holidays
    from .runtime_state import get_runtime_state
    from .screener_terminal import passive_instruments
    from .strategy_read_models import publish
    from .terminal_universes import constituents

    now = now or datetime.now(IST)
    holidays = saved_exchange_holidays()
    exchange = build_calendar(holidays)
    if now.year not in exchange.known_years:
        exchange = build_calendar(holidays, get_runtime_state(HOLIDAY_STATE_KEY, {}))
    cutoff = exchange.completed(now)
    calendar = exchange.token()
    signature = (cutoff, json.dumps(calendar, sort_keys=True), RULE_VERSION)
    if _CUTOFF == signature and time.monotonic() < _NEXT:
        return False
    with SessionLocal.begin() as db:
        if not db.scalar(text("SELECT pg_try_advisory_xact_lock(hashtext(:key))"), {"key": STATE}):
            return False
        record = db.get(AppRuntimeState, STATE)
        saved = record.payload if record and record.payload.get("version") == CACHE_VERSION else {}
        checked = record.updated_at if record and saved else None
        same_calendar = saved.get("calendar") == calendar
        if (
            checked
            and same_calendar
            and saved.get("rules_version") == RULE_VERSION
            and saved.get("cutoff") == str(cutoff)
            and 0 <= (now - checked).total_seconds() < 300
        ):
            _CUTOFF = signature
            _NEXT = time.monotonic() + 300 - (now - checked).total_seconds()
            return False
        symbols, _ = constituents("nifty500")
        cash, _, _ = passive_instruments()
        instruments = {s: cash[s]["instrument_key"] for s in symbols if s in cash}
        # A missing instrument catalogue must not erase prepared results.
        if not instruments:
            _CUTOFF = signature
            _NEXT = time.monotonic() + 300
            return False
        sessions = exchange.sessions(cutoff - timedelta(weeks=52), cutoff)
        calendar_ready = exchange.covers(cutoff - timedelta(weeks=52), cutoff)
        cache = saved.get("instruments") or {}
        current = {}
        matches = {identity: [] for identity in IDS}
        counts = {identity: {} for identity in IDS}
        for identity in IDS:
            counts[identity]["missing_history"] = len(symbols) - len(instruments)
        items = list(instruments.items())
        for offset in range(0, len(items), 100):
            batch = items[offset : offset + 100]
            versions = db.execute(
                REVISIONS,
                {
                    "items": json.dumps(
                        [{"key": key, "revision": cache.get(key, {}).get("revision")} for _, key in batch]
                    ),
                    "end": datetime.combine(cutoff + timedelta(days=1), day_time.min, IST),
                    "current_start": datetime.combine(cutoff, day_time.min, IST),
                },
            ).all()
            by_key = {r.key: r for r in versions}
            for symbol, key in batch:
                change = by_key[key]
                old = cache.get(key) if same_calendar else None
                if change.updated_at is None:
                    for identity in IDS:
                        counts[identity]["missing_history"] += 1
                    continue
                latest = change.latest_bar.isoformat()
                if old and old.get("revision") == change.updated_at.isoformat() and old.get("latest") == latest:
                    value = old
                else:
                    value = summarize(db, key, cutoff, sessions, old, change.updated_at, change.first_changed)
                    value["latest"] = latest
                current_high = float(change.current_high) if change.current_high is not None else None
                value = {
                    **value,
                    "summary": {
                        **value["summary"],
                        "current_high": current_high
                        if current_high is not None and math.isfinite(current_high) and current_high > 0
                        else None,
                    },
                }
                current[key] = value
                for identity in IDS:
                    reason = eligibility(value["summary"], identity, cutoff, calendar_ready)
                    counts[identity][reason] = counts[identity].get(reason, 0) + 1
                    found = (
                        candidate(value["summary"], identity, cutoff) if reason in ("matches", "near_high") else None
                    )
                    if found:
                        matches[identity].append(
                            {
                                "symbol": symbol,
                                "signal_at": str(cutoff),
                                "setup_id": identity + ":" + symbol + ":" + str(cutoff),
                                **found,
                            }
                        )
        source_at = datetime.combine(cutoff, exchange.close(cutoff), IST).isoformat()
        for identity in IDS:
            rows = sorted(matches[identity], key=lambda row: (-row["Above high %"], row["symbol"]))
            publish(
                identity,
                {
                    "status": "ok",
                    "watchlist": rows,
                    "source_at": source_at,
                    "as_of": str(cutoff),
                    "basis": "Completed close breakout or within 3% below the saved high",
                    "near_high_pct": NEAR_HIGH_PCT,
                    "rules_version": RULE_VERSION,
                    "saved_history_only": True,
                    "screener_diagnostics": {
                        "as_of": str(cutoff),
                        "counts": counts[identity],
                        "universe_total": len(symbols),
                    },
                },
                db=db,
            )
        payload = {
            "version": CACHE_VERSION,
            "rules_version": RULE_VERSION,
            "cutoff": str(cutoff),
            "calendar": calendar,
            "calendar_ready": calendar_ready,
            "instruments": current,
        }
        if record:
            if record.payload != payload:
                record.payload = payload
            record.updated_at = now
        else:
            db.add(AppRuntimeState(key=STATE, payload=payload, updated_at=now))
    _CUTOFF = signature
    _NEXT = time.monotonic() + 300
    return True
