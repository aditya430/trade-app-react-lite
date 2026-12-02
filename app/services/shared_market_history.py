"""Account-scoped raw broker candles shared across strategies and processes.

Only provider candles are stored here. Stream-generated bars never establish
historical OI, and active/expired contracts have separate cache identities.
"""
import gzip
import hashlib
import json
import math
import time
from datetime import date, datetime, timedelta
from uuid import uuid4
from zoneinfo import ZoneInfo

import requests

IST=ZoneInfo('Asia/Kolkata')


def descriptor(path,kwargs,now,resolution_seconds=None):
    if any(key not in {'params','_api_version'} for key in kwargs) or kwargs.get('params') or kwargs.get('_api_version') not in (None,'v2','v3'):return None
    from .candle_requests import parse_request
    value=parse_request(path)
    if not value:return None
    today=datetime.fromtimestamp(now,IST).date()
    first=last=today if value['live'] else None
    if not value['live']:
        if not value['first']:return None
        first=date.fromisoformat(value['first']);last=date.fromisoformat(value['last'])
    if first>last or last>today:return None
    # A weekend endpoint is not a missing exchange candle. Do not endlessly
    # refetch a range ending Sunday when Friday is its latest possible session.
    while last.weekday()>=5:last-=timedelta(days=1)
    if first>last:return None
    # Long historical research keeps its existing isolated storage policy.
    if value['interval']!='day' and first<today-timedelta(days=120):return None
    resource=json.dumps(['upstox_v3' if value['version']=='v3' else 'upstox',bool(value['expired']),value['key'],value['interval']],separators=(',',':'))
    cutoff=math.floor(now/resolution_seconds)*resolution_seconds if resolution_seconds else now-10
    return resource,first.isoformat(),last.isoformat(),today.isoformat(),cutoff,resolution_seconds


def cached(control,account,spec,*,min_received=None):
    resource,first,last,today,cutoff,resolution=spec;now=control.clock()
    with control.connect() as db:
        receipts=db.execute('SELECT first,last,received FROM history_coverage WHERE account=? AND resource=? AND first<=? AND last>=? AND received>=? ORDER BY first',
            (account,resource,last,first,max(cutoff if last==today else now-86400,min_received if min_received is not None else 0))).fetchall()
        cursor=first;observed=0
        for begin,end,received in receipts:
            if begin>cursor:break
            if end>=cursor:
                observed=max(observed,received)
                cursor=(date.fromisoformat(end)+timedelta(days=1)).isoformat()
            if cursor>last:break
        if cursor<=last:return None
        sessions=db.execute('SELECT payload,received FROM history_sessions WHERE account=? AND resource=? AND session>=? AND session<=? ORDER BY session',(account,resource,first,last)).fetchall()
    rows=[row for blob,_ in sessions for row in json.loads(gzip.decompress(blob))]
    # A newer, narrower repair can replace session rows covered by an older
    # broad receipt. Never backdate those revised rows to the old receipt.
    observed=max([observed,*[received for _,received in sessions]])
    if last==today and resolution and json.loads(resource)[3] in ('1minute','5minute'):
        # A request made at the boundary can still receive a lagging provider
        # response. Do not hold that incomplete candle for the whole next bar.
        boundary=datetime.fromtimestamp(math.floor(now/resolution)*resolution,IST)
        boundary=min(boundary,boundary.replace(hour=15,minute=30,second=0,microsecond=0))
        start=boundary-timedelta(seconds=resolution)
        if start>=boundary.replace(hour=9,minute=15,second=0,microsecond=0):
            observed_minutes=set()
            for row in rows:
                try:observed_minutes.add(datetime.fromisoformat(row[0].replace('Z','+00:00')).astimezone(IST))
                except (ValueError,TypeError,AttributeError):continue
            # Every source bar (1m or 5m step) inside the latest completed bar must be present.
            step=5 if json.loads(resource)[3]=='5minute' else 1
            if any(start+timedelta(minutes=i) not in observed_minutes for i in range(0,max(step,resolution//60),step)):return None
    return {'status':'success','data':{'candles':rows},'_history_observed_at':datetime.fromtimestamp(observed,IST).isoformat()}


def save(control,account,spec,result,observed_at):
    if not isinstance(result,dict) or result.get('status')=='error' or result.get('errors'):return
    data=result.get('data')
    if not isinstance(data,dict) or not isinstance(data.get('candles'),list):return
    resource,first,last,today,_,_=spec;groups={}
    for row in data['candles']:
        if isinstance(row,(list,tuple)) and len(row)>=5 and first<=str(row[0])[:10]<=last:
            groups.setdefault(str(row[0])[:10],{})[str(row[0])]=row
    if not groups:return  # An empty or unpublished session is never evidence of coverage.
    # A lagging daily response must not hide the missing last completed close.
    covered=min(last,max(groups))
    blobs=[(session,gzip.compress(json.dumps([rows[k] for k in sorted(rows)],allow_nan=False).encode())) for session,rows in groups.items()]
    with control.write_lock,control.connect() as db:
        for session,blob in blobs:
            # A full broker-session response replaces that session, preserving
            # raw volume and OI rather than mixing in inferred stream fields.
            db.execute('INSERT INTO history_sessions VALUES (?,?,?,?,?) ON CONFLICT(account,resource,session) DO UPDATE SET received=excluded.received,payload=excluded.payload',
                       (account,resource,session,observed_at,blob))
        db.execute('INSERT INTO history_coverage VALUES (?,?,?,?,?)',(account,resource,first,covered,observed_at))
        db.execute('DELETE FROM history_coverage WHERE received<?',(control.clock()-86400,))


def coordinated(control,token,spec,send,*,refresh=False):
    account=hashlib.sha256(str(token or '').encode()).hexdigest();resource=spec[0]
    owner=uuid4().hex;deadline=time.monotonic()+35
    refresh_after=control.clock() if refresh else None
    while True:
        result=cached(control,account,spec,min_received=refresh_after)
        if result is not None:return result
        with control.write_lock,control.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            db.execute('DELETE FROM history_flights WHERE expires<=?',(control.clock(),))
            claimed=db.execute('INSERT OR IGNORE INTO history_flights VALUES (?,?,?,?)',(account,resource,owner,control.clock()+40)).rowcount
        if claimed:break
        if time.monotonic()>=deadline:raise requests.Timeout('Shared broker history refresh is still running')
        time.sleep(.05)
    try:
        # A concurrent process may have completed between the read and claim.
        result=cached(control,account,spec,min_received=refresh_after)
        if result is not None:return result
        observed_at=control.clock()
        result=send();save(control,account,spec,result,observed_at);return result
    finally:
        with control.write_lock,control.connect() as db:
            db.execute('DELETE FROM history_flights WHERE account=? AND resource=? AND owner=?',(account,resource,owner))
