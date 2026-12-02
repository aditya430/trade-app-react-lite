"""Exact-contract closed history prepared in PostgreSQL, reusable after restart."""
from datetime import date, datetime, timedelta, timezone
import json
from sqlalchemy import select
from app.db import SessionLocal
from app.models import MarketArchiveEvent
from app.services.market_archive.spool import packed
from app.services.market_archive.reader import payload_bytes
from app.services.market_archive.writer import write_batch
from app.services.market_archive.history_download import validate
from app.services.market_data_store import IST
from .engine import ident

DATASET='gap_fibo_preparation_v1'


def missing_ranges(first,last,spans):
    cursor=first;out=[]
    for start,end in sorted(spans):
        if end<cursor or start>last:continue
        if start>cursor:out.append((cursor,min(last,start-timedelta(days=1))))
        cursor=max(cursor,end+timedelta(days=1))
        if cursor>last:break
    if cursor<=last:out.append((cursor,last))
    return out


def records(db,key,interval,first,last,now):
    lower=datetime.combine(first-timedelta(days=28),datetime.min.time(),IST)
    upper=datetime.combine(last+timedelta(days=1),datetime.min.time(),IST)
    query=select(MarketArchiveEvent).where(MarketArchiveEvent.kind=='rest_response',
        MarketArchiveEvent.dataset==DATASET,MarketArchiveEvent.instrument_key==key,MarketArchiveEvent.interval==interval,
        MarketArchiveEvent.event_at>=lower,MarketArchiveEvent.event_at<upper,
        MarketArchiveEvent.observed_at<=now,MarketArchiveEvent.received_at<=now)
    rows=db.scalars(query.order_by(MarketArchiveEvent.observed_at,MarketArchiveEvent.event_id).limit(2000)).all()
    result=[]
    for row in rows:
        context=row.context or {}
        if context.get('retry_after') and datetime.fromisoformat(context['retry_after'])<=now:continue
        start,end=context.get('from_date'),context.get('covered_to')
        if start and end and start<=end and start<=str(last) and end>=str(first):result.append(row)
    return result


def coverage(key,interval,first,last,*,now=None,db=None):
    now=now or datetime.now(timezone.utc)
    if db is None:
        with SessionLocal() as session:return coverage(key,interval,first,last,now=now,db=session)
    return [(date.fromisoformat(r.context['from_date']),date.fromisoformat(r.context['covered_to'])) for r in records(db,key,interval,first,last,now)]


def load(key,interval,first,last,*,now=None,db=None,allow_partial=False):
    """None means not prepared; [] means a successful empty response is recorded.

    A missing provider session never becomes a synthetic close or a quote.
    """
    now=now or datetime.now(timezone.utc)
    try:
        if db is None:
            with SessionLocal() as session:return load(key,interval,first,last,now=now,db=session,allow_partial=allow_partial)
        roots=records(db,key,interval,first,last,now)
        spans=[(date.fromisoformat(r.context['from_date']),date.fromisoformat(r.context['covered_to'])) for r in roots]
        if not allow_partial and missing_ranges(first,last,spans):return None
        values={}
        for root in roots:
            raw,_=payload_bytes(root.payload_sha,db)
            for row in (json.loads(raw).get('data') or {}).get('candles') or []:
                if str(first)<=str(row[0])[:10]<=str(last):values[str(row[0])]=row
        return [values[t] for t in sorted(values)]
    except Exception:
        # A missing archive table/connection is not usable history. The caller
        # can still use the normal bounded provider adapter and report errors.
        return None


def archive(db,task,payload,started,received,*,expected_last,delivery_id):
    reference={'interval':task['interval'],'start_date':task['first'],'end_date':task['last']}
    count,diagnostic,days=validate(payload,reference,received)
    covered=task['last'] if days and max(days)>=str(expected_last) else max(days) if days else None
    # Empty older ranges can be listing-related, but retry them later rather
    # than certifying permanent absence or repeatedly redownloading them.
    empty=not count
    if empty:covered=task['last']
    unit,step=('days',1) if task['interval']=='day' else ('minutes',5 if task['interval']=='5minute' else 1)
    from urllib.parse import quote
    path=f"/v3/historical-candle/{quote(task['key'],safe='')}/{unit}/{step}/{task['last']}/{task['first']}"
    raw=json.dumps(payload,sort_keys=True,separators=(',',':'),allow_nan=False).encode()
    context={'path':path,'from_date':task['first'],'to_date':task['last'],'covered_to':covered,
        'empty':empty,'retry_after':(received+timedelta(minutes=15)).isoformat() if empty else None}
    source_time=payload.get('_history_observed_at')
    if source_time:
        try:started=min(started,datetime.fromisoformat(source_time))
        except (ValueError,TypeError):pass
    record={'event_id':'gap-preparation:'+delivery_id,'payload':packed(raw,'application/json'),
        'meta':{'kind':'rest_response','source':'upstox_preparation_v3','dataset':DATASET,'instrument_key':task['key'],
                'interval':task['interval'],'event_at':datetime.combine(date.fromisoformat(task['first']),datetime.min.time(),IST).timestamp(),
                'observed_at':started.timestamp(),'received_at':received.timestamp(),'context':context}}
    result=write_batch(db,[record])
    if result.get('projection_issues'):raise ValueError('Prepared history projection could not be verified')
    return count,diagnostic,days,covered
