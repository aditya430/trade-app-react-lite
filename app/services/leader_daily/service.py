"""Independent PostgreSQL paper ledgers sharing a single daily input worker."""
from app.db import CoordinationSessionLocal
from app.services.paper_execution import paper_cycle
from copy import deepcopy
from dataclasses import asdict
from datetime import datetime,timedelta
from pathlib import Path
import logging
import threading

from .engine import BOOKS,IST,VERSION,Settings,advance,validate,defaults
LOG=logging.getLogger(__name__);LOCK=threading.Lock()
def state_key(scanner):return 'leader_daily_paper_v1:'+scanner


def settings(scanner):
    if scanner not in BOOKS:raise ValueError('Unsupported leader strategy')
    from app.services.runtime_state import get_runtime_state
    from app.services.scanner_parameter_settings import PARAMETER_STATE_KEY
    values=(get_runtime_state(PARAMETER_STATE_KEY,{}) or {}).get('values',{})
    return validate(Settings(**{k:values.get(f'{scanner}.{k}',v) for k,v in asdict(defaults(scanner)).items()}))


def ensure_tables():
    from app.db import engine
    from app.models import Base,LeaderDailySetup,LeaderDailyTrade
    Base.metadata.create_all(engine,tables=[LeaderDailySetup.__table__,LeaderDailyTrade.__table__])


def read_state(scanner):
    from app.db import SessionLocal
    from app.models import AppRuntimeState
    with SessionLocal() as db:
        row=db.get(AppRuntimeState,state_key(scanner))
        return deepcopy(row.payload) if row else {}


def persist(scanner,transform):
    from sqlalchemy import select,text
    from app.db import SessionLocal
    from app.models import AppRuntimeState,LeaderDailySetup,LeaderDailyTrade,TradeEvent
    key=state_key(scanner)
    with SessionLocal() as db,db.begin():
        if db.bind.dialect.name=='postgresql':db.execute(text('SELECT pg_advisory_xact_lock(hashtext(:key))'),{'key':key})
        record=db.scalars(select(AppRuntimeState).where(AppRuntimeState.key==key).with_for_update()).one_or_none()
        before=record.payload if record else {};after=transform(deepcopy(before))
        now=datetime.fromisoformat(after['checked_at'])
        for sid,value in after.get('setups',{}).items():
            if before.get('setups',{}).get(sid)==value:continue
            row=db.get(LeaderDailySetup,sid)
            attrs=dict(scanner_id=scanner,symbol=value['symbol'],signal_date=value['signal_date'],status=value['status'],settings_version=value['settings_version'],observed_at=now,payload=value)
            if row:
                for k,v in attrs.items():setattr(row,k,v)
            else:db.add(LeaderDailySetup(setup_id=sid,**attrs))
        db.flush()
        old={p['trade_id']:p for p in before.get('closed_trades',[])+before.get('open_positions',[])}
        positions=after.get('closed_trades',[])+after.get('open_positions',[])
        for p in positions:
            if old.get(p['trade_id'])==p:continue
            row=db.get(LeaderDailyTrade,p['trade_id'])
            attrs=dict(scanner_id=scanner,setup_id=p['setup_id'],symbol=p['symbol'],status=p['status'],entry_at=datetime.fromisoformat(p['entry_at']),exit_at=datetime.fromisoformat(p['exit_at']) if p.get('exit_at') else None,payload=p)
            if row:
                for k,v in attrs.items():setattr(row,k,v)
            else:db.add(LeaderDailyTrade(trade_id=p['trade_id'],**attrs))
            db.flush()
        by_id={p['trade_id']:p for p in positions}
        for e in after.get('events',[]):
            if db.get(TradeEvent,e['id']):continue
            p=by_id[e['trade_id']];opened=e['type']=='opened'
            db.add(TradeEvent(event_key=e['id'],scanner_id=scanner,trade_key=p['trade_id'],symbol=p['symbol'],event_type='paper_opened' if opened else 'paper_closed',previous_state='watchlist' if opened else 'open',current_state='open' if opened else 'closed',event_time=datetime.fromisoformat(e['time']),observed_at=now,side='LONG',price=p['entry_price'] if opened else p['exit_price'],entry_price=p['entry_price'],details=p))
        after['events']=[]
        # Full evidence stays in the dedicated setup/trade tables. Keep screen
        # state compact so older source candles are not decoded on every read.
        for p in after.get('closed_trades',[]):
            if p.get('signal_at_entry'):p['signal_at_entry']={k:v for k,v in p['signal_at_entry'].items() if k!='source_candles'}
        cutoff=(now.date()-timedelta(days=60)).isoformat()
        after['setups']={sid:({k:v for k,v in value.items() if k!='source_candles'} if value['status'] not in {'Armed','Waiting data','Watching reclaim'} else value)
            for sid,value in after.get('setups',{}).items() if value['signal_date']>=cutoff or value['status'] in {'Armed','Waiting data','Watching reclaim'}}
        if record:record.payload=after
        else:db.add(AppRuntimeState(key=key,payload=after))
    return after


def thin(row):
    out={k:v for k,v in row.items() if k not in {'source_candles','entry_future_history'}}
    if out.get('signal_at_entry'):out['signal_at_entry']=thin(out['signal_at_entry'])
    return out


def rs_watchlist(watch, evaluations, session, minimum):
    """Display current verified RS only; leave saved setups and books untouched."""
    if not session:return {}
    result={}
    for symbol,row in watch.items():
        current=evaluations.get(symbol,{})
        source=current if current.get('signal_date')==session else row
        rating=source.get('rs_rating')
        verified=(source.get('checks') or {}).get('rs',{}).get('passed') is True
        as_of=source.get('rs_as_of') or ((source.get('selection_session') or source.get('signal_date')) if verified else None)
        if type(rating) in (int,float) and minimum<=rating<=99 and as_of==session:
            result[symbol]={**row,'rs_rating':rating,'rs_as_of':as_of}
    return result


def read_payload(scanner):
    from app.services.daily_trend.service import analytics
    from .rules import rules
    c=settings(scanner);state=read_state(scanner)
    decisions=[thin(r) for r in state.get('setups',{}).values()]
    decisions.sort(key=lambda r:(r['signal_date'],r.get('rs_rating') or 0,r['symbol']),reverse=True)
    latest=state.get('data_through')
    watch={r['symbol']:thin(r) for r in state.get('evaluations',{}).values() if r['signal_date']==latest}
    for r in decisions:
        if r['signal_date']==latest or r['status']=='Armed' or r.get('entry_mode')=='same_day_ema_reclaim' and r.get('selection_session')==latest:watch[r['symbol']]=r
    checked_count=len(watch)
    if scanner=='leaderPullback21':watch=rs_watchlist(watch,state.get('evaluations',{}),latest,c.rs_floor)
    opened=[thin(p) for p in state.get('open_positions',[])];closed=sorted((thin(p) for p in state.get('closed_trades',[])),key=lambda r:r['exit_at'],reverse=True)
    return {'scanner_id':scanner,'title':BOOKS[scanner][0],'version':VERSION,'mode':'paper_only',
        'status':'unavailable' if state.get('last_error') else 'partial' if state.get('data_errors') else 'ok' if latest else 'not_started',
        'settings':asdict(c),'updated_at':state.get('updated_at'),'checked_at':state.get('checked_at'),'data_through':latest,
        'market_gate':state.get('market_gate',{}),'rows':list(watch.values()),'watchlist':sorted(watch.values(),key=lambda r:(r['status']!='Armed',-(r.get('rs_rating') or 0),r['symbol'])),
        'holdings':opened,'open_positions':opened,'closed_trades':closed,'recent_decisions':decisions[:200],
        'initial_capital':c.initial_capital,'equity':state.get('equity',c.initial_capital),
        'marked_equity':state.get('equity',c.initial_capital)+sum(p.get('net_pnl',0) for p in opened),
        'analytics':analytics(closed),'rules':rules(scanner),
        'manual_actions':[a for a in state.get('manual_actions',{}).values() if a['status']=='pending'],
        'live_checked_at':state.get('live_checked_at'),
        'research':research_summary() if scanner=='leaderPullback21' else None,
        'health':{'error':state.get('last_error'),'data_errors':state.get('data_errors',[]),'preparation':state.get('preparation',{}),'symbols_checked':checked_count},
        'message':('EMA50 gate · two stock closes below EMA21 · new entries: candle-low closing SL, then +2R full-position cash ATR14 trail at 2.5×, never lowered. Existing trades retain their recorded stops. Confirmed closing exits fill at the next fresh executable futures bid.' if scanner=='leaderPullback21' else 'Completed daily signals; fresh final-minute ask entry in the next session, provisional live SMA50 market gate, and live bid exits. Daily candles set ATR/chandelier levels; they never fill trades. No broker or demo orders.')}


def detail(scanner,key):
    from app.db import SessionLocal
    from app.models import LeaderDailySetup,LeaderDailyTrade
    with SessionLocal() as db:
        row=db.get(LeaderDailyTrade,key) or db.get(LeaderDailySetup,key)
        if row:return deepcopy(row.payload) if row.scanner_id==scanner else None
    # Unqualified/current watchlist evaluations are intentionally not inserted
    # as trade setups. They still have valid identities and must open a chart.
    state=read_state(scanner)
    for candidate in state.get('evaluations',{}).values():
        if candidate.get('setup_id')==key and candidate.get('scanner_id')==scanner:
            return deepcopy(candidate)
    return None


def ledger(scanner):
    from app.db import SessionLocal
    from app.models import LeaderDailyTrade
    with SessionLocal() as db:return [r.payload for r in db.query(LeaderDailyTrade).filter(LeaderDailyTrade.scanner_id==scanner).order_by(LeaderDailyTrade.entry_at)]


def run_cycle(now=None):
    from .data import load_inputs
    from app.db import SessionLocal
    from sqlalchemy import text
    now=now or datetime.now(IST)
    if not LOCK.acquire(False):return
    lease=None;acquired=False
    try:
        lease=CoordinationSessionLocal()
        if lease.bind.dialect.name=='postgresql':
            acquired=bool(lease.scalar(text("SELECT pg_try_advisory_lock(hashtext('leader-daily-input-worker'))")))
            if not acquired:return
        ensure_pullback_settings()
        configs={s:settings(s) for s in BOOKS};states={s:read_state(s) for s in BOOKS}
        inputs,holidays,calendar_ok=load_inputs(states,now,configs)
        for scanner,c in configs.items():
            def apply(state):
                result=advance(state,inputs,now,scanner,c,holidays=holidays,calendar_ok=calendar_ok)
                result.update(data_errors=inputs.get('data_errors',[]),preparation=inputs.get('preparation',{}))
                return result
            persist(scanner,apply)
            try:
                from app.services.admin_system_health import record_scanner_snapshot
                record_scanner_snapshot(scanner,read_payload(scanner),record_trade_events=False)
            except Exception:LOG.exception('Leader strategy health publication failed')
    except Exception as exc:
        LOG.exception('Leader daily input cycle unavailable')
        from app.services.daily_trend.data import input_error
        reason=input_error(exc)
        for scanner in BOOKS:
            def fail(state):
                for p in state.get('open_positions',[]):p['price_stale']=True
                state.update(checked_at=now.isoformat(),last_error=reason);return state
            persist(scanner,fail)
    finally:
        try:
            if lease is not None:
                try:
                    if acquired:lease.execute(text("SELECT pg_advisory_unlock(hashtext('leader-daily-input-worker'))"))
                except Exception:LOG.exception('Leader input lease release failed')
                finally:lease.close()
        finally:LOCK.release()


def worker(stop):
    initialized=False
    while not stop.is_set():
        try:
            if not initialized:
                ensure_tables();initialized=True
                threading.Thread(target=live_worker,args=(stop,),name='ema21-live-fills',daemon=True).start()
            run_cycle()
        except Exception:LOG.exception('Daily leader strategy service unavailable; retrying')
        stop.wait(60)


RESEARCH_ROOT=Path(__file__).resolve().parents[2]/'data'/'research'/'leader_pullback_ema50_6'

def research_summary():
    import json,csv
    try:
        result=json.loads((RESEARCH_ROOT/'metadata.json').read_text())
        with (RESEARCH_ROOT/'annual.csv').open() as source:result['annual']=list(csv.DictReader(source))
        return result
    except (OSError,ValueError):return None


def ensure_pullback_settings():
    """One-time, transactionally audited application of the explicitly selected variant."""
    from sqlalchemy import select,text
    from app.db import SessionLocal
    from app.models import AppRuntimeState
    from app.services.scanner_parameter_settings import PARAMETER_STATE_KEY
    marker='leader_pullback_ema50_live_upgrade_v2';now=datetime.now(IST).isoformat()
    with SessionLocal() as db,db.begin():
        if db.bind.dialect.name=='postgresql':db.execute(text('SELECT pg_advisory_xact_lock(hashtext(:key))'),{'key':PARAMETER_STATE_KEY})
        if db.get(AppRuntimeState,marker):return
        row=db.scalars(select(AppRuntimeState).where(AppRuntimeState.key==PARAMETER_STATE_KEY).with_for_update()).one_or_none()
        payload=deepcopy(row.payload) if row else {};values=dict(payload.get('values',{}));history=list(payload.get('history',[]))
        chosen={'enabled':True,'kill_switch':False,'market_ema':50,'ema_exit_closes':2,'hard_stop_pct':6,'initial_capital':2500000,'max_positions':5}
        for key,value in chosen.items():
            name='leaderPullback21.'+key;old=values.get(name,getattr(Settings(),key))
            if old!=value:history.append({'change_id':marker+':'+key,'changed_at':now,'scanner':'leaderPullback21','key':key,'label':key,'old_value':old,'new_value':value,'actor':'requested strategy upgrade','reason':'EMA50 / two stock closes / 6% stop; existing trade parameters preserved'})
            values[name]=value
        payload.update(values=values,history=history[-100:],updated_at=now)
        if row:row.payload=payload
        else:db.add(AppRuntimeState(key=PARAMETER_STATE_KEY,payload=payload))
        db.add(AppRuntimeState(key=marker,payload={'at':now,'values':chosen}))


@paper_cycle(lambda now=None, scanner='leaderPullback21': scanner)
def run_live_cycle(now=None,scanner='leaderPullback21'):
    from .data import live_inputs
    from .live_engine import live
    supplied_now=now;now=now or datetime.now(IST)
    ensure_pullback_settings();c=settings(scanner);state=read_state(scanner)
    from .engine import entry_due
    from .engine import close_at
    from .reclaim import window
    due_today=entry_due(now.date());end_today=close_at(now.date()) if scanner=='leaderPullback21' and c.same_day_reclaim else due_today
    near_entry=due_today-timedelta(minutes=1 if c.same_day_reclaim else 2)<=now<end_today+timedelta(minutes=1)
    overdue=any(s['status'] in {'Armed','Watching reclaim'} and now>=window(s)[1] for s in state.get('setups',{}).values())
    if not state.get('open_positions') and not near_entry and not overdue:return False
    try:quotes,holidays,ok=live_inputs(state,now,scanner=scanner)
    except Exception:
        LOG.exception('EMA21 quote adapter unavailable; preserving fills and requesting attention')
        from .data import live_calendar
        holidays,ok=live_calendar(now);quotes={}
    observed=supplied_now or datetime.now(IST)
    persist(scanner,lambda current:live(current,quotes,observed,c,holidays=holidays,calendar_ok=ok))
    from .live_engine import session_open
    return ok and session_open(now,holidays)


def live_worker(stop):
    from app.db import SessionLocal
    from sqlalchemy import text
    while not stop.is_set():
        lease=CoordinationSessionLocal();owned=False
        try:
            owned=lease.bind.dialect.name!='postgresql' or bool(lease.scalar(text("SELECT pg_try_advisory_lock(hashtext('ema21-live-quote-owner'))")))
            if not owned:stop.wait(10);continue
            while not stop.is_set():
                try:active=any([run_live_cycle(scanner=scanner) for scanner in BOOKS])
                except Exception:
                    active=False;LOG.exception('EMA21 live paper quote cycle unavailable; no fill recorded')
                stop.wait(2 if active else 30)
        except Exception:
            LOG.exception('EMA21 quote worker lease unavailable');stop.wait(10)
        finally:
            if owned and lease.bind.dialect.name=='postgresql':
                try:lease.execute(text("SELECT pg_advisory_unlock(hashtext('ema21-live-quote-owner'))"))
                except Exception:LOG.exception('EMA21 quote worker lease release failed')
            lease.close()


def save_manual_fill(action_id,price,note,actor,request_id,*,index_price=None):
    from .data import live_calendar
    from .live_engine import manual_fill
    import uuid
    uuid.UUID(request_id)
    now=datetime.now(IST);holidays,ok=live_calendar(now)
    return persist('leaderPullback21',lambda state:manual_fill(state,action_id,price,note,now,settings('leaderPullback21'),actor,request_id,index_price=index_price,holidays=holidays,calendar_ok=ok))
