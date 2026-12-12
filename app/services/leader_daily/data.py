"""One archive-first, bounded input cycle shared by both daily leader books."""
from datetime import datetime, timedelta
import time
from urllib.parse import quote

from .engine import IST, bars, previous_session
_CACHE={};_READ_AT={};_ATTEMPT={}


def archived(key,through,minimum=1):
    """Reuse verified bulk archive reads; never request the broker from a page."""
    from app.db import SessionLocal
    from app.services.chart_history import _read
    now=time.monotonic();saved=_CACHE.get(key,[])
    if len(saved)>=minimum and saved[-1]['time']==through:return saved
    if now-_READ_AT.get((key,through),-1e9)<60:return saved
    first=datetime.fromisoformat(saved[-5]['time'] if len(saved)>=5 else through).date()-timedelta(days=2) if len(saved)>=minimum else datetime.fromisoformat(through).date()-timedelta(days=800)
    start=datetime.combine(first,datetime.min.time(),IST)
    end=datetime.combine(datetime.fromisoformat(through).date()+timedelta(days=1),datetime.min.time(),IST)
    records=_read(key,('day',),start,end,SessionLocal,timeout_ms=10000)
    fresh=bars([{'time':r[0],'open':r[1],'high':r[2],'low':r[3],'close':r[4],'volume':r[5]} for _,r in records],through)
    result=bars(saved+fresh,through)[-650:];_CACHE[key]=result;_READ_AT[key,through]=now
    return result


def download(client,key,through,minimum=1):
    from app.services.stock_option_intra.research_data import request
    from app.services.stock_option_intra.data import candles
    saved=_CACHE.get(key,[])
    first=(datetime.fromisoformat(saved[-1]['time']).date()+timedelta(days=1)).isoformat() if len(saved)>=minimum else (datetime.fromisoformat(through).date()-timedelta(days=800)).isoformat()
    if first>through:return saved
    # Direct exact range: no live-price or alternate-instrument fallback.
    payload=request(client,f'/historical-candle/{quote(key,safe="")}/day/{through}/{first}',stage='Leader strategies completed daily history')
    fresh=bars(candles(((payload or {}).get('data') or {}).get('candles') or []),through)
    _CACHE[key]=bars(saved+fresh,through)[-650:]
    return _CACHE[key]


def ratings_for(day,benchmark_history):
    from app.services.rs_strength import VERSION,load_snapshots,canonical_symbols,build_strength,save_snapshot
    saved=load_snapshots([day]).get(day)
    if saved and saved.get('model_version')==VERSION:
        return {s:{'rating':r,'as_of':day,'source':'Recorded app RS snapshot','model_version':VERSION} for s,r in saved['ratings'].items()},None
    # Same reference universe and formula as RS. Reuse shared close histories;
    # never rerank just the F&O candidates or start a separate 750-stock fetch.
    from app.services.analysis_cache import load_rs_history
    payload=load_rs_history();histories=payload.get('histories',{});reference=canonical_symbols()
    def latest(rows):
        return any(str(r.get('time') or r.get('date'))[:10]==day if isinstance(r,dict) else str(r[0])[:10]==day for r in rows)
    fresh=sum(latest(histories.get(s,[])) for s in reference)
    if fresh<.95*len(reference):return {},f'App RS reference is not current: {fresh}/{len(reference)} stocks have the {day} close'
    try:result=build_strength(histories,benchmark_history,day,reference)
    except ValueError as exc:return {},str(exc)
    if result['as_of']!=day or result['reference_eligible']<2:return {},'Matching completed app RS reference unavailable'
    result['reference_symbols']=reference;save_snapshot(result)
    return {r['symbol']:{'rating':r['rating'],'as_of':day,'source':'Shared app RS model / completed closes','model_version':VERSION} for r in result['rows']},None


def load_inputs(states,now,configs):
    from app.services.upstox_client import UpstoxClient
    from app.services.monthly_options_data import market_calendar
    from app.services.daily_trend.data import catalogue,input_error
    from app.services.runtime_state import get_runtime_state
    client=UpstoxClient();errors=[];calendar_ok=True
    from app.services.broker_request_control import HISTORY_BACKFILL
    client.budget_family=HISTORY_BACKFILL
    try:
        saved=get_runtime_state('exchange_trading_holidays_v1',{}) or {}
        if client.is_authenticated():holidays=market_calendar(client,now)
        elif str(saved.get('fetched_at',''))[:4]==str(now.year):holidays=set(saved.get('dates',[]))
        else:raise ValueError('Verified exchange calendar unavailable')
    except Exception:
        holidays=set();calendar_ok=False
    session=str(now.date()) if now.hour*60+now.minute>=930 and now.weekday()<5 and str(now.date()) not in holidays else previous_session(str(now.date()),holidays)
    result={'session':session,'stocks':{},'futures':{},'index':[],'ratings':{},'data_errors':errors}
    if not calendar_ok:return result,holidays,False
    held=[p for state in states.values() for p in state.get('open_positions',[])]
    armed=[s for state in states.values() for s in state.get('setups',{}).values() if s['status']=='Armed']
    try:meta=deep_catalogue(catalogue(str(now.date())))
    except Exception:
        meta={};errors.append({'symbol':'Universe','reason':'Current F&O catalogue unavailable; existing frozen positions retained'})
    for p in held:
        from app.services.fetcher import get_instrument_key
        try:cash_key=get_instrument_key(p['symbol'])
        except ValueError:cash_key=None
        m=meta.setdefault(p['symbol'],{'cash_key':cash_key,'sector':p.get('sector'),'contracts':[]})
        m['contracts']=sorted({r['instrument_key']:r for r in m['contracts']+[p['contract']]}.values(),key=lambda r:r['expiry'])
    keys={r['cash_key'] for r in meta.values() if r.get('cash_key')}|{'NSE_INDEX|Nifty 500','NSE_INDEX|Nifty 50'}|set(_PROSPECTIVE)
    priority={'NSE_INDEX|Nifty 500','NSE_INDEX|Nifty 50'}
    for p in held:
        priority.add(p['futures_instrument_key']);keys.add(p['futures_instrument_key'])
        keys.update(r['instrument_key'] for r in meta[p['symbol']]['contracts'][:2]);priority.update(r['instrument_key'] for r in meta[p['symbol']]['contracts'][:2])
        if meta[p['symbol']].get('cash_key'):priority.add(meta[p['symbol']]['cash_key'])
    for s in armed:keys.add(s['entry_contract']['instrument_key']);priority.add(s['entry_contract']['instrument_key'])
    cash_min=max(max(c.high_sessions,c.slow_sma+c.sma_rise_sessions,c.volume_sessions+1,c.base_sessions+1) for c in configs.values())
    future_min=max(c.atr_sessions+1 for c in configs.values())
    minima={key:(cash_min if key.startswith('NSE_EQ|') else 253 if key.startswith('NSE_INDEX|') else future_min) for key in keys}
    collected={}
    for key in sorted(keys):
        try:collected[key]=archived(key,session,minima[key])
        except Exception:
            collected[key]=_CACHE.get(key,[]);errors.append({'symbol':key,'reason':'PostgreSQL daily archive read pending'})
    # At most six shared-budget requests per minute, only outside the regular
    # session. Both books share this queue and never compete for minute history.
    off_hours=not (now.weekday()<5 and str(now.date()) not in holidays and 555<=now.hour*60+now.minute<945)
    missing=[key for key in keys if len(collected.get(key,[]))<minima[key] or collected[key][-1]['time']!=session]
    missing.sort(key=lambda key:(key not in priority,_ATTEMPT.get(key,0),key))
    if client.is_authenticated() and off_hours:
        eligible=[key for key in missing if time.monotonic()-_ATTEMPT.get(key,-1e9)>=300][:6]
        for key in eligible:
            _ATTEMPT[key]=time.monotonic()
            try:collected[key]=download(client,key,session,minima[key])
            except Exception as exc:
                errors.append({'symbol':key,'reason':input_error(exc)})
                if getattr(getattr(exc,'response',None),'status_code',None)==429:break
    result['index']=collected.get('NSE_INDEX|Nifty 500',[])
    try:result['ratings'],reason=ratings_for(session,{'nifty50':collected.get('NSE_INDEX|Nifty 50',[]),'nifty500':result['index']})
    except Exception:reason='App RS snapshot or shared reference history unavailable'
    if reason:errors.append({'symbol':'RS rating','reason':reason})
    for symbol,m in meta.items():
        daily=collected.get(m.get('cash_key'),[]);result['stocks'][symbol]={**m,'daily':daily}
        if len(daily)<cash_min or daily[-1]['time']!=session:errors.append({'symbol':symbol,'reason':f'Need {cash_min} completed cash sessions through {session}; have {len(daily)} stored'})
        # Prewarm current/next futures only for high-RS candidates and held books.
        floor=min(c.rs_floor for c in configs.values())
        rating=result['ratings'].get(symbol,{}).get('rating')
        if rating is not None and rating>=floor or any(p['symbol']==symbol for p in held):
            for contract in m['contracts'][:2]:
                key=contract['instrument_key']
                if key not in collected:
                    try:collected[key]=archived(key,session,future_min)
                    except Exception:collected[key]=[]
                    # These keys enter the next shared preparation pass, bounded
                    # by the same six-request cap, not an extra download burst.
                result['futures'][key]=collected[key]
    for s in armed:
        key=s['entry_contract']['instrument_key'];result['futures'][key]=collected.get(key,[])
    for p in held:
        key=p['futures_instrument_key'];result['futures'][key]=collected.get(key,[])
    # Register prospective candidate contracts for the next bounded cycle.
    _PROSPECTIVE.clear();_PROSPECTIVE.update(result['futures'])
    result['preparation']={'state':'warming' if missing else 'ready','missing_daily_instruments':len(missing),'max_requests_per_cycle':6,'outside_market_downloads':True}
    return result,holidays,True


_PROSPECTIVE={}
def deep_catalogue(meta):
    return {s:{**r,'contracts':list(r['contracts'])} for s,r in meta.items()}


_LIVE_QUOTE_AT=-1e9
_LIVE_QUOTE_CACHE={}

def live_calendar(now):
    from app.services.upstox_client import UpstoxClient
    from app.services.monthly_options_data import market_calendar
    from app.services.runtime_state import get_runtime_state
    try:return market_calendar(UpstoxClient(),now),True
    except Exception:
        saved=get_runtime_state('exchange_trading_holidays_v1',{}) or {}
        return (set(saved.get('dates',[])),True) if str(saved.get('fetched_at',''))[:4]==str(now.year) else (set(),False)


def live_inputs(state,now,scanner='leaderPullback21'):
    """Held/armed quotes only. Stream first; grouped REST at most once / 10 seconds."""
    global _LIVE_QUOTE_AT,_LIVE_QUOTE_CACHE
    from .live_engine import INDEX,session_open,quote_price
    from .service import settings
    from app.services.live_quotes import collect_stream_market_quote_nodes
    from app.services.gap_fibo.data import quote_node
    from app.services.upstox_client import UpstoxClient
    holidays,ok=live_calendar(now)
    if not ok or not session_open(now,holidays):return {},holidays,ok
    held=state.get('open_positions',[]);keys={p['futures_instrument_key'] for p in held}
    keys.update(p['rollover_contract']['instrument_key'] for p in held if p.get('rollover_due') and p.get('rollover_contract'))
    from .reclaim import MODE, window
    candidates=[s for s in state.get('setups',{}).values()
                if s['status'] in {'Armed','Watching reclaim'} and s['scheduled_entry_date']==str(now.date())
                and window(s)[0]-timedelta(minutes=1)<=now<window(s)[1]]
    keys.update(s['entry_contract']['instrument_key'] for s in candidates if s.get('entry_contract'))
    cash_keys={s['cash_key'] for s in candidates if s.get('entry_mode')==MODE and s.get('cash_key')}
    keys.update(cash_keys)
    if candidates:keys.add(INDEX)
    if not keys:return {},holidays,ok
    from app.services.market_data_store import STORE
    held_keys={p['futures_instrument_key'] for p in held}|{p['rollover_contract']['instrument_key'] for p in held if p.get('rollover_due') and p.get('rollover_contract')}
    STORE.demand(held_keys,'ema21_live_held',priority=200,ttl=120)
    STORE.demand(keys-held_keys,'ema21_live_armed',priority=150,ttl=120)
    def normalized(key,node):
        return {**quote_node(node),'instrument_key':key,'session_ohlc':dict(node.get('ohlc') or {})}
    raw=collect_stream_market_quote_nodes(keys);latest={}
    for key,node in raw.items():
        if key not in keys:continue
        try:latest[key]=normalized(key,node)
        except (ValueError,TypeError,KeyError):continue
    c=settings(scanner)
    def incomplete(key):
        q=latest.get(key,{})
        if quote_price(q,key,now,c,index=key==INDEX or key in cash_keys)[1]:return True
        if key in cash_keys:
            try:return not 0<float(q['session_ohlc']['low'])<=q['ltp']<=float(q['session_ohlc']['high'])
            except (KeyError,TypeError,ValueError):return True
        return key!=INDEX and not (q.get('bid_qty',0)>0 and q.get('ask_qty',0)>0)
    missing=[k for k in keys if incomplete(k)]
    if missing and time.monotonic()-_LIVE_QUOTE_AT>=10:
        _LIVE_QUOTE_AT=time.monotonic()
        try:
            payload=UpstoxClient().get_market_quotes(sorted(missing))
            for name,node in (payload.get('data') or {}).items():
                key=node.get('instrument_token') or name
                if key in keys:_LIVE_QUOTE_CACHE[key]=normalized(key,node)
        except Exception:pass # The engine reports missing/stale quotes; no price fallback.
    for key in missing:
        if key in _LIVE_QUOTE_CACHE:latest[key]=_LIVE_QUOTE_CACHE[key]
    return latest,holidays,ok
