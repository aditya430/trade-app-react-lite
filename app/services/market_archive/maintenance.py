"""Admin-reviewed and nightly archive cleanup. No broker calls or ledger deletion.

All work is paged and restartable. The same transactional advisory lock is used
by capture, protection writes and deletion, so a newly protected event cannot
race its payload's removal. Only the explicit retention allow-list is eligible.
"""
from datetime import datetime, timedelta, timezone
import gzip
import hashlib
import json
import logging
import time
from uuid import uuid4

from sqlalchemy import and_, delete, exists, func, inspect, or_, select, text, update
from app.models import (MarketArchiveEvent as Event, MarketArchivePayload as Payload,
    MarketArchiveStats as Stats, ArchiveMaintenanceState as State, ArchiveRetention as Retention,
    ArchiveProtection as Hold, ArchivePayloadDependency as Dependency, ArchiveMaintenanceJob as Job, ArchiveGcCandidate as Gc)
from . import policy, protection
from .reader import payload_bytes, session_factory
from .writer import bulk, link_payload

LOG = logging.getLogger(__name__)
BATCH = 128
MAX_NIGHT_SECONDS = 1800


def now_utc():return datetime.now(timezone.utc)


def state(db, name, default=None):
    row = db.get(State, name)
    return row.payload if row else (default or {})


def save_state(db, name, value, now):
    row = db.get(State, name)
    if row:row.payload = value;row.updated_at = now
    else:db.add(State(name=name, payload=value, updated_at=now))


def save_policy(settings, revision, actor, *, factory=None):
    policy.validate(settings); factory = factory or session_factory()
    with factory() as db, db.begin():
        protection.lock(db)
        current = policy.read(db)
        if type(revision) is not int or revision != current['revision']:
            raise ValueError('Retention settings changed. Reload before saving.')
        value = {'version': policy.VERSION, 'settings': policy.validate({**current['settings'],**settings}), 'revision': revision+1}
        save_state(db, 'policy', value, now_utc())
        save_state(db, 'policy_audit:'+uuid4().hex, {'actor':actor,'before':current,'after':value}, now_utc())
        # A new revision requires a new inventory/expiry calculation.
    return policy.refresh(factory)


def job_dict(row):
    return {k:getattr(row,k) for k in ('id','kind','state','actor','created_at','updated_at','cutoff_at',
            'policy_revision','selection','progress','message')}


def create_job(kind, actor, now=None, selection=None, *, factory=None):
    if kind not in ('inventory','preview'):raise ValueError('Choose inventory or preview')
    factory=factory or session_factory();now=now or now_utc();selection=selection or {}
    if set(selection)-{'categories','received_before'}:raise ValueError('Unsupported cleanup selection')
    categories=selection.get('categories',list(policy.CATEGORIES))
    if not isinstance(categories,list) or not categories or set(categories)-set(policy.CATEGORIES):raise ValueError('Choose valid cleanup categories')
    cutoff=protection.at(selection.get('received_before')) if selection.get('received_before') else now
    if cutoff is None or cutoff>now:raise ValueError('Cleanup cutoff cannot be in the future')
    with factory() as db, db.begin():
        if not policy.ready(db):raise ValueError('Apply archive retention migration '+policy.MIGRATION)
        protection.lock(db)
        if kind=='inventory':
            old=db.scalar(select(Job).where(Job.kind==kind,Job.state.in_(('queued','running','paused'))).limit(1))
            if old:return job_dict(old)
        current=policy.read(db)
        if kind=='preview':require_inventory(db,current['revision'])
        row=Job(id=uuid4().hex,kind=kind,state='queued',actor=actor,created_at=now,updated_at=now,
            cutoff_at=cutoff,policy_revision=current['revision'],selection={'categories':categories},
            cursor={},progress={'scanned':0,'eligible_events':0,'associated_payload_bytes':0,'protected_events':0},
            message='Queued; candles, ledgers and research evidence are protected.')
        db.add(row);db.flush();return job_dict(row)


def confirm(preview_id, actor, *, factory=None):
    with (factory or session_factory())() as db, db.begin():
        protection.lock(db);row=db.get(Job,preview_id)
        if not row or row.kind!='preview' or row.state!='complete':raise ValueError('Complete a cleanup preview before deleting')
        if row.policy_revision!=policy.read(db)['revision']:raise ValueError('Settings changed. Generate a fresh preview.')
        if now_utc()-policy.utc(row.updated_at)>timedelta(hours=24):raise ValueError('Preview expired. Generate a fresh preview.')
        used=db.scalar(select(Job).where(Job.kind=='cleanup',Job.selection['preview_id'].as_string()==row.id).limit(1))
        if used:return job_dict(used)
        old=db.scalar(select(Job).where(Job.kind=='cleanup',Job.state.in_(('queued','running','paused'))).limit(1))
        if old:raise ValueError('A cleanup is already queued, running or paused')
        require_inventory(db,row.policy_revision)
        value=Job(id=uuid4().hex,kind='cleanup',state='queued',actor=actor,created_at=now_utc(),updated_at=now_utc(),
            cutoff_at=row.cutoff_at,policy_revision=row.policy_revision,selection={**row.selection,'preview_id':row.id},
            cursor={},progress={'deleted_events':0,'deleted_payloads':0,'deleted_payload_bytes':0,'protected_events':0},
            message='Confirmed; waiting for the next maintenance window.')
        db.add(value);db.flush();return job_dict(value)


def action(job_id, command, *, actor='admin', factory=None):
    if command not in ('pause','resume','cancel'):raise ValueError('Choose pause, resume or cancel')
    with (factory or session_factory())() as db,db.begin():
        protection.lock(db);row=db.get(Job,job_id)
        if not row:raise LookupError('Maintenance job not found')
        if row.state in ('complete','cancelled','failed'):raise ValueError('This job has already finished')
        before=row.state;row.state={'pause':'paused','resume':'queued','cancel':'cancelled'}[command]
        row.owner=None;row.lease_until=None;row.updated_at=now_utc()
        save_state(db,'job_audit:'+uuid4().hex,{'actor':actor,'job_id':row.id,'before':before,'after':row.state},now_utc())
        if row.kind=='inventory' and command=='cancel':
            save_state(db,'inventory',{'state':'cancelled','policy_revision':row.policy_revision,'job_id':row.id},now_utc())
        return job_dict(row)


def require_inventory(db, revision):
    inv=state(db,'inventory')
    if inv.get('state')!='complete' or inv.get('policy_revision')!=revision:
        raise ValueError('Protection inventory must complete for the current policy before cleanup')
    return inv


def protected(now):
    return exists(select(Hold.id).where(or_(Hold.expires_at.is_(None),Hold.expires_at>now),or_(
        Hold.event_id==Event.event_id,
        and_(Hold.start_at.is_not(None),or_(Hold.instrument_key.is_(None),Hold.instrument_key==Event.instrument_key),
             Event.event_at>=Hold.start_at,or_(Hold.end_at.is_(None),Event.event_at<=Hold.end_at)))))


def upgrade_policy(db, now):
    """Apply the approved bounds once; re-index old expiries in the existing worker.

    No candle deletion, history scan or schema change runs during this upgrade.
    Preserve the operator's cleanup/diagnostic switches and subsequent edits.
    """
    current = policy.read(db)
    if current.get('version') == policy.VERSION:return False
    settings = {**current['settings'], **{key: policy.DEFAULTS[key] for key in ('raw_days', 'routine_days', 'quote_days', 'detail_days')}}
    value = {'version': policy.VERSION, 'revision': current['revision'] + 1, 'settings': settings}
    save_state(db, 'policy', value, now)
    save_state(db, 'policy_audit:' + policy.VERSION, {'actor': 'storage-policy-upgrade', 'before': current, 'after': value}, now)
    db.execute(update(Job).where(Job.state.in_(('queued', 'running', 'paused'))).values(
        state='cancelled', owner=None, lease_until=None, updated_at=now,
        message='Superseded by bounded intraday retention; the worker will rebuild protection inventory.'))
    return True


def eligible_query(row, now, *, projected=False, dialect='postgresql'):
    # Expiry uses the saved, frozen cutoff; a preview can never authorise newer data.
    from app.services.candle_retention import ONE_MINUTE, INTRADAY, INTRADAY_DAYS, rollup_available
    minute_safe = or_(Retention.category != 'minute_candle', Event.interval.not_in(ONE_MINUTE),
        Event.event_at < row.cutoff_at - timedelta(days=INTRADAY_DAYS), rollup_available(Event, projected=projected, dialect=dialect))
    forming = or_(and_(Event.kind=='candle',Event.complete.is_(False)),
        and_(Event.kind=='legacy_candle',Event.context['complete'].as_boolean().is_(False)))
    complete = or_(and_(Event.kind=='candle',Event.complete.is_(True)),
        and_(Event.kind=='legacy_candle',Event.context['complete'].as_boolean().is_(True)))
    return select(Event,Payload.stored_bytes).join(Retention,Retention.event_id==Event.event_id).join(
        Payload,Payload.sha256==Event.payload_sha).where(Retention.category.in_(row.selection['categories']),
        Retention.expires_at<=row.cutoff_at,Event.received_at<=row.cutoff_at,
        Event.kind.not_in(('trade_evidence','decision_evidence','instrument','instrument_master','public_report','legacy_file')),
        or_(Event.kind.not_in(('candle','legacy_candle')),forming,
            and_(complete,Event.interval.in_(ONE_MINUTE + INTRADAY))), minute_safe)


def inventory_batch(db,row,now):
    cursor=dict(row.cursor);progress=dict(row.progress);settings=policy.read(db)['settings']
    if not cursor.get('phase') or cursor['phase']=='events':
        values=db.scalars(select(Event).where(Event.event_id>cursor.get('event',''),Event.received_at<=row.cutoff_at).order_by(Event.event_id).limit(BATCH)).all()
        expiries=[];refresh_ids=[]
        needing_payload={e.payload_sha for e in values if not (e.kind=='candle' and e.complete is True) and e.kind!='instrument'}
        packed={p.sha256:p for p in db.scalars(select(Payload).where(Payload.sha256.in_(needing_payload)))} if needing_payload else {}
        for item in values:
            progress['scanned']=progress.get('scanned',0)+1
            # Classify leaf candles from indexed metadata; never decompress
            # millions of OHLC payloads merely to add expiry markers.
            if item.kind=='candle' and item.complete is True:
                refresh_ids.append(item.event_id)
                category=policy.classify(item.kind,item.context,item.complete,item.interval)
                if category:
                    expires=policy.expiration(category,item.received_at,settings,event_at=item.event_at,interval=item.interval,context=item.context)
                    if expires:expiries.append(dict(event_id=item.event_id,category=category,expires_at=expires))
                continue
            if item.kind=='instrument':continue
            payload=packed[item.payload_sha];raw=gzip.decompress(payload.data);media=payload.media_type
            if hashlib.sha256(raw).hexdigest()!=item.payload_sha:raise ValueError('Archive checksum mismatch during protection inventory')
            link_payload(db,item.payload_sha,media,raw,item.context or {})
            ctx=dict(item.context or {})
            if item.kind=='rest_response' and not ctx.get('archive_projection_failed'):
                from .writer import history_metadata
                def aware(v):return v.replace(tzinfo=timezone.utc) if isinstance(v,datetime) and v.tzinfo is None else v
                # SQLite returns naive UTC datetimes; epoch() ignores naive values.
                record={'event_id':item.event_id,'meta':{**{c.name:aware(getattr(item,c.name)) for c in Event.__table__.columns}, 'context':ctx}}
                metadata=history_metadata(record,raw)
                if metadata:
                    if not ctx.get('archive_projected'):
                        from .writer import projections,write_batch
                        children=list(projections(record,raw,lambda sha:payload_bytes(sha,db)[0]))
                        if children:write_batch(db,children)
                    ctx.update(metadata, archive_projected=True)
            if item.kind=='app_snapshot' and not ctx.get('archive_keep') and not ctx.get('archive_evidence_split'):
                if policy.state_is_evidence(item.dataset,json.loads(raw)):ctx['archive_keep']=True
                elif any(w in item.dataset.lower() for w in ('cache','snapshot','bundle','diagnostic','heartbeat','stored_price_analysis')):ctx['archive_routine']=True
            if item.kind=='feed_frame' and not ctx.get('archive_projection_verified'):
                # Repair missing projections before permitting old raw packet expiry.
                from .writer import projections,write_batch
                record={'event_id':item.event_id,'meta':{'kind':item.kind,'source':item.source,'dataset':item.dataset,
                    'received_at':item.received_at.timestamp(),'observed_at':item.observed_at.timestamp(),'context':ctx}}
                try:
                    children=list(projections(record,raw,lambda sha:payload_bytes(sha,db)[0]))
                    if children:write_batch(db,children)
                    ctx['archive_projection_verified']=True
                except Exception:
                    ctx['archive_keep']=True;progress['unparsed_originals']=progress.get('unparsed_originals',0)+1
            item.context=ctx
            category=policy.classify(item.kind,ctx,item.complete,item.interval)
            refresh_ids.append(item.event_id)
            if category:
                expires=policy.expiration(category,item.received_at,settings,event_at=item.event_at,interval=item.interval,context=ctx)
                if expires:expiries.append(dict(event_id=item.event_id,category=category,expires_at=expires))
            if item.kind=='trade_evidence' and item.dataset.startswith('market_history_tasks:'):
                # Task metadata is retained, without pinning a bulk intraday
                # download forever. Real trade/research references still hold it.
                protection.protect(db,'archive:'+item.event_id,{})
            if ctx.get('archive_keep') and item.kind=='app_snapshot':protection.protect(db,'archive:'+item.event_id,json.loads(raw))
        if refresh_ids:db.execute(delete(Retention).where(Retention.event_id.in_(refresh_ids)))
        bulk(db,Retention.__table__,expiries,'event_id')
        if values:cursor.update(phase='events',event=values[-1].event_id)
        else:cursor.update(phase='sources',table=0,pk=None)
    else:
        tables=[t for t in protection.sources() if inspect(db.bind).has_table(t.name)]
        index=cursor.get('table',0)
        if index>=len(tables):
            from .requirements import validate
            count=validate()
            save_state(db,'inventory',{'state':'complete','policy_revision':row.policy_revision,'at':now.isoformat(),
                       'job_id':row.id,'tables':[t.name for t in tables],'requirements_count':count},now)
            row.state='complete';row.message='All archive dependencies and existing evidence references indexed.'
        else:
            table=tables[index];pk=list(table.primary_key.columns)
            if len(pk)!=1:raise ValueError('Cannot safely inventory composite evidence table '+table.name)
            q=select(table).order_by(pk[0]).limit(BATCH)
            if cursor.get('pk') is not None:q=q.where(pk[0]>cursor['pk'])
            values=db.execute(q).mappings().all()
            for item in values:protection.protect(db,f'{table.name}:{item[pk[0].name]}'[:240],dict(item))
            progress['protected_source_rows']=progress.get('protected_source_rows',0)+len(values)
            if len(values)<BATCH:cursor.update(table=index+1,pk=None)
            else:cursor['pk']=values[-1][pk[0].name]
    row.cursor=cursor;row.progress=progress


def preview_batch(db,row,now):
    require_inventory(db,row.policy_revision)
    from app.services.candle_projection import ready
    last=row.cursor.get('event','');q=eligible_query(row,now,projected=ready(db),dialect=db.bind.dialect.name).where(Event.event_id>last).order_by(Event.event_id).limit(BATCH)
    values=db.execute(q.add_columns(protected(now).label('held'))).all();p=dict(row.progress)
    for item,size,held in values:
        p['protected_events']=p.get('protected_events',0)+int(held)
        if not held:
            p['eligible_events']=p.get('eligible_events',0)+1
            p['associated_payload_bytes']=p.get('associated_payload_bytes',0)+size
    # Associated bytes are an upper bound: shared payloads are counted once per
    # referencing event. Only actual orphan payload deletions count as savings.
    if values:row.cursor={'event':values[-1][0].event_id}
    if len(values)<BATCH:
        row.state='complete';row.message='Preview complete. Shared-payload bytes are an upper bound; protections are checked again during deletion.'
    row.progress=p


def cleanup_batch(db,row,now):
    require_inventory(db,row.policy_revision)
    p=dict(row.progress);cursor=dict(row.cursor)
    if cursor.get('phase')!='payloads':
        from app.services.candle_projection import ready
        q=eligible_query(row,now,projected=ready(db),dialect=db.bind.dialect.name).where(Event.event_id>cursor.get('event','')).order_by(Event.event_id).limit(BATCH)
        values=db.execute(q.add_columns(protected(now).label('held'))).all()
        ids=[e.event_id for e,_,held in values if not held]
        p['protected_events']=p.get('protected_events',0)+sum(int(held) for _,_,held in values)
        if ids:
            bulk(db,Gc.__table__,[dict(sha256=e.payload_sha,queued_at=now) for e,_,held in values if not held],'sha256')
            db.execute(delete(Retention).where(Retention.event_id.in_(ids)))
            db.execute(delete(Event).where(Event.event_id.in_(ids)))
            db.execute(update(Stats).where(Stats.name=='total').values(events=Stats.events-len(ids)))
            p['deleted_events']=p.get('deleted_events',0)+len(ids)
        if values:cursor['event']=values[-1][0].event_id
        if len(values)<BATCH:cursor={'phase':'payloads','sha':''}
    else:
        # Newly inserted payloads and unacknowledged captures get a 48h grace.
        q=select(Payload,exists(select(Event.event_id).where(Event.payload_sha==Payload.sha256)).label('referenced'),
                 exists(select(Dependency.parent_sha).where(Dependency.child_sha==Payload.sha256)).label('parented')).join(
                 Gc,Gc.sha256==Payload.sha256).where(Payload.sha256>cursor.get('sha',''),Payload.created_at<now-timedelta(days=2)).order_by(Payload.sha256).limit(BATCH)
        values=db.execute(q).all()
        for item,referenced,parented in values:
            db.execute(delete(Gc).where(Gc.sha256==item.sha256))
            if referenced or parented:continue
            # Outgoing links may become unreferenced in the next nightly pass.
            children=list(db.scalars(select(Dependency.child_sha).where(Dependency.parent_sha==item.sha256)))
            bulk(db,Gc.__table__,[dict(sha256=sha,queued_at=now) for sha in children],'sha256')
            db.execute(delete(Dependency).where(Dependency.parent_sha==item.sha256))
            db.execute(delete(Payload).where(Payload.sha256==item.sha256))
            db.execute(update(Stats).where(Stats.name=='total').values(payloads=Stats.payloads-1,
                raw_bytes=Stats.raw_bytes-item.raw_bytes,stored_bytes=Stats.stored_bytes-item.stored_bytes))
            p['deleted_payloads']=p.get('deleted_payloads',0)+1;p['deleted_payload_bytes']=p.get('deleted_payload_bytes',0)+item.stored_bytes
        if values:cursor['sha']=values[-1][0].sha256
        if len(values)<BATCH:
            row.state='complete';row.message='Eligible archive data deleted. PostgreSQL can reuse freed space; physical files may not shrink immediately.'
    row.cursor=cursor;row.progress=p


def maintenance_window(now):
    from app.services.market_data_store import IST
    local=now.astimezone(IST)
    return (2,0)<=(local.hour,local.minute)<(8,30)


def schedule(db,now):
    revision=policy.read(db)['revision'];inv=state(db,'inventory')
    active=db.scalar(select(Job).where(Job.state.in_(('queued','running','paused'))).limit(1))
    if active:return
    if inv.get('policy_revision')!=revision or inv.get('state')!='complete':
        if inv.get('policy_revision')==revision and inv.get('state')=='cancelled':return
        value=Job(id=uuid4().hex,kind='inventory',state='queued',actor='scheduler',created_at=now,updated_at=now,
                  cutoff_at=now,policy_revision=revision,selection={},progress={},cursor={},message='Preparing evidence protection inventory.')
        db.add(value);save_state(db,'inventory',{'state':'preparing','policy_revision':revision,'job_id':value.id},now);return
    if not policy.read(db)['settings']['automatic_cleanup'] or not maintenance_window(now):return
    from app.services.market_data_store import IST
    day=str(now.astimezone(IST).date());prior=state(db,'nightly')
    if prior.get('day')==day and prior.get('seconds',0)>=MAX_NIGHT_SECONDS:return
    last=db.scalar(select(Job).where(Job.actor=='scheduler',Job.kind=='cleanup',Job.created_at>=now-timedelta(hours=8)).limit(1))
    if last:return
    value=Job(id=uuid4().hex,kind='preview',state='queued',actor='scheduler',created_at=now,updated_at=now,cutoff_at=now,
              policy_revision=revision,selection={'categories':list(policy.CATEGORIES),'automatic':True},progress={},cursor={},message='Nightly automatic preview.')
    db.add(value)


def step(owner, now=None, *, factory=None):
    """At most one bounded transaction; no work on an HTTP request path."""
    now=now or now_utc();factory=factory or session_factory();began=time.monotonic()
    with factory() as db,db.begin():
        if not policy.ready(db):return 30
        if db.bind.dialect.name=='postgresql':
            db.execute(text("SET LOCAL lock_timeout='1000ms'"));db.execute(text("SET LOCAL statement_timeout='5000ms'"))
        # A busy live ledger is expected. Defer cleanup without a lock-timeout
        # exception or a waiting writer queue that stalls strategy commits.
        if not protection.lock(db, wait=False):return 5
        upgrade_policy(db,now)
        schedule(db,now)
        lease=state(db,'worker_lease')
        if lease.get('owner')!=owner and (until:=protection.at(lease.get('until'))) and until>now:return 5
        save_state(db,'worker_lease',{'owner':owner,'until':(now+timedelta(seconds=60)).isoformat()},now)
        db.flush()
        row=db.scalar(select(Job).where(Job.state.in_(('queued','running')),
            or_(Job.owner.is_(None),Job.owner==owner,Job.lease_until<=now)).order_by(Job.created_at).with_for_update(skip_locked=True).limit(1))
        if not row:
            save_state(db,'heartbeat',{'at':now.isoformat(),'state':'idle','error':None},now)
            return 60
        # Large initial indexing and all deletions wait outside market hours.
        from app.services.market_data_store import IST
        local=now.astimezone(IST)
        if 8*60+30<=local.hour*60+local.minute<16*60:
            row.message='Waiting outside 08:30–16:00 IST to protect live strategies.'
            save_state(db,'heartbeat',{'at':now.isoformat(),'state':'waiting_off_hours','error':None},now)
            return 30
        if row.kind=='cleanup' and not maintenance_window(now):
            save_state(db,'heartbeat',{'at':now.isoformat(),'state':'waiting_nightly_window','error':None},now)
            return 30
        if row.kind=='cleanup':
            from .spool import SPOOL
            from app.services.market_data_store import epoch
            pending=SPOOL.status().get('oldest_pending_at');oldest=epoch(pending)
            if oldest and now.timestamp()-oldest>120:
                row.message='Cleanup waits for the durable capture queue to catch up.'
                save_state(db,'heartbeat',{'at':now.isoformat(),'state':'waiting_capture_queue','error':None},now)
                return 30
            day=str(local.date());night=state(db,'nightly')
            if night.get('day')==day and night.get('seconds',0)>=MAX_NIGHT_SECONDS:return 30
        if row.policy_revision!=policy.read(db)['revision']:
            row.state='cancelled';row.message='Policy changed; generate a new preview.';return 1
        row.owner=owner;row.lease_until=now+timedelta(seconds=60);row.state='running';row.updated_at=now
        if row.kind=='inventory':inventory_batch(db,row,now)
        elif row.kind=='preview':preview_batch(db,row,now)
        else:cleanup_batch(db,row,now)
        if row.kind=='cleanup':
            night=state(db,'nightly');seconds=night.get('seconds',0) if night.get('day')==str(local.date()) else 0
            save_state(db,'nightly',{'day':str(local.date()),'seconds':seconds+time.monotonic()-began},now)
        if row.kind=='preview' and row.state=='complete' and row.selection.get('automatic'):
            db.add(Job(id=uuid4().hex,kind='cleanup',state='queued',actor='scheduler',created_at=now,updated_at=now,
                cutoff_at=row.cutoff_at,policy_revision=row.policy_revision,selection={**row.selection,'preview_id':row.id},
                progress={},cursor={},message='Automatic preview complete; starting protected cleanup.'))
        row.owner=None;row.lease_until=None
        save_state(db,'heartbeat',{'at':now.isoformat(),'job_id':row.id,'state':row.state,'error':None},now)
    return 0.25


def status(*,factory=None):
    with (factory or session_factory())() as db:
        if not policy.ready(db):return {'ready':False,'migration':policy.MIGRATION}
        jobs=db.scalars(select(Job).order_by(Job.created_at.desc()).limit(15)).all()
        return {'ready':True,'policy':policy.read(db),'inventory':state(db,'inventory'),
                'heartbeat':state(db,'heartbeat'),'storage':state(db,'storage'),
                'jobs':[job_dict(r) for r in jobs], 'categories':policy.CATEGORIES,
                'candles_retained':policy.RETENTION_NOTE,
                'schedule':'02:00–08:30 IST; up to 30 minutes of cleanup work per night',
                'space_note':'Deleted payload bytes are logical savings. PostgreSQL normally reuses that space; physical files may not immediately shrink.'}


def storage_inventory(now=None, *,factory=None,owner=None):
    """Background-only metadata / category inventory, never a per-page scan."""
    now=now or now_utc()
    with (factory or session_factory())() as db,db.begin():
        if not policy.ready(db):return
        if owner and state(db,'worker_lease').get('owner')!=owner:return
        if db.bind.dialect.name=='postgresql':db.execute(text("SET LOCAL statement_timeout='10000ms'"))
        current=state(db,'storage');old_at=protection.at(current.get('at'))
        if old_at and now-old_at<timedelta(minutes=15):return
        pg={}
        if db.bind.dialect.name=='postgresql':
            pg['database_bytes']=db.scalar(text('SELECT pg_database_size(current_database())'))
            tables=('market_archive_events','market_archive_payloads','market_archive_stats','archive_retention',
                    'archive_protections','archive_payload_dependencies','archive_samples','archive_gc_candidates',
                    'archive_maintenance_state','archive_maintenance_jobs')
            pg['archive_relation_bytes']=sum(db.scalar(text('SELECT pg_total_relation_size(to_regclass(:name))'),{'name':name}) or 0 for name in tables)
        total=db.get(Stats,'total')
        # Indexed category accounting. Byte figures are associated rather than
        # unique; shared compressed payloads must not be promised twice.
        from app.services.market_data_store import IST
        clock=now.astimezone(IST);live_window=510<=clock.hour*60+clock.minute<960
        categories=current.get('expirable_categories',[]) if live_window else [
            {'category':c,'events':n} for c,n in db.execute(select(Retention.category,func.count()).group_by(Retention.category))]
        holds=current.get('protection_records') if live_window else db.scalar(select(func.count()).select_from(Hold))
        stored=int(total.stored_bytes) if total else 0
        prior=state(db,'daily_storage');day=str(now.astimezone(IST).date())
        if prior.get('day')!=day:
            save_state(db,'daily_storage',{'day':day,'bytes':stored},now);prior={'bytes':stored}
        value={**pg,'at':now.isoformat(),'payload_bytes':stored,'net_growth_today_bytes':stored-prior.get('bytes',stored),
               'expirable_categories':categories,'protection_records':holds,
               'category_inventory_at':current.get('category_inventory_at') if live_window else now.isoformat()}
        save_state(db,'storage',value,now)


def run(stop, *,factory=None):
    factory=factory or session_factory();owner=uuid4().hex;last_policy=last_storage=last_candles=0
    protection.install()
    while not stop.is_set():
        try:
            if time.monotonic()-last_policy>30:
                policy.refresh(factory);last_policy=time.monotonic()
            delay=step(owner,factory=factory)
            if time.monotonic()-last_candles>600:
                # Minute buffers expire after rollup; all other intraday after 35 days.
                from app.services.candle_retention import prune_step
                last_candles=time.monotonic()
                try:prune_step(factory)
                except Exception as exc:LOG.warning('Candle retention deferred (%s)',type(exc).__name__)
            if time.monotonic()-last_storage>900:
                storage_inventory(factory=factory,owner=owner);last_storage=time.monotonic()
        except Exception as exc:
            LOG.warning('Archive maintenance deferred (%s)',type(exc).__name__)
            try:
                with factory() as db,db.begin():
                    save_state(db,'heartbeat',{'at':now_utc().isoformat(),'state':'retrying','error':type(exc).__name__},now_utc())
                    row=db.scalar(select(Job).where(Job.state.in_(('queued','running'))).order_by(Job.created_at).limit(1))
                    if row:
                        row.message=f'Maintenance deferred ({type(exc).__name__}); no unverified deletion. Inspect service logs; automatic retry is pending.'
            except Exception:pass
            delay=30
        stop.wait(delay)
