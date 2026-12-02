"""Read-only market-data adapter. Preserve candle volume and OI separately."""
from __future__ import annotations
from datetime import datetime,date,time,timedelta
from statistics import median
from concurrent.futures import ThreadPoolExecutor
import threading
from app.services.nifty_ema_option_model import IST,_stamp,_finite
from .engine import evaluate,choose_contract,Settings,fresh

_CACHE={};_LOCK=threading.RLock()


def candles(raw):
    result={}
    for row in raw:
        try:
            stamp=_stamp(row['time'] if isinstance(row,dict) else row[0])
            if isinstance(row,dict):
                p={k:_finite(row.get(k)) for k in ('open','high','low','close','volume','oi')}
                if p['oi'] is None:p['oi']=_finite(row.get('open_interest'))
            else:p={k:_finite(row[i]) if len(row)>i else None for k,i in [('open',1),('high',2),('low',3),('close',4),('volume',5),('oi',6)]}
            if any(p[k] is None or p[k]<=0 for k in ('open','high','low','close')):continue
            if p['low']>min(p['open'],p['close']) or p['high']<max(p['open'],p['close']):continue
            result[stamp.isoformat()]={'time':stamp.isoformat(),**p}
        except (KeyError,ValueError,TypeError,IndexError):continue
    return [result[k] for k in sorted(result)]


def five_minutes(minutes,session_days=None,*,native=False):
    # native=True: input is already broker-native 5-minute candles (Upstox
    # stamps the bar start), each is one complete bar. Default aggregates 1m
    # bars (e.g. today's live STORE feed) and requires all five minutes.
    groups={}
    for b in minutes:
        stamp=_stamp(b['time'])
        if stamp.second or stamp.microsecond or not time(9,15)<=stamp.time()<time(15,30):continue
        start=stamp.replace(minute=stamp.minute-stamp.minute%5)
        groups.setdefault(start,{})[stamp]=b
    out=[];cumulative={};expected={};valid={}
    for start,parts in sorted(groups.items()):
        slots=[start] if native else [start+timedelta(minutes=i) for i in range(5)]
        day=start.date();expected.setdefault(day,datetime.combine(day,time(9,15),IST));valid.setdefault(day,True)
        if start!=expected[day]:valid[day]=False
        expected[day]=start+timedelta(minutes=5)
        if not all(s in parts for s in slots):
            valid[day]=False
            continue
        rows=[parts[s] for s in slots];vol=sum(r.get('volume') or 0 for r in rows)
        if any(not r.get('volume') or r['volume']<=0 for r in rows):valid[day]=False
        total,weighted=cumulative.get(start.date(),(0,0))
        total+=vol;weighted+=sum((r['high']+r['low']+r['close'])/3*(r.get('volume') or 0) for r in rows)
        cumulative[start.date()]=(total,weighted)
        out.append({'time':start.isoformat(),'open':rows[0]['open'],'high':max(r['high'] for r in rows),'low':min(r['low'] for r in rows),
                    'close':rows[-1]['close'],'volume':vol,'vwap':weighted/total if total>0 and valid[day] else None})
    # Precompute same-time volume ratios once. Replay slices may then use the
    # attached ratios without repeatedly scanning months of earlier candles.
    days=sorted(set(session_days or [])|{b['time'][:10] for b in out});totals={}
    for b in out:
        if b['vwap'] is not None:
            slot=_stamp(b['time']).time()
            totals[(b['time'][:10],slot)]=cumulative_volume=totals.get((b['time'][:10],'running'),0)+b['volume']
            totals[(b['time'][:10],'running')]=cumulative_volume
    day_index={day:i for i,day in enumerate(days)}
    for b in out:
        day=b['time'][:10];slot=_stamp(b['time']).time();i=day_index[day];amount=totals.get((day,slot))
        for n in (5,20):
            previous=[totals.get((d,slot)) for d in days[max(0,i-n):i]]
            average=sum(previous)/n if len(previous)==n and all(v is not None and v>0 for v in previous) else None
            b[f'volume_ratio_{n}d']=amount/average if amount is not None and average else None
    return out


def history(client,key,interval,start,end,*,expired=False,raw_oi=False):
    from app.services.candle_cache import get_historical_candles_cached
    if expired:
        payload=client._request('GET',f'/expired-instruments/historical-candle/{key}/{interval}/{end}/{start}')
    elif raw_oi:
        # Stream-derived cache bars do not necessarily carry historical OI.
        from .research_data import history as raw_history
        return raw_history(client,key,interval,start,end,expired=expired,broker_only=True)
    elif interval in ('1minute','5minute') and (date.fromisoformat(str(end)) < datetime.now(IST).date()-timedelta(days=20) or (date.fromisoformat(str(end))-date.fromisoformat(str(start))).days>20):
        # The shared live-minute cache deliberately retains only a short rolling
        # window. Research/TOD-volume history must not be trimmed by that policy.
        rows=[];cursor=date.fromisoformat(str(start));last=date.fromisoformat(str(end))
        while cursor<=last:
            # 5m history allows wider broker ranges; keep each request bounded.
            until=min(cursor+timedelta(days=7 if interval=='1minute' else 27),last)
            part=client.get_historical_candles(key,interval,cursor.isoformat(),until.isoformat())
            rows.extend((part.get('data') or {}).get('candles') or []);cursor=until+timedelta(days=1)
        payload={'data':{'candles':rows}}
    else:payload=get_historical_candles_cached(client,key,interval,str(start),str(end))
    return candles((payload.get('data') or {}).get('candles') or [])


def prior_session(day):
    from app.services.market_hours import is_trading_day
    day-=timedelta(days=1)
    for _ in range(20):
        if is_trading_day(day):return day
        day-=timedelta(days=1)
    raise ValueError('Prior exchange session unavailable')


def contract_rows(symbol,day):
    from app.services.futures_dashboard import _derivative_rows,_contract_kind,_instrument_key,_lot_size,_strike,_contract_label
    result=[]
    for expiry,row in _derivative_rows(symbol,day):
        if expiry.year!=day.year or expiry.month!=day.month:continue
        kind=_contract_kind(row);typ='CE' if 'CE' in kind else 'PE' if 'PE' in kind else 'FUT' if 'FUT' in kind else None
        token=_instrument_key(row)
        if not typ or not token:continue
        result.append({'instrument_key':token,'option_type':typ,'strike':_strike(row) or 0,'lot_size':_lot_size(row),
                       'expiry':expiry.isoformat(),'contract':_contract_label(row,symbol,expiry,typ,_strike(row))})
    return result


def prepare(client,symbol,key,day,contracts=None):
    prev=prior_session(day);contracts=contracts if contracts is not None else contract_rows(symbol,day)
    futures=[c for c in contracts if c['option_type']=='FUT' and c['expiry']>=day.isoformat()]
    if not futures:raise ValueError('Current-month futures contract unavailable for OI')
    future=min(futures,key=lambda c:c['expiry'])
    def saved(label,read,usable):
        identity=('opening-input',str(day),symbol,future['instrument_key'],label)
        with _LOCK:value=_CACHE.get(identity)
        if value is not None:return value
        value=read()
        if usable(value):
            with _LOCK:_CACHE[identity]=value
        return value
    old=saved('previous-future',lambda:history(client,future['instrument_key'],'day',prev,prev,expired=future.get('expired',False),raw_oi=True),
              lambda rows:any(b['time'][:10]==prev.isoformat() and b.get('oi') and b['oi']>0 for b in rows))
    old=[b for b in old if b['time'][:10]==prev.isoformat()]
    # Rule change (5m only): 09:20 OI/close was the 09:19 one-minute bar; it is
    # now the 09:15-09:20 5-minute bar (stamped 09:15), complete at 09:20.
    minutes=saved('future-0920',lambda:history(client,future['instrument_key'],'5minute',day,day,expired=future.get('expired',False),raw_oi=True),
                  lambda rows:any(_stamp(b['time']).time()==time(9,15) and b['time'][:10]==day.isoformat() and b.get('oi') and b['oi']>0 for b in rows))
    minute=next((b for b in minutes if _stamp(b['time']).time()==time(9,15) and b['time'][:10]==day.isoformat()),None)
    daily=saved('previous-cash',lambda:history(client,key,'day',prev,prev),lambda rows:any(b['time'][:10]==prev.isoformat() for b in rows))
    daily=[b for b in daily if b['time'][:10]==prev.isoformat()]
    cash_minutes=history(client,key,'5minute',day,day)  # 5m bars (key kept as 'minutes')
    return {'previous_session':prev.isoformat(),'minutes':cash_minutes,'bars':five_minutes(cash_minutes,native=True),'contracts':[c for c in contracts if c['option_type'] in ('CE','PE')], 'previous_daily':daily[-1] if daily else {},
            'previous_oi':old[-1].get('oi') if old else None,'previous_future_close':old[-1].get('close') if old else None,
            'oi_0920':minute.get('oi') if minute else None,'future_0920_close':minute.get('close') if minute else None,
            'oi_time':datetime.combine(day,time(9,20),IST).isoformat() if minute else None,'oi_contract':future['instrument_key'],'previous_oi_contract':future['instrument_key']}


def sector_contexts(quotes,previous,keys,now,settings):
    from app.services.rs_classification import classify_stock
    groups={};nifty=quotes.get('NSE_INDEX|Nifty 50',{});index0=previous.get('NIFTY')
    benchmark=(nifty['ltp']/index0-1)*100 if index0 and nifty.get('ltp') and fresh(nifty,now,settings) else None
    for symbol,key in keys.items():
        q=quotes.get(key,{});p=previous.get(symbol);sector=classify_stock(symbol)['sector']
        if sector!='Unclassified' and p and q.get('ltp') and fresh(q,now,settings):groups.setdefault(sector,[]).append((q['ltp']/p-1)*100)
    return {name:{'name':name,'count':len(values),'return_pct':median(values),'benchmark_return_pct':benchmark,'as_of':now.isoformat()} for name,values in groups.items()}


def load_inputs(state,now,settings):
    from app.services.market_data_store import register_state
    register_state(state)
    from app.services.upstox_client import UpstoxClient
    from app.services.instrument_master import get_equity_fo_underlyings
    from app.services.fetcher import get_instrument_key
    from app.services.monthly_options_data import _quotes
    from app.services.rs_classification import classify_stock
    client=UpstoxClient();client.history_resolution_seconds=300
    if not client.is_authenticated():raise ValueError('Connect Upstox on this installation for stock-option data')
    day=now.date();prev=prior_session(day)
    symbols=get_equity_fo_underlyings();keys={}
    for s in symbols:
        try:keys[s]=get_instrument_key(s)
        except ValueError:pass
    # Batched fresh stock quotes provide all-sector breadth without minute
    # history requests for every stock on every poll.
    cache_day=day.isoformat()
    with _LOCK:
        if _CACHE.get('day')!=cache_day:_CACHE.clear();_CACHE['day']=cache_day
        morning=_CACHE.setdefault('morning',{});previous=_CACHE.setdefault('previous',{});pending=_CACHE.setdefault('pending',{});attempts=_CACHE.setdefault('attempts',{})
    if 'session_days' not in _CACHE:
        rows=history(client,'NSE_INDEX|Nifty 50','day',day-timedelta(days=65),prev)
        _CACHE['session_days']=sorted({r['time'][:10] for r in rows}|{day.isoformat()})
        last=next((r for r in rows if r['time'][:10]==prev.isoformat()),None)
        if last:previous['NIFTY']=last['close']
    def morning_one(item):
        symbol,key=item
        if symbol in morning or (now.timestamp()-attempts.get(symbol,0)<120):return
        attempts[symbol]=now.timestamp()
        try:
            snap=prepare(client,symbol,key,day)
            pending[symbol]=snap
            if snap['previous_daily']:previous[symbol]=snap['previous_daily']['close']
            # Retry incomplete 09:20 OI; never substitute current OI for it.
            if snap.get('oi_0920') and snap.get('previous_oi'):morning[symbol]=snap
        except Exception as exc:
            from .research_data import live_failure
            pending[symbol]={'error':live_failure(exc,stage='09:20 stock/futures input')}
    if now.time()>=time(9,20):
        # Cold/missing-OI retries previously redownloaded four histories for
        # every F&O stock every two minutes. Warm a bounded rotating batch;
        # both intraday option books share it, including successful stages.
        queued=[(s,k) for s,k in keys.items() if s not in morning and now.timestamp()-attempts.get(s,0)>=900]
        queued.sort(key=lambda item:(attempts.get(item[0],0),item[0]))
        with ThreadPoolExecutor(max_workers=3) as pool:list(pool.map(morning_one,queued[:12]))
    result={};wanted={p['instrument_key'] for p in state.get('open_positions',[])}
    held={p['symbol'] for p in state.get('open_positions',[])}
    for symbol,key in keys.items():
        base=morning.get(symbol) or pending.get(symbol)
        if not base:
            result[symbol]={'error':'Waiting for exact 09:20 futures OI / previous same-contract OI'};continue
        snap={**base};result[symbol]=snap
        oi0=base.get('previous_oi') or 0
        qualified=oi0>0 and ((base.get('oi_0920') or 0)/oi0-1)*100>=settings.oi_min_pct
        if qualified or symbol in held:
            try:
                histkey=('cash-history',symbol)
                if histkey not in _CACHE:
                    _CACHE[histkey]=history(client,key,'5minute',day-timedelta(days=65),prev)
                current=history(client,key,'5minute',day,day)
                snap.update(minutes=current,bars=five_minutes(_CACHE[histkey]+current,_CACHE['session_days'],native=True))
            except Exception:snap['error']='Cash minute/volume history unavailable'
    # Quotes are collected after cold-cache history loading, so that the first
    # full-universe pass cannot make the sector/stock execution reference stale.
    observed=datetime.now(IST)
    quotes=_quotes(client,[*keys.values(),'NSE_INDEX|Nifty 50'])
    sectors=sector_contexts(quotes,previous,keys,observed,settings)
    for symbol,snap in result.items():
        snap.update(cash_quote=quotes.get(keys[symbol],{}),sector_context=sectors.get(classify_stock(symbol)['sector'],{}))
        signal=evaluate(symbol,snap,observed,settings)
        if signal['status']=='Qualified' and snap['cash_quote'].get('ltp'):
            contract=choose_contract(snap['contracts'],signal['side'],snap['cash_quote']['ltp'],observed)
            if contract:wanted.add(contract['instrument_key'])
    option_quotes=_quotes(client,wanted)
    for snap in result.values():snap['option_quotes']=option_quotes
    return result
