"""Live paper execution policy and durable, bounded missing-price attention.

Research must not enter ``paper_cycle``. Manual observations are current, exact-
instrument quotes, not permission to bypass a strategy's signal/risk/depth gates.
They expire after 15 seconds and never repair an old ledger retrospectively.
"""
from __future__ import annotations

import copy
import functools
import hashlib
import logging
import math
from contextvars import ContextVar
from datetime import datetime, time, timedelta
from uuid import UUID
from zoneinfo import ZoneInfo

IST = ZoneInfo('Asia/Kolkata')
MAX_AGE_SECONDS = 15
PREFIX = 'paper_execution_attention_v1:'
MANUAL_PREFIX = 'paper_execution_observations_v1:'
POLICY = 'live-paper-quote-v1'
_CYCLE = ContextVar('paper_execution_cycle', default=None)
LOG = logging.getLogger(__name__)


def in_live_cycle():return _CYCLE.get() is not None


def timestamp(value):
    try:
        t = value if isinstance(value, datetime) else datetime.fromisoformat(str(value).replace('Z', '+00:00'))
        return t.astimezone(IST) if t.tzinfo else None
    except (ValueError, TypeError, OverflowError):
        return None


def positive(value):
    if isinstance(value, bool): return None
    try:
        n = float(value)
        return n if math.isfinite(n) and n > 0 else None
    except (ValueError, TypeError, OverflowError): return None


def in_session(now):
    now = timestamp(now)
    return bool(now and now.weekday() < 5 and time(9, 15) <= now.time().replace(tzinfo=None) < time(15, 30))


def key_of(q):
    return str((q or {}).get('instrument_key') or (q or {}).get('instrument_token') or '')


def fresh(q, now, max_age=MAX_AGE_SECONDS, *, key=None, report=False):
    """Provider observation time only. Naive, future and wrong-contract quotes fail."""
    now, at = timestamp(now), timestamp((q or {}).get('quoted_at'))
    valid = bool(now and at and (not key or key_of(q) == key)
                 and 0 <= (now-at).total_seconds() <= min(float(max_age), MAX_AGE_SECONDS)
                 and at.date() == now.date())
    if report and not valid and _CYCLE.get() and key_of(q):
        unavailable(q,now,'Current provider quote unavailable, stale or future-dated; no fill recorded',
                    key=key,side='bid' if '_FO|' in key_of(q) else 'ltp')
    return valid


def observation(q, now, *, key=None):
    """Use an explicitly attested observation only inside the selected live book."""
    ctx = _CYCLE.get()
    key = key or key_of(q)
    if not ctx or not key: return q or {}
    if market_observation(q,now,key):return q
    manual = ctx['manual'].get(key)
    if manual and fresh(manual, now, key=key):
        # Preserve quote evidence in callers which store their original dict.
        if isinstance(q, dict): q.clear(); q.update(copy.deepcopy(manual)); return q
        return copy.deepcopy(manual)
    return q or {}


def market_observation(q,now,key):
    if not q or q.get('source')=='manual_current_price' or not fresh(q,now,key=key):return False
    if key.startswith(('NSE_INDEX|','BSE_INDEX|','NSE_EQ|','BSE_EQ|')):return positive(q.get('ltp')) is not None
    bid,ask=positive(q.get('bid')),positive(q.get('ask'))
    return bool(bid and ask and bid<=ask and positive(q.get('bid_qty')) and positive(q.get('ask_qty')))


def provider_overlay(nodes, keys, now):
    """Adapt attested observations to the existing read-only quote adapter shape."""
    result = dict(nodes)
    ctx = _CYCLE.get()
    if not ctx: return result
    for key in keys:
        q = ctx['manual'].get(key)
        node=result.get(key,{})
        depth=node.get('depth') or {}
        from .market_quote_timestamp import quote_timestamp
        live=dict(instrument_key=key,quoted_at=quote_timestamp(node.get('timestamp')),ltp=node.get('last_price'),
                  bid=((depth.get('buy') or [{}])[0]).get('price'),ask=((depth.get('sell') or [{}])[0]).get('price'),
                  bid_qty=((depth.get('buy') or [{}])[0]).get('quantity'),ask_qty=((depth.get('sell') or [{}])[0]).get('quantity'))
        if q and fresh(q, now, key=key) and not market_observation(live,now,key):
            result[key] = dict(instrument_token=key, timestamp=q['quoted_at'], last_price=q.get('ltp'),
                depth={'buy':[{'price':q.get('bid'),'quantity':q.get('bid_qty')}],
                       'sell':[{'price':q.get('ask'),'quantity':q.get('ask_qty')}]}, paper_observation=copy.deepcopy(q))
    return result


def live_quote(key, now, *, side='ltp', quantity=0, after=None):
    """Legacy execution bridge; uses the same shared stream/REST cache, never history."""
    from app.services.monthly_options_data import _quotes
    from app.services.upstox_client import UpstoxClient
    try: q = _quotes(UpstoxClient(), [key]).get(key, {'instrument_key':key})
    except Exception: q = {'instrument_key':key}
    # A REST observation can arrive after the caller captured its cycle time.
    # Validate against the post-I/O clock; that is never a future quote allowance.
    checked = datetime.now(IST) if in_live_cycle() else timestamp(now)
    value = price(q, checked, key=key, side=side, quantity=quantity, after=after)
    if value is not None:q['execution_at']=checked.isoformat()
    return value, q


def unavailable(q, now, reason, *, key=None, side='ltp', quantity=0):
    ctx = _CYCLE.get(); key = key or key_of(q)
    if not ctx or not key or not in_session(now): return
    ident = hashlib.sha256(f"{ctx['scanner']}|{key}|{side}".encode()).hexdigest()
    ctx['checks'][ident] = dict(id=ident, scanner=ctx['scanner'], instrument_key=key,
        contract=(q or {}).get('contract') or key, symbol=(q or {}).get('symbol') or key,
        side=side, quantity=int(quantity or 0), reason=reason, status='pending',
        updated_at=timestamp(now).isoformat(), expires_at=(timestamp(now)+timedelta(minutes=15)).isoformat(), policy=POLICY)


def recovered(q, *, key=None, side='ltp'):
    ctx = _CYCLE.get(); key = key or key_of(q)
    if ctx and key:
        ident = hashlib.sha256(f"{ctx['scanner']}|{key}|{side}".encode()).hexdigest()
        ctx['checks'][ident] = None


def price(q, now, *, key=None, side='ltp', quantity=0, max_age=MAX_AGE_SECONDS, spread_pct=None, after=None):
    """Return a current observed price, or preserve an actionable missing-price issue."""
    # The exact-key response map is a trusted adapter boundary. A provider
    # token, when present, must agree; never overwrite a conflicting identity.
    if isinstance(q,dict) and key and not key_of(q):q['instrument_key']=key
    q = observation(q, now, key=key)
    at, after = timestamp(q.get('quoted_at')), timestamp(after) if after else None
    reason = None
    if not in_session(now): reason = 'Current observation is outside the exchange session; no live paper fill'
    elif not fresh(q, now, max_age, key=key): reason = 'Current exact-instrument quote unavailable, stale or future-dated; no fill recorded'
    elif after and at < after: reason = 'Quote predates the signal or entry; no fill recorded'
    elif positive(q.get(side)) is None: reason = f'Current {side.upper()} is unavailable; no fill recorded'
    elif side in ('bid', 'ask'):
        bid, ask = positive(q.get('bid')), positive(q.get('ask'))
        if bid is None or ask is None or ask < bid: reason = 'Valid uncrossed bid/ask is unavailable'
        elif spread_pct is not None and (ask-bid)/((ask+bid)/2)*100 > spread_pct: reason = 'Spread exceeds the strategy limit'
        elif quantity and (positive(q.get(side+'_qty')) or 0) < quantity: reason = 'Executable displayed quantity is insufficient'
    if reason:
        q['_paper_price_issue']=reason
        unavailable(q, now, reason, key=key, side=side, quantity=quantity)
        return None
    q.pop('_paper_price_issue',None)
    recovered(q, key=key, side=side)
    if in_live_cycle():
        # Observed execution checks, not invented fills. Ledger protections
        # retain the actual entry/exit windows; other checks expire normally.
        from .market_archive.capture import capture
        from .market_archive.policy import digest
        evidence={k:v for k,v in q.items() if not k.startswith('_')}
        evidence.update(instrument_token=key,last_price=q.get('ltp'),timestamp=q.get('quoted_at'))
        if not evidence.get('depth'):
            evidence['depth']={'buy':[{'price':q.get('bid'),'quantity':q.get('bid_qty')}],
                               'sell':[{'price':q.get('ask'),'quantity':q.get('ask_qty')}]}
        capture('quote',evidence,source='paper_execution',instrument_key=key,event_at=at,
                observed_at=at,context={'archive_detail':True,'scanner':_CYCLE.get()['scanner']},
                event_id='execution:'+digest([key,evidence]))
    return float(q[side])


def paper_cycle(scanner):
    """Wrap live orchestration, not pure replay engines. One DB write per cycle."""
    def decorate(fn):
        @functools.wraps(fn)
        def run(*args, **kwargs):
            selected = scanner(*args, **kwargs) if callable(scanner) else scanner
            if _CYCLE.get() is not None: return fn(*args, **kwargs)
            from app.services.runtime_state import get_runtime_state
            manual = (get_runtime_state(MANUAL_PREFIX+selected, {}) or {}).get('quotes', {})
            bucket = dict(manual=manual, checks={})
            ctx = dict(scanner=selected, manual=manual, checks=bucket['checks'], books={selected:bucket})
            token = _CYCLE.set(ctx)
            try: return fn(*args, **kwargs)
            finally:
                _CYCLE.reset(token)
                for name, bucket in ctx['books'].items():
                    if bucket['checks']:
                        try: save_checks(name, bucket['checks'])
                        except Exception: LOG.exception('Could not persist paper price attention for %s', name)
        return run
    return decorate


def set_book(scanner):
    """Workers shared by multiple books keep observations and attention isolated."""
    ctx = _CYCLE.get()
    if not ctx: return
    if scanner not in ctx['books']:
        from app.services.runtime_state import get_runtime_state
        manual = (get_runtime_state(MANUAL_PREFIX+scanner,{}) or {}).get('quotes',{})
        ctx['books'][scanner] = dict(manual=manual, checks={})
    ctx.update(scanner=scanner, **ctx['books'][scanner])


def track_state(state, now=None):
    """A failed input adapter must still expose held positions needing a price."""
    if not _CYCLE.get() or not isinstance(state,dict):return
    now=timestamp(now or datetime.now(IST))
    for p in state.get('open_positions',[]):
        if p.get('reconciliation_required'):continue  # A current quote cannot repair an expired contract.
        if not (p.get('price_stale') or p.get('quote_stale')):continue
        contract=p.get('contract') if isinstance(p.get('contract'),dict) else {}
        key=p.get('futures_instrument_key') or p.get('instrument_key') or contract.get('instrument_key')
        if key:unavailable({'instrument_key':key,'symbol':p.get('symbol'),'contract':p.get('futures_contract') or (p.get('contract') if isinstance(p.get('contract'),str) else key)},now,
            'Current executable price unavailable. The stored position remains open; no historical or future fill is substituted.',
            side='ask' if str(p.get('side')).upper() in {'SHORT','SELL'} else 'bid',quantity=p.get('quantity',0))


def save_checks(scanner, checks):
    from app.db import SessionLocal
    from app.models import AppRuntimeState
    from sqlalchemy import text
    with SessionLocal() as db, db.begin():
        if db.bind.dialect.name == 'postgresql': db.execute(text('SELECT pg_advisory_xact_lock(hashtext(:key))'), {'key':PREFIX+scanner})
        row = db.get(AppRuntimeState, PREFIX+scanner)
        saved = copy.deepcopy(row.payload if row else {})
        actions = saved.setdefault('actions', {})
        for ident, check in checks.items():
            if check:
                old = actions.get(ident, {})
                actions[ident] = {**check, 'created_at':old.get('created_at', check['updated_at'])}
            elif ident in actions: actions.pop(ident)
        saved['actions'] = dict(sorted(actions.items(), key=lambda x:x[1]['updated_at'], reverse=True)[:500])
        saved['updated_at'] = datetime.now(IST).isoformat()
        if row: row.payload = saved
        else: db.add(AppRuntimeState(key=PREFIX+scanner, payload=saved))


def pending(user):
    from app.db import SessionLocal
    from app.models import AppRuntimeState
    from sqlalchemy import select
    allowed = set(user.get('scanner_permissions') or [])
    with SessionLocal() as db:
        rows = db.scalars(select(AppRuntimeState).where(AppRuntimeState.key.startswith(PREFIX)))
        actions = [a for r in rows for a in (r.payload or {}).get('actions', {}).values()
                   if a['scanner'] != 'insideBarPro' and (user.get('is_admin') or a['scanner'] in allowed) and (not a.get('expires_at') or (timestamp(a['expires_at']) or datetime.min.replace(tzinfo=IST))>datetime.now(IST))]
    return sorted(actions, key=lambda a:a['updated_at'], reverse=True)


def manual_observation(user, payload, *, now=None):
    """Audited current BBO update. The book must still qualify it before any fill."""
    if not user.get('is_admin'): raise PermissionError('Admin access is required')
    if payload.get('confirm_current') is not True: raise ValueError('Confirm the prices and quantities you are observing now')
    if any(k in payload for k in ('at', 'quoted_at', 'entry_at', 'exit_at', 'timestamp')): raise ValueError('Manual observations always use the current server time')
    now = timestamp(now or datetime.now(IST))
    if not in_session(now): raise ValueError('Record current observations during the exchange session')
    from app.services.market_hours import saved_exchange_holidays
    if now.date().isoformat() in saved_exchange_holidays(): raise ValueError('Exchange holiday; no paper fill')
    note = str(payload.get('note') or '').strip()
    if not 3 <= len(note) <= 1000: raise ValueError('Enter a verification note (3–1000 characters)')
    request_id = str(UUID(str(payload.get('request_id') or '')))
    action_id = str(payload.get('action_id') or '')
    from app.db import SessionLocal
    from app.models import AppRuntimeState
    from sqlalchemy import text
    # A retry after the book has already consumed/resolved the issue returns
    # its original receipt; it cannot renew the quote timestamp or fill twice.
    with SessionLocal() as db:
        from sqlalchemy import select
        for saved_row in db.scalars(select(AppRuntimeState).where(AppRuntimeState.key.startswith(MANUAL_PREFIX))):
            old=(saved_row.payload or {}).get('requests',{}).get(request_id)
            if old:
                if old['action_id']!=action_id or old['input']!=payload or old['quote']['actor']!=str(user.get('username') or user.get('id')):raise ValueError('Request ID already used with different values')
                return old['result']
    actions = pending(user)
    action = next((a for a in actions if a['id'] == action_id), None)
    if not action: raise ValueError('This price issue has recovered or is no longer pending')
    scanner, key = action['scanner'], action['instrument_key']
    quote = dict(instrument_key=key, quoted_at=now.isoformat(), ltp=positive(payload.get('ltp')),
                 bid=positive(payload.get('bid')), ask=positive(payload.get('ask')),
                 bid_qty=positive(payload.get('bid_qty')), ask_qty=positive(payload.get('ask_qty')),
                 source='manual_current_price', policy=POLICY, actor=str(user.get('username') or user.get('id')),
                 note=note, request_id=request_id, attested_at=now.isoformat())
    if action['side'] == 'ltp' and quote['ltp'] is None: raise ValueError('A positive current price is required')
    if action['side'] != 'ltp':
        if quote['bid'] is None or quote['ask'] is None or quote['bid'] > quote['ask']: raise ValueError('Enter both current bid and ask; bid cannot exceed ask')
        for side in ('bid','ask'):
            qty = quote[side+'_qty']
            if qty is None or qty != int(qty): raise ValueError('Enter the whole displayed bid and ask quantities')
        # LTP is not inferred from BBO. Trigger checks still need its observation.
        if quote['ltp'] is None: raise ValueError('Enter the observed current last price as well')
    with SessionLocal() as db, db.begin():
        name = MANUAL_PREFIX+scanner
        if db.bind.dialect.name == 'postgresql': db.execute(text('SELECT pg_advisory_xact_lock(hashtext(:key))'), {'key':name})
        row = db.get(AppRuntimeState, name); saved = copy.deepcopy(row.payload if row else {})
        requests = saved.setdefault('requests', {})
        if request_id in requests:
            old = requests[request_id]
            if old['action_id'] != action_id or old['input'] != payload: raise ValueError('Request ID already used with different values')
            return old['result']
        result = dict(status='observed', scanner=scanner, action_id=action_id, observed_at=now.isoformat(),
            message='Current observation recorded. The strategy will recheck its signal and execution gates; an expired setup will not be filled.')
        saved.setdefault('quotes', {})[key] = quote
        saved['quotes'] = {k:q for k,q in saved['quotes'].items() if fresh(q,now)}
        requests[request_id] = dict(action_id=action_id, input=payload, result=result, quote=quote)
        # Audit is retained in PostgreSQL; requests are never silently overwritten.
        if row: row.payload = saved
        else: db.add(AppRuntimeState(key=name, payload=saved))
    return result
