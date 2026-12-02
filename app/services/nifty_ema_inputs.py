"""Strict NIFTY spot 5m inputs, independent of the all-minute live gateway.

Reuse completed PostgreSQL/shared candles first. Repair missing *five-minute*
OHLC with bounded native provider reads, never synthetic minutes or futures.
"""
import copy
import hashlib
import threading
import time
from datetime import datetime, timedelta
from urllib.parse import quote

from .nifty_ema_option_model import IST, _stamp, _finite, completed_candles

KEY = 'NSE_INDEX|Nifty 50'
_LOCK = threading.RLock()
_REQUESTS = {}
_ARCHIVE = {}


def _cause(exc):
    status = getattr(getattr(exc, 'response', None), 'status_code', None)
    retry = getattr(exc, 'retry_after', None)
    seconds = _finite(retry) or (300 if status in (401, 403) else 60)
    return f'HTTP {status}' if status else type(exc).__name__, max(30, int(seconds))


def _notice(stage, exc):
    from .operations_monitor import error
    kind, retry = _cause(exc)
    error('nifty_ema_otm.inputs', type(exc).__name__, f'{stage}: {kind}; retry in at least {retry}s. No substitute prices used.')


def _parse(raw):
    rows = []
    for row in raw or []:
        try:
            if isinstance(row, dict):
                value = dict(row)
            else:
                value = dict(zip(('time', 'open', 'high', 'low', 'close', 'volume'), row[:6]))
            at = _stamp(value['time'])
            if any(isinstance(value.get(name), bool) for name in ('open', 'high', 'low', 'close')):
                continue
            prices = {name: _finite(value.get(name)) for name in ('open', 'high', 'low', 'close')}
            if any(v is None or v <= 0 for v in prices.values()):
                continue
            if not prices['low'] <= min(prices['open'], prices['close']) <= max(prices['open'], prices['close']) <= prices['high']:
                continue
            volume = _finite(value.get('volume')) or 0
            if volume < 0:
                continue
            rows.append({**value, **prices, 'time': at.isoformat(), 'volume': volume})
        except (KeyError, ValueError, TypeError, IndexError, OverflowError):
            continue
    return rows


def _projected(now):
    """One exact-instrument bounded read, without decoding original payloads."""
    from sqlalchemy import select, text
    from app.db import SessionLocal, database_workload
    from app.models import QueryableCandle
    from .candle_projection import ready, as_row
    first = now.replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=7)
    with database_workload('archive'), SessionLocal() as db:
        if db.get_bind().dialect.name == 'postgresql':
            db.execute(text("SET LOCAL statement_timeout = '2000ms'"))
        if not ready(db):
            return []
        rows = db.scalars(select(QueryableCandle).where(
            QueryableCandle.instrument_key == KEY, QueryableCandle.interval.in_(('5minute', '5minute_complete')),
            QueryableCandle.bar_time >= first, QueryableCandle.bar_time < now,
            QueryableCandle.observed_at <= now).order_by(QueryableCandle.bar_time).limit(4000)).all()
        return [(row.interval, as_row(row)) for row in rows]


def _local(now, minute_bars):
    from .market_data_store import STORE
    from .candle_cache import get_cached_candle_snapshot
    out, streamed = {}, {}
    try:
        STORE.demand([KEY], consumer='nifty-ema-otm-candles', priority=100, ttl=180)
        for bar in minute_bars(_parse(STORE.candles(KEY, now.date(), complete=True)), now):
            streamed[bar['time']] = bar
    except Exception as exc:
        _notice('Shared NIFTY candles', exc)
    try:
        saved = get_cached_candle_snapshot(KEY, '1minute')
        observed = saved.get('observed_at')
        if observed:
            values = (saved.get('payload', {}).get('data') or {}).get('candles') or []
            for bar in minute_bars(_parse(values), min(now, _stamp(observed))):
                out.setdefault(bar['time'], bar)
    except Exception as exc:
        _notice('Saved NIFTY candles', exc)
    with _LOCK:
        saved = _ARCHIVE.get(now.date())
    if not saved or time.monotonic() >= saved[0]:
        try:
            rows = _projected(now)
        except Exception as exc:
            _notice('PostgreSQL NIFTY candles', exc)
            rows = []
        saved = (time.monotonic() + 60, rows)
        with _LOCK:
            _ARCHIVE.clear()
            _ARCHIVE[now.date()] = saved
    # Stored history is read as 5-minute candles only; native provider 5m wins over rollups.
    rollups = completed_candles(_parse([r for interval, r in saved[1] if interval == '5minute_complete']), now)
    native = completed_candles(_parse([r for interval, r in saved[1] if interval == '5minute']), now)
    for bar in rollups + native:
        out[bar['time']] = bar
    return {**out, **streamed}


def _expected(now):
    from .market_candles import is_exchange_session
    today = now.date()
    history, current = set(), set()
    first = today - timedelta(days=7)
    for offset in range(8):
        day = first + timedelta(days=offset)
        if not is_exchange_session(day):
            continue
        start = datetime.combine(day, datetime.min.time(), IST).replace(hour=9, minute=15)
        target = current if day == today else history
        for i in range(75):
            at = start + timedelta(minutes=5 * i)
            if at + timedelta(minutes=5) <= now:
                target.add(at.isoformat())
    return history, current


def _native(client, now, first, last, expected):
    """At most one successful read per completed bar; failures retain backoff."""
    account = hashlib.sha256(str(getattr(client, 'access_token', '')).encode()).hexdigest()[:16]
    live = last == now.date()
    identity = (account, str(first), str(last))
    boundary = max(expected) if live and expected else 'warmup'
    with _LOCK:
        saved = _REQUESTS.get(identity)
    if saved and ((saved['ready'] and saved['boundary'] == boundary)
                  or (not saved['ready'] and time.monotonic() < saved['retry_at'])):
        return saved['rows'], saved['issue']
    local = copy.copy(client)
    local.history_resolution_seconds = 300
    local._force_history_refresh = bool(saved)
    encoded = quote(KEY, safe='')
    path = f'/historical-candle/intraday/{encoded}/5minute' if live else f'/historical-candle/{encoded}/5minute/{last}/{first}'
    retry, rows, issue = 60, [], None
    try:
        # A network response without cache metadata was observed no earlier than
        # request start. Cached forming candles cannot mature by wall-clock age.
        raw = local._request('GET', path)
        if not isinstance(raw, dict) or raw.get('status') == 'error' or raw.get('errors'):
            raise ValueError('Provider did not return usable NIFTY candles')
        cutoff = min(now, _stamp(raw['_history_observed_at'])) if raw.get('_history_observed_at') else now
        rows = [b for b in completed_candles(_parse((raw.get('data') or {}).get('candles')), cutoff)
                if first <= _stamp(b['time']).date() <= last]
        missing = expected - {b['time'] for b in rows}
        if missing:
            issue = f'Provider NIFTY 5-minute history is pending: {len(missing)} completed candles missing, first {min(missing)}'
    except Exception as exc:
        kind, retry = _cause(exc)
        issue = f'NIFTY {"current-session" if live else "EMA warm-up"} candles waiting: {kind}; automatic retry in at least {retry}s'
        _notice('Native NIFTY five-minute recovery', exc)
    with _LOCK:
        _REQUESTS[identity] = dict(rows=rows, issue=issue, ready=not issue, boundary=boundary,
                                   retry_at=time.monotonic() + retry)
        while len(_REQUESTS) > 200:
            _REQUESTS.pop(next(iter(_REQUESTS)))
    return rows, issue


def read(client, now, minute_bars):
    """Return trusted input only when the unchanged seven-day horizon is covered."""
    now = _stamp(now)
    known = _local(now, minute_bars)
    historical, current = _expected(now)
    sources, issues = ['recorded/shared completed candles'], []
    # Recover today's actual candle first, independently of older history.
    for expected, first, last, name in (
        (current, now.date(), now.date(), 'native five-minute session'),
        (historical, now.date() - timedelta(days=7), now.date() - timedelta(days=1), 'native five-minute warm-up')):
        if expected - known.keys():
            rows, issue = _native(client, now, first, last, expected)
            for bar in rows:
                known[bar['time']] = bar
            sources.append(name)
            if issue:
                issues.append(issue)
    missing_history, missing_current = historical - known.keys(), current - known.keys()
    expected = historical | current
    bars = [known[at] for at in sorted(expected & known.keys())]
    ready = not missing_history and not missing_current and len(bars) >= 35
    reason = None if ready else ('; '.join(issues) or f'NIFTY completed candles warming: {len(missing_current)} current and {len(missing_history)} warm-up candles missing')
    health = dict(state='ready' if ready else 'warming', instrument_key=KEY, interval='5minute',
                  sources=sources, latest_bar=bars[-1]['time'] if bars else None,
                  missing_current=len(missing_current), missing_warmup=len(missing_history), reason=reason,
                  checked_at=now.isoformat())
    # Retain partial real data in the sources for the next retry. Incomplete EMA
    # context is not usable for entries or structural/trailing exit calculations.
    return (bars if ready else []), health, reason
