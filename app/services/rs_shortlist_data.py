"""Bounded shared reads for RS setups. No broker history or order requests."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
import gzip
import hashlib
import json
import threading
import time

from .market_data_store import IST, epoch, minute_row
from .rs_trading_shortlist import RULES, candidate, source_end

_WORKER = ThreadPoolExecutor(max_workers=1, thread_name_prefix='rs-shortlist-local')
_LOCK = threading.Lock()
_HISTORY = {}; _PENDING = set(); _RATING_JOBS = {}
MAX_CANDLE_KEYS = RULES['maximum_candle_candidates']


def rating_snapshot(day):
    from .rs_strength import VERSION, load_snapshots
    try: saved = load_snapshots([day]).get(day)
    except Exception: return {}, 'Completed RS rating database unavailable; no ratings are inferred'
    if saved and saved.get('model_version') == VERSION and saved.get('as_of') == day:
        return saved, None
    with _LOCK:
        status = _RATING_JOBS.get(day, {})
        if time.monotonic()-status.get('attempt', -1e9) >= 60:
            _RATING_JOBS.clear()
            _RATING_JOBS[day] = {'attempt': time.monotonic(), 'message': 'Preparing completed RS ratings from stored daily candles'}
            _WORKER.submit(_prepare_ratings, day)
        warning = _RATING_JOBS.get(day, {}).get('message')
    return {}, warning or 'Completed RS ratings are preparing'


def _prepare_ratings(day):
    try:
        # These two reads are PostgreSQL only. The existing rating service uses
        # the same fixed reference universe and observed daily history.
        from app.db import SessionLocal
        from .chart_history import _read
        from .leader_daily.data import ratings_for
        start = datetime.fromisoformat(day).replace(tzinfo=IST)-timedelta(days=800)
        end = datetime.fromisoformat(day).replace(tzinfo=IST)+timedelta(days=1)
        benchmarks = {name: [row for _, row in _read(key, ('day',), start, end, SessionLocal, timeout_ms=1500)]
                      for name, key in [('nifty50', 'NSE_INDEX|Nifty 50'), ('nifty500', 'NSE_INDEX|Nifty 500')]}
        _, reason = ratings_for(day, benchmarks)
        message = reason or 'Completed RS ratings ready'
    except Exception:
        message = 'Completed RS reference / daily archive unavailable; existing data collection must finish before qualification'
    with _LOCK:
        if day in _RATING_JOBS: _RATING_JOBS[day]['message'] = message


def read_session_candles(keys, first, end, now, *, store=None, factory=None):
    """Read all selected keys together; hot complete minutes first, PG for gaps."""
    from .market_data_store import STORE
    from sqlalchemy import select, func, text
    from app.models import MarketArchiveEvent as Event, MarketArchivePayload as Payload
    from app.db import SessionLocal
    store = store or STORE; keys = sorted(set(keys)); result = {k: {} for k in keys}
    if not keys or end <= first: return {k: [] for k in keys}
    expected = int((end-first).total_seconds()/60)
    # No persistent archive mutation, repair queue or REST call from this view.
    with store.connect() as db:
        for offset in range(0, len(keys), 200):
            part = keys[offset:offset+200]
            query = 'SELECT instrument,at,payload,observed,source FROM candles WHERE instrument IN ('+','.join('?' for _ in part)+') AND at>=? AND at<? AND complete=1 AND observed<=? ORDER BY observed,source'
            for key, at, raw, observed, source in db.execute(query, (*part, first.timestamp(), end.timestamp(), now.timestamp())):
                row = minute_row(json.loads(raw))
                if row:
                    old = result[key].get(at)
                    priority = (source == 'rest', observed)
                    if old is None or priority >= old[0]: result[key][at] = (priority, row[1])
    missing = [k for k in keys if len(result[k]) != expected]
    warning = None
    if missing:
        ranked = select(Event.event_id, func.row_number().over(partition_by=(Event.instrument_key, Event.event_at),
            order_by=(Event.observed_at.desc(), Event.received_at.desc(), Event.event_id.desc())).label('version')).where(
                Event.kind == 'candle', Event.instrument_key.in_(missing), Event.interval == '1minute',
                Event.event_at >= first, Event.event_at < end, Event.complete.is_(True),
                Event.received_at <= now, Event.observed_at <= now).subquery()
        query = select(Event.instrument_key, Event.payload_sha, Payload.data).join(ranked, ranked.c.event_id == Event.event_id).join(
            Payload, Payload.sha256 == Event.payload_sha).where(ranked.c.version == 1).limit(len(missing)*expected)
        try:
            with (factory or SessionLocal)() as db:
                if db.bind.dialect.name == 'postgresql': db.execute(text("SET LOCAL statement_timeout = '1500ms'"))
                for key, sha, packed in db.execute(query):
                    raw = gzip.decompress(packed)
                    if hashlib.sha256(raw).hexdigest() != sha: continue
                    row = minute_row(json.loads(raw))
                    if row and first.timestamp() <= row[0] < end.timestamp():
                        result[key].setdefault(row[0], ((False, 0), row[1]))
        except Exception:
            # Available hot data remains usable; explicit minute coverage fails
            # closed for every incomplete symbol instead of painting candles.
            warning = 'PostgreSQL session-candle read is unavailable or timed out. Available shared minutes remain visible; incomplete setups stay blocked and retry automatically.'
    return {**{key: [v[1] for _, v in sorted(rows.items())] for key, rows in result.items()}, '_warning': warning}


def candles_for_today(today, ratings, now):
    groups = {d: {g['name']: g for g in today.get('groups', {}).get(d, [])} for d in ('sector', 'industry')}
    values = ratings.get('ratings') or {}; keys = []
    for stock in today.get('stocks', []):
        value = values.get(stock['symbol'])
        if not isinstance(value, (int, float)) or isinstance(value, bool) or not 1 <= value <= 99 or value != int(value): continue
        side = 'LONG' if value >= RULES['long_rs_min'] else 'SHORT' if value <= RULES['short_rs_max'] else None
        if not side: continue
        row = candidate(stock, side, value, ratings.get('as_of'), today['previous_session'], groups, now, today['phase'], today['benchmark'])
        if all(c['passed'] is True for c in row['checks'].values()): keys.append((stock['instrument_key'], abs(stock['excess_pp'])))
    # A fixed source budget protects the page and other strategy workers. Any
    # overflow remains visibly blocked, never silently dropped from the table.
    ordered = tuple(key for key, _ in sorted(keys, key=lambda x: (-x[1], x[0])))
    keys, overflow = ordered[:MAX_CANDLE_KEYS], ordered[MAX_CANDLE_KEYS:]
    first, end = source_end(now)
    if not keys or end <= first: return {}, False
    cache_key = (str(now.date()), end.isoformat(), tuple(sorted(keys)))
    with _LOCK:
        saved = _HISTORY.get(cache_key)
        if cache_key not in _PENDING and len(_PENDING) < 2 and (not saved or time.monotonic()-saved[0] > 15):
            _PENDING.add(cache_key)
            def load():
                try:
                    value = read_session_candles(keys, first, end, now)
                except Exception:
                    value = {'_warning': 'Stored session candles could not be read. No broker history request was started; automatic local-data retry is pending.'}
                try:
                    with _LOCK:
                        if len(_HISTORY) >= 2: _HISTORY.pop(next(iter(_HISTORY)))
                        _HISTORY[cache_key] = (time.monotonic(), value)
                finally:
                    with _LOCK: _PENDING.discard(cache_key)
            _WORKER.submit(load)
        return {**(saved[1] if saved else {}), **{key: None for key in overflow}}, not bool(saved)
