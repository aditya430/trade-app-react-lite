"""Market-data-only adapter. Historical data is cached separately from Home."""
from __future__ import annotations
import threading,time
from datetime import datetime,date,timedelta
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
from .engine import IST,Settings,_stamp,choose_contract
from app.services.stock_option_intra.data import candles,five_minutes
from app.services.stock_option_intra.research_data import history,request
from app.services.stock_option_intra.backtest import json_write,load_json
from app.services.gap_fibo.engine import ident

ROOT=Path(__file__).resolve().parents[3]/'data'/'gap_fibo'
_CACHE={};_LOCK=threading.RLock()
# (session, symbol) pairs whose opening gap was measured outside the entry band.
# The gap cannot change after 09:15, so these skip minute-history downloads for
# the rest of the session; otherwise every cycle re-fetches ~200 symbols and
# exhausts the shared history budget within minutes of the open.
_SCREENED_OUT=set()
_SCAN_ATTEMPTS={}
_OPENING_GAPS={}
INDICES={'NIFTY','BANKNIFTY'}

@lru_cache(maxsize=2)
def _universe(day):
    from app.services.instrument_master import get_equity_fo_underlyings,get_master_rows
    nse={str(r.get('underlying_symbol') or r.get('asset_symbol') or r.get('name') or '').strip().upper() for r in get_master_rows() if str(r.get('segment')).upper()=='NSE_FO'}
    return tuple(sorted((set(get_equity_fo_underlyings())&nse)|INDICES))

def universe():return set(_universe(datetime.now(IST).date().isoformat()))

def quote_node(node):
    from app.services.monthly_options_data import quote_node as base_quote
    q=base_quote(node);depth=node.get('depth') or {}
    for side,name in [('buy','bid'),('sell','ask')]:
        rows=depth.get(side) or []
        q[name+'_qty']=int((rows[0] if rows else {}).get('quantity') or 0)
    q.update(oi=node.get('oi',node.get('open_interest')),volume=node.get('volume'),instrument_key=node.get('instrument_token'),observed_at=datetime.now(IST).isoformat(),last_trade_time=node.get('last_trade_time'))
    return q

def quotes(client,keys):
    from app.services.live_quotes import collect_stream_market_quote_nodes
    keys=sorted(set(k for k in keys if k));raw=collect_stream_market_quote_nodes(keys)
    for start in range(0,len(keys),500):
        # Stream snapshots may be LTP-only. A node's presence is not proof of
        # timestamped, executable depth; fetch the full quote when incomplete.
        def complete(key):
            node=raw.get(key,{})
            from app.services.market_quote_timestamp import quote_timestamp
            when=quote_timestamp(node.get('timestamp'))
            if not when or not 0<=(datetime.now(IST)-_stamp(when)).total_seconds()<=3:return False
            if key.startswith(('NSE_INDEX|','BSE_INDEX|')):return True
            return bool((node.get('depth') or {}).get('buy') and (node.get('depth') or {}).get('sell'))
        absent=[k for k in keys[start:start+500] if not complete(k)]
        if absent:
            try:result=client.get_market_quotes(absent)
            except Exception:
                from app.services.paper_execution import in_live_cycle
                if not in_live_cycle():raise
                result={}
            for name,node in (result.get('data') or {}).items():
                if isinstance(node,dict):raw[node.get('instrument_token') or name]=node
    from app.services.paper_execution import observation
    current=datetime.now(IST)
    return {key:observation({**quote_node(raw.get(key,{})), 'instrument_key':key},current,key=key) for key in keys}


def held_only(state,now):
    """History throttling must not prevent executable premium/time exits."""
    from app.services.upstox_client import UpstoxClient
    client=UpstoxClient();positions=state.get('open_positions',[])
    latest=quotes(client,[p['instrument_key'] for p in positions]) if positions else {}
    return {p['symbol']:{'kind':p.get('kind','stock'),'options':{p['instrument_key']:{'quote':latest.get(p['instrument_key'],{}),
        'daily':p.get('source_daily',{}).get('option',{})}}} for p in positions}

def contracts(symbol,day):
    from app.services.futures_dashboard import _derivative_rows,_contract_kind,_instrument_key,_lot_size,_strike,_contract_label
    out=[]
    for expiry,row in _derivative_rows(symbol,day):
        if str(row.get('segment')).upper()!='NSE_FO':continue
        if expiry<day:continue
        kind=_contract_kind(row);side='CE' if 'CE' in kind else 'PE' if 'PE' in kind else 'FUT' if 'FUT' in kind else None
        token=_instrument_key(row);tick=float(row.get('tick_size') or 0)/100
        if side and token:out.append({'instrument_key':token,'option_type':side,'strike':_strike(row) or 0,'lot_size':_lot_size(row),'tick_size':tick,'expiry':expiry.isoformat(),'contract':_contract_label(row,symbol,expiry,side,_strike(row)),'weekly':bool(row.get('weekly'))})
    expiries=[r['expiry'] for r in out if r['option_type']=='FUT']
    monthly={min(expiries)} if expiries else set()
    return [{**r,'monthly':True} for r in out if r['expiry'] in monthly and (r['option_type']=='FUT' or not r.get('weekly') and r['strike']>0)]

def daily(client,key,previous):
    cache_key=('daily',key,str(previous))
    with _LOCK:
        if cache_key in _CACHE:return _CACHE[cache_key]
    from .prepared_history import load
    saved=load(key,'day',previous,previous)
    raw={'data':{'candles':saved}} if saved is not None else request(client,f'/historical-candle/{key}/day/{previous}/{previous}',stage='previous daily OHLC')
    rows=candles((raw.get('data') or {}).get('candles') or [])
    row=next((b for b in rows if b['time'][:10]==str(previous)),{})
    result={**row,'date':str(previous)} if row else {}
    if result:
        with _LOCK:_CACHE[cache_key]=result
    return result

def minute_history(client,key,first,end,*,expired=False):
    key_id=ident(key,first,end,expired,'gap-fibo-data-v2-5m');path=ROOT/'market'/f'{key_id}.json.gz'
    if end<datetime.now(IST).date() and path.exists():return load_json(path)
    cache_key=('minutes',key,str(first),str(end),expired)
    with _LOCK:
        cached=_CACHE.get(cache_key)
        # Live freshness is coordinated centrally at completed-bar boundaries;
        # a longer local timer could otherwise mask a newly closed candle.
        if cached and end<datetime.now(IST).date() and time.monotonic()-cached[0]<45:return cached[1]
    from .prepared_history import load
    # 5m-only rule: this history is broker-native 5-minute bars.
    saved=load(key,'5minute',first,end) if not expired and end<datetime.now(IST).date() else None
    rows=candles(saved) if saved is not None else history(client,key,'5minute',first,end,expired=expired)
    if rows:
        if end<datetime.now(IST).date():json_write(path,rows)
        with _LOCK:_CACHE[cache_key]=(time.monotonic(),rows)
    return rows

def bars(client,key,now,previous,*,warmup=False,legacy=False):
    if legacy:
        rows=minute_history(client,key,now.date(),now.date())
        return five_minutes(atr_history(client,key,previous)+rows if warmup else rows,native=True)
    from .five_minute_data import read,atr_baseline
    rows=read(client,key,now)
    return atr_baseline(client,key,previous,now,int(getattr(client,'_gap_atr_period',14)))+rows if warmup else rows


def atr_history(client,key,previous):
    """Do not freeze an incomplete closing session in a historical disk cache."""
    from copy import copy
    from .engine import atr
    period=int(getattr(client,'_gap_atr_period',14));first=previous-timedelta(days=45)
    cache_key=('atr_history',key,str(previous),period)
    with _LOCK:
        saved=_CACHE.get(cache_key)
        if saved and (saved[2] or time.monotonic()-saved[0]<300):return saved[1]
    def ready(values):
        complete=five_minutes(values,native=True);value=atr(complete,period)
        tail=_stamp(complete[-1]['time']) if complete else None
        return value is not None and value>0 and tail is not None and tail.date()==previous and (tail.hour,tail.minute)==(15,25)
    from .prepared_history import load
    # Older strikes may not have traded for the entire 45-day activity window.
    # Only real archived rows are used; the required recent ATR suffix must pass.
    rows=candles(load(key,'5minute',first,previous,allow_partial=True) or [])
    if not ready(rows):rows=minute_history(client,key,first,previous)
    if ready(rows):
        with _LOCK:_CACHE[cache_key]=(time.monotonic(),rows,True)
        return rows
    # One exact-session refresh per five minutes while missing. It uses the
    # same account-wide budget and never substitutes a quote or another strike.
    with _LOCK:_CACHE[cache_key]=(time.monotonic(),rows,False)
    # Other symbols use this client concurrently. Keep the refresh flag local
    # and bypass the live-candle reader only for this exact historical repair.
    repair=copy(client);repair._force_history_refresh=True
    latest=history(repair,key,'5minute',previous,previous,broker_only=True)
    if latest:
        rows=sorted([r for r in rows if r['time'][:10]!=str(previous)]+latest,key=lambda r:r['time'])
    good=ready(rows)
    with _LOCK:_CACHE[cache_key]=(time.monotonic(),rows,good)
    if good:
        path=ROOT/'market'/f"{ident(key,first,previous,False,'gap-fibo-data-v2-5m')}.json.gz"
        json_write(path,rows)
    return rows

def load_inputs(state,now,c=Settings()):
    from app.services.market_data_store import register_state
    register_state(state)
    from app.services.upstox_client import UpstoxClient
    from app.services.instrument_master import get_equity_fo_underlyings
    from app.services.fetcher import get_instrument_key
    from app.services.monthly_options_data import market_calendar
    from app.services.broker_request_control import GAP_FIBO
    client=UpstoxClient();client.history_resolution_seconds=300;client._gap_atr_period=c.atr_period
    client.budget_family=GAP_FIBO;client.market_stream_priority=100
    if not client.is_authenticated():raise ValueError('Connect Upstox on this installation for Gap + Fibo market data')
    holidays=market_calendar(client,now)
    if now.weekday()>=5 or now.date().isoformat() in holidays:return {},False
    previous=now.date()-timedelta(days=1)
    while previous.weekday()>=5 or previous.isoformat() in holidays:previous-=timedelta(days=1)
    symbols=sorted(universe());keys={}
    for symbol in symbols:
        try:keys[symbol]=get_instrument_key(symbol)
        except Exception:keys[symbol]=None
    held={p['symbol']:p for p in state.get('open_positions',[])};armed=state.get('armed') or {}
    # Freeze the opening screen once per session. Warm only eight previously
    # unseen symbols per cycle instead of cold-downloading the entire universe.
    cold=[s for s in symbols if (now.date(),s) not in _OPENING_GAPS and s not in held and s not in armed]
    cold.sort(key=lambda s:(_SCAN_ATTEMPTS.get((now.date(),s),0),s));allowed=set(cold[:8])
    symbols.sort(key=lambda s:(s not in held,s not in armed,_SCAN_ATTEMPTS.get((now.date(),s),0),s))
    underquotes=quotes(client,keys.values());snapshots={};wanted=set();abort=threading.Event();abort_error=[None]
    def one(symbol):
        key=keys[symbol]
        if (now.date(),symbol) in _SCREENED_OUT and symbol not in held and symbol not in armed:return symbol,None
        from .five_minute_data import DATA_VERSION
        base={'kind':'index' if symbol in INDICES else 'stock','previous_session':previous.isoformat(),'underlying_quote':underquotes.get(key,{}),'underlying_key':key,'data_version':DATA_VERSION}
        position=held.get(symbol)
        legacy=bool(position and position.get('data_version')!=DATA_VERSION)
        if legacy:base['data_version']=position.get('data_version','gap-fibo-data-v2-5m')
        if position:
            base['options']={position['instrument_key']:{'instrument_key':position['instrument_key'],'daily':position.get('source_daily',{}).get('option',{})}}
        try:
            if symbol in cold and symbol not in allowed:
                raise ValueError('Incremental 5-minute opening scan queued; no market-data request was made for this symbol in this cycle')
            if abort.is_set():
                base['error']={**abort_error[0],'symbol':symbol,'reason':abort_error[0]['reason']+' Further cold downloads paused for this cycle; held options still request fresh quotes.'}
                return symbol,base
            if not key:raise ValueError('Underlying instrument missing from current catalog')
            _SCAN_ATTEMPTS[(now.date(),symbol)]=time.monotonic()
            base.update(underlying_daily=daily(client,key,previous),underlying_bars=bars(client,key,now,previous,legacy=legacy))
            opening=next((b for b in base['underlying_bars'] if b['time'][:10]==now.date().isoformat() and _stamp(b['time']).hour==9 and _stamp(b['time']).minute==15),None)
            gap=(opening['open']/base['underlying_daily']['close']-1)*100 if opening and base['underlying_daily'] else None
            if gap is not None:_OPENING_GAPS[(now.date(),symbol)]=gap
            candidate=gap is not None and c.gap_min_pct<=abs(gap)<=c.gap_max_pct
            if not candidate and symbol not in held and symbol not in armed:
                if gap is not None:
                    with _LOCK:
                        if len(_SCREENED_OUT)>5000:_SCREENED_OUT.clear()
                        _SCREENED_OUT.add((now.date(),symbol))
                return symbol,None
            if not position and opening:
                from .five_minute_data import opening_minute
                base['underlying_open_minute']=opening_minute(client,key,now,opening)
            catalogue=contracts(symbol,now.date());base['contracts']=catalogue
            spot=underquotes.get(key,{}).get('ltp');side='CE' if gap is not None and gap>0 else 'PE'
            selected=choose_contract(catalogue,side,spot,now) if spot else None
            frozen=(held.get(symbol) or armed.get(symbol) or {})
            option_keys={r['instrument_key'] for r in [selected,frozen] if r and r.get('instrument_key')}
            base.setdefault('options',{})
            if symbol in INDICES:
                futures=[r for r in catalogue if r['option_type']=='FUT']
                if futures:
                    future=min(futures,key=lambda r:r['expiry']);base['futures_contract']=future
                    base['futures_bars']=bars(client,future['instrument_key'],now,previous,legacy=legacy)
            for token in option_keys:
                meta=next((r for r in catalogue if r['instrument_key']==token),None) or frozen
                d=daily(client,token,previous)
                base['options'][token]={'instrument_key':token,'daily':d,'previous_oi':d.get('oi'),'bars':bars(client,token,now,previous,warmup=True,legacy=legacy),'contract':meta}
                if not position:
                    from .five_minute_data import opening_minute
                    first=next((b for b in base['options'][token]['bars'] if _stamp(b['time']).date()==now.date() and _stamp(b['time']).time().isoformat()=='09:15:00'),None)
                    if first:base['options'][token]['opening_minute']=opening_minute(client,token,now,first)
            return symbol,base
        except Exception as exc:
            from app.services.stock_option_intra.research_data import ResearchDataError,provider_error
            if isinstance(exc,ResearchDataError) and exc.fatal:
                with _LOCK:
                    if abort_error[0] is None:abort_error[0]=dict(exc.detail)
                    abort.set()
            if isinstance(exc,ValueError) and str(exc).startswith('Incremental 5-minute opening scan queued'):
                base['error']={'symbol':symbol,'stage':'Opening scan','reason':str(exc)}
            else:base['error']=(exc.detail if isinstance(exc,ResearchDataError) else provider_error(exc,stage='Gap + Fibo data',symbol=symbol).detail)
            return symbol,base
    with ThreadPoolExecutor(max_workers=2) as pool:
        for symbol,base in pool.map(one,symbols):
            if base is not None:snapshots[symbol]=base;wanted.update((base.get('options') or {}).keys())
    # Quotes are read last: slow backfills must count against quote freshness.
    latest=quotes(client,list(wanted)+list(keys[s] for s in snapshots))
    for symbol,base in snapshots.items():
        base['underlying_quote']=latest.get(keys[symbol],{})
        for token,o in (base.get('options') or {}).items():o['quote']=latest.get(token,{})
    return snapshots,True
