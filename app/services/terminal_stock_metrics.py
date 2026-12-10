"""Bounded, display-only stock metrics from existing completed cash candles."""
from collections import OrderedDict
from datetime import datetime, time, timedelta
import threading
import time as clock

from sqlalchemy import text
from .market_data_store import IST

_CACHE=OrderedDict();_LOCK=threading.Lock()


def calculate(rows, *, studies=False):
    result={'metrics_as_of':rows[-1]['date'] if rows else None,'cash_close':rows[-1]['close'] if rows else None,
            'cash_change_pct':(rows[-1]['close']/rows[-2]['close']-1)*100 if len(rows)>1 else None,'volume_10d_vs_avg_pct':None,
            'momentum_3m_pct':None,'range_10w_pct':None,'range_10w_low':None,'range_10w_high':None,'rsi14':None,'ema20':None,'ema50':None,
            'average_volume_20d':None,'average_volume_10d':None,'rvol20':None}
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
    if studies:
        from .terminal_studies import ema
        for period in (20,50):
            if fresh(period*5+1,period*9):
                result[f'ema{period}']=ema([r['close'] for r in rows[-251:]],period)[-1]
        if fresh(71,140):
            gains=losses=0.0
            for i in range(1,len(rows)):
                change=rows[i]['close']-rows[i-1]['close']
                if i<=14:
                    gains+=max(change,0);losses+=max(-change,0)
                    if i<14:continue
                    gains/=14;losses/=14
                else:
                    gains=(gains*13+max(change,0))/14;losses=(losses*13+max(-change,0))/14
            result['rsi14']=50 if gains==losses==0 else 100 if losses==0 else 100-100/(1+gains/losses)
        for period in (10,20):
            if fresh(period,period*2) and all(r['volume'] is not None and r['volume']>=0 for r in rows[-period:]):
                result[f'average_volume_{period}d']=sum(r['volume'] for r in rows[-period:])/period
        if fresh(21,45) and all(r['volume'] is not None and r['volume']>0 for r in rows[-21:]):
            baseline=sum(r['volume'] for r in rows[-21:-1])/20
            result['rvol20']=rows[-1]['volume']/baseline
    return result


def read(db, instruments, cutoff, *, studies=False):
    """One indexed query: 70 metric bars, or 251 for visible studies. No fetches."""
    found={};missing=[];now=clock.monotonic();scope=str(db.get_bind().url)
    with _LOCK:
        for symbol,key in instruments.items():
            identity=(scope,key,str(cutoff),studies);cached=_CACHE.get(identity)
            if cached and now-cached[0]<60:found[symbol]=cached[1];_CACHE.move_to_end(identity)
            else:missing.append((symbol,key))
    if not missing:return found
    end=datetime.combine(cutoff+timedelta(days=1),time.min,IST)
    # Visible pages only. The primary key provides the instrument/day lookup.
    values=db.execute(text("""SELECT k.key,c.bar_time,c.high,c.low,c.close,c.volume,c.observed_at,c.received_at,c.source_event_id
        FROM unnest(CAST(:keys AS text[])) AS k(key)
        CROSS JOIN LATERAL (SELECT bar_time,high,low,close,volume,observed_at,received_at,source_event_id FROM queryable_candles
            WHERE instrument_key=k.key AND interval='day' AND bar_time<:end
            ORDER BY bar_time DESC LIMIT :bar_limit) c"""),{'keys':list({key for _,key in missing}),'end':end,'bar_limit':251 if studies else 70}).all()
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
            value=calculate([daily[d] for d in sorted(daily)],studies=studies)
            found[symbol]=value;_CACHE[(scope,key,str(cutoff),studies)]=(now,value)
        while len(_CACHE)>256:_CACHE.popitem(last=False)
    return found
