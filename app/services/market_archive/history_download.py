"""One-year cash/spot history, bounded V3 requests and PostgreSQL checkpoints."""
from collections import Counter
from datetime import date, datetime, timedelta, timezone
import hashlib
import json
import logging
import math
import threading
from uuid import uuid4

import requests
from app.services.market_data_store import IST, epoch
from . import history_store as store
from .spool import packed

LOG = logging.getLogger(__name__)
INDICES = {
    'NIFTY': 'NSE_INDEX|Nifty 50', 'BANKNIFTY': 'NSE_INDEX|Nifty Bank',
    'FINNIFTY': 'NSE_INDEX|Nifty Fin Service', 'MIDCPNIFTY': 'NSE_INDEX|NIFTY MID SELECT',
    'NIFTY500': 'NSE_INDEX|Nifty 500', 'NIFTYTOTAL': 'NSE_INDEX|NIFTY TOTAL MKT',
    'SENSEX': 'BSE_INDEX|SENSEX', 'BANKEX': 'BSE_INDEX|BANKEX',
}


def window(now, holidays=()):
    local=now.astimezone(IST);last=local.date()
    if (local.hour,local.minute)<(15,30):last-=timedelta(days=1)
    for _ in range(20):
        if last.weekday()<5 and str(last) not in holidays:break
        last-=timedelta(days=1)
    else:raise ValueError('Could not determine a completed exchange session')
    try:first=last.replace(year=last.year-1)
    except ValueError:first=last.replace(year=last.year-1,day=28)
    return first,last


def ranges(first,last):
    # 28 calendar days stay below the documented V3 one-month limit for 1-15 minute units.
    while first<=last:
        end=min(first+timedelta(days=27),last)
        yield first,end
        first=end+timedelta(days=1)


def universe(master):
    cash={};symbols={}
    for row in master:
        if row.get('segment')!='NSE_EQ' or row.get('instrument_type') not in (None,'EQ'):continue
        if not str(row.get('instrument_key','')).startswith('NSE_EQ|'):continue
        cash[row['instrument_key']]=row
        symbols.setdefault(str(row.get('trading_symbol') or '').upper(),[]).append(row)
    targets={}
    for row in master:
        if row.get('segment')!='NSE_FO':continue
        key=row.get('underlying_key') or row.get('asset_key') or ''
        kind=str(row.get('underlying_type') or '').upper()
        if kind and kind not in ('EQ','EQUITY'):continue
        if key and not key.startswith('NSE_EQ|'):continue
        symbol=str(row.get('underlying_symbol') or row.get('asset_symbol') or '').upper()
        if not symbol or symbol in INDICES:continue
        found=cash.get(key)
        if not found:
            matches=symbols.get(symbol,[])
            found=matches[0] if len(matches)==1 else None
        value={'symbol':symbol,'instrument_key':found['instrument_key'] if found else None,'kind':'cash',
               'catalog':found or {'underlying_key':key},'membership_basis':'current NSE F&O master; not historical membership'}
        if symbol in targets and targets[symbol]['instrument_key']!=value['instrument_key']:
            raise ValueError('Ambiguous F&O underlying identity in the current master')
        targets[symbol]=value
    if not targets:raise ValueError('No NSE F&O cash-stock universe was available in the current instrument master')
    result=[targets[s] for s in sorted(targets)]
    result.extend({'symbol':symbol,'instrument_key':key,'kind':'spot_index','catalog':{'instrument_key':key}} for symbol,key in INDICES.items())
    return result


def outside_live_window(now):
    local=now.astimezone(IST)
    # Conservatively protect open/close preparation as well as the cash session.
    return local.weekday()>=5 or not 540<=local.hour*60+local.minute<960


def validate(payload, task, observed):
    if not isinstance(payload,dict) or payload.get('status')=='error' or payload.get('errors'):
        raise ValueError('Provider did not return a successful history response')
    data=payload.get('data')
    if not isinstance(data,dict) or not isinstance(data.get('candles'),list):raise ValueError('Provider response has no candle list')
    rows=data['candles'];limit=2400 if task['interval']=='5minute' else 400
    if len(rows)>limit:raise ValueError('Provider returned more candles than this bounded range permits')
    first=date.fromisoformat(task['start_date']);last=date.fromisoformat(task['end_date'])
    times={};counts=Counter()
    for row in rows:
        if not isinstance(row,(list,tuple)) or len(row)<6:raise ValueError('Malformed historical candle')
        at=epoch(row[0]);values=[float(v) for v in row[1:6]]
        if at is None or not all(math.isfinite(v) for v in values):raise ValueError('Invalid historical price, volume or timestamp')
        o,h,l,c,v=values
        if not 0<l<=min(o,c)<=max(o,c)<=h or v<0:raise ValueError('Invalid historical OHLC or volume')
        if len(row)>6 and row[6] is not None and (not math.isfinite(float(row[6])) or float(row[6])<0):raise ValueError('Invalid historical OI')
        local=datetime.fromtimestamp(at,IST);day=local.date()
        if not first<=day<=last:raise ValueError('Provider returned a candle outside the requested range')
        end=at+300 if task['interval']=='5minute' else local.replace(hour=15,minute=30,second=0,microsecond=0).timestamp()
        if end>observed.timestamp() or task['interval']=='5minute' and at%300:raise ValueError('Provider returned an incomplete or unaligned candle')
        if at in times and times[at]!=list(row):raise ValueError('Provider returned conflicting candles for the same timestamp')
        times[at]=list(row)
    for at in times:counts[datetime.fromtimestamp(at,IST).date().isoformat()]+=1
    sessions=task.get('sessions')
    expected=[d for d in sessions if str(first)<=d<=str(last)] if sessions is not None else None
    missing=[d for d in (expected or []) if d not in counts]
    sparse=[{'session':d,'candles':n} for d,n in sorted(counts.items()) if n<75] if task['interval']=='5minute' else []  # 75 five-minute bars = 375 minutes
    diagnostic={'reason': 'Downloaded; review coverage details.' if rows else 'No candles returned. Listing dates or provider availability may limit this range.',
                'reference_calendar':'recorded NIFTY daily sessions' if expected is not None else 'unavailable',
                'missing_sessions':missing,'observed_sessions':sorted(counts),'sessions_below_375_minutes':sparse,
                'has_gaps':bool(missing or sparse or expected is None or not rows),
                'note':'Missing candles are not filled. Illiquidity, listing dates and special sessions may explain gaps; 375 is a regular-session diagnostic, not proof of completeness.',
                'first_candle':datetime.fromtimestamp(min(times),timezone.utc).isoformat() if times else None,
                'last_candle':datetime.fromtimestamp(max(times),timezone.utc).isoformat() if times else None}
    return len(times),diagnostic,sorted(counts)


def record(task,payload,started,received,*,rejected=False):
    from urllib.parse import quote
    unit,step=('days',1) if task['interval']=='day' else ('minutes',5)
    path=f"/v3/historical-candle/{quote(task['instrument_key'],safe='')}/{unit}/{step}/{task['end_date']}/{task['start_date']}"
    raw=json.dumps(payload,sort_keys=True,separators=(',',':'),allow_nan=False).encode()
    return {'event_id':'backfill:'+task['delivery_id'],'payload':packed(raw,'application/json'),
            'meta':{'kind':'historical_rejected_response' if rejected else 'rest_response',
                    'source':'upstox_backfill_v3','dataset':'history_download:'+task['job_id'],
                    'instrument_key':task['instrument_key'],'interval':task['interval'],
                    'observed_at':started.timestamp(),'received_at':received.timestamp(),
                    'context':{'path':path,'history_job_id':task['job_id'],'history_task_id':task['id'],
                               'availability_basis':'actual_download_receipt; not historical availability'}}}


def step(owner,now,*,factory=None,client_factory=None,master_loader=None,clock=None):
    """At most one provider history call. No network while holding a DB lock."""
    factory=factory or store.session_factory()
    if not store.ready(factory):return 10
    job=store.claim_worker(owner,now,factory=factory)
    if not job:return 30
    if job['off_hours_only'] and not outside_live_window(now):
        store.set_wait(job['id'],owner,now,'waiting_off_hours','Waiting outside weekday 09:00–16:00 IST to protect live strategies.',factory=factory)
        return 30
    from app.services.upstox_client import UpstoxClient
    client=(client_factory or UpstoxClient)()
    auth=hashlib.sha256(str(getattr(client,'access_token','')).encode()).hexdigest()
    if not client.is_authenticated() or job.get('blocked_auth_hash')==auth:
        store.set_wait(job['id'],owner,now,'waiting_login','Connect or renew Upstox login. Saved downloads remain in PostgreSQL.',auth_hash=auth,factory=factory)
        return 10
    if job['next_attempt_at'] and store.utc(datetime.fromisoformat(job['next_attempt_at']))>now:return 5
    if not job['instrument_count']:
        try:
            if master_loader is None:
                from app.services.instrument_master import get_master_rows
                master_loader=get_master_rows
            members=universe(master_loader())
            store.prepare(job['id'],owner,now,members,list(ranges(date.fromisoformat(job['start_date']),date.fromisoformat(job['end_date']))),factory=factory)
        except Exception as exc:
            store.set_wait(job['id'],owner,now,'preparation_retry',f'Current instrument master unavailable ({type(exc).__name__}); saved job will retry.',retry=now+timedelta(seconds=60),factory=factory)
        return 1
    task=store.claim_task(job['id'],owner,now,factory=factory)
    if task is None:return 3
    clock=clock or (lambda:datetime.now(timezone.utc))
    started=clock()
    try:
        payload=client.get_archive_history(task['instrument_key'],task['interval'],task['start_date'],task['end_date'])
    except Exception as exc:
        received=clock()
        from app.services.broker_request_control import MarketDataDeferred
        code=getattr(getattr(exc,'response',None),'status_code',None)
        if isinstance(exc,MarketDataDeferred) or code==429:
            delay=max(1,min(3600,getattr(exc,'retry_after',60)))
            store.finish_task(task,owner,received,'pending',{'reason':'Shared history request limit/cooldown; automatic resume.'},
                retry=received+timedelta(seconds=delay),job_state='waiting_rate_limit',factory=factory)
            return min(delay,30)
        if code in (401,403):
            store.finish_task(task,owner,received,'pending',{'reason':'Upstox login expired or access denied. Reconnect Upstox to resume.'},job_state='waiting_login',auth_hash=auth,factory=factory)
            return 10
        permanent=code in (400,404,410,422)
        failed=permanent or task['failures']>=4
        reason=f'History unavailable (HTTP {code}). Review this instrument/range.' if permanent else f'History request failed ({type(exc).__name__}); '+('automatic retries exhausted.' if failed else 'will retry.')
        store.finish_task(task,owner,received,'unavailable' if permanent else 'failed' if failed else 'pending',{'reason':reason},
            retry=None if failed else received+timedelta(seconds=min(600,30*2**task['failures'])),
            job_state='waiting_retry' if not permanent and not failed else None,failed_attempt=True,factory=factory)
        return 2
    received=clock()
    try:
        count,diagnostics,dates=validate(payload,task,received)
        reference_dates=None
        if task['symbol']=='NIFTY' and task['interval']=='day' and dates:
            # Reject a silently truncated reference as a complete year calendar.
            begin=date.fromisoformat(task['start_date']);end=date.fromisoformat(task['end_date'])
            weekdays=sum((begin+timedelta(days=i)).weekday()<5 for i in range((end-begin).days+1))
            plausible=(date.fromisoformat(dates[0])<=begin+timedelta(days=7) and date.fromisoformat(dates[-1])==end
                       and len(dates)>=weekdays*.7 and all((date.fromisoformat(b)-date.fromisoformat(a)).days<=7 for a,b in zip(dates,dates[1:])))
            if plausible:
                reference_dates=dates
                diagnostics['reference_calendar']='recorded NIFTY daily sessions';diagnostics['has_gaps']=False
            else:diagnostics.update(reason='Reference daily history appears truncated. Other coverage checks remain unverified.',has_gaps=True)
        entry=record(task,payload,started,received)
    except (ValueError,TypeError,OverflowError) as exc:
        diagnostics={'reason':f'Historical response rejected: {str(exc)[:200]}','has_gaps':True}
        # Preserve rejected originals, but do not index them as usable candles.
        from .capture import clean
        safe_payload=clean(payload)
        entry=record(task,safe_payload,started,received,rejected=True)
        store.finish_task(task,owner,received,'failed',diagnostics,records=[entry],failed_attempt=True,factory=factory)
        return 1
    truncated_reference=task['symbol']=='NIFTY' and task['interval']=='day' and count and reference_dates is None
    store.finish_task(task,owner,received,'failed' if truncated_reference else 'downloaded' if count else 'unavailable',diagnostics,records=[entry],count=count,
        sessions=reference_dates,factory=factory)
    return 1


_LOCK=threading.Lock();_THREAD=None;_STOP=None;_WAKE=threading.Event()


def run(stop,*,factory=None,client_factory=None,master_loader=None):
    owner=uuid4().hex
    try:
        while not stop.is_set():
            try:
                from app.services.cash_chart_history import step as cash_step
                delay=cash_step(owner,datetime.now(timezone.utc),factory=factory,client_factory=client_factory)
                if delay is None:delay=step(owner,datetime.now(timezone.utc),factory=factory,client_factory=client_factory,master_loader=master_loader)
            except Exception as exc:
                # A failed DB transaction leaves the running task reclaimable.
                LOG.warning('Historical download cycle deferred (%s)',type(exc).__name__);delay=10
            _WAKE.wait(delay);_WAKE.clear()
    finally:
        try:store.release(owner,factory=factory)
        except Exception:LOG.warning('Historical download lease will expire after shutdown')


def start_worker():
    global _THREAD,_STOP
    with _LOCK:
        if _THREAD and _THREAD.is_alive():
            _WAKE.set();return
        _STOP=threading.Event();_THREAD=threading.Thread(target=run,args=(_STOP,),name='historical-data-download',daemon=True);_THREAD.start()


def stop_worker():
    if _STOP:_STOP.set();_WAKE.set()
    if _THREAD:_THREAD.join(timeout=3)
