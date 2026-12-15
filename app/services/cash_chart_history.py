"""Shared, bounded daily cash-history recovery for display only.

GETs read prepared candles. Explicit recovery requests reuse the existing
history worker, PostgreSQL checkpoints and account-wide Upstox limiter.
"""
from datetime import date, datetime, time, timedelta, timezone
import gzip
import hashlib
import json
import time as clock
from weakref import WeakSet
from uuid import uuid4

from sqlalchemy import select, func, or_, update
from app.db import SessionLocal
from app.models import QueryableCandle as Candle, MarketHistoryJob as Job, MarketHistoryTask as Task
from app.models import MarketArchiveEvent as Event, MarketArchivePayload as Payload
from .market_archive import history_store as store
from .market_data_store import IST, epoch

MARKER = 'terminal:cash-history'
ACTIVE = ('restoring', 'queued', 'running', 'waiting_retry', 'waiting_rate_limit', 'waiting_login')
PENDING = ('restoring', 'queued', 'running', 'waiting_retry', 'waiting_rate_limit')
_NEXT_CHECK = 0
_READY = WeakSet()


def ready(factory):
    with factory() as db:
        bind=db.get_bind()
        if bind in _READY: return True
        if not store.ready(factory): return False
        from sqlalchemy import inspect
        if not all(inspect(db.connection()).has_table(model.__tablename__) for model in (Candle,Event,Payload)): return False
        _READY.add(bind)
        return True


def bounds(years, now):
    if isinstance(years, bool) or not isinstance(years,int) or years not in (1, 3, 5, 10):
        raise ValueError('Choose 1Y, 3Y, 5Y or 10Y cash history')
    from .terminal_research import completed_session
    from .market_hours import saved_exchange_holidays
    last = completed_session(now.astimezone(IST), saved_exchange_holidays())
    today = now.astimezone(IST).date()
    try:
        first = today.replace(year=today.year-years)
    except ValueError:
        first = today.replace(year=today.year-years, day=28)
    return first, last


def job_id(key):
    return hashlib.sha256(('cash-chart-v1:'+key).encode()).hexdigest()[:32]


def span(first, last):
    return (datetime.combine(first, time.min, IST).astimezone(timezone.utc), datetime.combine(last+timedelta(days=1), time.min, IST).astimezone(timezone.utc))


def saved_dates(db, key, first, last):
    start, end = span(first, last)
    return {(at if at.tzinfo else at.replace(tzinfo=timezone.utc)).astimezone(IST).date() for at in db.scalars(select(Candle.bar_time).where(
        Candle.instrument_key == key, Candle.interval == 'day', Candle.bar_time >= start, Candle.bar_time < end))}


def missing_ranges(first, last, days, checked=(), holidays=()):
    """Never request a stored candle; bridge closed days, not stored sessions."""
    checked = sorted((date.fromisoformat(str(a)), date.fromisoformat(str(b))) for a, b in checked)
    merged=[]
    for a,b in checked:
        if merged and a<=merged[-1][1]+timedelta(days=1):merged[-1]=(merged[-1][0],max(b,merged[-1][1]))
        else:merged.append((a,b))
    result = []; begin = end = None; day = first; receipt=0
    while day <= last:
        while receipt<len(merged) and merged[receipt][1]<day:receipt+=1
        covered = day in days or receipt<len(merged) and merged[receipt][0]<=day<=merged[receipt][1]
        potential = day.weekday() < 5 and day.isoformat() not in holidays
        if covered:
            if begin is not None: result.append((begin, end)); begin = end = None
        elif potential:
            if begin is None: begin = day
            end = day
        day += timedelta(days=1)
    if begin is not None: result.append((begin, end))
    chunks = []
    for begin, end in result:
        while begin <= end:
            # Existing validation is bounded to 400 daily bars per response.
            through = min(begin+timedelta(days=364), end)
            finish=through; start=begin
            while start<=finish and (start.weekday()>=5 or str(start) in holidays): start+=timedelta(days=1)
            while finish>=start and (finish.weekday()>=5 or str(finish) in holidays): finish-=timedelta(days=1)
            if start<=finish: chunks.append((start,finish))
            begin = through+timedelta(days=1)
    return chunks


def task_ranges(db, identifier):
    return list(db.execute(select(Task.start_date, Task.end_date).where(
        Task.job_id == identifier, Task.state.in_(('downloaded', 'unavailable')))))


def state_value(row):
    if row is None:
        return {'state':'needs_history', 'pending':False, 'message':'Missing saved daily candles. Cash history can be loaded from Upstox.'}
    return {'state':row.state, 'pending':row.state in PENDING,
            'message':row.message, 'version':store.iso(row.updated_at), 'job_id':row.id}


def status(key, *, factory=None):
    with (factory or SessionLocal)() as db:
        return state_value(db.get(Job, job_id(key)))


def coverage(key, years, now, *, factory=None, known_days=None):
    first, last = bounds(years, now)
    from .market_hours import saved_exchange_holidays
    with (factory or SessionLocal)() as db:
        days = saved_dates(db, key, first, last) if known_days is None else known_days
        row = db.get(Job, job_id(key))
        tasks = db.execute(select(Task.start_date,Task.end_date,Task.state,Task.diagnostics).where(
            Task.job_id==row.id,Task.start_date<=last,Task.end_date>=first)).all() if row else []
        checked = [(task.start_date,task.end_date) for task in tasks if task.state in ('downloaded','unavailable')]
        gaps = missing_ranges(first, last, days, checked, saved_exchange_holidays())
        value = state_value(row)
        if not gaps:
            unavailable = any(task.state=='unavailable' or task.state=='downloaded' and
                (task.diagnostics or {}).get('missing_sessions',0) for task in tasks)
            value.update(state='partial' if unavailable and days else 'ready' if days else 'no_history', pending=False,
                message=('Some requested dates have no provider candles; listing dates or provider availability may limit history.'
                         if unavailable else 'Saved daily history is ready.' if days else 'No daily candles are available for this range.'))
        elif row is None or row.start_date > first or row.end_date < last:
            value = state_value(None)
        value.update(requested_from=str(first), requested_through=str(last), saved_candles=len(days),
                     available_from=str(min(days)) if days else None, available_through=str(max(days)) if days else None,
                     needs_history=bool(gaps) and value['state']=='needs_history')
        return value


def request(key, symbol, years, now, *, retry=False, factory=None):
    global _NEXT_CHECK
    if not str(key).startswith('NSE_EQ|'):
        raise ValueError('Only exact NSE cash instruments support history recovery')
    factory = factory or SessionLocal
    if not ready(factory):
        return {'state':'migration_required', 'pending':False, 'message':'Cash history recovery needs the database history migration. Ask Admin to apply it.'}
    first, last = bounds(years, now)
    from .market_hours import saved_exchange_holidays
    with factory() as db, db.begin():
        store.control(db)  # Serialize planning and cross-user deduplication.
        row = db.get(Job, job_id(key))
        days = saved_dates(db, key, first, last)
        checked = [] if retry else task_ranges(db, row.id) if row else []
        gaps = missing_ranges(first, last, days, checked, saved_exchange_holidays())
        if not gaps:
            return {'state':'ready' if days else 'no_history', 'pending':False,
                    'message':'Saved daily candles are already available.' if days else 'Upstox returned no candles for these dates; older history may predate listing.'}
        if row and row.state in ACTIVE and row.start_date <= first and row.end_date >= last and not retry:
            _NEXT_CHECK=0
            return state_value(row)
        if retry and row and row.state=='waiting_login' and row.start_date<=first and row.end_date>=last:
            # A reconnect can be checked immediately. Keep the rejected-token
            # fingerprint so the same expired credential never spends a call.
            row.next_attempt_at=now;row.updated_at=now;_NEXT_CHECK=0
            db.execute(update(Task).where(Task.job_id==row.id,Task.state=='pending',Task.retry_at>now).values(retry_at=now))
            return {**state_value(row),'pending':True,'message':'Checking the shared Upstox connection…'}
        if retry and row and (now-store.utc(row.updated_at)).total_seconds() < 60:
            return {**state_value(row), 'message':row.message or 'Please wait before retrying cash history.'}
        active = db.scalar(select(func.count()).select_from(Job).where(Job.created_by == MARKER, Job.state.in_(ACTIVE)))
        if active >= 12 and (row is None or row.state not in ACTIVE):
            return {'state':'busy', 'pending':False, 'message':'The shared history queue is busy. Existing charts remain available; retry shortly.'}
        if row is None:
            row = Job(id=job_id(key), created_by=MARKER, created_at=now, updated_at=now,
                start_date=first, end_date=last, intervals=['day'], off_hours_only=False, paused=False,
                state='restoring', universe=[{'symbol':symbol, 'instrument_key':key, 'kind':'cash_chart'}])
            db.add(row)
        else:
            row.start_date=min(row.start_date,first); row.end_date=max(row.end_date,last)
            if retry:
                # Forget only attempted gaps, never remove any candle or original.
                for task in db.scalars(select(Task).where(Task.job_id==row.id, Task.state.in_(('downloaded','unavailable','failed')))):
                    task.state='recheck'
            row.state='restoring'; row.next_attempt_at=None; row.blocked_auth_hash=None
        row.updated_at=now; row.message='Reusing saved daily candles before fetching missing Cash history…'
        result=state_value(row)
    _NEXT_CHECK=0
    return result


def restore_saved(key, first, last, now, factory):
    """Project missing originals; no network and no close-only OHLC fabrication."""
    from .candle_projection import normalized, upsert
    from .candle_cache import get_cached_candle_snapshot
    from .market_archive.writer import write_batch
    from .market_archive.history_download import record
    start, end = span(first,last)
    with factory() as db:
        existing=saved_dates(db,key,first,last)
        ranked=select(Event.event_id,func.row_number().over(partition_by=Event.event_at,
            order_by=(Event.observed_at.desc(),Event.received_at.desc(),Event.event_id.desc())).label('n')).where(
            Event.kind=='candle', Event.instrument_key==key, Event.interval=='day', Event.complete.is_(True),
            Event.event_at>=start, Event.event_at<end).subquery()
        query=select(Event,Payload.data).join(ranked,ranked.c.event_id==Event.event_id).join(
            Payload,Payload.sha256==Event.payload_sha).where(ranked.c.n==1).limit(8000)
        values=[]
        for event,compressed in db.execute(query):
            if (event.event_at if event.event_at.tzinfo else event.event_at.replace(tzinfo=timezone.utc)).astimezone(IST).date() in existing: continue
            raw=gzip.decompress(compressed)
            if hashlib.sha256(raw).hexdigest()!=event.payload_sha: raise ValueError('Saved candle checksum mismatch')
            item=normalized({'instrument_key':key,'interval':'day','complete':True,'event_id':event.event_id,
                            'observed_at':event.observed_at,'received_at':event.received_at},json.loads(raw))
            if item: values.append(item)
        if values: upsert(db,values,dirty=False); db.commit()
    # A bounded exact-key provider cache is a second saved source, not a fetch.
    snapshot=get_cached_candle_snapshot(key,'day') or {}
    observed=epoch(snapshot.get('observed_at'))
    if observed is None: return
    with factory() as db:
        existing=saved_dates(db,key,first,last)
    cached=[]
    for bar in ((snapshot.get('payload') or {}).get('data') or {}).get('candles',[])[:8000]:
        try:
            day=datetime.fromtimestamp(epoch(bar[0]),IST).date()
            closed=datetime.combine(day,time(15,30),IST).timestamp() <= observed
            if first<=day<=last and day not in existing and closed: cached.append(bar)
        except (TypeError,ValueError,IndexError,OverflowError): continue
    if not cached: return
    # Validate each bounded annual cache slice using the provider-history validator.
    from .market_archive.history_download import validate
    for begin,through in missing_ranges(first,last,existing):
        bars=[bar for bar in cached if begin<=datetime.fromtimestamp(epoch(bar[0]),IST).date()<=through]
        if not bars: continue
        task={'instrument_key':key,'interval':'day','start_date':str(begin),'end_date':str(through),
              'job_id':job_id(key),'id':'saved-cache','delivery_id':uuid4().hex}
        payload={'status':'success','data':{'candles':bars}}
        validate(payload,task,datetime.fromtimestamp(observed,timezone.utc))
        entry=record(task,payload,datetime.fromtimestamp(observed,timezone.utc),now)
        entry['meta'].update(source='saved_cash_cache',dataset='cash_chart_history')
        entry['meta']['context']['availability_basis']='existing_provider_cache; original_observed_time_retained'
        with factory() as db,db.begin(): write_batch(db,[entry])


def _owned(db, identifier, owner, now):
    slot=store.control(db)
    return bool(slot.owner==owner and slot.lease_until and store.utc(slot.lease_until)>now and db.get(Job,identifier))


def step(owner, now, *, factory=None, client_factory=None, force=False, clock_fn=None):
    """One restoration or one daily-only provider call in the existing worker."""
    global _NEXT_CHECK
    clock_fn=clock_fn or (lambda:datetime.now(timezone.utc))
    if not force and clock.monotonic() < _NEXT_CHECK: return None
    _NEXT_CHECK=clock.monotonic()+30
    factory=factory or SessionLocal
    if not ready(factory): return None
    with factory() as db,db.begin():
        slot=store.control(db)
        if slot.owner and slot.owner!=owner and slot.lease_until and store.utc(slot.lease_until)>now: return None
        row=db.scalars(select(Job).where(Job.created_by==MARKER, Job.state.in_(ACTIVE),
            or_(Job.next_attempt_at.is_(None),Job.next_attempt_at<=now)).order_by(Job.updated_at).with_for_update(skip_locked=True).limit(1)).first()
        if row is None: return None
        slot.owner=owner; slot.lease_until=now+timedelta(seconds=store.LEASE_SECONDS)
        identifier=row.id; item=row.universe[0]; first,last=row.start_date,row.end_date
        restoring=row.state=='restoring'; blocked_auth=row.blocked_auth_hash
        task=None
        if not restoring:
            task=db.scalars(select(Task).where(Task.job_id==identifier,
                or_(Task.state=='pending',(Task.state=='running') & (Task.lease_until<=now)),
                or_(Task.retry_at.is_(None),Task.retry_at<=now)).order_by(Task.ordinal).with_for_update(skip_locked=True).limit(1)).first()
            if task is None:
                remaining=db.scalar(select(func.count()).select_from(Task).where(Task.job_id==identifier,Task.state.in_(('pending','running'))))
                if remaining:
                    row.next_attempt_at=now+timedelta(seconds=10)
                else:
                    issues=db.scalar(select(func.count()).select_from(Task).where(Task.job_id==identifier,Task.state.in_(('failed','unavailable'))))
                    failed=db.scalar(select(func.count()).select_from(Task).where(Task.job_id==identifier,Task.state=='failed'))
                    row.state='failed' if failed else 'partial' if issues else 'ready';row.message='Cash history retries exhausted. Saved candles remain visible; check Upstox and retry.' if failed else 'Some dates have no available provider history.' if issues else 'Cash daily history is saved. Charts can reuse it.'
                    row.updated_at=now
                _NEXT_CHECK=0
                return 1
            task.state='running';task.attempts+=1;task.delivery_id=uuid4().hex
            task.lease_until=now+timedelta(seconds=store.LEASE_SECONDS);task.updated_at=now
            task={**store.task_dict(task),'delivery_id':task.delivery_id,'failures':task.failures}
            row.state='running';row.message=f"Loading missing daily candles · {task['start_date']} to {task['end_date']}";row.updated_at=now
    _NEXT_CHECK=0
    if restoring:
        try:
            restore_saved(item['instrument_key'],first,last,now,factory)
            from .market_hours import saved_exchange_holidays
            with factory() as db,db.begin():
                if not _owned(db,identifier,owner,now): return 1
                row=db.get(Job,identifier)
                # A concurrent range expansion must be restored before planning it.
                if (row.start_date,row.end_date)!=(first,last): return 1
                gaps=missing_ranges(first,last,saved_dates(db,item['instrument_key'],first,last),task_ranges(db,identifier),saved_exchange_holidays())
                ordinal=0
                for begin,through in gaps:
                    saved=db.scalars(select(Task).where(Task.job_id==identifier,Task.interval=='day',Task.start_date==begin,Task.end_date==through)).first()
                    if saved is None:
                        db.add(Task(id=uuid4().hex,job_id=identifier,ordinal=ordinal,symbol=item['symbol'],instrument_key=item['instrument_key'],
                            interval='day',start_date=begin,end_date=through,state='pending',attempts=0,failures=0,candle_count=0,diagnostics={},updated_at=now))
                    elif saved.state in ('recheck','failed'): saved.state='pending';saved.failures=0;saved.retry_at=None
                    ordinal+=1
                row.state='queued' if gaps else 'ready';row.updated_at=now
                row.message='Loading only missing Cash daily ranges…' if gaps else 'Existing saved history restored; no Upstox download needed.'
        except Exception:
            with factory() as db,db.begin():
                if _owned(db,identifier,owner,now):
                    row=db.get(Job,identifier);row.state='failed';row.message='Saved history could not be restored. Retry history or ask Admin to inspect storage.';row.updated_at=now
        return 1
    from .market_archive.history_download import validate,record
    from .market_archive.writer import write_batch
    from .upstox_client import UpstoxClient
    from .broker_request_control import MarketDataDeferred
    state='downloaded'; diagnostics={}; payload=None; retry_at=None; job_state=None; auth=None
    try:
        # Check again immediately before fetching: another importer may have filled it.
        with factory() as db:
            gaps=missing_ranges(date.fromisoformat(task['start_date']),date.fromisoformat(task['end_date']),
                saved_dates(db,item['instrument_key'],date.fromisoformat(task['start_date']),date.fromisoformat(task['end_date'])))
        if not gaps:
            diagnostics={'reason':'Already filled by another saved-history importer'}; count=0
        elif len(gaps)!=1 or (str(gaps[0][0]),str(gaps[0][1]))!=(task['start_date'],task['end_date']):
            # Re-plan rather than downloading candles that have since been saved.
            state='recheck';count=0;job_state='restoring';diagnostics={'reason':'Replanning around newly saved candles'}
        else:
            client=(client_factory or UpstoxClient)()
            auth=hashlib.sha256(str(getattr(client,'access_token','')).encode()).hexdigest()
            if not client.is_authenticated() or blocked_auth==auth: raise PermissionError('login')
            started=clock_fn()
            payload=client.get_archive_history(task['instrument_key'],'day',task['start_date'],task['end_date'])
            count,diagnostics,dates=validate(payload,task,clock_fn())
            from .market_hours import saved_exchange_holidays
            expected=missing_ranges(date.fromisoformat(task['start_date']),date.fromisoformat(task['end_date']),
                {date.fromisoformat(day) for day in dates},holidays=saved_exchange_holidays())
            diagnostics['missing_sessions']=sum((end-begin).days+1 for begin,end in expected)
            if not count: state='unavailable'
    except Exception as exc:
        code=getattr(getattr(exc,'response',None),'status_code',None)
        count=0
        if isinstance(exc,PermissionError) or code in (401,403):
            state='pending';job_state='waiting_login';retry_at=now+timedelta(seconds=60);message='Upstox login required. Reconnect Upstox, then retry history.'
        elif isinstance(exc,MarketDataDeferred) or code==429:
            state='pending';job_state='waiting_rate_limit';retry_at=now+timedelta(seconds=max(5,min(3600,getattr(exc,'retry_after',60))));message='Upstox history rate limit reached. The shared queue will resume automatically.'
        else:
            permanent=code in (400,404,410,422) or isinstance(exc,(ValueError,TypeError,OverflowError))
            state='unavailable' if permanent else 'failed' if task['failures']>=3 else 'pending'
            job_state=None if state!='pending' else 'waiting_retry';retry_at=None if state!='pending' else now+timedelta(seconds=min(300,15*2**task['failures']))
            message='Provider history is unavailable for these dates.' if permanent else 'Cash history request failed; retrying.' if state=='pending' else 'Cash history retries exhausted. Retry history after checking Upstox.'
        diagnostics={'reason':message};payload=None
    finished=clock_fn()
    with factory() as db,db.begin():
        if not _owned(db,identifier,owner,finished): return 1
        row=db.get(Job,identifier);saved=db.get(Task,task['id'])
        if saved.delivery_id!=task['delivery_id'] or saved.state!='running': return 1
        if payload:
            entry=record(task,payload,started,finished);entry['meta']['dataset']='cash_chart_history'
            result=write_batch(db,[entry])
            if result['projection_issues']: raise ValueError('Cash history projection failed')
            saved.source_event_id=entry['event_id']
        saved.state=state;saved.candle_count=count;saved.diagnostics=diagnostics;saved.retry_at=retry_at;saved.lease_until=None;saved.updated_at=finished
        if state in ('pending','failed'):saved.failures+=int(job_state!='waiting_login' and job_state!='waiting_rate_limit')
        if row.state!='restoring':row.state=job_state or 'queued'
        row.next_attempt_at=retry_at;row.blocked_auth_hash=auth if job_state=='waiting_login' else None;row.updated_at=finished
        if job_state:row.message=diagnostics['reason']
    return 1


def read(key, years, now, tf='1D', before=None, *, factory=None, warmup_sessions=0):
    """Only numeric stored candles, bounded to ten years; no downloads on GET."""
    factory=factory or SessionLocal
    first,last=bounds(years,now);start,end=span(first,last)
    # Selected EMA charts reuse a small saved warm-up window. A calendar year
    # can contain fewer than the scanner's 251 sessions; this never queues a
    # download or changes the requested history coverage/retention.
    if warmup_sessions:
        if tf!='1D' or before or type(warmup_sessions) is not int or not 1<=warmup_sessions<=251:
            raise ValueError('Invalid daily chart warm-up')
        start=min(start,span(last-timedelta(days=600),last)[0])
    if before:
        cursor=epoch(before)
        if cursor is None: raise ValueError('Invalid history cursor')
        end=min(end,datetime.fromtimestamp(cursor,timezone.utc))
    from .chart_history import _periods
    from .candle_projection import as_row,ready as candles_ready
    with factory() as db:
        if not candles_ready(db):
            return [],{'state':'migration_required','pending':False,'message':'Stored chart candles require the database migration. Ask Admin to apply it.'}
        # At most two native provider daily stamps per exchange date (midnight
        # and session open) are common. Choose the latest observed version.
        query=select(Candle).where(Candle.instrument_key==key,Candle.interval=='day',Candle.bar_time>=start,Candle.bar_time<end)
        found=db.scalars(query.order_by(Candle.observed_at.desc(),Candle.received_at.desc(),Candle.source_event_id.desc()).limit(8000)).all()
        days={}
        for item in found:
            day=(item.bar_time if item.bar_time.tzinfo else item.bar_time.replace(tzinfo=timezone.utc)).astimezone(IST).date()
            if day not in days:
                bar=as_row(item)
                bar[0]=datetime.combine(day,time(9,15),IST).isoformat()
                days[day]=bar
        if warmup_sessions:
            from .cash_analysis_calendar import build
            from .market_hours import saved_exchange_holidays
            calendar=build(saved_exchange_holidays())
            days={day:bar for day,bar in days.items() if calendar.session(day)}
        ordered=sorted(days)
        visible=set(ordered[-warmup_sessions:]) if warmup_sessions else set()
        daily=[days[day] for day in ordered if day>=first or day in visible]
        native=[]
        if not daily and tf in ('1W','1M'):
            period='week' if tf=='1W' else 'month'
            native=[as_row(row) for row in db.scalars(select(Candle).where(Candle.instrument_key==key,Candle.interval==period,
                Candle.bar_time>=start,Candle.bar_time<end).order_by(Candle.bar_time).limit(1200))]
    if ready(factory):
        info=coverage(key,years,now,factory=factory,known_days={day for day in days if day>=first})
    else:
        info={'state':'migration_required','pending':False,'message':'Saved candles remain visible; apply the database history migration to recover missing data.'}
    result=_periods(daily,'week' if tf=='1W' else 'month') if tf in ('1W','1M') and daily else daily or native
    info.update(has_older=False,source='saved_daily',years=years)
    if warmup_sessions:info['warmup_sessions']=sum(day<first for day in ordered if day in visible)
    return result,info
