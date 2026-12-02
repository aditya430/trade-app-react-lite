"""Intraday display only. Never updates confirmed ratings, rotation or alerts."""
from datetime import datetime, time
from math import isfinite
from statistics import median
import hashlib
import json
from uuid import uuid4
from concurrent.futures import ThreadPoolExecutor
from threading import BoundedSemaphore

from .market_data_store import IST, epoch
from .rs_groups import group_members

MAX_AGE = 90
MIN_COVERAGE = 70
_QUOTE_WORKERS = ThreadPoolExecutor(max_workers=2, thread_name_prefix='rs-today-quotes')
_QUOTE_SLOTS = BoundedSemaphore(2)


def number(value):
    try:
        value = float(value)
        return value if isfinite(value) and value > 0 else None
    except (ValueError, TypeError):
        return None


def session_phase(now, holidays):
    if now.weekday() >= 5 or now.date().isoformat() in holidays:
        return 'non_trading_day'
    clock = now.time().replace(tzinfo=None)
    return 'premarket' if clock < time(9, 15) else 'live' if clock < time(15, 30) else 'closed'


def observation(key, node, now, previous_close=None, phase='live'):
    node = node or {}
    at = epoch(node.get('timestamp'))
    traded = epoch(node.get('last_trade_time'))
    price = number(node.get('last_price'))
    today = now.date()
    current_session = at is not None and datetime.fromtimestamp(at, IST).date() == today
    prior = number((node.get('ohlc') or {}).get('close')) if current_session else None
    source = 'provider_previous_close' if prior is not None else 'stored_previous_session_close'
    prior = prior if prior is not None else number(previous_close)
    age = now.timestamp()-at if at is not None else None
    status, reason = 'available', None
    if not key:
        status, reason = 'unmapped', 'Cash instrument key unavailable.'
    elif phase in ('premarket', 'non_trading_day'):
        status, reason = 'awaiting_session', 'No regular-session observation for Today yet.'
    elif not price or at is None:
        status, reason = 'missing', 'A price with a provider quote timestamp is required.'
    elif age < -2:
        status, reason = 'invalid_timestamp', 'Provider quote timestamp is in the future.'
    elif not current_session:
        status, reason = 'wrong_session', 'The quote belongs to another session; it is not Today data.'
    elif traded and datetime.fromtimestamp(traded, IST).date() < today:
        status, reason = 'awaiting_trade', 'No trade recorded in today’s regular session.'
    elif phase == 'live' and age > MAX_AGE:
        status, reason = 'stale', f'Quote is older than {MAX_AGE} seconds; excluded from live calculations.'
    elif prior is None:
        status, reason = 'missing_previous_close', 'The exact previous-session close is unavailable.'
    return {'instrument_key': key, 'last_price': price, 'previous_close': prior,
            'previous_close_source': source if prior else None,
            'quote_at': datetime.fromtimestamp(at, IST).isoformat() if at else None,
            'last_trade_at': datetime.fromtimestamp(traded, IST).isoformat() if traded else None,
            'quote_age_seconds': max(0, age) if age is not None else None,
            'today_return_pct': (price/prior-1)*100 if status == 'available' else None,
            'status': status, 'reason': reason}


def build_today(symbols, instruments, quotes, histories, *, now, previous_session, benchmark,
                classify, phase='live'):
    from app.relative_strength_api import closes
    from .rs_benchmarks import BENCHMARKS
    benchmark_row = observation(BENCHMARKS[benchmark]['instrument_key'],
        quotes.get(BENCHMARKS[benchmark]['instrument_key']), now, phase=phase)
    benchmark_return = benchmark_row['today_return_pct']
    rows = []
    classifications = {s: classify(s) for s in symbols}
    for symbol in sorted(set(symbols)):
        key = instruments.get(symbol)
        node = quotes.get(key) or {}
        prior = None
        if not number((node.get('ohlc') or {}).get('close')):
            prior = closes(histories.get(symbol) or []).get(previous_session)
        row = {'symbol': symbol, **classifications[symbol],
               **observation(key, node, now, prior, phase)}
        value = row['today_return_pct']
        row['excess_pp'] = value-benchmark_return if value is not None and benchmark_return is not None else None
        rows.append(row)
    by_symbol = {row['symbol']: row for row in rows}
    groups = {}
    for dimension, baskets in group_members(symbols, classifications.get).items():
        result = []
        for name, basket in baskets.items():
            eligible = [by_symbol[s] for s in basket['symbols'] if by_symbol[s]['today_return_pct'] is not None]
            coverage = len(eligible)/len(basket['symbols'])*100
            qualified = bool(eligible) and coverage >= MIN_COVERAGE
            value = median(row['today_return_pct'] for row in eligible) if qualified else None
            result.append({'name': name, 'sector': basket['sector'], 'members': basket['symbols'],
                'count': len(eligible), 'total_stocks': len(basket['symbols']), 'coverage_pct': coverage,
                'advancing': sum(row['today_return_pct'] > 0 for row in eligible),
                'declining': sum(row['today_return_pct'] < 0 for row in eligible),
                'today_return_pct': value,
                'excess_pp': value-benchmark_return if value is not None and benchmark_return is not None else None,
                'oldest_quote_at': min((row['quote_at'] for row in eligible), default=None),
                'reason': None if qualified else f'{len(eligible)}/{len(basket["symbols"])} current quotes; at least {MIN_COVERAGE}% coverage is required.'})
        groups[dimension] = sorted(result, key=lambda r: (r['today_return_pct'] is None, -(r['today_return_pct'] or 0), r['name']))
    valid = [row for row in rows if row['today_return_pct'] is not None]
    ages = [r['quote_age_seconds'] for r in valid + ([benchmark_row] if benchmark_return is not None else [])]
    return {'mode': 'today_live', 'session_date': now.date().isoformat(), 'previous_session': previous_session,
            'generated_at': now.isoformat(), 'phase': phase, 'confirmed': False,
            'status': 'ok' if valid and len(valid) == len(rows) and benchmark_return is not None else 'partial' if valid else 'unavailable',
            'benchmark': {'key': benchmark, 'label': BENCHMARKS[benchmark]['name'], **benchmark_row},
            'stocks': sorted(rows, key=lambda r: (r['today_return_pct'] is None, -(r['today_return_pct'] or 0), r['symbol'])),
            'groups': groups, 'counts': {'total': len(rows), 'available': len(valid),
                'advancing': sum(r['today_return_pct'] > 0 for r in valid),
                'declining': sum(r['today_return_pct'] < 0 for r in valid),
                'unavailable': len(rows)-len(valid)}, 'max_quote_age_seconds': MAX_AGE,
            'fresh_for_seconds': max(0, MAX_AGE-max(ages)) if phase == 'live' and ages else 0,
            'method': 'Today = latest observed cash price / previous-session close − 1. Group return is the median of available constituent returns in the selected universe, with at least 70% current coverage. Themes overlap. Excess is the difference from today’s benchmark return in percentage points. These are intraday observations, not confirmed RS ratings or rotation states.'}


def read_quotes(keys, *, benchmark_key, now, phase, store=None, control=None, client_factory=None):
    """Shared stream first; one account-wide fallback batch per 30 seconds.

    Existing broker limits still apply. No retries or history downloads are
    started here; unavailable observations remain unavailable.
    """
    from .market_data_store import STORE
    from .broker_request_control import CONTROL
    from .upstox_client import UpstoxClient
    store, control = store or STORE, control or CONTROL
    keys = sorted(set(k for k in keys if k))
    quotes = store.quote_nodes(keys, max_age=86400)
    if phase == 'live':
        store.demand(keys, consumer='rs-today', priority=20, ttl=75)
    client = (client_factory or UpstoxClient)()
    account = hashlib.sha256(str(client.access_token or '').encode()).hexdigest()
    with control.connect() as db:
        for offset in range(0, len(keys), 400):
            batch = keys[offset:offset+400]
            if not batch:continue
            query = 'SELECT instrument,payload FROM quote_cache WHERE account=? AND instrument IN ('+','.join('?' for _ in batch)+')'
            for key, payload in db.execute(query, (account, *batch)):
                node = json.loads(payload)
                if (epoch(node.get('timestamp')) or 0) > (epoch(quotes.get(key, {}).get('timestamp')) or 0):quotes[key] = node
    missing = [key for key in keys if observation(key, quotes.get(key), now, 1, phase)['status'] != 'available']
    if phase != 'live' or not missing:return quotes, None
    if not client.is_authenticated():return quotes, 'The market-data connection is not authenticated. Renew the existing Upstox connection; no live prices are being invented.'
    lease = 'rs-today-rest:'+account
    if not store.lease(lease, uuid4().hex, ttl=30):return quotes, None
    with store.connect() as db:
        saved = db.execute('SELECT payload FROM health WHERE name=?', (lease,)).fetchone()
    cursor = int((json.loads(saved[0]) if saved else {}).get('cursor', 0)) % len(missing)
    ordered = missing[cursor:]+missing[:cursor]
    if benchmark_key in ordered:ordered = [benchmark_key]+[k for k in ordered if k != benchmark_key]
    batch = ordered[:500]
    if not _QUOTE_SLOTS.acquire(blocking=False):return quotes, 'Live quote recovery is already running. Available shared quotes remain visible.'
    def recover():
        error = None
        try:
            client.market_stream_subscribe = False
            # The broker adapter saves actual provider observations in its shared
            # quote cache. The next poll reads them; this response never waits
            # for the network or changes observations after serialization.
            response = client.get_market_quotes(batch)
            if response.get('status') == 'error' or response.get('errors'):raise ValueError('Quote provider unavailable')
        except Exception:
            error = 'Live quote recovery is pending or the shared request budget is cooling down.'
        finally:
            try:
                with store.connect() as db:
                    db.execute('INSERT INTO health VALUES (?,?) ON CONFLICT(name) DO UPDATE SET payload=excluded.payload',
                        (lease, json.dumps({'cursor': cursor+len(batch), 'error': error, 'checked_at': now.isoformat()})))
            finally:_QUOTE_SLOTS.release()
    try:_QUOTE_WORKERS.submit(recover)
    except Exception:
        _QUOTE_SLOTS.release()
    return quotes, 'Missing live quotes are warming in the background. Available shared observations are shown now; this view refreshes automatically.'
