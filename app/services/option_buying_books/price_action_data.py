"""Shared archive/stream input only; no chain-wide polling or history backfill."""
import threading
import functools
from datetime import datetime,timedelta
from .engine import IST,stamp,previous_session,contract_for
from .price_action import evaluate_all

_CACHE={}
_LOCK=threading.Lock()


def single_input_owner(fn):
    """Only one process hydrates this universe; coordination has its own pool."""
    @functools.wraps(fn)
    def run(key,*args,**kwargs):
        if key!='price_action':return fn(key,*args,**kwargs)
        from app.db import CoordinationSessionLocal
        from sqlalchemy import text
        with CoordinationSessionLocal() as lease:
            postgres=lease.bind.dialect.name=='postgresql'
            owned=not postgres or bool(lease.scalar(text("SELECT pg_try_advisory_lock(hashtext('price-action-input-owner'))")))
            if not owned:return False
            try:return fn(key,*args,**kwargs)
            finally:
                if postgres:lease.execute(text("SELECT pg_advisory_unlock(hashtext('price-action-input-owner'))"))
    return run


def source(symbol,key,now,c,client,holidays):
    from app.db import SessionLocal
    from app.services.candle_projection import read
    from app.services.price_analysis import aggregate
    from app.services.market_data_store import STORE
    from app.services.daily_trend.data import history
    slot=now.replace(second=0,microsecond=0,minute=now.minute//15*15)
    cache_key=(key,slot,c.pa_intraday,c.pa_positional,c.pa_lookback)
    with _LOCK:cached=_CACHE.get(cache_key)
    if cached is not None:return dict(cached)
    daily=[];bars=[];errors=[]
    try:daily=history(client,key,previous_session(now.date(),holidays),allow_download=False)
    except Exception as exc:
        if type(exc).__name__ in ('TimeoutError','OperationalError'):raise
        errors.append('Completed daily history preparing: '+type(exc).__name__)
    if c.pa_intraday:
        try:
            days=max(14,int(c.pa_lookback/25*7/5)+8)
            # 5m-only: stored 1-minute candles are no longer read; 15m bars build from
            # stored 15m/5m, bridged by today's live 1m stream aggregated in memory.
            rows=read(key,['15minute','5minute','5minute_complete'],now-timedelta(days=days),now,factory=SessionLocal,limit=18000)
            rows += [('1minute',b) for b in STORE.candles(key,now.date(),complete=True)]
            for b in aggregate(rows,15,now):
                bars.append({**b,'time':b['ts'].isoformat()});bars[-1].pop('ts',None)
        except Exception as exc:
            if type(exc).__name__ in ('TimeoutError','OperationalError'):raise
            errors.append('Completed 15-minute history preparing: '+type(exc).__name__)
    result={'cash_key':key,'daily':daily,'bars15':bars,'error':'; '.join(errors) or None}
    # Do not cache missing history for a whole slot; projection preparation may
    # become ready seconds later. Successful reads are reused across cycles.
    if daily and (bars or not c.pa_intraday):
        with _LOCK:
            _CACHE[cache_key]=result
            while len(_CACHE)>600:_CACHE.pop(next(iter(_CACHE)))
    return dict(result)


def load_inputs(state,now,c):
    from app.services.upstox_client import UpstoxClient
    from app.services.daily_trend.data import catalogue,quotes
    from app.services.monthly_options_data import market_calendar
    from app.services.market_data_store import STORE,register_state
    from .data import contracts
    client=UpstoxClient()
    if not client.is_authenticated():raise ValueError('Connect market data for exact option quotes; stored paper ledgers remain available')
    holidays=market_calendar(client,now);trading=now.weekday()<5 and now.date().isoformat() not in holidays
    if not trading:return {},False,holidays
    register_state(state);held=state.get('open_positions',[])
    meta=dict(catalogue(str(now.date()))) if c.enabled and not c.kill_switch else {}
    meta['NIFTY']={'cash_key':'NSE_INDEX|Nifty 50'} if c.enabled and not c.kill_switch else meta.get('NIFTY',{})
    for p in held:meta.setdefault(p['symbol'],{'cash_key':p['cash_key']})
    meta={s:m for s,m in meta.items() if m.get('cash_key')}
    STORE.demand([m['cash_key'] for m in meta.values()],consumer='price-action-options',priority=60)
    # Bounded pure stored reads. Each symbol is hydrated once per completed
    # 15-minute slot, never a REST download loop for hundreds of stocks.
    from concurrent.futures import ThreadPoolExecutor
    overloaded=threading.Event()
    def one(item):
        s,m=item
        if overloaded.is_set():return s,{'cash_key':m['cash_key'],'daily':[],'bars15':[],'error':'Stored history busy; next cycle retries. Held positions still receive live quotes.'}
        try:return s,source(s,m['cash_key'],now,c,client,holidays)
        except Exception as exc:
            if type(exc).__name__ in ('TimeoutError','OperationalError'):overloaded.set()
            return s,{'cash_key':m['cash_key'],'daily':[],'bars15':[],'error':type(exc).__name__+': stored history unavailable'}
    with ThreadPoolExecutor(max_workers=2,thread_name_prefix='price-action-stored') as pool:inputs=dict(pool.map(one,sorted(meta.items())))
    cash=quotes(client,[m['cash_key'] for m in meta.values()]);wanted={p['instrument_key'] for p in held}
    client.execution_quote_requirements={p['instrument_key']:{'side':'sell','quantity':p['quantity']} for p in held if p['expiry'][:10]>=now.date().isoformat()}
    observed=datetime.now(IST);selected={p['symbol'] for p in held}
    for s,snap in inputs.items():
        snap['cash_quote']=cash.get(snap['cash_key'],{});snap['contracts']=[]
        candidates=evaluate_all(s,snap,observed,c,holidays)
        active=[r for r in state.get('setups',{}).values() if r['symbol']==s and r['status'] in ('Qualified','Armed') and observed<stamp(r['entry_deadline'])]
        fresh=[r for r in candidates if r['status']=='Qualified' and not (state.get('setups',{}).get(r['setup_id']) or {}).get('consumed_at')]
        if not c.enabled or c.kill_switch or not c.entry_start_minute<=now.hour*60+now.minute<c.entry_end_minute:continue
        if not active and not fresh:continue
        from app.services.paper_execution import fresh as current_quote
        if not current_quote(snap['cash_quote'],observed,c.quote_max_age_seconds,key=snap['cash_key']):continue
        selected.add(s)
        try:listed=contracts(s,str(now.date()))
        except Exception:
            snap['error']='Monthly option catalogue unavailable for this symbol';continue
        snap['contracts']=[]
        for r in active+fresh:
            frozen=r.get('selected_contract')
            contract=frozen or contract_for(listed,r['side'],snap['cash_quote'].get('ltp',0),observed,c,'price_action')
            if contract:
                if contract not in snap['contracts']:snap['contracts'].append(contract)
                if len(held)<c.max_positions and not any(p['symbol']==s for p in held):
                    wanted.add(contract['instrument_key']);client.execution_quote_requirements[contract['instrument_key']]={'side':'buy','quantity':int(contract['lot_size'])*c.lots}
    premiums=quotes(client,wanted)
    for symbol,snap in inputs.items():
        snap['option_quotes']=premiums
        snap['replay_held_keys']=[p['instrument_key'] for p in held if p['symbol']==symbol]
    try:
        from .price_action_replay import record
        record(inputs,selected,datetime.now(IST),holidays,history_limit=c.pa_lookback+5)
    except Exception:
        import logging
        logging.getLogger(__name__).exception('Price Action replay evidence capture failed')
    return inputs,True,holidays
