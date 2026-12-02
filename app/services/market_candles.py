"""One live-candle read path for all strategies; historical OI/replay bypass it.

Historical warmup uses the raw shared broker cache. Current-session consumers
read the persistent minute bus and request a deduplicated background gap repair.
"""
from datetime import date,datetime,timedelta
import threading
import time
import requests
from urllib.parse import quote,unquote

from .market_data_store import STORE,IST,epoch,session_bounds

INTERVALS={'1minute':1,'5minute':5,'15minute':15,'30minute':30,'1hourly':60}


class CandleInputPending(ValueError):
    pass


_CALENDAR_CACHE={'checked':0,'dates':set()}


def is_exchange_session(day):
    if day.weekday()>=5:return False
    if time.monotonic()-_CALENDAR_CACHE['checked']>60:
        # Read the already collected calendar, never download it on a candle read.
        from .runtime_state import get_runtime_state
        from .market_hours import HOLIDAY_STATE_KEY
        saved=get_runtime_state(HOLIDAY_STATE_KEY,{}) or {}
        _CALENDAR_CACHE.update(checked=time.monotonic(),dates=set(saved.get('dates') or []))
    from .monthly_options_data import _CALENDAR
    from .market_hours import _HOLIDAYS
    known=set(_CALENDAR_CACHE['dates'])|set(_CALENDAR.get('holidays') or [])|set(_HOLIDAYS.get('dates') or [])
    return day.isoformat() not in known


def enabled(client):
    # Strict research calls use raw _request and never enter this gateway.
    return not getattr(client,'_market_data_bypass',False)


def aggregate(rows,minutes,now):
    if minutes==1:return rows
    groups={}
    for r in rows:
        at=epoch(r[0]);t=datetime.fromtimestamp(at,IST)
        offset=(t.hour*60+t.minute-555)%minutes
        start=int(at-offset*60);groups.setdefault(start,{})[int(at)]=r
    out=[]
    for start,parts in sorted(groups.items()):
        if start+minutes*60>now or any(start+i*60 not in parts for i in range(minutes)):continue
        bars=[parts[start+i*60] for i in range(minutes)]
        out.append([datetime.fromtimestamp(start,IST).isoformat(),bars[0][1],max(r[2] for r in bars),min(r[3] for r in bars),bars[-1][4],sum(r[5] for r in bars),None])
    return out


def history(client,key,interval,first,last,raw_fetch,*,store=None):
    store=store or STORE
    key=unquote(str(key))
    first,last=date.fromisoformat(str(first)),date.fromisoformat(str(last))
    today=datetime.fromtimestamp(store.clock(),IST).date()
    if interval not in INTERVALS or last<today or not key.startswith(('NSE_','BSE_')):
        return raw_fetch(first,last)
    if first>last:raise ValueError('Invalid candle date range')
    if not is_exchange_session(today):
        return raw_fetch(first,today-timedelta(days=1)) if first<today else {'status':'success','data':{'candles':[]},'_market_data_source':'exchange_closed'}
    consumer=threading.current_thread().name
    store.demand([key],consumer=consumer,priority=60)
    past=[]
    if first<today:
        prior=raw_fetch(first,today-timedelta(days=1))
        past=list((prior.get('data') or {}).get('candles') or [])
    resolution=getattr(client,'history_resolution_seconds',60)
    if not isinstance(resolution,(int,float)) or resolution<60:resolution=60
    missing=store.missing(key,today,int(resolution))
    warning=None
    if missing:
        store.enqueue(key,today,priority=store.priority(key,60))
        label=datetime.fromtimestamp(missing[0],IST).strftime('%H:%M')
        warning=f'Shared candles warming / repairing {key}: {len(missing)} missing completed minutes from {label} IST. Background history recovery is queued; no late or fabricated entries.'
        # Interactive charts can display known history while recovery runs.
        # Strategy readers remain strict, and display consumers must withhold
        # any larger candle whose source minutes are incomplete.
        if not getattr(client,'_market_data_chart',False):
            raise CandleInputPending(warning)
    live=store.candles(key,today,complete=True)
    if getattr(client,'_market_data_include_forming',False):
        # Display/open-price reads may include ONLY the currently forming minute;
        # an older, unfinalized snapshot must not mature just because time passed.
        current=int(store.clock()//60)*60
        live=[r for r in live if epoch(r[0])!=current]+[r for r in store.candles(key,today,complete=False) if epoch(r[0])==current]
    # Request an initial session snapshot even in the first minute of the day.
    if not live and datetime.fromtimestamp(store.clock(),IST).hour*60+datetime.fromtimestamp(store.clock(),IST).minute>=555:
        store.enqueue(key,today,priority=60)
    live=aggregate(live,INTERVALS[interval],store.clock()-2)
    # Closed dates outside the requested range are never replaced by live data.
    rows=past+live
    with store.connect() as db:
        observed=db.execute('SELECT MAX(observed) FROM candles WHERE instrument=? AND at>=? AND at<?',
            (key,datetime.combine(today,datetime.min.time(),IST).timestamp(),datetime.combine(today+timedelta(days=1),datetime.min.time(),IST).timestamp())).fetchone()[0]
    return {'status':'success','data':{'candles':rows},'_market_data_source':'shared_stream_store',
            **({'_chart_warning':warning} if warning else {}),
            '_cache_observed_at':datetime.fromtimestamp(observed,IST).isoformat() if observed else None}


def repair_once(client,owner,*,store=None):
    """One idempotent job, at most one bounded provider call; never an order."""
    store=store or STORE
    token=getattr(client,'access_token','')
    if store.recovery_pause(token):return False
    job=store.job(owner)
    if not job:return False
    key,session,attempts=job
    if not is_exchange_session(date.fromisoformat(session)):
        store.finish(job,owner);return True
    try:
        observed=store.clock();today=datetime.fromtimestamp(observed,IST).date().isoformat()
        encoded_key=quote(key,safe='')
        path=f'/historical-candle/intraday/{encoded_key}/1minute' if session==today else f'/historical-candle/{encoded_key}/1minute/{session}/{session}'
        result=client._request('GET',path)
        if result.get('status')=='error' or result.get('errors'):raise ValueError('Provider did not return usable candle data')
        rows=[r for r in (result.get('data') or {}).get('candles') or [] if str(r[0])[:10]==session]
        observed=min(observed,epoch(result.get('_history_observed_at')) or observed)
        store.rest(key,rows,observed)
        if not rows or store.missing(key,date.fromisoformat(session)):
            # The provider itself lacks these minutes; repeated retries rarely help and
            # starve fresh gaps (e.g. NIFTY 50) of the shared repair budget. Back off to 30 min.
            store.finish(job,owner,'Provider candles have gaps; missing minutes remain unavailable',
                         delay=min(120,10*2**min(attempts,3)) if attempts<3 else min(1800,120*2**min(attempts-3,4)))
        else:store.finish(job,owner)
    except Exception as exc:
        from .stock_option_intra.research_data import live_failure
        delay=max(10,min(900,int(getattr(exc,'retry_after',10*2**min(attempts,6)))))
        reason=live_failure(exc,stage='Shared candle recovery')
        status=getattr(getattr(exc,'response',None),'status_code',None)
        if status in (401,403,429) or status is not None and status>=500 or isinstance(exc,(requests.ConnectionError,requests.Timeout)):
            delay=max(delay,60 if status in (401,403) else 10)
            store.recovery_pause(token,delay,reason)
        store.finish(job,owner,reason,delay=delay)
    return True
