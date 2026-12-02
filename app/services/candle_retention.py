"""Intraday candle retention for the queryable read model.

Charts need daily/weekly/monthly history for 1–10 years and only a short
intraday window (option analysis uses 5-minute candles for about a month).
Daily, weekly and monthly rows are never touched here.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import logging

from sqlalchemy import text

LOG = logging.getLogger(__name__)

# 1-minute rows are only a same-day input for building 5-minute candles.
ONE_MINUTE_DAYS = 2
INTRADAY_DAYS = 35
ONE_MINUTE = ("1minute", "1minute_complete")
# Include the V3 hour spelling as well as legacy names. Unknown periods and
# daily/weekly/monthly data remain outside the deletion allow-list.
INTRADAY = tuple(f"{n}minute{suffix}" for n in range(2, 301) for suffix in ("", "_complete")) + tuple(
    f"{n}{unit}{suffix}" for n in range(1, 6) for unit in ("hour", "hourly") for suffix in ("", "_complete"))
_INTRADAY_SET = frozenset(INTRADAY)
BATCH = 5000


def retention_days(interval: str) -> int | None:
    if interval in ONE_MINUTE:
        return ONE_MINUTE_DAYS
    if interval in _INTRADAY_SET:
        return INTRADAY_DAYS
    return None


def _utc(value):
    return value.replace(tzinfo=timezone.utc) if value is not None and value.tzinfo is None else value


def keep(row, *, now=None) -> bool:
    """Skip intraday rows that are already outside retention when they are written.

    Live capture supplies its write time; archive replay supplies its current
    clock, so an old receipt cannot repopulate already-pruned intraday history.
    Standalone historical calculations can explicitly use their receipt clock.
    """
    days = retention_days(str(row.get("interval") or ""))
    if days is None:
        return True
    at, received = _utc(row.get("bar_time")), _utc(row.get("received_at"))
    if at is None or received is None:
        return True
    return at >= _utc(now or received) - timedelta(days=days)


def rollup_available(candle, *, projected=True, dialect='postgresql'):
    """SQL proof that a complete five-minute bar covers this raw minute.

    Keep not-yet-rolled minutes within the 35-day chart window. An incomplete
    source bucket is never filled or certified merely to make cleanup progress.
    """
    from sqlalchemy import exists, select, func
    from sqlalchemy.orm import aliased
    from app.models import QueryableCandle, MarketArchiveEvent
    from datetime import timedelta
    at = candle.bar_time if hasattr(candle, 'bar_time') else candle.event_at
    instrument = candle.instrument_key
    native = aliased(MarketArchiveEvent)
    def covers(start):
        if dialect == 'sqlite':
            from sqlalchemy import cast, BigInteger
            return (start <= at, func.julianday(start) > func.julianday(at) - 5/1440,
                    cast(func.strftime('%s', start), BigInteger) % 300 == 0)
        return (start <= at, start > at - timedelta(minutes=5), func.extract('epoch', start) % 300 == 0)
    clauses = [exists(select(native.event_id).where(
        native.kind == 'candle', native.complete.is_(True), native.instrument_key == instrument,
        native.interval.in_(('5minute', '5minute_complete')), *covers(native.event_at)))]
    if projected:
        saved = aliased(QueryableCandle)
        clauses.append(exists(select(saved.instrument_key).where(
            saved.instrument_key == instrument, saved.interval.in_(('5minute', '5minute_complete')),
            *covers(saved.bar_time))))
    from sqlalchemy import or_
    return or_(*clauses)


def in_market_hours(now: datetime) -> bool:
    from app.services.market_data_store import IST
    local = now.astimezone(IST)
    return local.weekday() < 5 and 8 * 60 + 30 <= local.hour * 60 + local.minute < 16 * 60


def prune_step(factory, now: datetime | None = None, *, max_batches: int = 4) -> int:
    """Delete a bounded number of expired intraday rows; never during market hours."""
    now = now or datetime.now(timezone.utc)
    if in_market_hours(now):
        return 0
    deleted = 0
    for intervals, days in ((ONE_MINUTE, ONE_MINUTE_DAYS), (INTRADAY, INTRADAY_DAYS)):
        cutoff = now - timedelta(days=days)
        # Give each interval class a bounded turn; a minute backlog must not
        # starve the 35-day cleanup indefinitely.
        for _ in range(max_batches):
            with factory() as db, db.begin():
                from app.models import QueryableCandle as Candle
                from sqlalchemy import select, or_
                expired = (Candle.interval.in_(intervals), Candle.bar_time < cutoff)
                guard = or_(Candle.bar_time < now - timedelta(days=INTRADAY_DAYS), rollup_available(Candle, dialect=db.bind.dialect.name)) if intervals == ONE_MINUTE else True
                if db.bind.dialect.name == "postgresql":
                    db.execute(text("SET LOCAL lock_timeout='1000ms'"))
                    db.execute(text("SET LOCAL statement_timeout='5000ms'"))
                from sqlalchemy import tuple_
                chosen = select(Candle.instrument_key, Candle.interval, Candle.bar_time).where(*expired, guard).limit(BATCH)
                result = db.execute(Candle.__table__.delete().where(
                    tuple_(Candle.instrument_key, Candle.interval, Candle.bar_time).in_(chosen)))
                count = result.rowcount or 0
            deleted += count
            if count < BATCH:
                break
    if deleted:
        LOG.info("Candle retention removed %s expired intraday rows", deleted)
    return deleted
