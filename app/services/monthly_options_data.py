"""Read-only broker data adapter and atomic local paper-ledger worker."""
from __future__ import annotations

from app.services.paper_execution import paper_cycle
import copy
import logging
import threading
from datetime import date, datetime, time, timedelta, timezone

from sqlalchemy import select, text

from app.services import monthly_options as engine

logger = logging.getLogger(__name__)
_CALENDAR = {}
_HISTORY = {}
_CYCLE_LOCK = threading.Lock()
_MONITOR_LOCK = threading.Lock()


def _positions(state):
    return [p for mode in engine.BOOK_KEYS for p in (state.get(mode) or {}).get('open_positions',[])]


def _protective_quotes(client,positions,now):
    """Held exact contracts get depth-aware REST recovery, ahead of studies."""
    client.market_stream_priority=120
    grouped={}
    for p in positions:
        if str(p.get('expiry') or '')[:10]<now.date().isoformat():continue
        for leg in p.get('legs',[]):
            sides=grouped.setdefault(leg['instrument_key'],{})
            side='sell' if leg['side']=='BUY' else 'buy'
            sides[side]=max(sides.get(side,0),leg['quantity'])
    requirements={}
    for key,sides in grouped.items():
        checks=[{'side':side,'quantity':quantity} for side,quantity in sides.items()]
        requirements[key]={**checks[0],**({'checks':checks} if len(checks)>1 else {})}
    client.execution_quote_requirements=requirements
    return set(requirements)


def load_position_inputs(state,now):
    """Protection has no ranking, catalogue or historical-download dependency."""
    from .upstox_client import UpstoxClient
    from .fetcher import get_instrument_key
    from .market_data_store import register_state
    register_state(state)
    client=UpstoxClient()
    if not client.is_authenticated():raise ValueError('Upstox login required for current option quotes')
    holidays=market_calendar(client,now)
    if not engine.trading_day(now.date(),holidays):return {},holidays
    positions=_positions(state)
    wanted=_protective_quotes(client,positions,now)
    active={p['symbol'] for p in positions if str(p.get('expiry') or '')[:10]>=now.date().isoformat()}
    snapshots={p['symbol']:{'quotes':{},'holidays':holidays} for p in positions}
    keys={}
    for symbol in active:
        try:keys[symbol]=get_instrument_key(symbol)
        except ValueError:continue  # A missing cash key must not block premium/expiry exits.
    cash=_quotes(client,keys.values())
    for symbol,key in keys.items():
        q=cash.get(key,{})
        snapshots[symbol].update(spot=q.get('ltp'),ltp=q.get('ltp'),instrument_key=key,
            quoted_at=q.get('quoted_at'),daily=copy.deepcopy(_HISTORY.get((key,now.date().isoformat()),[])))
    options=_quotes(client,wanted)
    for snap in snapshots.values():snap['quotes']=options
    return snapshots,holidays


def quote_node(node):
    from app.services.market_quote_timestamp import quote_timestamp
    stamp = quote_timestamp(node.get('timestamp'))
    depth = node.get('depth') or {}
    def best(side):
        rows = depth.get(side) or []
        return engine.number(rows[0].get('price')) if rows else None
    if node.get('paper_observation'): return copy.deepcopy(node['paper_observation'])
    return {'ltp': engine.number(node.get('last_price')), 'bid': best('buy'), 'ask': best('sell'), 'quoted_at': stamp,
            'instrument_key': node.get('instrument_token'), 'symbol':node.get('symbol') or node.get('trading_symbol'), 'contract':node.get('symbol') or node.get('trading_symbol'),
            'bid_qty': engine.number(((depth.get('buy') or [{}])[0]).get('quantity')),
            'ask_qty': engine.number(((depth.get('sell') or [{}])[0]).get('quantity'))}


def market_calendar(client, now):
    key = now.date().isoformat()
    if _CALENDAR.get('day') == key:
        return _CALENDAR['holidays']
    response = client._request('GET', '/market/holidays')
    if response.get('status') != 'success' or not isinstance(response.get('data'), list):
        raise ValueError('Exchange holiday calendar unavailable; new paper actions are paused')
    holidays = {r['date'] for r in response['data'] if 'NFO' in (r.get('closed_exchanges') or [])}
    _CALENDAR.update(day=key, holidays=holidays)
    return holidays


def _with_retry(call, attempts=3, delay=2.0):
    """Retry Upstox timeouts/resets; one slow batch would otherwise fail the whole scan."""
    import time as _time
    import requests
    for attempt in range(attempts):
        try:
            return call()
        except (requests.Timeout, requests.ConnectionError):
            if attempt == attempts - 1:
                raise
            logger.warning('Upstox quote request timed out; retrying (%d/%d)', attempt + 1, attempts - 1)
            _time.sleep(delay * (attempt + 1))


def _quotes(client, keys):
    keys = sorted({k for k in keys if k})
    result = {}
    for start in range(0, len(keys), 500):
        try:response = _with_retry(lambda: client.get_market_quotes(keys[start:start + 500]))
        except Exception:
            from app.services.paper_execution import in_live_cycle
            if not in_live_cycle():raise
            logger.warning('Current paper quote batch unavailable; retaining pending fills',exc_info=True)
            response={}
        for key, node in (response.get('data') or {}).items():
            token = node.get('instrument_token') or key
            if token in keys: result[token] = {**quote_node(node), 'instrument_key': token}
    from app.services.paper_execution import observation
    current = datetime.now(engine.IST)
    return {key: observation(result.get(key, {'instrument_key': key}), current, key=key) for key in keys}


def _history(key, now, expected):
    from app.services.futures_dashboard import _daily_candles
    today = now.date()
    cache_key = (key, today.isoformat())
    if cache_key in _HISTORY:
        return copy.deepcopy(_HISTORY[cache_key])
    bars = _daily_candles(key, today - timedelta(days=550), today - timedelta(days=1))
    normalized = []
    for bar in bars:
        raw = bar.get('time') or bar.get('ts') or bar.get('date')
        if isinstance(raw, (int, float)):
            day = datetime.fromtimestamp(raw, engine.IST).date().isoformat()
        elif isinstance(raw, datetime):
            day = raw.astimezone(engine.IST).date().isoformat()
        else:
            day = str(raw)[:10]
        if day < today.isoformat() and engine.number(bar.get('close')) is not None:
            normalized.append({**bar, 'date': day})
    normalized = sorted({b['date']: b for b in normalized}.values(), key=lambda b: b['date'])
    if normalized and normalized[-1]['date'] == expected:
        _HISTORY[cache_key] = copy.deepcopy(normalized)
    # Bound cache to this session; don't retain years of daily snapshots.
    for old_key in list(_HISTORY):
        if old_key[1] != today.isoformat(): _HISTORY.pop(old_key, None)
    return normalized


def load_inputs(state, now, *, clock=None):
    from app.services.market_data_store import register_state
    from app.services.paper_execution import in_live_cycle
    register_state(state)
    from app.services.futures_dashboard import monthly_momentum_watchlist, _derivative_rows, _contract_kind, _strike, _instrument_key, _lot_size, _contract_label
    from app.services.fetcher import get_instrument_key
    from app.services.upstox_client import UpstoxClient

    clock = clock or (lambda: datetime.now(engine.IST) if in_live_cycle() else now)
    client = UpstoxClient()
    if not client.is_authenticated():raise ValueError('Upstox login required for monthly option quotes')
    holidays = market_calendar(client, now)
    if not engine.trading_day(now.date(), holidays):return {}, [], holidays
    ranked, _, _, _ = monthly_momentum_watchlist()
    watchlist = list(dict.fromkeys(str(r.get('symbol') or '').upper() for r in ranked if r.get('symbol')))
    positions = _positions(state)
    held=_protective_quotes(client,positions,now)
    symbols = set(watchlist) | {p['symbol'] for p in positions}
    symbols.update(s for mode in engine.ENTRY_BOOK_KEYS for s in (state.get(mode) or {}).get('rollovers', {}))
    keys, snapshots = {}, {}
    expected = engine.previous_session(now.date(), holidays).isoformat()
    # History/catalogue preparation can be slow on a cold cache. Do it before
    # requesting execution quotes, so its duration never ages a fresh quote.
    for symbol in sorted(symbols):
        snap=snapshots.setdefault(symbol,{'contracts':[],'quotes':{},'zones':[],'daily':[]})
        try:keys[symbol]=get_instrument_key(symbol)
        except ValueError as exc:snap['error']=str(exc);continue
        try:
            snap['daily']=_history(keys[symbol],now,expected)
            if not snap['daily'] or snap['daily'][-1]['date']!=expected:
                snap.update(error='Latest completed daily candle unavailable; entries paused',entry_data_valid=False)
            seen=set()
            for expiry,row in _derivative_rows(symbol,now.date()):
                kind=_contract_kind(row)
                typ='CE' if 'CE' in kind or 'CALL' in kind else 'PE' if 'PE' in kind or 'PUT' in kind else None
                strike,token=_strike(row),_instrument_key(row)
                if not typ or strike is None or not token or str(row.get('segment'))!='NSE_FO':continue
                identity=(expiry,typ,strike)
                if identity in seen:continue
                seen.add(identity)
                snap['contracts'].append({'instrument_key':token,'contract':_contract_label(row,symbol,expiry,typ,strike),
                    'expiry':expiry.isoformat(),'option_type':typ,'strike':strike,'lot_size':_lot_size(row)})
        except Exception as exc:
            snap.update(error=f'Daily history / contract preparation unavailable ({type(exc).__name__}): {str(exc)[:160]}',entry_data_valid=False)
    cash_quotes=_quotes(client,keys.values())
    checked=clock()
    wanted=set(held)
    for symbol,key in keys.items():
        q=cash_quotes.get(key,{})
        spot=q.get('ltp');snap=snapshots[symbol]
        snap.update(spot=spot,ltp=spot,quoted_at=q.get('quoted_at'),instrument_key=key,symbol=symbol,cash_quote=copy.deepcopy(q))
        if not spot or not engine.fresh(snap,checked):
            snap['error']=engine.underlying_quote_reason(snap,checked)
            snap['underlying_quote_valid']=False
            continue
        snap['underlying_quote_valid']=True
        from .unhedged_option_call import atm_call
        for expiry in sorted({c['expiry'] for c in snap['contracts']}):
            contract=atm_call(snap['contracts'],spot,expiry)
            if contract:wanted.add(contract['instrument_key'])
    option_quotes=_quotes(client,wanted)
    for snap in snapshots.values():snap['quotes']=option_quotes
    return snapshots,watchlist,holidays


def read_payload(mode):
    from app.services.runtime_state import get_runtime_state
    state = get_runtime_state(engine.STATE_KEY, default={}) or {}
    original=engine.payload(state, mode)
    if mode!='monthlyOptionBuying':return original
    original.update(retired=True,new_entries_enabled=False,watchlist=[],rows=[])
    from .unhedged_option_call import alternatives,MONTHLY_BOOK
    unhedged=engine.payload(state,MONTHLY_BOOK)
    unhedged['scanner']=mode
    return alternatives(original,unhedged)


def _persist(transform):
    """Cross-process serialization; no silent persistence failure or duplicate first insert."""
    from app.db import SessionLocal
    from app.models import AppRuntimeState
    with SessionLocal() as session:
        with session.begin():
            session.execute(text('SELECT pg_advisory_xact_lock(hashtext(:key))'), {'key': engine.STATE_KEY})
            row = session.execute(select(AppRuntimeState).where(AppRuntimeState.key == engine.STATE_KEY).with_for_update()).scalar_one_or_none()
            # A copy: an in-place edit of the loaded JSON would not be detected as a change and never saved.
            updated = transform(copy.deepcopy(row.payload) if row else {})
            if row: row.payload = updated
            else: session.add(AppRuntimeState(key=engine.STATE_KEY, payload=updated))
    return updated


def send_new_event_alerts(state, now):
    """Telegram one alert per entry/exit recorded in this cycle; failures never affect the ledger."""
    from app.services.telegram import send_monthly_option_alert
    stamp = now.isoformat()
    for book_key in engine.BOOK_KEYS:
        mode='monthlyOptionBuying' if book_key==engine.MONTHLY_BOOK else book_key
        book = (state or {}).get(book_key) or {}
        positions = {p.get('position_id'): p for p in [*book.get('open_positions', []), *book.get('closed_trades', [])]}
        for event in book.get('events', []):
            if event.get('at') != stamp or event.get('event') not in ('entry', 'exit'):
                continue
            row = positions.get(event.get('position_id'))
            try:
                send_monthly_option_alert(mode=mode, event_type=event['event'], row=row,
                                          stable_key=f"monthly_option:{event.get('position_id')}:{event['event']}")
            except Exception:
                logger.warning('Monthly option alert failed', exc_info=True)


@paper_cycle('monthlyOptionBuying')
def run_monitor_cycle(now=None):
    from .market_hours import now_ist
    from .runtime_state import get_runtime_state
    supplied_now=now;now=now_ist(now)
    if now.weekday()>=5 or not time(9,15)<=now.time().replace(tzinfo=None)<time(15,30):return
    if not _MONITOR_LOCK.acquire(blocking=False):return
    try:
        state=get_runtime_state(engine.STATE_KEY,{}) or {}
        if not _positions(state):return
        snapshots,holidays=load_position_inputs(state,now)
        if not engine.trading_day(now.date(),holidays):return
        now=now_ist(supplied_now)
        def apply(current):
            updated=engine.advance(current,snapshots,current.get('source_watchlist',[]),now,holidays,monitor_only=True)
            updated['monitor_checked_at']=now.isoformat();updated.pop('monitor_error',None)
            return updated
        send_new_event_alerts(_persist(apply),now)
    except Exception as exc:
        logger.exception('Monthly option protective monitoring failed')
        from .operations_monitor import error
        error('monthly-options:protection',type(exc).__name__,str(exc))
        try:_persist(lambda current:{**current,'monitor_error':str(exc)[:250],'monitor_checked_at':now.isoformat()})
        except Exception:logger.exception('Could not persist monthly option monitoring health')
    finally:_MONITOR_LOCK.release()


@paper_cycle('monthlyOptionBuying')
def run_cycle(now=None):
    from app.services.market_hours import now_ist
    from app.services.runtime_state import get_runtime_state
    supplied_now = now
    now = now_ist(now)
    if now.weekday() >= 5 or not time(9, 15) <= now.time().replace(tzinfo=None) <= time(15, 45): return
    if not _CYCLE_LOCK.acquire(blocking=False): return
    try:
        state = get_runtime_state(engine.STATE_KEY, default={}) or {}
        snapshots, watchlist, holidays = load_inputs(state, now)
        if not engine.trading_day(now.date(), holidays): return
        now = now_ist(supplied_now)
        def apply(current):
            new = engine.advance(current, snapshots, watchlist, now, holidays)
            new.pop('error', None)
            new['checked_at'] = now.isoformat()
            return new
        send_new_event_alerts(_persist(apply), now)
    except Exception as exc:
        logger.exception('Monthly option paper scan failed')
        try:
            _persist(lambda current: {**current, 'error': str(exc)[:250], 'checked_at': now.isoformat()})
        except Exception:
            logger.exception('Could not persist monthly option scanner health')
    finally:
        _CYCLE_LOCK.release()


def worker(stop):
    # Cold ranking/history preparation must never hold up protective exits.
    def entries():
        while not stop.is_set():
            run_cycle();stop.wait(60)
    if stop.is_set():return
    run_monitor_cycle()
    preparation=threading.Thread(target=entries,name='monthly-option-preparation',daemon=True)
    preparation.start()
    try:
        while not stop.wait(10):run_monitor_cycle()
    finally:preparation.join(timeout=2)
