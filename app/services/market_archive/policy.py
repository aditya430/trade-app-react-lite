"""One persistence policy. This never changes live quotes or strategy rules."""
from datetime import datetime, timedelta, timezone
import copy
import hashlib
import json
import threading

from sqlalchemy import inspect, select
from app.models import ArchiveMaintenanceState as State, ArchiveSample, ArchiveRetention

VERSION = 'bounded-intraday-v2'
MIGRATION = 'w2x3y4z5a6b7'
# Daily history and trade evidence are permanent; routine intraday data is bounded.
DEFAULTS = dict(automatic_cleanup=True, diagnostic_capture=False, raw_days=7,
                routine_days=7, quote_days=30, detail_days=90, sample_minutes=5)
CATEGORIES = {'raw_feed': 'Original diagnostic feed packets',
              'routine_snapshot': 'Routine application snapshots',
              'forming_candle': 'Old forming-candle revisions',
              'quote': 'General quote / OI / volume observations',
              'detailed_quote': 'Armed / open-contract quote history',
              'option_chain': 'Sampled option chains',
              'payload_part': 'Unneeded multipart receipt metadata',
              'raw_quote_response': 'Original quote / chain responses',
              'minute_candle': '1-minute candles / legacy copies (2 days)',
              'intraday_candle': '5-minute and other intraday candles (35 days)',
              'intraday_response': 'Projected intraday broker-response copies'}
CANDLE_CATEGORIES = {'minute_candle', 'intraday_candle', 'intraday_response'}
RETENTION_NOTE = '1-minute: 2 days; 5-minute and other intraday: 35 days; daily/weekly/monthly history and protected trade/research evidence: permanent'
_CACHE = {'ready': False, 'revision': 0, 'settings': dict(DEFAULTS)}
_LOCK = threading.Lock()


def utc(value):
    return value.replace(tzinfo=timezone.utc) if value and value.tzinfo is None else value


def digest(value):
    return hashlib.sha256(json.dumps(value, default=str, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def ready(db):
    return inspect(db.bind).has_table(State.__tablename__)


def read(db):
    row = db.get(State, 'policy')
    value = row.payload if row else {}
    return {'version': value.get('version'), 'revision': int(value.get('revision', 0)), 'settings': {**DEFAULTS, **value.get('settings', {})}}


def cached():
    with _LOCK:
        return copy.deepcopy(_CACHE)


def refresh(factory):
    global _CACHE
    try:
        with factory() as db:
            value = {'ready': True, **read(db)} if ready(db) else {'ready': False, 'revision': 0, 'settings': dict(DEFAULTS)}
    except Exception:
        # Keep the last verified policy during a DB interruption. The durable
        # outbox continues; cleanup requires a healthy database independently.
        return cached()
    with _LOCK:
        _CACHE = value
    return copy.deepcopy(value)


def validate(settings):
    if not isinstance(settings, dict) or set(settings) - set(DEFAULTS):
        raise ValueError('Choose only the supported archive retention settings')
    out = {**DEFAULTS, **settings}
    for key in ('automatic_cleanup', 'diagnostic_capture'):
        if type(out[key]) is not bool:
            raise ValueError(f'{key} must be true or false')
    for key in ('raw_days', 'routine_days', 'quote_days', 'detail_days'):
        if type(out[key]) is not int or not 7 <= out[key] <= 3650:
            raise ValueError('Retention must be a whole number between 7 and 3650 days')
    if out['sample_minutes'] != 5 or type(out['sample_minutes']) is not int:
        raise ValueError('The shared background sampling interval is five minutes')
    return out


def classify(kind, context=None, complete=None, interval=None):
    """An allow-list: unknown periods, daily history and evidence stay permanent."""
    ctx = context or {}
    if ctx.get('archive_keep') or kind in ('trade_evidence', 'decision_evidence'):
        return None
    if kind == 'candle':
        if complete is False:return 'forming_candle'
        if complete is True:
            from app.services.candle_retention import retention_days, ONE_MINUTE_DAYS
            days = retention_days(interval)
            if days is not None:return 'minute_candle' if days == ONE_MINUTE_DAYS else 'intraday_candle'
        return None
    if kind == 'legacy_candle':
        return classify('candle', ctx, ctx.get('complete'), interval)
    if kind == 'feed_frame':
        return 'raw_feed'
    if kind == 'payload_part':return 'payload_part'
    if kind == 'quote':
        return 'detailed_quote' if ctx.get('archive_detail') else 'quote'
    if kind == 'option_chain':
        return 'option_chain'
    if kind == 'app_snapshot' and ctx.get('archive_routine') is True:
        return 'routine_snapshot'
    # Strategy responses are restored only from the newest copy per strategy;
    # trade lifecycle evidence is recorded separately and stays permanent.
    if kind == 'strategy_snapshot':
        return 'routine_snapshot'
    if kind == 'rest_response' and ctx.get('archive_projected') is True:
        path = ctx.get('path', '')
        if 'market-quote/' in path or path.startswith('/option/chain'):
            return 'raw_quote_response'
        from app.services.candle_requests import parse_request
        from app.services.candle_retention import retention_days
        request = parse_request(path)
        if request and retention_days(request['interval']) is not None and ctx.get('archive_candle_end_at'):
            return 'intraday_response'
    return None


def expiration(category, at, settings, *, event_at=None, interval=None, context=None):
    if category in CANDLE_CATEGORIES:
        from app.services.candle_retention import retention_days, ONE_MINUTE_DAYS, INTRADAY_DAYS
        if category == 'intraday_response':
            context = context or {}
            from .protection import at as parse_time
            anchor = parse_time(context.get('archive_candle_end_at'))
            days = retention_days(context.get('archive_candle_interval'))
        else:
            anchor = utc(event_at)
            days = ONE_MINUTE_DAYS if category == 'minute_candle' else INTRADAY_DAYS
        # Never certify an expiry for an unknown bar timestamp.
        if anchor is None or days is None:return None
        expires = anchor + timedelta(days=days)
        return min(expires, utc(at) + timedelta(days=settings['raw_days'])) if category == 'intraday_response' else expires
    key = {'raw_feed': 'raw_days', 'routine_snapshot': 'routine_days',
           'forming_candle': 'routine_days', 'quote': 'quote_days',
           'detailed_quote': 'detail_days', 'option_chain': 'quote_days',
           'raw_quote_response': 'raw_days', 'payload_part':'raw_days'}[category]
    return utc(at) + timedelta(days=settings[key])


def annotate(db, event, settings):
    category = classify(event.kind, event.context, event.complete, event.interval)
    if category:
        expires = expiration(category, event.received_at, settings, event_at=event.event_at, interval=event.interval, context=event.context)
        if expires is None:return
        from .writer import bulk
        bulk(db, ArchiveRetention.__table__, [dict(event_id=event.event_id, category=category,
             expires_at=expires)], 'event_id')


def sampled(db, identity, at, value, seconds=300):
    """Persistent selection under the export transaction; no clock fabrication."""
    key = digest(identity); at = utc(at); sha = digest(value)
    cache=db.info.setdefault('archive_sampled',{})
    row = db.get(ArchiveSample, key) if key not in cache else None
    old=cache.get(key) or ((utc(row.observed_at),row.digest) if row else None)
    if old:
        previous,previous_sha=old
        if at<previous or seconds>0 and (at-previous).total_seconds()<seconds or at==previous and sha==previous_sha:
            return False
    from sqlalchemy.dialects.postgresql import insert as pg_insert
    from sqlalchemy.dialects.sqlite import insert as sqlite_insert
    insert=pg_insert if db.bind.dialect.name=='postgresql' else sqlite_insert
    db.execute(insert(ArchiveSample).values(key=key,observed_at=at,digest=sha).on_conflict_do_update(
        index_elements=['key'],set_={'observed_at':at,'digest':sha}))
    cache[key]=(at,sha)
    return True


_VOLATILE = {'ltp', 'last_price', 'current_price', 'pnl', 'pnl_inr', 'net_pnl', 'net_pnl_inr',
             'unrealized_pnl', 'unrealized_pnl_inr', 'updated_at', 'checked_at', 'generated_at',
             'quoted_at', 'quote', 'quotes', 'last_quote', 'cash_quote', 'option_quotes',
             'history_status', 'preparation', 'data_errors', 'heartbeat', 'checked', 'synced_at',
             'observed_at', 'monitoring', 'price_stale', 'quote_stale', 'last_seen_at',
             'change_pct', 'return_pct', 'unrealized_return_pct', 'daily_change_pct',
             'futures_ltp', 'premium_ltp', 'underlying_ltp', 'as_of'}


def meaningful(value):
    if isinstance(value, dict):
        frozen={'entry_quote','exit_quote','entry_snapshot','exit_snapshot','signal_at_entry','fills'}
        return {k: (v if k in frozen else meaningful(v)) for k, v in value.items()
                if k not in _VOLATILE and not k.endswith('_last_price') and 'pnl' not in k.lower()}
    if isinstance(value, list):
        return [meaningful(v) for v in value]
    return value


def state_is_evidence(key, value):
    if any(word in key.lower() for word in ('settings', 'parameter', 'audit', 'research', 'revaluation', 'trade_log', 'trade_history', 'paper_execution')):
        return True
    def visit(node):
        if isinstance(node, dict):
            if any(k in node for k in ('entry_quote', 'exit_quote', 'fills', 'entry_snapshot', 'exit_snapshot', 'open_positions', 'closed_trades', 'holdings')):
                return True
            return any(visit(v) for k, v in node.items() if k in ('open_positions', 'closed_trades', 'holdings', 'positions', 'books', 'trades', 'legs', 'portfolio'))
        return isinstance(node, list) and any(visit(v) for v in node)
    return visit(value)


def trade_records(value, path=''):
    """Evidence deltas avoid repeatedly storing a book's entire closed ledger."""
    names={'open_positions','closed_trades','holdings','trades','positions','legs','fills'}
    if not isinstance(value,dict):return
    for key,part in value.items():
        if key in names and isinstance(part,(list,dict)):
            rows=part.items() if isinstance(part,dict) else enumerate(part)
            for ident,record in rows:
                if isinstance(record,dict):yield path+key, str(ident), record
        elif key in ('portfolio','books') or isinstance(part,dict) and key not in ('evaluations','setups','watchlist','analytics','settings','parameters','quotes'):
            if isinstance(part,dict):yield from trade_records(part,path+key+'.')
