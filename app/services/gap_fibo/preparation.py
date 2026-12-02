"""Resumable, leased PostgreSQL preparation of closed history. No trading calls."""
import copy
import hashlib
import logging
import threading
from datetime import date, datetime, timedelta, timezone
from uuid import uuid4
from sqlalchemy import select, text
from app.db import SessionLocal
from app.models import AppRuntimeState
from .engine import IST, Settings, ident
from . import prepared_history as cache

STATE='gap_fibo_history_preparation_v1'
STATUS=STATE+':status'
LOG=logging.getLogger(__name__)
_LOCK=threading.Lock()


def outside_live_window(now):
    from app.services.market_hours import saved_exchange_holidays
    local=now.astimezone(IST)
    return local.weekday()>=5 or str(local.date()) in saved_exchange_holidays() or not 540<=local.hour*60+local.minute<945


def dates(now,holidays):
    local=now.astimezone(IST)
    def trading(day):return day.weekday()<5 and str(day) not in holidays
    previous=local.date() if local.hour*60+local.minute>=930 else local.date()-timedelta(days=1)
    target=local.date() if local.hour*60+local.minute<555 else local.date()+timedelta(days=1)
    for _ in range(30):
        if trading(previous):break
        previous-=timedelta(days=1)
    else:raise ValueError('Completed exchange session unavailable')
    for _ in range(30):
        if trading(target):break
        target+=timedelta(days=1)
    else:raise ValueError('Next exchange session unavailable')
    return previous,target


def cohort(contracts,close,c):
    """All first-OTM strikes across the configured opening-gap band, both sides.

    Later intraday prices can select other strikes; those still load on demand.
    """
    selected={}
    for side in ('CE','PE'):
        chain=sorted((r for r in contracts if r['option_type']==side and r.get('monthly')),key=lambda r:r['strike'])
        low,high=(close*(1+c.gap_min_pct/100),close*(1+c.gap_max_pct/100)) if side=='CE' else (close*(1-c.gap_max_pct/100),close*(1-c.gap_min_pct/100))
        values=[r for r in chain if low<r['strike']<=high] if side=='CE' else [r for r in chain if low<=r['strike']<high]
        outer=next((r for r in chain if r['strike']>high),None) if side=='CE' else next((r for r in reversed(chain) if r['strike']<low),None)
        if outer:values.append(outer)
        if len(values)>64:raise ValueError('Option preparation cohort exceeds its safe catalogue bound')
        for row in values:selected[row['instrument_key']]=row
    return list(selected.values())


def task(reference,symbol,key,interval,first,last,*,underlying=False):
    return {'id':ident(reference,symbol,key,interval,first,last,underlying),'symbol':symbol,'key':key,'interval':interval,
        'first':str(first),'last':str(last),'underlying':underlying,'state':'pending','attempts':0}


def option_tasks(reference,symbol,key):
    out=[task(reference,symbol,key,'day',reference,reference)]
    first=reference-timedelta(days=45)
    while first<=reference:
        last=min(reference,first+timedelta(days=27))
        # All strategies use 5m candles now; ATR/activity archive is native 5m.
        out.append({**task(reference,symbol,key,'5minute',first,last),'required':last==reference});first=last+timedelta(days=1)
    return out


def required(task_row,reference):
    # Older persisted queues predate this field. Their recent ATR/previous close
    # remain mandatory; an empty older activity window is only a ranking gap.
    return task_row.get('required',not (task_row['interval'] in ('1minute','5minute') and task_row['last']<reference))


def ready(state):
    tasks=[t for t in state.get('tasks',[]) if required(t,state['reference_session'])]
    return bool(tasks) and all(t['state']=='complete' for t in tasks)


def initial_tasks(previous,target):
    from .data import universe,contracts,INDICES
    from .service import read_state
    from app.services.fetcher import get_instrument_key
    out=[]
    for symbol in sorted(universe()):
        key=get_instrument_key(symbol)
        if key:out.append(task(previous,symbol,key,'day',previous,previous,underlying=True))
        if symbol in INDICES:
            future=next((r for r in contracts(symbol,target) if r['option_type']=='FUT'),None)
            if future:out.append(task(previous,symbol,future['instrument_key'],'day',previous,previous))
    saved=read_state()
    for row in list(saved.get('open_positions') or [])+list((saved.get('armed') or {}).values()):
        if row.get('instrument_key'):out.extend(option_tasks(previous,row['symbol'],row['instrument_key']))
    return list({r['id']:r for r in out}.values())


def lock(db):
    return db.bind.dialect.name!='postgresql' or db.scalar(text('SELECT pg_try_advisory_xact_lock(hashtext(:key))'),{'key':STATE})


def put(db,key,payload):
    row=db.get(AppRuntimeState,key)
    if row:row.payload=copy.deepcopy(payload)
    else:db.add(AppRuntimeState(key=key,payload=copy.deepcopy(payload)))


def publish(db,state,now,**extra):
    tasks=state.get('tasks',[]);complete=sum(t['state']=='complete' for t in tasks)
    value={'state':state.get('state','waiting'),'checked_at':now.isoformat(),'reference_session':state.get('reference_session'),
        'next_session':state.get('next_session'),'completed':complete,'total':len(tasks),'pending':len(tasks)-complete,
        'retry_at':state.get('next_attempt_at'),'error':state.get('error'),'rate_limit':state.get('rate_limit'),
        'older_history_gaps':sum(t['state']!='complete' and not required(t,state['reference_session']) for t in tasks),
        'issues':[{'symbol':t['symbol'],'instrument_key':t['key'],'interval':t['interval'],'requested_from':t['first'],
            'requested_through':t['last'],'retry_at':t.get('retry_at'),'diagnostic':t.get('diagnostic'),
            'reason':t['reason']} for t in tasks if t.get('reason')][:5],
        'scope':'Completed stock/index baselines and monthly options covering the configured opening-gap band. Newly selected intraday strikes load on demand.',**extra}
    put(db,STATUS,value)


def status():
    from app.services.runtime_state import get_runtime_state
    from app.services.cash_daily_history import completed_exchange_session
    value=get_runtime_state(STATUS,{}) or {}
    if not value:return value
    now=datetime.now(timezone.utc)
    reference=str(completed_exchange_session(now,allow_network=False))
    current=value.get('reference_session')==reference
    return {**value,
        'outside_live_window':outside_live_window(now),'reference_current':current,'current_reference_session':reference,
        'history_ready':current and value.get('state')=='prepared'}


def report(now,state,reason):
    with SessionLocal() as db,db.begin():
        if not lock(db):return
        row=db.get(AppRuntimeState,STATE)
        value=copy.deepcopy(row.payload) if row else {}
        publish(db,value,now,state=state,error=reason)


def claim(now,previous,target,config,auth):
    identity=ident(previous,target,config.gap_min_pct,config.gap_max_pct,config.atr_period)
    # Catalogue work stays outside the database lock and only runs for a new
    # completed session/configuration. No quote or order endpoint is used.
    with SessionLocal() as db:
        row=db.get(AppRuntimeState,STATE);old=copy.deepcopy(row.payload) if row else {}
    planned=initial_tasks(previous,target) if old.get('identity')!=identity else None
    with SessionLocal() as db,db.begin():
        if not lock(db):return None
        row=db.get(AppRuntimeState,STATE);state=copy.deepcopy(row.payload) if row else {}
        if state.get('lease_until') and datetime.fromisoformat(state['lease_until'])>now:return None
        if state.get('identity')!=identity:
            state={'identity':identity,'reference_session':str(previous),'next_session':str(target),'tasks':planned or [],'cursor':0}
        if state.get('blocked_auth')==auth:return None
        if state.get('next_attempt_at') and datetime.fromisoformat(state['next_attempt_at'])>now:return None
        tasks=state['tasks'];chosen=None
        for offset in range(len(tasks)):
            index=(state.get('cursor',0)+offset)%len(tasks);candidate=tasks[index]
            if candidate['state']=='complete':continue
            if candidate.get('retry_at') and datetime.fromisoformat(candidate['retry_at'])>now:continue
            chosen=copy.deepcopy(candidate);state['cursor']=(index+1)%len(tasks);break
        if chosen is None:
            state.update(state='prepared' if ready(state) else 'waiting_provider')
            retries=[t['retry_at'] for t in tasks if t.get('retry_at')]
            state['next_attempt_at']=min(retries) if retries else (now+timedelta(minutes=5)).isoformat()
            put(db,STATE,state);publish(db,state,now);return None
        owner=uuid4().hex
        state.update(owner=owner,lease_until=(now+timedelta(seconds=90)).isoformat(),state='catching_up',error=None,rate_limit=None)
        put(db,STATE,state);publish(db,state,now,symbol=chosen['symbol'],interval=chosen['interval'])
        return owner,chosen


def finish(owner,task_row,now,*,previous,target,config,auth,raw=None,cached_rows=None,started=None,error=None,holidays=()):
    from .data import contracts
    added=[];daily_rows=[]
    if (raw is not None or cached_rows is not None) and task_row.get('underlying'):
        from app.services.stock_option_intra.data import candles
        daily_rows=[r for r in candles(cached_rows if cached_rows is not None else (raw.get('data') or {}).get('candles') or []) if r['time'][:10]==str(previous)]
        if daily_rows:
            options=cohort(contracts(task_row['symbol'],target),daily_rows[-1]['close'],config)
            if {r['option_type'] for r in options}!={'CE','PE'}:
                from app.services.candle_requests import CandleResponseError
                raise CandleResponseError('Monthly CE/PE catalogue is incomplete for '+task_row['symbol']+'. Historical preparation will retry; no substitute contract is used.')
            for contract in options:
                added.extend(option_tasks(previous,task_row['symbol'],contract['instrument_key']))
    with SessionLocal() as db,db.begin():
        if not lock(db):return
        row=db.get(AppRuntimeState,STATE);state=copy.deepcopy(row.payload) if row else {}
        if state.get('owner')!=owner:return
        saved=next(t for t in state['tasks'] if t['id']==task_row['id']);saved['attempts']+=1
        state.update(owner=None,lease_until=None,blocked_auth=None,next_attempt_at=None)
        if error is None:
            last=date.fromisoformat(task_row['last'])
            while last.weekday()>=5 or str(last) in holidays:last-=timedelta(days=1)
            if raw is not None:
                count,diagnostic,days,_=cache.archive(db,task_row,raw,started,now,expected_last=last,delivery_id=owner)
                usable=count>0 and days and max(days)>=str(last)
                saved['diagnostic']={'candles':count,'first':diagnostic['first_candle'],'last':diagnostic['last_candle'],'sessions_below_375_minutes':len(diagnostic['sessions_below_375_minutes'])}
            else:usable=bool(cached_rows) if cached_rows is not None else True
            covered=not cache.missing_ranges(date.fromisoformat(saved['first']),date.fromisoformat(saved['last']),
                cache.coverage(saved['key'],saved['interval'],date.fromisoformat(saved['first']),date.fromisoformat(saved['last']),now=now,db=db))
            diagnostic=saved.get('diagnostic') or {}
            reason=(f"Provider history pending for {saved['key']} ({saved['interval']}), {saved['first']} to {saved['last']}. "
                f"Returned {diagnostic.get('candles',len(cached_rows or []))} candles; latest {diagnostic.get('last') or 'none'}. "
                'Automatic retry is pending; this is not a completed data download.')
            if usable and covered and saved['interval']=='5minute' and saved['last']==str(previous):
                from .engine import atr,_stamp
                from app.services.stock_option_intra.data import candles,five_minutes
                rows=cache.load(saved['key'],'5minute',date.fromisoformat(saved['first']),previous,now=now,db=db) or []
                bars=five_minutes(candles(rows),native=True);value=atr(bars,int(config.atr_period))
                tail=_stamp(bars[-1]['time']) if bars else None
                usable=bool(value and value>0 and tail and tail.date()==previous and (tail.hour,tail.minute)==(15,25))
                if not usable:reason='Latest exact option history lacks consecutive ATR candles through the prior-session close; automatic retry is pending.'
                saved['refresh_latest']=not usable
            saved.update(state=('complete' if covered else 'pending') if usable else 'waiting_provider',retry_at=None if usable else (now+timedelta(minutes=15)).isoformat())
            saved['refresh_missing']=not usable
            if not usable:saved['reason']=reason
            else:saved.pop('reason',None)
            known={t['id'] for t in state['tasks']}
            state['tasks'].extend(t for t in added if t['id'] not in known)
        else:
            from app.services.stock_option_intra.research_data import live_failure,rate_limit_state
            code=getattr(getattr(error,'response',None),'status_code',None)
            delay=max(30,int(getattr(error,'retry_after',min(900,30*2**min(saved['attempts'],5)))))
            saved.update(state='waiting_provider',retry_at=(now+timedelta(seconds=delay)).isoformat(),reason=live_failure(error,stage='Gap + Fibo history preparation'))
            state.update(error=saved['reason'],state='waiting_login' if code in (401,403) else 'retry_wait',next_attempt_at=saved['retry_at'])
            limited=rate_limit_state(error,now)
            if limited:
                state.update(state='provider_cooldown' if limited['source']=='provider_cooldown' else 'waiting_budget',rate_limit=limited,
                    next_attempt_at=limited['retry_at'])
                saved['retry_at']=limited['retry_at']
            if code in (401,403):state['blocked_auth']=auth
        if not state.get('error') and ready(state):
            state['state']='prepared'
            for candidate in state['tasks']:
                if candidate['state']!='complete' and not required(candidate,state['reference_session']):
                    candidate['retry_at']=(now+timedelta(days=1)).isoformat()
        put(db,STATE,state);publish(db,state,now)


def step(now=None,*,client=None,config=None,clock=None):
    """At most one bounded candle request; durable checkpoints survive restart."""
    now=now or datetime.now(timezone.utc)
    if not outside_live_window(now):return 15
    if not _LOCK.acquire(False):return 5
    try:
        from .service import settings,collection_paused
        from app.services.upstox_client import UpstoxClient
        from app.services.monthly_options_data import market_calendar
        from app.services.market_archive.reader import database_status
        from app.services.broker_request_control import HISTORY_BACKFILL
        config=config or settings()
        if collection_paused() or not config.enabled:
            report(now,'disabled','Gap + Fibo is disabled; automatic history preparation is paused.');return 60
        client=client or UpstoxClient()
        if not client.is_authenticated():
            report(now,'waiting_login','Connect Upstox to resume closed-history preparation automatically.');return 60
        if not database_status()['ready']:
            report(now,'migration_required','PostgreSQL market archive is unavailable. Apply archive migrations and restore database connectivity.');return 60
        client.budget_family=HISTORY_BACKFILL
        holidays=market_calendar(client,now.astimezone(IST));previous,target=dates(now,holidays)
        auth=hashlib.sha256(str(client.access_token).encode()).hexdigest()
        selected=claim(now,previous,target,config,auth)
        if not selected:return 15
        owner,chosen=selected
        started=(clock or (lambda:datetime.now(timezone.utc)))()
        try:
            first,last=date.fromisoformat(chosen['first']),date.fromisoformat(chosen['last'])
            refresh=bool(chosen.get('refresh_latest') or chosen.get('refresh_missing'))
            client._force_history_refresh=refresh
            rows=cache.load(chosen['key'],chosen['interval'],first,last,now=started) if not refresh else None
            # A completed underlying baseline is also needed to freeze its
            # option preparation cohort, even when no download is necessary.
            if rows is not None:
                raw=None  # A cached response is never a newly observed download.
            else:
                gaps=[(previous,previous)] if chosen.get('refresh_latest') else cache.missing_ranges(first,last,cache.coverage(chosen['key'],chosen['interval'],first,last,now=started))
                begin,end=gaps[0]
                request_task={**chosen,'first':str(begin),'last':str(end)}
                from urllib.parse import quote
                logical='day' if chosen['interval']=='day' else '5minute'
                raw=client._request('GET',f"/historical-candle/{quote(chosen['key'],safe='')}/{logical}/{end}/{begin}")
                # Cache the new slice, then finish the whole planned task only
                # once every requested slice is durably present.
                chosen=request_task
            received=(clock or (lambda:datetime.now(timezone.utc)))()
            finish(owner,chosen,received,previous=previous,target=target,config=config,auth=auth,raw=raw,cached_rows=rows,started=started,holidays=holidays)
        except Exception as exc:
            received=(clock or (lambda:datetime.now(timezone.utc)))()
            finish(owner,chosen,received,previous=previous,target=target,config=config,auth=auth,error=exc,holidays=holidays)
        return 1
    except Exception as exc:
        LOG.exception('Gap + Fibo historical preparation failed; checkpoint retained')
        from app.services.operations_monitor import clean
        report(now,'retry_wait',f'Historical preparation failed ({type(exc).__name__}: {clean(exc, 300)}); checkpoint retained. Automatic retry continues.')
        return 30
    finally:_LOCK.release()
