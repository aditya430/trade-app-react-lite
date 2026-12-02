"""Bounded, display-only stock metrics from existing completed cash candles."""
from collections import OrderedDict
from datetime import datetime, time, timedelta
import threading
import time as clock

from sqlalchemy import text
from .market_data_store import IST

_CACHE=OrderedDict();_LOCK=threading.Lock()


def calculate(rows):
    result={'metrics_as_of':rows[-1]['date'] if rows else None,'cash_close':rows[-1]['close'] if rows else None,
            'cash_change_pct':(rows[-1]['close']/rows[-2]['close']-1)*100 if len(rows)>1 else None,'volume_10d_vs_avg_pct':None,
            'momentum_3m_pct':None,'range_10w_pct':None,'range_10w_low':None,'range_10w_high':None}
    if not rows:return result
    # An interrupted series must not silently turn years into "three months".
    fresh=lambda n,days:len(rows)>=n and (datetime.fromisoformat(rows[-1]['date'])-datetime.fromisoformat(rows[-n]['date'])).days<=days
    if fresh(64,120):result['momentum_3m_pct']=(rows[-1]['close']/rows[-64]['close']-1)*100
    if fresh(50,100):
        low=min(r['low'] for r in rows[-50:]);high=max(r['high'] for r in rows[-50:])
        result.update(range_10w_low=low,range_10w_high=high,range_10w_pct=(high/low-1)*100 if low>0 else None)
    if fresh(60,110) and all(r['volume'] is not None and r['volume']>=0 for r in rows[-60:]):
        baseline=sum(r['volume'] for r in rows[-60:-10])/50
        if baseline>0:result['volume_10d_vs_avg_pct']=100*sum(r['volume'] for r in rows[-10:])/10/baseline
    return result


def read(db, instruments, cutoff):
    """One indexed lateral query, at most 70 bars per visible symbol. No fetches."""
    found={};missing=[];now=clock.monotonic();scope=str(db.get_bind().url)
    with _LOCK:
        for symbol,key in instruments.items():
            identity=(scope,key,str(cutoff));cached=_CACHE.get(identity)
            if cached and now-cached[0]<60:found[symbol]=cached[1];_CACHE.move_to_end(identity)
            else:missing.append((symbol,key))
    if not missing:return found
    end=datetime.combine(cutoff+timedelta(days=1),time.min,IST)
    # Visible pages only. The primary key provides the instrument/day lookup.
    values=db.execute(text("""SELECT k.key,c.bar_time,c.high,c.low,c.close,c.volume,c.observed_at,c.received_at,c.source_event_id
        FROM unnest(CAST(:keys AS text[])) AS k(key)
        CROSS JOIN LATERAL (SELECT bar_time,high,low,close,volume,observed_at,received_at,source_event_id FROM queryable_candles
            WHERE instrument_key=k.key AND interval='day' AND bar_time<:end
            ORDER BY bar_time DESC LIMIT 70) c"""),{'keys':list({key for _,key in missing}),'end':end}).all()
    grouped={};versions={}
    for row in reversed(values):
        day=row.bar_time.astimezone(IST).date().isoformat()
        identity=(row.key,day);version=(row.observed_at,row.received_at,row.source_event_id)
        if identity in versions and versions[identity]>=version:continue
        versions[identity]=version
        grouped.setdefault(row.key,{})[day]={'date':day,'high':float(row.high),'low':float(row.low),
            'close':float(row.close),'volume':float(row.volume) if row.volume is not None else None}
    with _LOCK:
        for symbol,key in missing:
            daily=grouped.get(key,{})
            value=calculate([daily[d] for d in sorted(daily)])
            found[symbol]=value;_CACHE[(scope,key,str(cutoff))]=(now,value)
        while len(_CACHE)>256:_CACHE.popitem(last=False)
    return found
