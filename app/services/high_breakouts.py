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

from .market_data_store import IST

IDS = ("high52Breakout", "athBreakout")
STATE = "terminal:high-breakouts:v1"
_NEXT = 0
_CUTOFF = None

# The existing (instrument_key, interval, updated_at) index makes unchanged
# instruments cheap. A correction/backfill at an old date forces a full rebuild.
REVISIONS = text("""
    SELECT k.key, v.updated_at, c.first_changed, latest.bar_time AS latest_bar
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
            max(high) FILTER (WHERE day>=:window AND day<:cutoff AND valid) AS year_high,
            count(*) FILTER (WHERE day>=:window AND day<:cutoff AND NOT valid) AS year_invalid,
            count(*) FILTER (WHERE day=ANY(CAST(:sessions AS date[])) AND valid) AS covered,
            max(close) FILTER (WHERE day=:cutoff AND valid) AS close
        FROM checked
    ) SELECT base.*,
        (SELECT max(day) FROM checked WHERE day>CAST(:after AS date) AND valid
            AND high=base.inclusive_high) AS inclusive_high_date,
        (SELECT max(day) FROM checked WHERE day>CAST(:after AS date) AND day<:cutoff
            AND valid AND high=base.prior_high) AS prior_high_date,
        (SELECT max(day) FROM checked WHERE day>=:window AND day<:cutoff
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
            close=number("close"),
            window_start=str(window),
        ),
        full_rebuild=not append,
    )


def candidate(value, identity, cutoff):
    """Latest completed close strictly clears a prior high; equality/wicks fail."""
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
    if not isinstance(level, (int, float)) or not math.isfinite(level) or level <= 0 or close <= level:
        return None
    return {
        "price": close,
        "Prior 52-week high" if year else "Prior saved high": level,
        "Above high %": (close / level - 1) * 100,
        "High date": value.get("year_high_date" if year else "prior_high_date"),
        "Breakout date": str(cutoff),
        "History from": value.get("history_from"),
        "History sessions": value.get("history_count"),
        "Window start": value.get("window_start"),
        "History coverage": "Prior 52 weeks complete" if year else "Saved history only; lifetime unverified",
    }


def expected_sessions(first, cutoff, holidays):
    result = []
    while first < cutoff:
        if first.weekday() < 5 and str(first) not in holidays:
            result.append(first)
        first += timedelta(days=1)
    return result


def prepare(now=None):
    """Five-minute version checks, bounded batches, atomic compact publication."""
    global _NEXT, _CUTOFF
    import json

    from .market_hours import saved_exchange_holidays
    from .screener_terminal import passive_instruments
    from .strategy_read_models import publish
    from .terminal_research import completed_session
    from .terminal_universes import constituents

    now = now or datetime.now(IST)
    holidays = saved_exchange_holidays()
    cutoff = completed_session(now.astimezone(IST), holidays)
    calendar = sorted(holidays)
    signature = (cutoff, tuple(calendar))
    if _CUTOFF == signature and time.monotonic() < _NEXT:
        return False
    with SessionLocal.begin() as db:
        if not db.scalar(text("SELECT pg_try_advisory_xact_lock(hashtext(:key))"), {"key": STATE}):
            return False
        record = db.get(AppRuntimeState, STATE)
        saved = record.payload if record and record.payload.get("version") == 1 else {}
        checked = record.updated_at if record and saved else None
        same_calendar = saved.get("calendar") == calendar
        if (
            checked
            and same_calendar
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
        sessions = expected_sessions(cutoff - timedelta(weeks=52), cutoff, holidays)
        cache = saved.get("instruments") or {}
        current = {}
        matches = {identity: [] for identity in IDS}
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
                },
            ).all()
            by_key = {r.key: r for r in versions}
            for symbol, key in batch:
                change = by_key[key]
                old = cache.get(key) if same_calendar else None
                if change.updated_at is None:
                    continue
                latest = change.latest_bar.isoformat()
                if old and old.get("revision") == change.updated_at.isoformat() and old.get("latest") == latest:
                    value = old
                else:
                    value = summarize(db, key, cutoff, sessions, old, change.updated_at, change.first_changed)
                    value["latest"] = latest
                current[key] = value
                for identity in IDS:
                    found = candidate(value["summary"], identity, cutoff)
                    if found:
                        matches[identity].append(
                            {
                                "symbol": symbol,
                                "signal_at": str(cutoff),
                                "setup_id": identity + ":" + symbol + ":" + str(cutoff),
                                **found,
                            }
                        )
        source_at = datetime.combine(cutoff, day_time(15, 30), IST).isoformat()
        for identity in IDS:
            rows = sorted(matches[identity], key=lambda row: (-row["Above high %"], row["symbol"]))
            publish(
                identity,
                {
                    "status": "ok",
                    "watchlist": rows,
                    "source_at": source_at,
                    "as_of": str(cutoff),
                    "basis": "Completed close strictly above the prior high",
                    "saved_history_only": True,
                },
                db=db,
            )
        payload = {"version": 1, "cutoff": str(cutoff), "calendar": calendar, "instruments": current}
        if record:
            if record.payload != payload:
                record.payload = payload
            record.updated_at = now
        else:
            db.add(AppRuntimeState(key=STATE, payload=payload, updated_at=now))
    _CUTOFF = signature
    _NEXT = time.monotonic() + 300
    return True
