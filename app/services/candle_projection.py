"""Incremental PostgreSQL read model of completed candles; originals stay immutable.

Writes share the archive transaction. Old archives are replayed in bounded,
restartable batches, and corrections dirty the affected hourly/4h buckets.
"""

from datetime import datetime, timedelta, timezone
import gzip
import hashlib
import json
import logging
import math
import threading

from sqlalchemy import select, func, tuple_, inspect, and_, or_, case
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from app.models import QueryableCandle as Candle, CandleRollupDirty as Dirty, PerformanceBuildState as Build
from app.models import MarketArchiveEvent as Event, MarketArchivePayload as Payload
from app.services.market_data_store import IST, epoch

LOG = logging.getLogger(__name__)
INTERVALS = {"1minute": 1, "5minute": 5, "15minute": 15, "30minute": 30, "1hourly": 60}
BACKFILL = "completed-candle-projection-v1"
_LOCK = threading.Lock()
_READY = set()


def ready(db):
    bind = db.get_bind()
    if bind in _READY:
        return True
    if inspect(db.connection()).has_table(Candle.__tablename__):
        _READY.add(bind)
        return True
    return False


def insert(db, table):
    return pg_insert(table) if db.bind.dialect.name == "postgresql" else sqlite_insert(table)


def utc(value):
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc) if value.tzinfo else value.replace(tzinfo=timezone.utc)
    value = epoch(value)
    return datetime.fromtimestamp(value, timezone.utc) if value is not None else None


def normalized(meta, body):
    if not isinstance(body, list) or len(body) < 6 or not meta.get("complete"):
        return None
    at = utc(body[0])
    numbers = [float(x) for x in body[1:5]]
    if at is None or not all(math.isfinite(x) and x > 0 for x in numbers):
        return None
    o, h, l, c = numbers
    quantities = [float(body[5] or 0), float(body[6]) if len(body) > 6 and body[6] is not None else None]
    if any(value is not None and (not math.isfinite(value) or value < 0) for value in quantities):
        return None
    if not l <= min(o, c) <= max(o, c) <= h:
        return None
    values = dict(
        instrument_key=meta["instrument_key"],
        interval=meta["interval"],
        bar_time=at,
        open=o,
        high=h,
        low=l,
        close=c,
        volume=float(body[5] or 0),
        oi=float(body[6]) if len(body) > 6 and body[6] is not None else None,
        origin="provider",
        source_event_id=meta["event_id"],
        observed_at=utc(meta["observed_at"]),
        received_at=utc(meta["received_at"]),
        updated_at=datetime.now(timezone.utc),
    )
    values["fingerprint"] = hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()
    return values


def upsert(db, values, dirty=True, *, retention_at=None):
    from .candle_retention import keep
    values = [row for row in values if keep(row, now=retention_at)]
    if not values:
        return 0
    # One row per key in each statement; later source versions win deterministically.
    unique = {}
    for row in values:
        key = (row["instrument_key"], row["interval"], row["bar_time"])
        old = unique.get(key)
        if old is None or (row["observed_at"], row["received_at"], row["source_event_id"]) > (
            old["observed_at"],
            old["received_at"],
            old["source_event_id"],
        ):
            unique[key] = row
    if dirty:
        groups = {}
        for row in unique.values():
            if row["interval"] not in INTERVALS:
                continue
            key, at = row["instrument_key"], row["bar_time"]
            first, last = groups.get(key, (at, at))
            groups[key] = (min(first, at), max(last, at))
        # Match rollup lock order: dirty cursor first, then candle rows.
        pending = [
            dict(instrument_key=key, first_at=first, last_at=last, updated_at=datetime.now(timezone.utc))
            for key, (first, last) in sorted(groups.items())
        ]
        for offset in range(0, len(pending), 250):
            statement = insert(db, Dirty).values(pending[offset : offset + 250])
            ex = statement.excluded
            db.execute(
                statement.on_conflict_do_update(
                    index_elements=["instrument_key"],
                    set_={
                        "first_at": func.least(Dirty.first_at, ex.first_at)
                        if db.bind.dialect.name == "postgresql"
                        else func.min(Dirty.first_at, ex.first_at),
                        "last_at": func.greatest(Dirty.last_at, ex.last_at)
                        if db.bind.dialect.name == "postgresql"
                        else func.max(Dirty.last_at, ex.last_at),
                        "updated_at": datetime.now(timezone.utc),
                    },
                )
            )
    changed = []
    for offset in range(0, len(unique), 250):
        rows = list(unique.values())[offset : offset + 250]
        statement = insert(db, Candle).values(rows)
        ex = statement.excluded
        newer = tuple_(ex.observed_at, ex.received_at, ex.source_event_id) > tuple_(
            Candle.observed_at, Candle.received_at, Candle.source_event_id
        )
        update = {
            column.name: getattr(ex, column.name) for column in Candle.__table__.columns if not column.primary_key
        }
        material = or_(Candle.fingerprint != ex.fingerprint, Candle.origin != ex.origin)
        # Keep the newest evidence timestamp even when its OHLC is identical.
        # Otherwise an intermediate, older correction could overwrite it later.
        update["updated_at"] = case((material, ex.updated_at), else_=Candle.updated_at)
        statement = statement.on_conflict_do_update(
            index_elements=["instrument_key", "interval", "bar_time"],
            set_=update,
            where=or_(newer, and_(ex.origin == "rollup", Candle.origin == "rollup", material)),
        )
        changed.extend(db.execute(statement.returning(Candle.instrument_key, Candle.interval, Candle.bar_time,Candle.updated_at)).all())
    from .ema_screener_revision import changed as changed_daily
    changed_daily(db,changed)
    return len(changed)


def capture_records(db, records, *, now=None):
    if not ready(db):
        return 0
    rows = []
    for record in records:
        meta = record["meta"]
        if meta["kind"] != "candle" or not meta.get("complete"):
            continue
        try:
            raw = gzip.decompress(record["payload"]["data"])
            if hashlib.sha256(raw).hexdigest() != record["payload"]["sha256"]:
                raise ValueError("Candle projection checksum mismatch")
            row = normalized({**meta, "event_id": record["event_id"]}, json.loads(raw))
            if row:
                rows.append(row)
        except (ValueError, TypeError, IndexError, OverflowError, OSError):
            from app.services.operations_monitor import error

            error("candle projection", "Invalid archived candle", record["event_id"])
    return upsert(db, rows, retention_at=now)


def as_row(row):
    return [
        utc(row.bar_time).astimezone(IST).isoformat(),
        *[float(getattr(row, name)) for name in ("open", "high", "low", "close")],
        float(row.volume or 0),
        float(row.oi) if row.oi is not None else None,
    ]


def read(key, intervals, first, last, *, factory, limit=220000):
    intervals = tuple(
        dict.fromkeys(
            [*intervals, *[interval + "_complete" for interval in intervals if interval in ("1hourly", "4hourly")]]
        )
    )
    with factory() as db:
        if not ready(db):
            raise LookupError("Queryable candles require the latest migration")
        rows = db.scalars(
            select(Candle)
            .where(
                Candle.instrument_key == key,
                Candle.interval.in_(intervals),
                Candle.bar_time >= utc(first),
                Candle.bar_time < utc(last),
            )
            .order_by(Candle.bar_time.desc())
            .limit(limit)
        ).all()
        selected = {}
        for row in rows:
            interval = row.interval.removesuffix("_complete")
            identity = (interval, row.bar_time)
            if identity not in selected or row.origin == "rollup":
                selected[identity] = row
        return [(interval, as_row(row)) for (interval, _), row in selected.items()]


def complete_bars(rows, minutes, now):
    """Cover the entire session bucket; finer repaired bars take precedence."""
    starts = {}
    by_time = {}
    bucket_times = {}
    for row in rows:
        step = INTERVALS.get(row.interval)
        if not step:
            continue
        at = utc(row.bar_time).astimezone(IST)
        offset = at.hour * 60 + at.minute - 555
        if at.second or not 0 <= offset < 375:
            continue
        end = min(at + timedelta(minutes=step), at.replace(hour=15, minute=30))
        if end > now:
            continue
        start = at.replace(hour=9, minute=15) + timedelta(minutes=offset // minutes * minutes)
        starts[start] = min(start + timedelta(minutes=minutes), start.replace(hour=15, minute=30))
        by_time.setdefault(at, []).append((end, row))
        bucket_times.setdefault(start,set()).add(at)
    result = []
    for start, end in sorted(starts.items()):
        if end > now:
            continue
        # Each source timestamp belongs to one bucket. Scanning every source
        # minute for every bucket made a multi-day rollup quadratic.
        paths = {end: None}
        for cursor in sorted(bucket_times[start], reverse=True):
            for finish, row in sorted(by_time[cursor], key=lambda item: item[0]):
                if finish <= end and finish in paths:
                    paths[cursor] = (row,finish)
                    break
        if start not in paths:
            continue
        parts=[];cursor=start
        while cursor!=end:
            row,cursor=paths[cursor];parts.append(row)
        values = [as_row(r) for r in parts]
        body = [
            start.isoformat(),
            values[0][1],
            max(v[2] for v in values),
            min(v[3] for v in values),
            values[-1][4],
            sum(v[5] for v in values),
            None,
        ]
        digest = hashlib.sha256("|".join(r.fingerprint for r in parts).encode()).hexdigest()
        interval = {5: "5minute", 15: "15minute", 30: "30minute", 60: "1hourly", 240: "4hourly"}[minutes] + "_complete"
        result.append(
            dict(
                instrument_key=parts[0].instrument_key,
                interval=interval,
                bar_time=utc(start),
                open=body[1],
                high=body[2],
                low=body[3],
                close=body[4],
                volume=body[5],
                oi=None,
                origin="rollup",
                source_event_id=digest,
                observed_at=max(utc(r.observed_at) for r in parts),
                received_at=max(utc(r.received_at) for r in parts),
                updated_at=datetime.now(timezone.utc),
                fingerprint=digest,
            )
        )
    return result


def rollup_step(factory, now=None):
    now = now or datetime.now(IST)
    with factory() as db, db.begin():
        if not ready(db):
            return False
        dirty = db.scalar(select(Dirty).order_by(Dirty.updated_at).with_for_update(skip_locked=True).limit(1))
        if not dirty:
            return False
        first = utc(dirty.first_at).astimezone(IST).replace(hour=0, minute=0, second=0, microsecond=0)
        last = min(
            utc(dirty.last_at).astimezone(IST).replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1),
            first + timedelta(days=7),
        )
        source = db.scalars(
            select(Candle)
            .where(
                Candle.instrument_key == dirty.instrument_key,
                Candle.origin == "provider",
                Candle.interval.in_(INTERVALS),
                Candle.bar_time >= first,
                Candle.bar_time < last,
            )
            .order_by(Candle.bar_time)
        ).all()
        values = [bar for size in (5, 15, 30, 60, 240) for bar in complete_bars(source, size, now)]
        # Dirty ranges can include an unfinished session. Completed buckets are
        # unchanged until they have full source coverage; no partial OHLC is published.
        upsert(db, values, dirty=False)
        if last > utc(dirty.last_at):
            db.delete(dirty)
        else:
            dirty.first_at = last
            dirty.updated_at = datetime.now(timezone.utc)
    return True


def backfill_step(factory, limit=1000, *, now=None):
    with factory() as db, db.begin():
        if not ready(db):
            return {"state": "migration_required"}
        if db.bind.dialect.name == "postgresql":
            from sqlalchemy import text

            if not db.scalar(text("SELECT pg_try_advisory_xact_lock(hashtext('candle-read-model-backfill'))")):
                return {"state": "other_worker"}
        state = db.get(Build, BACKFILL, with_for_update=True)
        payload = dict(state.payload) if state else {}
        if payload.get("state") == "complete":
            return payload
        condition = and_(Event.kind == "candle", Event.complete.is_(True))
        if not payload.get("highwater"):
            high = db.execute(
                select(Event.received_at, Event.event_id)
                .where(condition)
                .order_by(Event.received_at.desc(), Event.event_id.desc())
                .limit(1)
            ).first()
            if not high:
                return {"state": "waiting_for_candles", "processed": 0}
            payload["highwater"] = [utc(high[0]).isoformat(), high[1]]
        high = payload["highwater"]
        query = (
            select(Event, Payload.data)
            .outerjoin(Payload, Payload.sha256 == Event.payload_sha)
            .where(condition, tuple_(Event.received_at, Event.event_id) <= tuple_(utc(high[0]), high[1]))
        )
        if payload.get("cursor"):
            cursor = payload["cursor"]
            query = query.where(tuple_(Event.received_at, Event.event_id) < tuple_(utc(cursor[0]), cursor[1]))
        # Make the latest sessions useful first; older history follows on demand
        # and in bounded background batches, with a durable descending cursor.
        rows = db.execute(query.order_by(Event.received_at.desc(), Event.event_id.desc()).limit(limit)).all()
        values = []
        invalid = []
        for event, compressed in rows:
            try:
                raw = gzip.decompress(compressed)
                if hashlib.sha256(raw).hexdigest() != event.payload_sha:
                    raise ValueError("Historical candle checksum mismatch")
                value = normalized(
                    {column.name: getattr(event, column.name) for column in Event.__table__.columns}, json.loads(raw)
                )
                if value:
                    values.append(value)
                else:
                    invalid.append(event.event_id)
            except (ValueError, TypeError, IndexError, OverflowError, OSError):
                invalid.append(event.event_id)
        changed = upsert(db, values, retention_at=now or datetime.now(timezone.utc))
        payload.update(
            state="complete" if len(rows) < limit else "running",
            processed=payload.get("processed", 0) + len(rows),
            changed=payload.get("changed", 0) + changed,
            checked_at=datetime.now(timezone.utc).isoformat(),
        )
        payload["invalid"] = payload.get("invalid", 0) + len(invalid)
        payload["invalid_examples"] = (payload.get("invalid_examples", []) + invalid)[-10:]
        if rows:
            payload["cursor"] = [utc(rows[-1][0].received_at).isoformat(), rows[-1][0].event_id]
        if state:
            state.payload = payload
            state.updated_at = datetime.now(timezone.utc)
        else:
            db.add(Build(key=BACKFILL, payload=payload, updated_at=datetime.now(timezone.utc)))
    return payload


def analysis_rows(key, now, factory):
    with factory() as db:
        if not ready(db):
            raise LookupError("Queryable candle preparation requires the latest migration")
        versions = dict(
            db.execute(
                select(Candle.interval, func.max(Candle.updated_at))
                .where(
                    Candle.instrument_key == key, Candle.interval.in_(["1hourly_complete", "4hourly_complete", "day"])
                )
                .group_by(Candle.interval)
            ).all()
        )
    return versions


def start_worker(stop):
    from app.db import SessionLocal

    def work():
        from app.db import database_workload
        while not stop.is_set():
            working = False
            try:
                with database_workload('archive'):
                    status = backfill_step(SessionLocal)
                working = status.get("state") == "running"
                if status.get("state") == "migration_required":
                    stop.wait(30)
                    continue
                for _ in range(4):
                    with database_workload('archive'):
                        changed = rollup_step(SessionLocal)
                    if not changed:
                        break
                    working = True
            except Exception:
                LOG.exception("Queryable candle preparation failed")
            stop.wait(1 if working else 5)

    thread = threading.Thread(target=work, name="queryable-candle-preparation", daemon=True)
    thread.start()
    return thread


def analysis_data(key, now, factory):
    result = {}
    with factory() as db:
        for interval, limit in [("1hourly_complete", 1000), ("4hourly_complete", 600), ("day", 1100)]:
            rows = db.scalars(
                select(Candle)
                .where(Candle.instrument_key == key, Candle.interval == interval, Candle.bar_time < utc(now))
                .order_by(Candle.bar_time.desc())
                .limit(limit)
            ).all()
            result[interval] = [(interval, as_row(row)) for row in reversed(rows)]
    return result
