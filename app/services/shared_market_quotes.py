"""Full quotes shared by exact instrument across workers and local processes.

Three seconds of reuse avoids downloading overlapping watchlists repeatedly.
Exchange timestamps and depth stay unchanged; execution still checks quote age.
"""
import copy
import hashlib
import json
import threading
import sqlite3
import requests

from .broker_request_control import CONTROL

TTL = 3.0
EXECUTION_REFRESH_SECONDS = 10.0
_GUARD = threading.Lock()
_LOCKS = {}


def _executable(key, node, requirement, now):
    """An occupied cache key is not necessarily an executable observation."""
    from datetime import datetime, timezone
    from .index_option_accounting import evidence
    try:
        # The same exact option can be long in one independent paper book and
        # short in another. Both required execution sides must be usable.
        return all(evidence(key,node,check['side'],check['quantity'],datetime.fromtimestamp(now,timezone.utc)) is not None
                   for check in requirement.get('checks',[requirement]))
    except (TypeError, ValueError, KeyError, AttributeError):
        return False


def _reserve_execution_refresh(control, account, keys, now):
    # Negative recovery is shared across API/collector processes. A genuinely
    # thin/empty book must not become a five-second REST polling storm.
    allowed = []
    with control.write_lock, control.connect() as db:
        db.execute('BEGIN IMMEDIATE')
        for key in keys:
            row = db.execute('SELECT attempted FROM quote_execution_refresh WHERE account=? AND instrument=?',
                             (account, key)).fetchone()
            if row and 0 <= now-row[0] < EXECUTION_REFRESH_SECONDS:
                continue
            db.execute('INSERT INTO quote_execution_refresh VALUES (?,?,?) ON CONFLICT(account,instrument) DO UPDATE SET attempted=excluded.attempted',
                       (account, key, now))
            allowed.append(key)
        db.execute('DELETE FROM quote_execution_refresh WHERE attempted<?', (now-60,))
    return allowed


def read_quotes(client, keys, *, control=None):
    control = control or CONTROL
    keys = sorted({str(key).strip() for key in keys if key and str(key).strip()})
    if not keys:return {'status':'success','data':{}}
    account = hashlib.sha256(str(client.access_token or '').encode()).hexdigest()
    requirements = getattr(client, 'execution_quote_requirements', {})
    with _GUARD:lock = _LOCKS.setdefault((str(control.path),account),threading.Lock())
    with lock:
        now = control.clock()
        from .market_data_store import STORE
        try:
            # Quote lookups alone do not make an instrument an active trade.
            # Keep bulk studies below core candles; register_state separately
            # reserves higher priorities for held and armed exact contracts.
            priority=max(0,min(120,int(getattr(client,'market_stream_priority',40))))
            if getattr(client,'market_stream_subscribe',True):
                STORE.demand(keys,consumer=threading.current_thread().name,priority=priority)
            streamed=STORE.quote_nodes(keys,max_age=TTL)
        except (sqlite3.Error,OSError):streamed={}  # Protective exits can still use actual REST BBO.
        # Derivative execution requires full depth; price-only nodes remain useful
        # to index/cash consumers and never stand in for a tradable premium BBO.
        if getattr(client,'data_provider','upstox')=='definedge':
            streamed={k:n for k,n in streamed.items() if str(n.get('source','')).startswith('definedge')}
        result={k:n for k,n in streamed.items() if k.startswith(('NSE_INDEX|','BSE_INDEX|','NSE_EQ|','BSE_EQ|')) or n.get('depth')}

        with control.connect() as db:
            for at in range(0,len(keys),500):
                chunk=keys[at:at+500];marks=','.join('?' for _ in chunk)
                window = max(TTL, 15) if requirements else TTL
                for key,received,payload in db.execute(f'SELECT instrument,received,payload FROM quote_cache WHERE account=? AND instrument IN ({marks}) AND received>? AND received<=?',(account,*chunk,now-window,now)):
                    if key not in requirements and received<=now-TTL:continue
                    node = json.loads(payload)
                    if key in requirements and not _executable(key, result.get(key, {}), requirements[key], now):
                        if _executable(key, node, requirements[key], now):result[key] = node
                    else:result.setdefault(key,node)
        from .paper_execution import provider_overlay
        from .market_hours import now_ist
        result=provider_overlay(result,keys,now_ist())
        missing=[key for key in keys if key not in result and key not in requirements]
        recovery=[key for key in keys if key in requirements and not _executable(key,result.get(key,{}),requirements[key],now)]
        if recovery:missing += _reserve_execution_refresh(control,account,recovery,now)
        recovery_error=None
        for at in range(0,len(missing),500):
            requested=missing[at:at+500]
            try:response=client._request('GET','/market-quote/quotes',params={'instrument_key':','.join(requested)})
            except requests.RequestException as exc:
                if not result:raise
                recovery_error=type(exc).__name__
                break  # Retain actual good observations; do not hammer other batches.
            if response.get('status')=='error' or response.get('errors'):
                if not result:return response
                recovery_error='Provider quote error'
                break
            nodes={str(node.get('instrument_token') or name):node for name,node in (response.get('data') or {}).items() if isinstance(node,dict)}
            nodes={key:node for key,node in nodes.items() if key in requested}
            result.update(nodes)
            with control.write_lock,control.connect() as db:
                received=control.clock()
                db.executemany('INSERT INTO quote_cache VALUES (?,?,?,?) ON CONFLICT(account,instrument) DO UPDATE SET received=excluded.received,payload=excluded.payload',
                               [(account,key,received,json.dumps(node,allow_nan=False)) for key,node in nodes.items()])
                db.execute('DELETE FROM quote_cache WHERE received<?',(received-60,))
        if recovery_error:
            from .operations_monitor import error
            error('market-quotes:recovery',recovery_error,'Quote refresh deferred. Existing provider observations retain their original timestamps; missing prices remain pending.')
        return {'status':'success','data':copy.deepcopy(provider_overlay(result,keys,now_ist())),
                **({'_quote_recovery':'pending'} if recovery_error else {})}
