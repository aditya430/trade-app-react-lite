"""PostgreSQL jobs and range checkpoints. No provider requests in screen reads."""
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from sqlalchemy import select, func, inspect, or_, update
from app.models import MarketHistoryJob as Job, MarketHistoryTask as Task, MarketHistoryControl as Control
from .reader import session_factory
from .writer import bulk

TERMINAL = ('completed', 'completed_with_issues')
TASK_TERMINAL = ('downloaded', 'unavailable', 'failed')
LEASE_SECONDS = 180


def utc(value):
    return value.replace(tzinfo=timezone.utc) if value and value.tzinfo is None else value


def iso(value):
    return utc(value).isoformat() if value else None


def ready(factory=None):
    with (factory or session_factory())() as db:
        inspector = inspect(db.bind)
        return all(inspector.has_table(model.__tablename__) for model in (Job, Task, Control))


def control(db):
    # The singleton plus row locks serializes Start and workers across processes.
    bulk(db, Control.__table__, [{'name': 'one_year'}], 'name')
    return db.scalars(select(Control).where(Control.name == 'one_year').with_for_update()).one()


def create(actor, now, first, last, *, off_hours_only=True, factory=None):
    if not isinstance(off_hours_only, bool):raise ValueError('Outside-market-hours setting must be true or false')
    with (factory or session_factory())() as db, db.begin():
        slot = control(db)
        old = db.get(Job, slot.active_job_id) if slot.active_job_id else None
        if old and (old.state not in TERMINAL or (old.start_date == first and old.end_date == last)):
            return old.id, False
        row = Job(id=uuid4().hex, created_by=str(actor)[:120], created_at=now, updated_at=now,
                  start_date=first, end_date=last, intervals=['day', '5minute'], off_hours_only=off_hours_only,
                  paused=False, state='preparing', universe=[], message='Preparing the current F&O cash-stock and spot-index universe.')
        db.add(row);db.flush();slot.active_job_id = row.id
        return row.id, True


def current(factory=None):
    with (factory or session_factory())() as db:
        slot = db.get(Control, 'one_year')
        row = db.get(Job, slot.active_job_id) if slot and slot.active_job_id else None
        return job_dict(row) if row else None


def job_dict(row):
    return dict(id=row.id, created_at=iso(row.created_at), updated_at=iso(row.updated_at),
                start_date=str(row.start_date), end_date=str(row.end_date), intervals=row.intervals,
                off_hours_only=row.off_hours_only, paused=row.paused, state=row.state,
                instrument_count=len(row.universe or []), message=row.message,
                next_attempt_at=iso(row.next_attempt_at), created_by=row.created_by,
                reference_sessions=len(row.sessions) if row.sessions is not None else None)


def claim_worker(owner, now, *, factory=None):
    with (factory or session_factory())() as db, db.begin():
        slot = control(db)
        if slot.owner and slot.owner != owner and utc(slot.lease_until) > now:return None
        job = db.get(Job, slot.active_job_id) if slot.active_job_id else None
        if not job or job.paused or job.state in TERMINAL:return None
        slot.owner = owner;slot.lease_until = now + timedelta(seconds=LEASE_SECONDS)
        value = job_dict(job)
        value['blocked_auth_hash'] = job.blocked_auth_hash
        return value


def owned(db, job_id, owner, now, allow_paused=False):
    slot = control(db)
    if slot.active_job_id != job_id or slot.owner != owner or not slot.lease_until or utc(slot.lease_until) <= now:return None
    row = db.scalars(select(Job).where(Job.id == job_id).with_for_update()).one_or_none()
    if row is None or (row.paused and not allow_paused) or row.state in TERMINAL:return None
    return row


def set_wait(job_id, owner, now, state, message, *, retry=None, auth_hash=None, factory=None):
    with (factory or session_factory())() as db, db.begin():
        job = owned(db, job_id, owner, now)
        if not job:return False
        job.state = state;job.message = message;job.updated_at = now
        job.next_attempt_at = retry;job.blocked_auth_hash = auth_hash
        return True


def prepare(job_id, owner, now, universe, windows, *, factory=None):
    with (factory or session_factory())() as db, db.begin():
        job = owned(db, job_id, owner, now)
        if not job or job.universe:return False
        job.universe = universe;job.state = 'running';job.message = 'Universe frozen. Downloading daily reference candles first.'
        job.updated_at = now;job.next_attempt_at = None
        tasks=[];ordinal=0
        # Reference first, then daily for every instrument, then 28-day five-minute chunks.
        for interval in ('day', '5minute'):
            for item in sorted(universe, key=lambda item:(item['symbol'] != 'NIFTY', item['symbol'])):
                from app.services.candle_retention import INTRADAY_DAYS
                from app.services.market_data_store import IST
                cutoff=(now.astimezone(IST)-timedelta(days=INTRADAY_DAYS)).date()
                ranges=[(job.start_date, job.end_date)] if interval=='day' else [(max(first,cutoff),last) for first,last in windows if last>=cutoff]
                for first,last in ranges:
                    missing=not item.get('instrument_key')
                    tasks.append(dict(id=uuid4().hex, job_id=job.id, ordinal=ordinal, symbol=item['symbol'],
                        instrument_key=item.get('instrument_key'), interval=interval, start_date=first, end_date=last,
                        state='unavailable' if missing else 'pending', attempts=0, failures=0, candle_count=0,
                        diagnostics={'reason':'No unambiguous current NSE cash instrument found'} if missing else {}, updated_at=now))
                    ordinal+=1
        # Chunked inserts avoid large SQL statements; all planning commits together.
        bulk(db, Task.__table__, tasks, 'id')
        return True


def claim_task(job_id, owner, now, *, factory=None):
    with (factory or session_factory())() as db, db.begin():
        job=owned(db, job_id, owner, now)
        if not job:return None
        if job.next_attempt_at and utc(job.next_attempt_at)>now:return None
        from app.services.candle_retention import INTRADAY_DAYS
        from app.services.market_data_store import IST
        cutoff=(now.astimezone(IST)-timedelta(days=INTRADAY_DAYS)).date()
        # Old saved jobs resume without downloading a year of immediately
        # expiring minutes. Advance at most 128 task checkpoints per cycle.
        expired=select(Task.id).where(Task.job_id==job_id,Task.state.in_(('pending','running')),
            or_(Task.interval=='1minute',(Task.interval=='5minute') & (Task.end_date<cutoff))).limit(128)
        db.execute(update(Task).where(Task.id.in_(expired)).values(state='unavailable',lease_until=None,retry_at=None,
            updated_at=now,diagnostics={'reason':'Outside the retained intraday window; no provider request was made.','retention_skipped':True}))
        row=db.scalars(select(Task).where(Task.job_id==job_id,
            or_(Task.state=='pending', (Task.state=='running') & (Task.lease_until<=now)),
            or_(Task.retry_at.is_(None), Task.retry_at<=now)).order_by(Task.ordinal).with_for_update(skip_locked=True).limit(1)).first()
        if row is None:
            remaining=db.scalar(select(func.count()).select_from(Task).where(Task.job_id==job_id, ~Task.state.in_(TASK_TERMINAL)))
            if not remaining:
                issues=db.scalar(select(func.count()).select_from(Task).where(Task.job_id==job_id, Task.state.in_(('failed','unavailable'))))
                # Diagnostic gaps are assessed without pretending they are filled.
                if not issues:
                    issues=any(bool(d.get('has_gaps')) for d in db.scalars(select(Task.diagnostics).where(Task.job_id==job_id)))
                job.state='completed_with_issues' if issues else 'completed'
                job.message='Download finished. Review unavailable ranges and coverage diagnostics.' if issues else 'All requested ranges downloaded and committed to PostgreSQL.'
                job.next_attempt_at=None;job.updated_at=now
            return None
        if row.interval=='5minute' and row.end_date<cutoff:return None  # More old checkpoints remain for the next bounded cycle.
        if row.interval=='5minute' and row.start_date<cutoff:
            row.diagnostics={**(row.diagnostics or {}),'retention_original_start_date':str(row.start_date)}
            row.start_date=cutoff
        row.state='running';row.attempts+=1;row.delivery_id=uuid4().hex
        row.lease_until=now+timedelta(seconds=LEASE_SECONDS);row.updated_at=now
        job.state='running';job.next_attempt_at=None;job.blocked_auth_hash=None;job.updated_at=now
        job.message=f"Downloading {row.symbol} · {'daily' if row.interval=='day' else '5-minute'} · {row.start_date} to {row.end_date}"
        return {**task_dict(row), 'delivery_id':row.delivery_id, 'sessions':job.sessions}


def task_dict(row):
    return dict(id=row.id, job_id=row.job_id, symbol=row.symbol, instrument_key=row.instrument_key,
                interval=row.interval, start_date=str(row.start_date), end_date=str(row.end_date),
                state=row.state, attempts=row.attempts, failures=row.failures, candle_count=row.candle_count,
                source_event_id=row.source_event_id, diagnostics=row.diagnostics, retry_at=iso(row.retry_at),
                updated_at=iso(row.updated_at))


def finish_task(task, owner, now, state, diagnostics, *, records=None, count=0, sessions=None,
                retry=None, job_state=None, auth_hash=None, failed_attempt=False, factory=None):
    """Archive payloads/projections and the checkpoint commit in one transaction."""
    from .writer import write_batch
    with (factory or session_factory())() as db, db.begin():
        job=owned(db, task['job_id'], owner, now, allow_paused=True)
        row=db.scalars(select(Task).where(Task.id==task['id']).with_for_update()).one_or_none()
        if not job or row is None or row.state!='running' or row.delivery_id!=task['delivery_id']:return False
        if records:
            result=write_batch(db, records)
            if result['projection_issues']:raise ValueError('Historical candle projection failed; checkpoint was not advanced')
        row.state=state;row.diagnostics=diagnostics;row.candle_count=count;row.updated_at=now
        row.retry_at=retry;row.lease_until=None
        if records:row.source_event_id=records[0]['event_id']
        if failed_attempt:row.failures+=1
        if sessions is not None:
            job.sessions=sessions
            # A later successful retry of the reference can verify earlier
            # downloaded ranges without spending more history calls.
            for saved in db.scalars(select(Task).where(Task.job_id==job.id,Task.state=='downloaded',Task.id!=row.id)):
                prior=saved.diagnostics or {}
                if prior.get('reference_calendar')!='unavailable' or 'observed_sessions' not in prior:continue
                missing=[day for day in sessions if str(saved.start_date)<=day<=str(saved.end_date) and day not in prior['observed_sessions']]
                saved.diagnostics={**prior,'reference_calendar':'recorded NIFTY daily sessions','missing_sessions':missing,
                                   'has_gaps':bool(missing or prior.get('sessions_below_375_minutes')),
                                   'coverage_checked_at':iso(now)}
        job.updated_at=now
        if job_state and not job.paused:
            job.state=job_state;job.message=diagnostics.get('reason');job.next_attempt_at=retry;job.blocked_auth_hash=auth_hash
        return True


def action(job_id, command, now, *, factory=None):
    if command not in ('pause','resume','retry_failed'):raise ValueError('Unknown historical download action')
    with (factory or session_factory())() as db, db.begin():
        slot=control(db)
        job=db.get(Job, job_id)
        if not job or slot.active_job_id!=job_id:raise LookupError('Historical download not found')
        if command=='pause':
            job.paused=True;job.state='paused';job.message='Paused by administrator. Saved PostgreSQL progress is retained.'
        else:
            if command=='retry_failed':
                for row in db.scalars(select(Task).where(Task.job_id==job_id, Task.state.in_(('failed','unavailable')))):
                    if not row.instrument_key:continue
                    row.state='pending';row.failures=0;row.retry_at=None;row.updated_at=now
            job.paused=False;job.state='running' if job.universe else 'preparing'
            job.message='Resuming saved ranges; successful downloads are not repeated.'
            job.next_attempt_at=None;job.blocked_auth_hash=None
        job.updated_at=now


def snapshot(*, factory=None, state=None, offset=0, limit=50):
    factory=factory or session_factory()
    if not 0<=offset<=100000 or not 1<=limit<=200:raise ValueError('Invalid historical task page')
    if state and state not in ('pending','running',*TASK_TERMINAL):raise ValueError('Invalid historical task state')
    if not ready(factory):return {'ready':False, 'migration':'u0v1w2x3y4z5', 'job':None}
    value=current(factory)
    if not value:return {'ready':True,'job':None}
    with factory() as db:
        counts=dict(db.execute(select(Task.state,func.count()).where(Task.job_id==value['id']).group_by(Task.state)).all())
        count=sum(counts.values());done=sum(counts.get(s,0) for s in TASK_TERMINAL)
        value.update(counts=counts,total_tasks=count,finished_tasks=done,progress_pct=round(done/count*100,1) if count else 0,
                     candles_saved=db.scalar(select(func.coalesce(func.sum(Task.candle_count),0)).where(Task.job_id==value['id'])),
                     states_note='Downloaded ranges may still have missing sessions or minutes; inspect coverage diagnostics.')
        query=select(Task).where(Task.job_id==value['id'])
        if state:query=query.where(Task.state==state)
        total=db.scalar(select(func.count()).select_from(query.subquery()))
        rows=db.scalars(query.order_by(Task.ordinal).offset(offset).limit(limit)).all()
        value['tasks']=[task_dict(row) for row in rows];value['task_rows']=total;value['task_offset']=offset
    return {'ready':True,'job':value}


def release(owner, *, factory=None):
    with (factory or session_factory())() as db,db.begin():
        slot=control(db)
        if slot.owner==owner:slot.owner=None;slot.lease_until=None


def diagnostics_csv(job_id, *, factory=None):
    """Bounded diagnostic export; original candles remain separate archive records."""
    import csv
    import io
    import json
    factory=factory or session_factory()
    with factory() as db:
        if db.get(Job,job_id) is None:raise LookupError('Historical download not found')
    def line(values):
        buffer=io.StringIO();csv.writer(buffer).writerow(values);return buffer.getvalue()
    def rows():
        yield line(['symbol','instrument_key','interval','from','through','state','candles_saved','attempts','reason',
                    'missing_reference_sessions','sessions_below_375_minutes','original_event_id','updated_at'])
        with factory() as db:
            query=select(Task).where(Task.job_id==job_id).order_by(Task.ordinal).execution_options(yield_per=100)
            for row in db.scalars(query):
                d=row.diagnostics or {}
                yield line([row.symbol,row.instrument_key,row.interval,row.start_date,row.end_date,row.state,row.candle_count,row.attempts,
                            d.get('reason'),json.dumps(d.get('missing_sessions')),json.dumps(d.get('sessions_below_375_minutes')),
                            row.source_event_id,iso(row.updated_at)])
    return rows()
