"""Read-only daily price change from the existing exact-instrument quote store."""
import math
from datetime import datetime
from sqlite3 import Error as StoreError

SCANNERS = frozenset({'futuresMomentum', 'leaderPullback21'})
OPEN_FIELDS = ('holdings', 'open_positions', 'open_trades')


def number(value):
    try:
        value = float(value) if not isinstance(value, bool) else None
        return value if value is not None and math.isfinite(value) and value > 0 else None
    except (ValueError, TypeError):
        return None


def instrument(row, scanner):
    snapshot = row.get('entry_snapshot') if isinstance(row.get('entry_snapshot'), dict) else {}
    if scanner == 'breakoutScanner':
        # This legacy book is marked on cash; a nearest future is not its basis.
        candidates = [row.get('cash_instrument_key'), row.get('instrument_key')]
        for source in (row, snapshot):
            for name in ('paper_quote', 'entry_quote', 'exit_quote'):
                quote = source.get(name) if isinstance(source.get(name), dict) else {}
                candidates.append(quote.get('instrument_key'))
        key = next((value for value in candidates if isinstance(value, str)
                    and value.startswith(('NSE_EQ|', 'BSE_EQ|'))), None)
        if key:
            return key
        # Only saved, unambiguous ISIN references; no provider/catalogue fetch.
        from .cash_instruments import references
        try:
            keys = references().get(str(row.get('symbol') or '').upper(), set())
            return next(iter(keys)) if len(keys) == 1 else None
        except OSError:
            return None
    contract = row.get('contract') or row.get('entry_contract') or {}
    contract = contract if isinstance(contract, dict) else {}
    key = row.get('futures_instrument_key') or snapshot.get('futures_instrument_key') or contract.get('instrument_key') or row.get('instrument_key')
    return key if isinstance(key, str) and key.startswith(('NSE_FO|', 'BSE_FO|')) else None


def quote_change(node, key, now):
    from .market_data_store import IST, epoch
    raw = node if isinstance(node, dict) else {}
    observed = raw.get('paper_observation') if isinstance(raw.get('paper_observation'), dict) else raw
    token = observed.get('instrument_key') or raw.get('instrument_token')
    at = epoch(observed.get('quoted_at') or raw.get('timestamp'))
    if token and token != key:
        return None, None, 'Quote does not match the position instrument.'
    if at is None or at > now.timestamp() + 1 or datetime.fromtimestamp(at, IST).date() != now.date():
        return None, None, 'No quote from today is available for this instrument.'
    ltp = number(raw.get('last_price')) or number(observed.get('ltp'))
    previous = number((raw.get('ohlc') or {}).get('close')) or number(observed.get('previous_close'))
    if ltp is None or previous is None:
        return None, None, 'Daily change needs a last price and previous session close for this instrument.'
    return round((ltp / previous - 1) * 100, 2), datetime.fromtimestamp(at, IST).isoformat(), None


def overlay(payload, scanner, *, now=None):
    """Copy display rows only. No broker calls, subscriptions, writes or P&L edits."""
    if scanner not in SCANNERS or not isinstance(payload, dict):
        return payload
    from .market_data_store import IST, STORE
    now = now or datetime.now(IST)
    rows = [row for field in OPEN_FIELDS for row in (payload.get(field) or []) if isinstance(row, dict)]
    identities = {id(row): instrument(row, scanner) for row in rows}
    keys = {key for key in identities.values() if key}
    try:
        nodes = STORE.quote_nodes(keys, max_age=86400) if keys else {}
    except (OSError, RuntimeError, StoreError):
        nodes = {}
    metrics = {key: quote_change(nodes.get(key), key, now) for key in keys}
    copies = {}
    for row in rows:
        key = identities[id(row)]
        expiry = row.get('futures_expiry') or row.get('expiry')
        value, at, reason = metrics.get(key, (None, None, 'The exact price instrument is unavailable.'))
        if key and '_FO|' in key and expiry and str(expiry)[:10] < now.date().isoformat():
            value, at, reason = None, None, 'The recorded futures contract has expired.'
        copies[id(row)] = {**row, 'daily_change_pct': value, 'daily_change_at': at,
                           'daily_change_basis': 'cash' if scanner == 'breakoutScanner' else 'futures',
                           'daily_change_reason': reason}
    return {**payload, **{field: [copies.get(id(row), row) for row in payload[field]]
                         for field in OPEN_FIELDS if isinstance(payload.get(field), list)}}
