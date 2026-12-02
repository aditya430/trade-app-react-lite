"""Resumable PostgreSQL-only futures accounting review, independent of live feeds.

Only quote-validated simple closed contracts are corrected automatically. Missing
evidence, candle estimates, complex rolls and open trades remain visible for review.
Original records and each decision are committed atomically with any correction.
"""
from copy import deepcopy
from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
from concurrent.futures import ThreadPoolExecutor
import csv
import io
import json
import threading
import uuid

from sqlalchemy import inspect, select, text
from app.db import CoordinationSessionLocal
from app.db import SessionLocal
from app import models as m
from . import index_option_accounting as q
from .runtime_state import _json_safe

CONTROL = 'futures_revaluation_control_v1'
PREFIX = 'futures_revaluation:'
POOL = ThreadPoolExecutor(max_workers=1, thread_name_prefix='futures-review')
GUARD = threading.Lock()
PENDING = set()
STATES = {'tightBaseBreakout':'leader_daily_paper_v1:tightBaseBreakout','leaderPullback21':'leader_daily_paper_v1:leaderPullback21','dailyTrendFutures':'daily_trend_paper_v1', 'weeklyMomentum12m':'weekly_momentum_12m_paper_v1',
          'srRejection':'sr_rejection_paper_v1', 'panchak':'panchak_nifty_futures_paper_v1'}
TABLES = {'index':m.IndexPnfTrade, 'monthly':m.FnoMomentumPositionLeg, 'monthly_legacy':m.FnoMomentumTrade,
          'ibrScanner':m.InsideBarRsiRvolTrade,
          'fnoLeadership':m.PnfShortlistTradeStint, 'breakoutScanner':m.PnfBreakoutStint}


def clock(): return datetime.now(timezone.utc)
def digest(value): return sha256(json.dumps(_json_safe(value),sort_keys=True,separators=(',',':')).encode()).hexdigest()
def pk(model): return inspect(model).primary_key[0].key
def plain(row): return _json_safe({c.name:getattr(row,c.name) for c in row.__table__.columns})
def result_key(run, task): return PREFIX+run+':'+digest(task)[:36]


def flatten(raw):
    value={**(raw.get('entry_snapshot') or {}), **(raw.get('details') or {}), **(raw.get('payload') or {})}
    value.update({k:v for k,v in raw.items() if v is not None and k not in {'entry_snapshot','exit_snapshot','details','payload'}})
    value.update(raw.get('exit_snapshot') or {})
    return value


def enumerate_tasks(db,scanner=None,closed_only=False):
    tables=set(inspect(db.connection()).get_table_names()); tasks=[]; monthly_keys=set()
    for adapter,model in TABLES.items():
        candidates={'index003','futuresIndexPnf'} if adapter=='index' else {'futuresMomentum'} if adapter.startswith('monthly') else {adapter}
        if scanner and scanner not in candidates:continue
        if model.__tablename__ not in tables:continue
        query=db.query(model)
        if closed_only:query=query.filter(model.status.in_(['Closed','closed'])) if hasattr(model,'status') else query.filter(model.active.is_(False))
        if adapter=='index' and scanner:query=query.filter(model.source=='pnf_structural_no_target') if scanner=='futuresIndexPnf' else query.filter(model.source!='pnf_structural_no_target')
        for row in query.yield_per(500):
            raw=plain(row); item=flatten(raw)
            if item.get('origin') in {'research','backtest'}:continue
            if adapter=='fnoLeadership' and item.get('source')!='leadership_trend':continue
            status=str(item.get('status') or ('Open' if item.get('active') else 'Closed')).lower()
            if status not in {'open','closed','t1_hit'}:continue
            if adapter=='monthly':monthly_keys.add(str(raw['position_key']))
            if adapter=='monthly_legacy' and str((raw.get('details') or {}).get('position_id')) in monthly_keys:continue
            row_scanner='futuresIndexPnf' if adapter=='index' and item.get('source')=='pnf_structural_no_target' else 'index003' if adapter=='index' else 'futuresMomentum' if adapter.startswith('monthly') else adapter
            tasks.append({'adapter':adapter,'id':str(getattr(row,pk(model))),'scanner':row_scanner})
    for state_scanner,key in STATES.items():
        if scanner and scanner!=state_scanner:continue
        row=db.get(m.AppRuntimeState,key)
        for item in (row.payload if row else {}).get('closed_trades',[])+([] if closed_only else (row.payload if row else {}).get('open_positions',[])):
            if item.get('trade_id'):tasks.append({'adapter':'state','id':str(item['trade_id']),'scanner':state_scanner})
    return tasks


def read_task(db, task, *, lock=False):
    if task['adapter']=='state':
        key=STATES[task['scanner']]
        if lock and db.bind.dialect.name=='postgresql':db.execute(text('SELECT pg_advisory_xact_lock(hashtext(:key))'),{'key':key})
        query=select(m.AppRuntimeState).where(m.AppRuntimeState.key==key)
        record=db.scalar(query.with_for_update() if lock else query)
        state=deepcopy(record.payload) if record else {}
        item=next((p for p in state.get('closed_trades',[])+state.get('open_positions',[]) if str(p.get('trade_id'))==task['id']),None)
        raw=deepcopy(item) if item else None
        if raw:
            from .futures_manual_exit import current_key,correction_valid
            manual=db.get(m.AppRuntimeState,current_key(task))
            if manual and correction_valid(raw,manual.payload):raw['_manual_exit']=manual.payload
        return record,raw,state
    model=TABLES[task['adapter']]; identity=int(task['id']) if isinstance(model.__table__.c[pk(model)].type,(m.Integer,m.BigInteger)) else task['id']
    query=select(model).where(getattr(model,pk(model))==identity)
    record=db.scalar(query.with_for_update() if lock else query)
    raw=plain(record) if record else None
    if raw and task['adapter']=='index':
        from .pnf_index_stints import _stint_payload
        model=m.PnfIndexStructuralStint if raw.get('source')=='pnf_structural_no_target' else m.PnfIndexStint
        source=db.get(model,int(raw['stint_id'])) if inspect(db.connection()).has_table(model.__tablename__) else None
        if source:raw['_source_stint']=_stint_payload(source)
    if raw:
        from .futures_manual_exit import current_key,correction_valid
        manual=db.get(m.AppRuntimeState,current_key(task))
        if manual and correction_valid(raw,manual.payload):raw['_manual_exit']=manual.payload
    return record,raw,None


def archived_quote(db, key, at, side, quantity):
    from .market_archive.reader import payload_bytes
    events=db.scalars(select(m.MarketArchiveEvent).where(
        m.MarketArchiveEvent.kind=='quote',m.MarketArchiveEvent.instrument_key==key,
        m.MarketArchiveEvent.event_at>=at-timedelta(seconds=15),m.MarketArchiveEvent.event_at<=at,
        m.MarketArchiveEvent.observed_at<=at,m.MarketArchiveEvent.received_at<=at
    ).order_by(m.MarketArchiveEvent.event_at.desc()).limit(32)).all()
    for event in events:
        node=json.loads(payload_bytes(event.payload_sha,db)[0])
        if not isinstance(node,dict):continue
        node={**node,'instrument_token':key,'timestamp':node.get('timestamp') or event.event_at.isoformat()}
        if not node.get('depth') and node.get('bid') is not None:
            node['depth']={'buy':[{'price':node['bid'],'quantity':node.get('bid_size')}],
                           'sell':[{'price':node.get('ask'),'quantity':node.get('ask_size')}]}
        proof=q.evidence(key,node,side,quantity,event.observed_at)
        if proof and 0<=(at-q.stamp(proof['observed_at'])).total_seconds()<=15:
            return {**proof,'archive_event_id':event.event_id,'fill_at':at.isoformat()}
    return None


def candle_estimate(db, key, at):
    from .market_archive.reader import payload_bytes
    event=db.scalar(select(m.MarketArchiveEvent).where(
        m.MarketArchiveEvent.kind=='candle',m.MarketArchiveEvent.instrument_key==key,
        # 5-minute bars: the latest bar completed by `at` starts 5-10 minutes before it.
        m.MarketArchiveEvent.interval=='5minute',m.MarketArchiveEvent.complete.is_(True),
        m.MarketArchiveEvent.event_at>=at-timedelta(minutes=10),
        m.MarketArchiveEvent.event_at<=at-timedelta(minutes=5)
    ).order_by(m.MarketArchiveEvent.event_at.desc(),m.MarketArchiveEvent.observed_at.desc()).limit(1))
    if not event:
        # The live feed archives 1-minute bars; completed 5-minute bars live in the
        # queryable read model (native provider bars or rollups, kept 35 days).
        bar=db.scalar(select(m.QueryableCandle).where(m.QueryableCandle.instrument_key==key,
            m.QueryableCandle.interval.in_(('5minute','5minute_complete')),
            m.QueryableCandle.bar_time>=at-timedelta(minutes=10),m.QueryableCandle.bar_time<=at-timedelta(minutes=5)
        ).order_by(m.QueryableCandle.bar_time.desc()).limit(1))
        price=q.number(bar.close) if bar is not None else None
        return {'price':price,'archive_event_id':bar.source_event_id,'basis':'Completed 5-minute-bar estimate; no execution/depth proof'} if price and price>0 else None
    row=json.loads(payload_bytes(event.payload_sha,db)[0])
    price=q.number(row[4]) if isinstance(row,list) and len(row)>4 else None
    return {'price':price,'archive_event_id':event.event_id,'basis':'Completed 5-minute-bar estimate; no execution/depth proof'} if price and price>0 else None


def evaluate(raw, task, db, *, estimates=False):
    item=flatten(raw); index=task['adapter']=='index'
    entry=item.get('futures_entry_price') if index or task['adapter'].startswith('monthly') else item.get('entry_price')
    old_exit=item.get('futures_exit_price') if index or task['adapter'].startswith('monthly') else item.get('exit_price')
    start=item.get('entry_at') or item.get('joined_at'); end=item.get('exit_at') or item.get('exited_at')
    status=str(item.get('status') or ('Open' if item.get('active') else 'Closed')).lower()
    key=item.get('futures_instrument_key') or item.get('instrument_key')
    side=str(item.get('side') or item.get('entry_type') or ('short' if item.get('entry_trigger')=='breakdown' else 'long')).lower()
    direction=-1 if side in {'short','sell'} else 1
    own_lot=item.get('futures_lot_size') if index else item.get('lot_size')
    quantity=q.number(item.get('quantity')) if not index else None
    quantity=quantity or (q.number(own_lot) or 0)*(q.number(item.get('lots')) or 0)
    out={**task,'symbol':item.get('symbol') or item.get('symbol_name'),'contract':item.get('futures_contract') or item.get('contract'),
         'instrument_key':key,'entry_at':start,'exit_at':end,'old_exit_price':q.number(old_exit),
         'old_pnl_inr':next((q.number(item[k]) for k in ('futures_pnl_inr','net_pnl','net_pnl_inr','pnl_inr') if q.number(item.get(k)) is not None),None),
         'reliability':'unreliable','applied':False,'new_exit_price':None,'new_pnl_inr':None,'reason':'','basis':None}
    def fail(reason):out['reason']=reason;return out
    out['display_id']=str(item.get('stint_id') if index else item.get('trade_id') or item.get('position_id') or task['id'])
    if raw.get('_manual_exit'):
        return {**raw['_manual_exit'],'reliability':'manual_corrected','applied':False,'reason':'Manual correction retained; automatic re-evaluation does not overwrite it.'}
    if status not in {'closed'}:
        out['reliability']='open_position'
        return fail('Open position retained; no historical exit to reprice.')
    if index and raw.get('_source_stint'):
        from .index_futures_accounting import audit,ledger
        verified=audit(raw['_source_stint'],raw)
        if verified['realized_verified']:
            out.update(reliability='quote_validated',new_exit_price=verified['exit_price'],new_pnl_inr=verified['net_pnl_inr'],
                       new_costs_inr=verified['costs_inr'],basis='Stored execution quotes',
                       verified_entry_price=verified['entry_price'],verified_lot_size=verified['lot_size'],
                       entry_at=verified['entry_at'],exit_at=verified['exit_at'],
                       reason='Complete frozen-contract execution evidence; net P&L independently recalculated.')
            return out
    at,entered=q.stamp(end),q.stamp(start)
    if not at or not entered:return fail('Exact entry/exit time and timezone unavailable; a date alone cannot prove a fill.')
    if at<entered or not q.regular_session(entered) or not q.regular_session(at):return fail('Invalid chronology or outside-session timestamp; no timestamp was guessed.')
    if not key or not quantity or quantity<=0 or int(quantity)!=quantity:return fail('Exact futures contract or recorded quantity missing; no substitute contract selected.')
    expiry=q.expiry_date(item.get('futures_expiry') or item.get('expiry'))
    if not expiry or at.astimezone(q.IST).date()>expiry:return fail('Contract expiry missing or exit falls after expiry.')
    if int(item.get('t1_closed_lots') or 0) or int(item.get('rollover_count') or item.get('roll_count') or 0) or item.get('realized_gross'):
        return fail('Partial/rollover ledger requires complete leg-by-leg execution evidence; no single-price replacement applied.')
    exit_proof=archived_quote(db,key,at,'sell' if direction==1 else 'buy',quantity)
    if not exit_proof:
        estimate=candle_estimate(db,key,at) if estimates else None
        if estimate:out.update(new_exit_price=estimate['price'],basis=estimate['basis'],evidence=estimate)
        return fail('Historical executable BBO/depth unavailable. '+('Candle estimate retained separately; original fill unchanged.' if estimate else 'No current quote or stale mark used.'))
    out.update(new_exit_price=exit_proof['price'],basis='Archived executable quote',exit_evidence=exit_proof)
    ep=q.number(entry)
    entry_proof=archived_quote(db,key,entered,'buy' if direction==1 else 'sell',quantity)
    if not ep or not entry_proof or abs(entry_proof['price']-ep)>.0001:
        return fail('Exit quote found, but recorded entry cannot be verified for this exact contract; correction not applied.')
    # Index mirrors did not historically freeze identity; require the old master.
    if index:
        from .market_archive import reader
        metadata=reader.instrument(key,entered.isoformat(),factory=lambda: SessionLocal())
        actual=(metadata.get('details') or {}).get('lot_size')
        if not actual or int(actual)!=int(own_lot or 0):return fail('Historical contract/lot-size evidence missing or conflicts with the mirror.')
    cost=next((q.number(item[k]) for k in ('cost','costs','costs_inr') if q.number(item.get(k)) is not None),None)
    if task['scanner'] in {'tightBaseBreakout','leaderPullback21','dailyTrendFutures','weeklyMomentum12m','panchak'}:
        try:
            if task['scanner'] in {'tightBaseBreakout','leaderPullback21'}:from .leader_daily.engine import costs as fee
            elif task['scanner']=='dailyTrendFutures':from .daily_trend.engine import trade_cost as fee
            elif task['scanner']=='weeklyMomentum12m':from .weekly_momentum.engine import trade_cost as fee
            else:from .panchak.engine import _fee as fee
            cost=fee(item,exit_proof['price'])
        except (KeyError,TypeError,ValueError):return fail('Frozen cost parameters are incomplete; net P&L cannot be corrected safely.')
    if cost is None or cost<0:return fail('Recorded costs unavailable; no zero-cost result assumed.')
    net=round((exit_proof['price']-ep)*direction*quantity-cost,2)
    out.update(new_pnl_inr=net,new_costs_inr=cost,entry_evidence=entry_proof,
               verified_entry_price=ep,verified_lot_size=own_lot,
               reliability='quote_validated',reason='Entry, exact contract, quantity, exit and costs validated from stored evidence.')
    return out


def update_record(db, record, raw, state, task, result):
    """Persist a validated proposal or an explicit Admin correction under its row lock."""
    value=flatten(raw); price=result['new_exit_price'];net=result['new_pnl_inr'];cost=result['new_costs_inr']
    patch={'exit_price':price,'ltp':price,'last_price':price,'gross_pnl':round(net+cost,2),
           'net_pnl':net,'net_pnl_inr':net,'pnl_inr':net,'cost':cost,
           'revaluation':{k:v for k,v in result.items() if k not in {'original'}}}
    if isinstance(value.get('fills'),list):
        patch['fills']=[*value['fills'],{'kind':'accounting_correction','at':result['checked_at'],
            'prior_exit_price':result['old_exit_price'],'price':price,'run_id':result['run_id'],
            'basis':result['basis']}]
    if task['adapter']=='state':
        target=next(p for p in state['closed_trades'] if str(p['trade_id'])==task['id'])
        previous=q.number(target.get('net_pnl'))
        target.update(patch)
        if previous is not None and q.number(state.get('equity')) is not None:state['equity']=round(state['equity']+net-previous,2)
        record.payload=state
        model={'tightBaseBreakout':m.LeaderDailyTrade,'leaderPullback21':m.LeaderDailyTrade,'dailyTrendFutures':m.DailyTrendTrade,'weeklyMomentum12m':m.WeeklyMomentumTrade,'srRejection':m.SrRejectionTrade}.get(task['scanner'])
        mirror=db.get(model,task['id']) if model else None
        if mirror:
            if task['scanner'] in {'tightBaseBreakout','leaderPullback21'}:
                target={**target,'signal_at_entry':{**(mirror.payload or {}).get('signal_at_entry',{}),**target.get('signal_at_entry',{})}}
            mirror.payload=target
    elif task['adapter']=='index':
        record.futures_exit_price=price;record.futures_pnl_inr=net
        if result.get('entry_evidence'):
            from .index_futures_accounting import VERSION
            model=m.PnfIndexStructuralStint if value.get('source')=='pnf_structural_no_target' else m.PnfIndexStint
            source=db.get(model,int(value['stint_id']),with_for_update=True)
            if not source or source.active:raise ValueError('Source trade no longer closed')
            book={'version':VERSION,'instrument_key':result['instrument_key'],'contract':result['contract'],
                  'expiry':value['futures_expiry'],'lot_size':value['futures_lot_size'],
                  'round_trip_cost_inr':cost,'entry':{**result['entry_evidence'],'version':VERSION},
                  'evidence_basis':'historical_revaluation','run_id':result.get('run_id')}
            source.entry_snapshot={**(source.entry_snapshot or {}),'futures_execution':book}
            source.exit_snapshot={**(source.exit_snapshot or {}),'futures_execution':{
                'version':VERSION,'final':{**result['exit_evidence'],'version':VERSION},'evidence_basis':'historical_revaluation'}}
    elif task['adapter'].startswith('monthly'):
        if hasattr(record,'futures_exit_price'):record.futures_exit_price=price
        else:record.exit_price=price
        record.details={**(record.details or {}),'futures_exit_price':price,'unhedged_pnl_inr':net,'revaluation':patch['revaluation']}
    else:
        record.exit_price=price
        if hasattr(record,'pnl_inr'):record.pnl_inr=net
        record.exit_snapshot={**(record.exit_snapshot or {}),**patch}


def start(actor, *, estimates=False,scanner=None,apply_verified=False):
    if scanner and scanner not in {'index003','futuresIndexPnf','futuresMomentum','ibrScanner','fnoLeadership','breakoutScanner',*STATES}:raise ValueError('Unsupported futures strategy')
    with SessionLocal.begin() as db:
        if db.bind.dialect.name=='postgresql':
            db.execute(text("SELECT pg_advisory_xact_lock(hashtext('futures-revaluation-start'))"))
        control=db.get(m.AppRuntimeState,CONTROL)
        existing=db.get(m.AppRuntimeState,PREFIX+(control.payload.get('run_id') or '')) if control else None
        if existing and existing.payload['status'] in {'queued','running'}:
            job=deepcopy(existing.payload)
        elif existing and existing.payload['status']=='failed' and existing.payload['estimates']==bool(estimates) and existing.payload.get('scanner')==scanner and existing.payload.get('apply_verified',False)==apply_verified:
            job={**existing.payload,'status':'queued','error':None,'resumed_by':actor,'resumed_at':clock().isoformat()}
            existing.payload=job
        else:
            run_id=uuid.uuid4().hex
            job={'run_id':run_id,'status':'queued','actor':actor,'created_at':clock().isoformat(),
                 'estimates':bool(estimates),'scanner':scanner,'apply_verified':apply_verified,'tasks':None,'total':0,'completed':0,'updated':0,'unreliable':0,'proposed':0}
            db.add(m.AppRuntimeState(key=PREFIX+run_id,payload=job))
            if control:control.payload={'run_id':run_id}
            else:db.add(m.AppRuntimeState(key=CONTROL,payload={'run_id':run_id}))
    kick(job['run_id'])
    return public_job(job)


def public_job(job):return {k:v for k,v in job.items() if k!='tasks'}


def kick(run_id):
    with GUARD:
        if run_id in PENDING:return
        PENDING.add(run_id)
    POOL.submit(work,run_id)


def work(run_id):
    lease=None
    try:
        lease=CoordinationSessionLocal()
        lease.connection(execution_options={'isolation_level':'AUTOCOMMIT'})
        if lease.bind.dialect.name=='postgresql' and not lease.scalar(text("SELECT pg_try_advisory_lock(hashtext('futures-revaluation-worker'))")):return
        with SessionLocal() as db:job=deepcopy(db.get(m.AppRuntimeState,PREFIX+run_id).payload)
        if job['tasks'] is None:
            with SessionLocal() as db:tasks=enumerate_tasks(db,scanner=job.get('scanner'),closed_only=True)
            with SessionLocal.begin() as db:
                row=db.get(m.AppRuntimeState,PREFIX+run_id,with_for_update=True)
                row.payload={**row.payload,'tasks':tasks,'total':len(tasks),'status':'running'}
                job=deepcopy(row.payload)
        for task in job['tasks']:
            key=result_key(run_id,task)
            with SessionLocal() as db:
                if db.get(m.AppRuntimeState,key):continue
                _,raw,_=read_task(db,task)
                fingerprint=digest(raw)
                try:result=evaluate(raw,task,db,estimates=job['estimates']) if raw else {**task,'reliability':'unreliable','reason':'Record no longer available','applied':False}
                except Exception as exc:result={**task,'reliability':'unreliable','reason':f'Evaluation unavailable ({type(exc).__name__}); original retained.','applied':False}
            with SessionLocal.begin() as db:
                if db.get(m.AppRuntimeState,key):continue
                record,current,state=read_task(db,task,lock=True)
                result.update(run_id=run_id,checked_at=clock().isoformat())
                if digest(current)!=fingerprint:result.update(reliability='unreliable',reason='Record changed during review; retry this trade.',applied=False)
                elif result['reliability']=='quote_validated':
                    if job.get('apply_verified',False):
                        result['applied']=True
                        update_record(db,record,current,state,task,result)
                    else:
                        result.update(proposed=True,reliability='quote_proposed',reason='Quote-based exit proposed. Review or edit it, then Apply to update the trade.')
                # Immutable per-run originals and decision, in the same commit as correction.
                result.update(original=raw)
                db.add(m.AppRuntimeState(key=key,payload=_json_safe(result)))
                flag_key='futures_review_flag:'+task['scanner']+':'+digest(task['id'])[:32]
                flag=db.get(m.AppRuntimeState,flag_key)
                summary={k:v for k,v in result.items() if k not in {'original','entry_evidence','exit_evidence'}}
                if flag:flag.payload=_json_safe(summary)
                else:db.add(m.AppRuntimeState(key=flag_key,payload=_json_safe(summary)))
                control=db.get(m.AppRuntimeState,CONTROL,with_for_update=True)
                if control:control.payload={**control.payload,'revision':result['checked_at']}
                run=db.get(m.AppRuntimeState,PREFIX+run_id,with_for_update=True)
                latest=deepcopy(run.payload);latest.update(status='running',completed=latest['completed']+1,
                    updated=latest['updated']+int(result.get('applied',False)),unreliable=latest['unreliable']+int(result['reliability']=='unreliable'),proposed=latest.get('proposed',0)+int(result.get('proposed',False)))
                run.payload=latest
        with SessionLocal.begin() as db:
            run=db.get(m.AppRuntimeState,PREFIX+run_id,with_for_update=True)
            run.payload={**run.payload,'status':'completed','finished_at':clock().isoformat()}
    except Exception as exc:
        with SessionLocal.begin() as db:
            row=db.get(m.AppRuntimeState,PREFIX+run_id)
            if row:row.payload={**row.payload,'status':'failed','error':f'{type(exc).__name__}: review interrupted; completed decisions retained. Retry resumes safely.'}
    finally:
        if lease:
            if lease.bind.dialect.name=='postgresql':lease.execute(text("SELECT pg_advisory_unlock(hashtext('futures-revaluation-worker'))"))
            lease.close()
        with GUARD:PENDING.discard(run_id)


def status(*, offset=0, limit=100):
    with SessionLocal() as db:
        control=db.get(m.AppRuntimeState,CONTROL)
        run=db.get(m.AppRuntimeState,PREFIX+control.payload['run_id']) if control and control.payload.get('run_id') else None
        if not run:return {'status':'not_started','rows':[]}
        job=deepcopy(run.payload)
        rows=[deepcopy(r.payload) for r in db.query(m.AppRuntimeState).filter(m.AppRuntimeState.key.like(PREFIX+job['run_id']+':%')).order_by(m.AppRuntimeState.key)]
        from .futures_manual_exit import current_key,reviewed_key,review_outcome
        keys=[key for row in rows for key in (current_key(row),reviewed_key(row))]
        saved={r.key:r.payload for r in db.query(m.AppRuntimeState).filter(m.AppRuntimeState.key.in_(keys))} if keys else {}
        resolved=[]
        for row in rows:
            manual=saved.get(current_key(row));stamp=saved.get(reviewed_key(row))
            if manual:
                _,raw,_=read_task(db,row) if manual.get('review_calculation') else (None,{'_manual_exit':manual},None)
                row=review_outcome(raw or {},row,row,stamp)
                row['manual_exit_correction']=manual
            elif stamp:
                _,raw,_=read_task(db,row)
                if raw:row=review_outcome(raw,row,row,stamp)
            resolved.append(row)
        job['unreliable']=sum(r.get('reliability')=='unreliable' for r in resolved)
        job['reviewed']=sum(r.get('review_status')=='reviewed' for r in resolved)
        job['proposed']=sum(bool(r.get('proposed')) and r.get('review_status')!='reviewed' for r in resolved)
        rows=resolved[offset:offset+limit]
    if job['status'] in {'queued','running'}:kick(job['run_id'])
    return {**public_job(job),'rows':[{k:v for k,v in r.items() if k not in {'original','entry_evidence','exit_evidence'}} for r in rows]}


def overlay(payload, scanner):
    """Attach latest decisions to position rows without changing strategy state filters."""
    if scanner not in {'index003','futuresIndexPnf','futuresMomentum','ibrScanner','breakoutScanner','fnoLeadership',*STATES}:return payload
    from .dashboard_revaluation_cache import decisions
    matches=decisions(scanner)
    if not matches:return payload
    result=deepcopy(payload)
    for field in ('holdings','open_positions','closed_trades','trade_history'):
        for row in result.get(field) or []:
            if not isinstance(row,dict):continue
            identity=str(row.get('trade_id') or row.get('position_id') or row.get('id') or '')
            decision=matches.get(identity)
            if decision:
                row['revaluation']=decision
                manual=bool(decision.get('manual'))
                if decision.get('applied') and (decision['reliability']=='quote_validated' or manual) and str(row.get('status')).lower()=='closed':
                    price,net=decision['new_exit_price'],decision['new_pnl_inr']
                    if scanner in {'index003','futuresIndexPnf'}:
                        row.update(futures_exit_price=price,
                            futures_entry_price=decision.get('verified_entry_price'),futures_entry_at=decision['entry_at'],
                            futures_exit_at=decision['exit_at'],futures_lot_size=decision.get('verified_lot_size'),
                            futures_pnl_verified=not manual,futures_entry_verified=not manual,
                            futures_manual_corrected=manual,futures_manual_exit_price=price if manual else None,
                            futures_accounting_status=decision['reliability'] if manual else 'verified',
                            futures_accounting_reason=decision['reason'] if manual else 'Quote-validated historical re-evaluation; originals retained.',
                            futures_costs_inr=decision.get('new_costs_inr'))
                        if net is not None:row.update(futures_net_pnl_inr=net,futures_pnl_inr=net,pnl_inr=net)
                    elif scanner=='futuresMomentum':
                        row.update(futures_exit_price=price)
                        if manual and net is not None:
                            from .futures_dashboard import _fno_closed_pnl
                            revised=_fno_closed_pnl({**row,'exit_price_basis':'manual_exit_correction'})
                            gross,hedged=revised.get('unhedged_pnl_inr'),revised.get('hedged_pnl_inr')
                            row.update(revised)
                            if gross is not None and hedged is not None:row['hedged_pnl_inr']=round(net+hedged-gross,2)
                        if net is not None:row.update(unhedged_pnl_inr=net)
                    else:
                        row.update(exit_price=price)
                        if net is not None:row.update(net_pnl=net,net_pnl_inr=net,pnl_inr=net)
    return result


def export_csv(scanner=None):
    out=io.StringIO();fields=['kind','run_id','correction_id','checked_at','actor','scanner','id','symbol','contract','instrument_key','entry_at','exit_at','old_exit_price','new_exit_price','old_pnl_inr','new_pnl_inr','reliability','applied','basis','note','reason']
    writer=csv.DictWriter(out,fieldnames=fields,extrasaction='ignore');writer.writeheader()
    with SessionLocal() as db:
        control=db.get(m.AppRuntimeState,CONTROL)
        if control and control.payload.get('run_id'):
            for row in db.query(m.AppRuntimeState).filter(m.AppRuntimeState.key.like(PREFIX+control.payload['run_id']+':%')).order_by(m.AppRuntimeState.key).yield_per(500):
                if not scanner or row.payload.get('scanner')==scanner:writer.writerow({**row.payload,'kind':'re-evaluation'})
        for row in db.query(m.AppRuntimeState).filter(m.AppRuntimeState.key.like('futures_exit_audit:%')).order_by(m.AppRuntimeState.updated_at).yield_per(500):
            if not scanner or row.payload.get('scanner')==scanner:writer.writerow({**row.payload,'kind':'manual correction'})
        for row in db.query(m.AppRuntimeState).filter(m.AppRuntimeState.key.like('futures_reviewed:%')).order_by(m.AppRuntimeState.updated_at).yield_per(500):
            if not scanner or row.payload.get('scanner')==scanner:writer.writerow({**row.payload,'kind':'review acknowledgement','checked_at':row.payload['reviewed_at'],'reliability':'reviewed','reason':'Recorded prices retained; no quote verification implied.'})
    return out.getvalue()
