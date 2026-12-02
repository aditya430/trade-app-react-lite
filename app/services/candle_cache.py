"""Disk-backed cache for Upstox historical candle API responses."""
from __future__ import annotations

import atexit
import hashlib
import json
import math
import os
import threading
import time
from collections import OrderedDict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from app.services.upstox_client import UpstoxClient

from app.lite_paths import STATE
CACHE_DIR = STATE / 'candles'
INTRADAY_TTL_SECONDS = 300
DAILY_TTL_SECONDS = 3600
INCOMPLETE_DAILY_TTL_SECONDS = 60
INTRADAY_CHUNK_DAYS = 30  # Upstox truncates long 1m windows; fetch in chunks
INTRADAY_1M_RETENTION_DAYS = 2  # 1m is a same-day input only; multi-day intraday history is 5minute
LIVE_MINUTE_INTERVALS = ("1minute", "5minute")  # intervals refreshed from the live 1m stream


def _stream_rows_for_interval(rows: list[list[Any]], interval: str) -> list[list[Any]]:
    """Live stream bars are 1-minute; roll them into completed 5-minute buckets when needed."""
    if str(interval) != "5minute":
        return rows
    buckets: dict[datetime, list[list[Any]]] = {}
    for row in rows:
        ts = _parse_candle_ts(row[0]) if isinstance(row, list) and row else None
        if ts is None:
            continue
        start = ts.replace(minute=ts.minute - ((ts.hour * 60 + ts.minute - 555) % 5), second=0, microsecond=0)
        buckets.setdefault(start, []).append(row)
    out = []
    for start in sorted(buckets):
        group = sorted(buckets[start], key=lambda r: str(r[0]))
        if len({str(r[0]) for r in group}) < 5:
            continue  # forming or gapped bucket; REST/rollup supplies it once complete
        out.append([start.isoformat(), group[0][1], max(float(r[2]) for r in group), min(float(r[3]) for r in group),
                    group[-1][4], sum(float(r[5] or 0) for r in group), group[-1][6] if len(group[-1]) > 6 else 0])
    return out
CANDLE_CACHE_DISK_FLUSH_SECONDS = max(
    300,
    int(os.getenv("CANDLE_CACHE_DISK_FLUSH_SECONDS", "3600")),
)
CANDLE_CACHE_MEMORY_MAX_ENTRIES = max(
    64,
    int(os.getenv("CANDLE_CACHE_MEMORY_MAX_ENTRIES", "512")),
)
CANDLE_CACHE_MEMORY_MAX_CANDLES = max(1,int(os.getenv('CANDLE_CACHE_MEMORY_MAX_CANDLES','250000')))

_MEMORY_CACHE_LOCK = threading.RLock()
_MEMORY_ENVELOPES: OrderedDict[str, dict[str, Any]] = OrderedDict()
_DIRTY_MEMORY_KEYS: set[str] = set()
_LAST_DISK_FLUSH_AT = time.monotonic()


def _cache_path(cache_key: str) -> Path:
    digest = hashlib.sha256(cache_key.encode("utf-8")).hexdigest()
    return CACHE_DIR / f"{digest}.json"


def _memory_key(path: Path) -> str:
    return str(path.absolute())


def _trim_memory_cache_locked() -> None:
    """Bound actual candle volume, not just keys; spill dirty data before eviction."""
    candles=sum(len(_candles_from_payload(value.get('payload'))) for value in _MEMORY_ENVELOPES.values())
    while len(_MEMORY_ENVELOPES) > CANDLE_CACHE_MEMORY_MAX_ENTRIES or candles>CANDLE_CACHE_MEMORY_MAX_CANDLES:
        clean_key = next(
            (key for key in _MEMORY_ENVELOPES if key not in _DIRTY_MEMORY_KEYS),
            None,
        )
        if clean_key is None:
            clean_key=next(iter(_MEMORY_ENVELOPES),None)
            if clean_key is None:return
            value=_MEMORY_ENVELOPES[clean_key]
            if not _write_cache_envelope(Path(clean_key),saved_at=float(value.get('saved_at',time.time())),
                    from_date=str(value.get('range_from') or ''),to_date=str(value.get('range_to') or ''),
                    payload=value.get('payload') or {'data':{'candles':[]}}):
                from .operations_monitor import count
                count('cache:candles:spill_failed')
                return  # Disk failure must never discard unflushed observations.
            _DIRTY_MEMORY_KEYS.discard(clean_key)
        value=_MEMORY_ENVELOPES.pop(clean_key,None)
        if value:candles-=len(_candles_from_payload(value.get('payload')))


def _load_cache_envelope(path: Path) -> dict[str, Any] | None:
    key = _memory_key(path)
    with _MEMORY_CACHE_LOCK:
        cached = _MEMORY_ENVELOPES.get(key)
        if cached is not None:
            _MEMORY_ENVELOPES.move_to_end(key)
            return cached

    envelope: dict[str, Any] | None = None
    if path.exists():
        try:
            loaded = json.loads(path.read_text())
            if isinstance(loaded, dict):
                envelope = loaded
        except Exception:
            envelope = None

    if envelope is not None:
        with _MEMORY_CACHE_LOCK:
            existing = _MEMORY_ENVELOPES.get(key)
            if existing is not None:
                return existing
            _MEMORY_ENVELOPES[key] = envelope
            _trim_memory_cache_locked()
    return envelope


def _remember_cache_envelope(
    path: Path,
    envelope: dict[str, Any],
    *,
    dirty: bool,
) -> None:
    key = _memory_key(path)
    with _MEMORY_CACHE_LOCK:
        _MEMORY_ENVELOPES[key] = envelope
        _MEMORY_ENVELOPES.move_to_end(key)
        if dirty:
            _DIRTY_MEMORY_KEYS.add(key)
        else:
            _DIRTY_MEMORY_KEYS.discard(key)
        _trim_memory_cache_locked()


def clear_candle_memory_cache() -> None:
    """Drop decoded envelopes; primarily useful for controlled restarts/tests."""
    with _MEMORY_CACHE_LOCK:
        _MEMORY_ENVELOPES.clear()
        _DIRTY_MEMORY_KEYS.clear()


def get_cached_session_candle_payload(
    instrument_key: str,
    *,
    session_date: date | None = None,
    interval: str = "5minute",
) -> dict[str, Any]:
    """Return cached+streamed 1m rows for one session without broker I/O.

    The lightweight PnF refresher runs between full scans. It must never turn
    into another 217-symbol REST scan, so this helper only reads the decoded
    candle cache populated by the normal collector and the in-process stream.
    """
    target_date = session_date or date.today()
    date_prefix = target_date.isoformat()
    path = _cache_path(_storage_cache_key(instrument_key, interval))
    envelope = _load_cache_envelope(path)
    cached_payload = envelope.get("payload") if isinstance(envelope, dict) else None

    stream_payload: dict[str, Any] | None = None
    verified_shared = False
    try:
        from app.services.streaming_candles import get_stream_candle_snapshot

        stream_snapshot=get_stream_candle_snapshot(instrument_key)
        stream_payload=_payload_from_candles(_stream_rows_for_interval(_candles_from_payload(stream_snapshot.get('payload')),interval))
        verified_shared=bool(stream_snapshot.get('verified_shared'))
    except Exception:
        stream_payload = None

    rows_by_timestamp: dict[str, list[Any]] = {}
    for row in ([] if verified_shared and target_date==datetime.now(timezone(timedelta(hours=5,minutes=30))).date() else _candles_from_payload(cached_payload)) + _candles_from_payload(stream_payload):
        if not isinstance(row, list) or not row:
            continue
        timestamp = str(row[0])
        if timestamp[:10] == date_prefix:
            rows_by_timestamp[timestamp] = row
    return _payload_from_candles([rows_by_timestamp[key] for key in sorted(rows_by_timestamp)])


def get_cached_candle_payload(instrument_key: str, interval: str) -> dict[str, Any]:
    """Read one decoded candle payload without freshness checks or broker I/O."""
    path = _cache_path(_storage_cache_key(instrument_key, interval))
    envelope = _load_cache_envelope(path)
    payload = envelope.get("payload") if isinstance(envelope, dict) else None
    return payload if isinstance(payload, dict) else _payload_from_candles([])


def get_cached_candle_snapshot(instrument_key: str, interval: str) -> dict[str, Any]:
    """Read payload and its observation cutoff from the same cache envelope.

    No freshness refresh or broker I/O. A missing/invalid timestamp remains
    unknown, so consumers can withhold the last potentially forming candle.
    Callers must treat the returned payload as read-only.
    """
    envelope = _load_cache_envelope(_cache_path(_storage_cache_key(instrument_key, interval)))
    payload = envelope.get("payload") if isinstance(envelope, dict) else None
    saved, observed = None, None
    try:
        value = envelope.get("saved_at") if isinstance(envelope, dict) else None
        if not isinstance(value, bool):
            number = float(value)
            if math.isfinite(number) and number > 0:
                observed = datetime.fromtimestamp(number, timezone.utc).isoformat()
                saved = number
    except (TypeError, ValueError, OverflowError, OSError):
        pass
    return {"payload": payload if isinstance(payload, dict) else _payload_from_candles([]),
            "saved_at": saved, "observed_at": observed}


def store_observed_candle_payload(instrument_key: str, interval: str,
                                 payload: dict[str, Any], observed_at: datetime) -> None:
    """Merge a successfully observed backfill without a second broker request.

    Uses the same deferred disk flush as streamed candles. An older observation
    cannot replace a newer cached candle at the same timestamp.
    """
    if observed_at.tzinfo is None:
        raise ValueError("Candle observation time must include a timezone")
    path = _cache_path(_storage_cache_key(instrument_key, interval))
    with _MEMORY_CACHE_LOCK:
        envelope = _load_cache_envelope(path) or {}
        saved = float(envelope.get("saved_at") or 0)
        observed = observed_at.timestamp()
        old = envelope.get("payload") or _payload_from_candles([])
        merged = merge_candle_payloads(old, payload) if observed >= saved else merge_candle_payloads(payload, old)
        rows = _candles_from_payload(merged)
        dates = sorted(str(row[0])[:10] for row in rows if row)
        _remember_cache_envelope(path, {"saved_at": max(saved, observed),
            "range_from": dates[0] if dates else "", "range_to": dates[-1] if dates else "",
            "payload": merged}, dirty=True)


def _ttl_for_interval(interval: str) -> int:
    return DAILY_TTL_SECONDS if str(interval).lower() in {"day", "1d", "daily"} else INTRADAY_TTL_SECONDS


def _storage_cache_key(instrument_key: str, interval: str) -> str:
    return f"{instrument_key}|{interval}"


def _parse_candle_ts(raw_ts: Any) -> datetime | None:
    try:
        return datetime.fromisoformat(str(raw_ts))
    except (TypeError, ValueError):
        return None


def _candles_from_payload(payload: dict[str, Any] | None) -> list[list[Any]]:
    return list(((payload or {}).get("data") or {}).get("candles") or [])


def _payload_from_candles(candles: list[list[Any]]) -> dict[str, Any]:
    return {"data": {"candles": candles}}


def _merge_candle_rows(existing: list[list[Any]], incoming: list[list[Any]]) -> list[list[Any]]:
    """Merge candle rows by timestamp, keeping the latest row for each ts."""
    merged: dict[str, list[Any]] = {}
    for row in existing + incoming:
        if not isinstance(row, list) or not row:
            continue
        merged[str(row[0])] = row
    return [merged[key] for key in sorted(merged.keys())]


def merge_candle_payloads(
    existing: dict[str, Any] | None,
    incoming: dict[str, Any] | None,
) -> dict[str, Any]:
    """Merge two Upstox candle payloads, deduplicating by candle timestamp."""
    merged_rows = _merge_candle_rows(
        _candles_from_payload(existing),
        _candles_from_payload(incoming),
    )
    return _payload_from_candles(merged_rows)


def last_candle_timestamp(payload: dict[str, Any] | None) -> datetime | None:
    """Return the newest candle timestamp in a payload, if any."""
    latest: datetime | None = None
    for row in _candles_from_payload(payload):
        ts = _parse_candle_ts(row[0] if row else None)
        if ts is not None and (latest is None or ts > latest):
            latest = ts
    return latest


def oldest_candle_timestamp(payload: dict[str, Any] | None) -> datetime | None:
    """Return the oldest candle timestamp in a payload, if any."""
    oldest: datetime | None = None
    for row in _candles_from_payload(payload):
        ts = _parse_candle_ts(row[0] if row else None)
        if ts is not None and (oldest is None or ts < oldest):
            oldest = ts
    return oldest


def _cache_covers_from_date(cached_payload: dict[str, Any] | None, from_date: str) -> bool:
    oldest = oldest_candle_timestamp(cached_payload)
    if oldest is None:
        return False
    try:
        return oldest.date() <= date.fromisoformat(from_date)
    except ValueError:
        return False


def filter_payload_by_date_range(
    payload: dict[str, Any] | None,
    from_date: str,
    to_date: str,
) -> dict[str, Any]:
    """Trim candle rows to the inclusive [from_date, to_date] window."""
    start = date.fromisoformat(from_date)
    end = date.fromisoformat(to_date)
    filtered: list[list[Any]] = []
    for row in _candles_from_payload(payload):
        ts = _parse_candle_ts(row[0] if row else None)
        if ts is None:
            continue
        candle_day = ts.date()
        if start <= candle_day <= end:
            filtered.append(row)
    return _payload_from_candles(filtered)


def _incremental_fetch_from(last_ts: datetime | None, requested_from: str) -> str:
    if last_ts is None:
        return requested_from
    incremental = last_ts.date().isoformat()
    return max(requested_from, incremental)


def _resolve_fetch_from(cached_payload: dict[str, Any] | None, requested_from: str) -> str:
    """Pick fetch start: backfill when cache is missing older history, else roll forward."""
    if not isinstance(cached_payload, dict):
        return requested_from
    try:
        requested = date.fromisoformat(requested_from)
    except ValueError:
        return requested_from
    oldest = oldest_candle_timestamp(cached_payload)
    if oldest is not None and requested < oldest.date():
        return requested_from
    return _incremental_fetch_from(last_candle_timestamp(cached_payload), requested_from)


def _date_range_inclusive_days(from_date: str, to_date: str) -> int:
    start = date.fromisoformat(from_date)
    end = date.fromisoformat(to_date)
    return (end - start).days + 1


def _fetch_historical_candles(
    client: UpstoxClient,
    instrument_key: str,
    interval: str,
    from_date: str,
    to_date: str,
) -> dict[str, Any]:
    """Fetch candles, chunking long 1m ranges to stay within Upstox window limits."""
    if (
        not str(interval).endswith("minute")
        or _date_range_inclusive_days(from_date, to_date) <= INTRADAY_CHUNK_DAYS
    ):
        return client.get_historical_candles(instrument_key, interval, from_date, to_date)

    start = date.fromisoformat(from_date)
    end = date.fromisoformat(to_date)
    merged: dict[str, Any] = {"data": {"candles": []}}
    cursor = start
    while cursor <= end:
        chunk_end = min(cursor + timedelta(days=INTRADAY_CHUNK_DAYS - 1), end)
        chunk_payload = client.get_historical_candles(
            instrument_key,
            interval,
            cursor.isoformat(),
            chunk_end.isoformat(),
        )
        merged = merge_candle_payloads(merged, chunk_payload)
        cursor = chunk_end + timedelta(days=1)
    return merged


def _session_cache_is_stale(cached_payload: dict[str, Any] | None, interval: str, to_date: str) -> bool:
    """Minute caches can look TTL-fresh while missing the current session."""
    if not str(interval).endswith("minute"):
        return False
    try:
        end = date.fromisoformat(to_date)
    except ValueError:
        return False
    if end < date.today():
        return False
    last = last_candle_timestamp(cached_payload)
    return last is None or last.date() < date.today()


def _stream_is_contiguous(
    cached_payload: dict[str, Any] | None,
    stream_payload: dict[str, Any] | None,
    tolerance_minutes: int = 2,
) -> bool:
    """True when stream bars continue the cached sequence without a REST gap."""
    cached_last = last_candle_timestamp(cached_payload)
    stream_first = oldest_candle_timestamp(stream_payload)
    if cached_last is None or stream_first is None:
        return False
    try:
        return stream_first <= cached_last + timedelta(minutes=tolerance_minutes)
    except TypeError:
        return False


def _write_cache_envelope(
    path: Path,
    *,
    saved_at: float,
    from_date: str,
    to_date: str,
    payload: dict[str, Any],
) -> bool:
    temporary_path = path.with_name(
        f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp"
    )
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary_path.write_text(
            json.dumps(
                {
                    "saved_at": saved_at,
                    "range_from": from_date,
                    "range_to": to_date,
                    "payload": payload,
                },
                separators=(",", ":"),
            )
        )
        temporary_path.replace(path)
        return True
    except Exception:
        try:
            temporary_path.unlink(missing_ok=True)
        except Exception:
            pass
        return False


def flush_candle_cache(*, force: bool = False) -> int:
    """Persist dirty WebSocket-merged envelopes in one controlled batch."""
    global _LAST_DISK_FLUSH_AT
    now = time.monotonic()
    with _MEMORY_CACHE_LOCK:
        if not force and now - _LAST_DISK_FLUSH_AT < CANDLE_CACHE_DISK_FLUSH_SECONDS:
            return 0
        dirty_keys = list(_DIRTY_MEMORY_KEYS)
        written = 0
        for key in dirty_keys:
            envelope = _MEMORY_ENVELOPES.get(key)
            if not isinstance(envelope, dict):
                _DIRTY_MEMORY_KEYS.discard(key)
                continue
            if _write_cache_envelope(
                Path(key),
                saved_at=float(envelope.get("saved_at", time.time())),
                from_date=str(envelope.get("range_from") or ""),
                to_date=str(envelope.get("range_to") or ""),
                payload=envelope.get("payload") or {"data": {"candles": []}},
            ):
                _DIRTY_MEMORY_KEYS.discard(key)
                written += 1
        _LAST_DISK_FLUSH_AT = now
        _trim_memory_cache_locked()
        return written


atexit.register(flush_candle_cache, force=True)


def get_historical_candles_cached(
    client: UpstoxClient,
    instrument_key: str,
    interval: str,
    from_date: str,
    to_date: str,
) -> dict[str, Any]:
    """Return candles from cache when fresh; otherwise fetch incrementally and merge."""
    if getattr(client, '_market_data_chart', False) is True:
        from .chart_history import chart_payload
        archived = chart_payload(instrument_key, interval, from_date, to_date, client=client)
        if archived is not None:
            return archived
        # Interactive reads must not wait for a broker timeout or a multi-range
        # backfill. Existing archive/recovery workers own missing downloads.
        saved = get_cached_candle_payload(instrument_key, interval) or {'data': {'candles': []}}
        return {**saved, '_chart_warning': 'Stored chart history is not available yet. Background data preparation must complete; this chart does not start foreground broker downloads.',
                '_chart_history': {'pending': False, 'coverage': 'cached_only'}}
    # Real broker clients use the cross-process live store. Legacy/testing
    # adapters retain the disk-cache path below. Do not let its older stream
    # continuity heuristic bypass the shared store's exact missing-minute check.
    if isinstance(client, UpstoxClient) and str(interval).endswith('minute') and to_date>=datetime.now(timezone(timedelta(hours=5,minutes=30))).date().isoformat():
        payload=client.get_historical_candles(instrument_key,interval,from_date,to_date)
        observed=payload.get('_cache_observed_at')
        if observed:store_observed_candle_payload(instrument_key,interval,payload,datetime.fromisoformat(observed))
        return payload
    cache_key = _storage_cache_key(instrument_key, interval)
    path = _cache_path(cache_key)
    ttl = _ttl_for_interval(interval)
    now = time.time()
    if str(interval) in LIVE_MINUTE_INTERVALS and to_date>=datetime.fromtimestamp(now,timezone(timedelta(hours=5,minutes=30))).date().isoformat():
        ttl=min(ttl,10)  # Strategies share completed-bar snapshots; interactive charts stay current.

    def captured_payload(payload, observed_at):
        # Pair the returned prices with this exact observation, even if another
        # caller refreshes the cache before the consumer finishes processing.
        result = filter_payload_by_date_range(payload, from_date, to_date)
        result["_cache_observed_at"] = datetime.fromtimestamp(observed_at, timezone.utc).isoformat() if observed_at > 0 else None
        return result

    envelope = _load_cache_envelope(path)

    cached_payload = envelope.get("payload") if isinstance(envelope, dict) else None
    saved_at = float(envelope.get("saved_at", 0)) if isinstance(envelope, dict) else 0.0
    if str(interval).lower() in {"day", "1d", "daily"} and isinstance(cached_payload, dict):
        from app.services.cash_daily_history import completed_day, IST

        local_now = datetime.fromtimestamp(now, IST)
        requested_end = date.fromisoformat(to_date)
        # A response fetched before the latest close was published must not
        # hide that close behind the normal one-hour daily cache lifetime.
        if requested_end >= local_now.date() - timedelta(days=7):
            target = min(requested_end, completed_day(local_now))
            target_present = any(
                (stamp.replace(tzinfo=IST) if stamp.tzinfo is None else stamp.astimezone(IST)).date() == target
                for row in _candles_from_payload(cached_payload)
                if row and (stamp := _parse_candle_ts(row[0])) is not None
            )
            target_close = datetime.combine(target, datetime.min.time(), tzinfo=IST).replace(hour=15, minute=30)
            if not target_present or saved_at < target_close.timestamp():
                ttl = min(ttl, INCOMPLETE_DAILY_TTL_SECONDS)

    stream_payload: dict[str, Any] | None = None
    stream_rows: list[list[Any]] = []
    stream_fresh = False
    stream_contiguous = False
    stream_changed = False
    stream_observed_at = None
    if str(interval) in LIVE_MINUTE_INTERVALS:
        try:
            from app.services.streaming_candles import get_stream_candle_snapshot

            stream_snapshot = get_stream_candle_snapshot(instrument_key)
            stream_payload = _payload_from_candles(_stream_rows_for_interval(_candles_from_payload(stream_snapshot.get("payload")), interval))
            received_at = stream_snapshot.get("received_at")
            if received_at:
                stream_observed_at = min(now, datetime.fromisoformat(received_at).timestamp())
            stream_fresh = bool(stream_snapshot.get("fresh") and _candles_from_payload(stream_payload))
            stream_contiguous = stream_fresh and _stream_is_contiguous(cached_payload, stream_payload, 2 if str(interval) == "1minute" else 10)
            if stream_fresh:
                stream_rows = _candles_from_payload(stream_payload)
                stream_signature = (
                    len(stream_rows),
                    tuple(stream_rows[-1]) if stream_rows else (),
                )
                previous_signature = envelope.get("_stream_signature") if isinstance(envelope, dict) else None
                if stream_signature != previous_signature:
                    cached_payload = merge_candle_payloads(cached_payload, stream_payload)
                    stream_changed = True
        except Exception:
            stream_payload = None
            stream_fresh = False
            stream_contiguous = False

    # A fresh continuous stream replaces repeated intraday REST refreshes. The
    # first cycle after a process restart still backfills via REST because the
    # in-memory stream cannot prove coverage of the intervening minutes.
    if (
        stream_fresh
        and stream_contiguous
        and isinstance(cached_payload, dict)
        and _cache_covers_from_date(cached_payload, from_date)
        and not _session_cache_is_stale(cached_payload, interval, to_date)
    ):
        cached_payload = trim_payload_to_retention_days(cached_payload, INTRADAY_1M_RETENTION_DAYS)
        memory_envelope = {
            "saved_at": stream_observed_at or 0.0,
            "range_from": from_date,
            "range_to": to_date,
            "payload": cached_payload,
            "_stream_signature": (
                len(stream_rows),
                tuple(stream_rows[-1]) if stream_rows else (),
            ),
        }
        _remember_cache_envelope(
            path,
            memory_envelope,
            dirty=stream_changed,
        )
        return captured_payload(cached_payload, memory_envelope["saved_at"])

    if isinstance(cached_payload, dict) and now - saved_at <= ttl and not stream_fresh:
        if _cache_covers_from_date(cached_payload, from_date) and not _session_cache_is_stale(
            cached_payload, interval, to_date
        ):
            return captured_payload(cached_payload, saved_at)

    fetch_from = min(_resolve_fetch_from(cached_payload, from_date), to_date)

    incoming = _fetch_historical_candles(client, instrument_key, interval, fetch_from, to_date)
    merged_payload = (
        merge_candle_payloads(cached_payload, incoming)
        if isinstance(cached_payload, dict)
        else incoming
    )
    if stream_payload:
        merged_payload = merge_candle_payloads(merged_payload, stream_payload)
    # Stream rows overwrite REST rows in the merged payload. Preserve their
    # capture time so a previously forming row cannot age into a final candle.
    observed_at = min(now, stream_observed_at) if stream_payload and stream_observed_at else now
    if stream_payload and not stream_observed_at:
        observed_at = 0.0
    if str(interval) == "1minute":
        merged_payload = trim_payload_to_retention_days(merged_payload, INTRADAY_1M_RETENTION_DAYS)

    _write_cache_envelope(
        path,
        saved_at=observed_at,
        from_date=from_date,
        to_date=to_date,
        payload=merged_payload,
    )
    memory_envelope = {
        "saved_at": observed_at,
        "range_from": from_date,
        "range_to": to_date,
        "payload": merged_payload,
    }
    if stream_rows:
        memory_envelope["_stream_signature"] = (
            len(stream_rows),
            tuple(stream_rows[-1]),
        )
    _remember_cache_envelope(
        path,
        memory_envelope,
        dirty=False,
    )

    return captured_payload(merged_payload, observed_at)


SESSION_MINUTES = 375  # 09:15-15:29 IST one-minute bars
SESSION_BARS = {"1minute": 375, "5minute": 75}
_IST = timezone(timedelta(hours=5, minutes=30))


def incomplete_minute_sessions(payload: dict[str, Any] | None, since: date, until: date, bars: int = SESSION_BARS["5minute"]) -> list[date]:
    """Past weekdays in [since, until] whose intraday session (default 75 five-minute bars) is not complete.

    The incremental fetch only rolls forward from the newest cached bar, so a
    collector outage (Upstox timeouts, Mac asleep) leaves permanent holes in
    earlier sessions. Days with no bars at all are included (holidays then
    simply fetch nothing).
    """
    counts: dict[date, int] = {}
    for row in _candles_from_payload(payload):
        ts = _parse_candle_ts(row[0]) if isinstance(row, list) and row else None
        if ts is not None and ts.tzinfo is not None:
            day = ts.astimezone(_IST).date()
            counts[day] = counts.get(day, 0) + 1
    days, cursor = [], since
    while cursor <= until:
        if cursor.weekday() < 5 and counts.get(cursor, 0) < bars:
            days.append(cursor)
        cursor += timedelta(days=1)
    return days


def repair_minute_candle_gaps(
    client: UpstoxClient,
    instrument_key: str,
    *,
    since: date,
    until: date | None = None,
    interval: str = "5minute",
) -> int:
    """Refetch incomplete intraday (default 5-minute) sessions and merge them into the cache.

    Returns the number of bars added. Today is included, because a network
    drop mid-session leaves holes the forward-only fetch never revisits; only
    its completed minutes are merged. The envelope's observation time is kept.
    """
    now = datetime.now(_IST)
    step = 5 if interval == "5minute" else 1
    # Only bars whose period has ended count as completed.
    current_minute = now.replace(second=0, microsecond=0) - timedelta(minutes=step - 1)
    until = until or now.date()
    path = _cache_path(_storage_cache_key(instrument_key, interval))
    envelope = _load_cache_envelope(path)
    if not isinstance(envelope, dict):
        return 0
    payload = envelope.get("payload") if isinstance(envelope.get("payload"), dict) else _payload_from_candles([])
    before = len(_candles_from_payload(payload))
    for day in incomplete_minute_sessions(payload, since, until, SESSION_BARS.get(interval, 75)):
        incoming = client.get_historical_candles(instrument_key, interval, day.isoformat(), day.isoformat())
        if day == now.date():
            completed = [row for row in _candles_from_payload(incoming)
                         if isinstance(row, list) and row and (ts := _parse_candle_ts(row[0])) is not None
                         and ts.tzinfo is not None and ts < current_minute]
            incoming = _payload_from_candles(completed)
        payload = merge_candle_payloads(payload, incoming)
    added = len(_candles_from_payload(payload)) - before
    if added <= 0:
        return 0
    repaired = {**envelope, "payload": payload}
    _write_cache_envelope(
        path,
        saved_at=float(envelope.get("saved_at") or 0.0),
        from_date=str(envelope.get("range_from") or ""),
        to_date=str(envelope.get("range_to") or ""),
        payload=payload,
    )
    _remember_cache_envelope(path, repaired, dirty=False)
    return added


def trim_payload_to_retention_days(payload: dict[str, Any], retention_days: int) -> dict[str, Any]:
    """Drop 1m rows older than retention_days (calendar) from a candle payload."""
    if retention_days <= 0:
        return payload
    cutoff = date.today() - timedelta(days=retention_days)
    trimmed: list[list[Any]] = []
    for row in _candles_from_payload(payload):
        ts = _parse_candle_ts(row[0] if row else None)
        if ts is None:
            continue
        if ts.date() >= cutoff:
            trimmed.append(row)
    return _payload_from_candles(trimmed)
