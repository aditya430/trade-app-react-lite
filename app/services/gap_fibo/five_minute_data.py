"""Bounded completed-five-minute reads; never manufacture missing minute ticks.

Use real shared minutes when complete, otherwise request broker-native 5m OHLC.
The original REST response is captured by UpstoxClient in the PostgreSQL archive.
VWAP is explicitly calculated from five-minute HLC3 and volume in both paths.
"""
import copy
import sqlite3
import threading
import time
from datetime import datetime,timedelta,time as day_time
import math
from urllib.parse import quote
from .engine import IST,_stamp,atr
from app.services.stock_option_intra.data import candles,five_minutes
from app.services.stock_option_intra.research_data import request
from app.services.market_candles import CandleInputPending

DATA_VERSION='gap-fibo-five-minute-v2'
_CACHE={}
_LOCK=threading.RLock()


def complete_bars(raw,now):
    """Keep only real, session-aligned completed bars and fail VWAP across gaps."""
    rows=candles(raw);out=[];sessions={}
    for bar in rows:
        at=_stamp(bar['time'])
        if at.second or at.microsecond or at.minute%5 or not day_time(9,15)<=at.time()<day_time(15,30) or at+timedelta(minutes=5)>now:continue
        day=at.date();expected,valid,total,weighted=sessions.get(day,(at.replace(hour=9,minute=15),True,0,0))
        vol=bar.get('volume')
        valid=valid and at==expected and vol is not None and vol>0
        if vol is not None and vol>0:
            total+=vol;weighted+=(bar['high']+bar['low']+bar['close'])/3*vol
        sessions[day]=(at+timedelta(minutes=5),valid,total,weighted)
        out.append({**bar,'vwap':weighted/total if valid and total>0 else None,
                    'vwap_basis':'5m HLC3 × volume','data_version':DATA_VERSION})
    return out


def expected_last(now):
    # Give a newly closed broker candle ten seconds to publish.
    at=(now-timedelta(seconds=10)).replace(second=0,microsecond=0)
    return min(at.replace(minute=at.minute-at.minute%5)-timedelta(minutes=5),at.replace(hour=15,minute=25))


def session_complete(rows,required):
    start=required.replace(hour=9,minute=15,second=0,microsecond=0)
    times={_stamp(b['time']) for b in rows}
    return all(start+timedelta(minutes=5*i) in times for i in range(int((required-start).total_seconds()/300)+1))


def read(client,key,now,*,first=None,last=None,refresh=False):
    """One cached request per bar, bounded retries for lagging/empty responses."""
    first=first or now.date();last=last or now.date();live=last==now.date()
    required=expected_last(now) if live else datetime.combine(last,day_time(15,25),IST)
    if live and required.time()<day_time(9,15):return []
    if live:
        from app.services.market_data_store import STORE
        try:
            # Reading here never registers a repair for every missing minute.
            streamed=complete_bars(five_minutes(candles(STORE.candles(key,last))),now)
            if streamed and _stamp(streamed[-1]['time'])>=required and session_complete(streamed,required):
                return streamed
        except (OSError,ValueError,sqlite3.Error):
            pass
    cache_key=(key,str(first),str(last),required.isoformat())
    with _LOCK:saved=_CACHE.get(cache_key)
    if not refresh and saved and saved['ready']:return copy.deepcopy(saved['rows'])
    if not refresh and saved and time.monotonic()<saved['retry_at']:raise CandleInputPending(saved['reason'])
    local=copy.copy(client);local.history_resolution_seconds=300
    # A lagging response is retried at most once per minute, not every tick.
    local._force_history_refresh=bool(saved or refresh)
    token=quote(key,safe='')
    path=f'/historical-candle/intraday/{token}/5minute' if live else f'/historical-candle/{token}/5minute/{last}/{first}'
    raw=request(local,path,stage='Gap + Fibo completed 5-minute history')
    rows=[b for b in complete_bars((raw.get('data') or {}).get('candles') or [],now) if first<=_stamp(b['time']).date()<=last]
    ready=bool(rows and _stamp(rows[-1]['time'])>=required)
    # The opening bar is mandatory; intraday gaps invalidate VWAP rather than
    # being filled with synthetic flat candles or carried prices.
    if live:ready=ready and session_complete(rows,required)
    reason=f'Broker 5-minute candles pending for the exact instrument through {required.strftime("%H:%M")} IST; bounded retry is scheduled. No minute ticks are reconstructed.'
    with _LOCK:
        _CACHE[cache_key]={'ready':ready,'rows':rows,'retry_at':time.monotonic()+60,'reason':reason}
        while len(_CACHE)>2000:_CACHE.pop(next(iter(_CACHE)))
    if not ready:raise CandleInputPending(reason)
    return copy.deepcopy(rows)


def atr_baseline(client,key,previous,now,period=14):
    cache_key=('atr',key,str(previous),period)
    with _LOCK:saved=_CACHE.get(cache_key)
    if saved and saved['ready']:return copy.deepcopy(saved['rows'])
    if saved and time.monotonic()<saved['retry_at']:raise CandleInputPending(saved['reason'])
    def ready(rows):
        value=atr(rows,period);tail=_stamp(rows[-1]['time']) if rows else None
        return value is not None and value>0 and tail.date()==previous and tail.time()==day_time(15,25)
    # Reuse a prepared minute archive locally. Only the most recent completed
    # option session is downloaded if the required ATR suffix is absent.
    from .prepared_history import load
    archived=load(key,'5minute',previous-timedelta(days=45),previous,allow_partial=True) or []
    rows=complete_bars(five_minutes(candles(archived),native=True),now)
    first=previous if period<75 else previous-timedelta(days=7*((period+1)//75))
    if not ready(rows):rows=read(client,key,now,first=first,last=previous,refresh=bool(saved))
    good=ready(rows)
    reason='Exact previous-session 5-minute ATR suffix is incomplete; no alternative strike or expiry is substituted.'
    with _LOCK:_CACHE[cache_key]={'ready':good,'rows':copy.deepcopy(rows),'retry_at':time.monotonic()+300,'reason':reason}
    if not good:raise CandleInputPending(reason)
    return rows


def opening_minute(client,key,now,opening):
    """A native 09:15 bucket does not prove its first trade occurred at 09:15."""
    from app.services.market_data_store import STORE
    expected=now.replace(hour=9,minute=15,second=0,microsecond=0)
    def match(raw):
        bar=next((b for b in candles(raw) if _stamp(b['time'])==expected),None)
        if bar and math.isclose(bar['open'],opening['open'],rel_tol=1e-9,abs_tol=1e-8):return bar
    try:
        found=match(STORE.candles(key,now.date()))
        if found:return found
    except (OSError,ValueError,sqlite3.Error):pass
    cache_key=('opening_minute',key,str(now.date()))
    with _LOCK:saved=_CACHE.get(cache_key)
    if saved and saved['ready']:
        found=match(saved['rows'])
        if found:return found
    if saved and not saved['ready'] and time.monotonic()<saved['retry_at']:raise CandleInputPending(saved['reason'])
    from app.services.stock_option_intra.research_data import history
    local=copy.copy(client);local._force_history_refresh=bool(saved)
    # Rule change (5m only): the 'opening minute' evidence is now the first
    # 5-minute bar (09:15) from broker-native 5m history, not the 09:15 1m bar.
    raw=history(local,key,'5minute',now.date(),now.date(),broker_only=True,stage='Gap + Fibo exact opening-bar (5m) evidence')
    found=match(raw)
    reason='Exact 09:15 opening minute is missing or conflicts with the 5-minute open; a later opening trade is not substituted.'
    with _LOCK:_CACHE[cache_key]={'ready':bool(found),'rows':[found] if found else [],'reason':reason,'retry_at':time.monotonic()+60}
    if not found:raise CandleInputPending(reason)
    return found
