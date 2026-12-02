"""Durable, independently funded paper books; snapshot reads never fetch history."""
from app.services.paper_execution import paper_cycle
import copy
import logging
import threading
from dataclasses import asdict
from datetime import datetime

from .engine import BOOKS, VERSION, IST, Settings, advance, defaults, stamp, validate
from app.services.daily_trend.service import analytics, csv_text
from .price_action_data import single_input_owner

LOG=logging.getLogger(__name__)


def state_key(key):
    if key not in BOOKS:raise ValueError('Unknown book')
    return 'single_option_book_v1:'+key


def settings(key):
    from app.services.runtime_state import get_runtime_state
    from app.services.scanner_parameter_settings import PARAMETER_STATE_KEY
    values=(get_runtime_state(PARAMETER_STATE_KEY,{}) or {}).get('values',{})
    scanner=BOOKS[key][0];prefix=key+'.' if scanner=='positionalOptionBuying' else ''
    return validate(Settings(**{k:values.get(f'{scanner}.{prefix}{k}',v) for k,v in asdict(defaults(key)).items()}))


def ensure_tables():
    from app.db import engine
    from app.models import Base, OptionBuyingSignal, OptionBuyingTrade
    Base.metadata.create_all(engine,tables=[OptionBuyingSignal.__table__,OptionBuyingTrade.__table__])


def read_state(key):
    from app.db import SessionLocal
    from app.models import AppRuntimeState
    with SessionLocal() as db:
        row=db.get(AppRuntimeState,state_key(key))
        return copy.deepcopy(row.payload) if row else {}


def persist(key,transform):
    from sqlalchemy import select,text
    from app.db import SessionLocal
    from app.models import AppRuntimeState, OptionBuyingSignal, OptionBuyingTrade, TradeEvent
    skey=state_key(key)
    with SessionLocal() as db,db.begin():
        if db.bind.dialect.name=='postgresql':db.execute(text('SELECT pg_advisory_xact_lock(hashtext(:key))'),{'key':skey})
        record=db.execute(select(AppRuntimeState).where(AppRuntimeState.key==skey).with_for_update()).scalar_one_or_none()
        before=record.payload if record else {};result=transform(copy.deepcopy(before));now=datetime.now(IST)
        from app.services.paper_execution import track_state
        track_state(result,now)
        for identity,value in result.get('setups',{}).items():
            if before.get('setups',{}).get(identity)==value:continue
            row=db.get(OptionBuyingSignal,identity)
            evidence=copy.deepcopy(value)
            for field in ('source_candles','source_daily_context'):
                if row and field not in evidence and field in row.payload:
                    evidence[field]=copy.deepcopy(row.payload[field])
            attrs=dict(book=key,scanner_id=BOOKS[key][0],symbol=value['symbol'],status=value['status'],
                signal_at=stamp(value['signal_time']),settings_version=value['settings_version'],observed_at=now,payload=evidence)
            if row:
                for k,v in attrs.items():setattr(row,k,v)
            else:db.add(OptionBuyingSignal(setup_id=identity,**attrs))
        db.flush()
        prior={p['trade_id']:p for p in before.get('closed_trades',[])+before.get('open_positions',[])}
        positions=result.get('closed_trades',[])+result.get('open_positions',[])
        for p in positions:
            if prior.get(p['trade_id'])==p:continue
            row=db.get(OptionBuyingTrade,p['trade_id'])
            evidence=copy.deepcopy(p)
            stored_signal=db.get(OptionBuyingSignal,p['setup_id'])
            for field in ('source_candles','source_daily_context'):
                if stored_signal and field in stored_signal.payload:
                    evidence['signal_at_entry'].setdefault(field,copy.deepcopy(stored_signal.payload[field]))
            attrs=dict(setup_id=p['setup_id'],book=key,scanner_id=BOOKS[key][0],symbol=p['symbol'],status=p['status'],
                entry_at=stamp(p['entry_at']),exit_at=stamp(p['exit_at']) if p.get('exit_at') else None,payload=evidence)
            if row:
                for k,v in attrs.items():setattr(row,k,v)
            else:db.add(OptionBuyingTrade(trade_id=p['trade_id'],**attrs))
            db.flush()
        by_id={p['trade_id']:p for p in positions}
        for event in result.get('events',[]):
            if db.get(TradeEvent,event['id']):continue
            p=by_id[event['trade_id']];opened=event['type']=='opened'
            db.add(TradeEvent(event_key=event['id'],scanner_id=BOOKS[key][0],trade_key=p['trade_id'],symbol=p['symbol'],
                event_type='paper_opened' if opened else 'paper_closed',previous_state='watchlist' if opened else 'open',
                current_state='open' if opened else 'closed',event_time=stamp(event['time']),observed_at=now,side=p['side'],
                price=p['entry_price'] if opened else p['exit_price'],entry_price=p['entry_price'],details=compact_evidence(p)))
        result['events']=[]
        result=compact_evidence(result)
        if record:record.payload=result
        else:db.add(AppRuntimeState(key=skey,payload=result))
    return result


def compact_evidence(value):
    """Full candles live in dedicated ledger tables, never the hot state blob."""
    if isinstance(value,dict):return {k:compact_evidence(v) for k,v in value.items() if k not in ('source_candles','source_daily_context')}
    if isinstance(value,list):return [compact_evidence(v) for v in value]
    return value


def payload(key):
    state=read_state(key);c=settings(key);closed=sorted(state.get('closed_trades',[]),key=lambda p:p['exit_at'],reverse=True)
    # Source candles are retained in the database, not repeated in Home payloads.
    def compact(row):
        return {k:v for k,v in row.items() if k not in ('source_candles','source_daily_context','baseline_signal','parameters')}
    decisions=[compact(r) for r in state.get('evaluations',{}).values()]
    version=state.get('version',VERSION)
    if key=='price_action':
        from .price_action import VERSION as PRICE_ACTION_VERSION
        version=state.get('version',PRICE_ACTION_VERSION)
        # Keep all actionable named setups; one pending row per symbol/profile
        # is enough to communicate missing history without a 1,700-row screen.
        pending={};actionable=[]
        for row in decisions:
            if row['status']=='Pending':pending.setdefault((row['symbol'],row.get('profile')),row)
            else:actionable.append(row)
        decisions=actionable+list(pending.values())
    if key=='nifty_supertrend':
        from .nifty_supertrend import VERSION as SUPERTREND_VERSION,SPOT_KEY
        version=state.get('version',SUPERTREND_VERSION)
        if not decisions:
            # Keep the known universe chartable before the first live cycle.
            # This is a display placeholder, never a historical signal or fill.
            decisions=[{'symbol':'NIFTY','book':key,'scanner_id':BOOKS[key][0],'cash_key':SPOT_KEY,
                'status':'Pending','checks':{},'version':version,'setup':'Supertrend + RSI + R1/S1 + Bollinger',
                'reasons':['Awaiting a completed five-minute live evaluation; stored candles remain available in the chart']}]
    recent=sorted((compact(r) for r in state.get('setups',{}).values()),key=lambda r:r['signal_time'],reverse=True)[:100]
    def compact_trade(p):
        result=copy.deepcopy(p)
        result['signal_at_entry']=compact(p.get('signal_at_entry',{}))
        return result
    opened=[compact_trade(p) for p in state.get('open_positions',[])]
    closed=[compact_trade(p) for p in closed]
    from app.services.runtime_state import get_runtime_state
    from app.services.gap_fibo.preparation import outside_live_window
    prep=get_runtime_state('single_option_history_preparation_v1:'+key,{}) or {}
    if prep:
        from app.services.cash_daily_history import completed_exchange_session
        reference=str(completed_exchange_session(datetime.now(IST),allow_network=False))
        prep={**prep,'current_reference_session':reference,'reference_current':prep.get('reference_session')==reference,
            'state':'waiting_session' if prep.get('state')=='prepared' and prep.get('reference_session')!=reference else prep.get('state')}
    preparing=bool(prep and outside_live_window(datetime.now(IST)))
    recovery=state.get('input_recovery')
    current_error=prep.get('error') if preparing else None if recovery else state.get('last_error')
    execution_issues=[{'symbol':p['symbol'],'reason':p['pending_exit_reason']} for p in opened if p.get('pending_exit_reason')]
    return {'scanner_id':BOOKS[key][0],'book':key,'label':BOOKS[key][1],'version':version,'mode':'paper_only',
        'settings':asdict(c),'updated_at':state.get('updated_at'),'as_of':state.get('updated_at'),
        'checked_at':state.get('checked_at'),'status':'preparing' if preparing else 'partial' if recovery else 'unavailable' if state.get('last_error') else 'partial' if state.get('data_errors') or execution_issues else 'ok' if state.get('updated_at') else 'not_started',
        'preparation':prep,'preparing_history':preparing,'input_recovery':state.get('input_recovery'),
        'watchlist':decisions,'open_positions':opened,'holdings':opened,'closed_trades':closed,'rows':opened+decisions,
        'recent_decisions':recent,'audit_rows':decisions,'analytics':analytics(closed),'initial_capital':c.initial_capital,
        'equity':state.get('equity',c.initial_capital),'health':{'error':current_error,'previous_error':state.get('last_error') if preparing or recovery else None,'checked_at':state.get('checked_at'),
        'symbols_checked':state.get('symbols_checked',0),'data_errors':[] if preparing else [*state.get('data_errors',[]),*execution_issues],
        'previous_data_errors':state.get('data_errors',[]) if preparing else []},
        'message':'Independent single-long-option paper book. Actual ask/bid fills; missing quotes block fills. Accumulated paper results only; no validated profitability claim.'}


def read_payload(scanner,book=None):
    allowed=[k for k,v in BOOKS.items() if v[0]==scanner]
    if not allowed or book is not None and book not in allowed:raise ValueError('Book does not belong to this strategy')
    if book:return payload(book)
    if len(allowed)==1:return payload(allowed[0])
    books={k:payload(k) for k in allowed};rows=list(books.values());closed=[p for r in rows for p in r['closed_trades']]
    return {'scanner_id':scanner,'books':books,'mode':'paper_only','open_positions':[p for r in rows for p in r['open_positions']],
        'initial_capital':sum(r['initial_capital'] for r in rows),'equity':sum(r['equity'] for r in rows),
        'closed_trades':closed,'watchlist':[p for r in rows for p in r['watchlist']],
        'rows':[p for r in rows for p in r['rows']],'analytics':analytics(closed),'status':'partial' if any(r['status']!='ok' for r in rows) else 'ok',
        'updated_at':min((r['updated_at'] for r in rows if r['updated_at']),default=None),
        'health':{'books':{k:r['health'] for k,r in books.items()}}}


def detail(scanner,identity):
    from app.db import SessionLocal
    from app.models import OptionBuyingSignal,OptionBuyingTrade
    with SessionLocal() as db:
        row=db.get(OptionBuyingTrade,identity) or db.get(OptionBuyingSignal,identity)
        return copy.deepcopy(row.payload) if row and row.scanner_id==scanner else None


def ledger_rows(scanner,book=None):
    allowed=[k for k,v in BOOKS.items() if v[0]==scanner]
    if not allowed or book is not None and book not in allowed:raise ValueError('Book does not belong to this strategy')
    from sqlalchemy import select
    from app.db import SessionLocal
    from app.models import OptionBuyingTrade
    query=select(OptionBuyingTrade).where(OptionBuyingTrade.scanner_id==scanner)
    if book:query=query.where(OptionBuyingTrade.book==book)
    with SessionLocal() as db:return [r.payload for r in db.scalars(query.order_by(OptionBuyingTrade.entry_at))]


@paper_cycle(lambda key: BOOKS[key][0])
@single_input_owner
def run_book(key):
    from .data import load_inputs,held_only
    now=datetime.now(IST);c=settings(key);state=read_state(key)
    if not c.enabled and not state.get('open_positions'):return
    from app.services.stock_option_intra.research_data import rate_limit_state,retry_pending
    recovery=state.get('input_recovery')
    # Positional inputs now read completed local history only. A persisted
    # download cooldown must not quarantine ready stocks or index signals.
    waiting=key not in {'index_swing','stock_swing'} and retry_pending(recovery,now) and recovery.get('family','').startswith('history')
    try:
        if waiting:
            inputs=held_only(state,now);trading=False;holidays=();error=state.get('last_error')
        else:
            inputs,trading,holidays=load_inputs(key,state,now,c);error=None
            limits=[value for snap in inputs.values() if (value:=rate_limit_state(snap.get('error_detail') or {},now))]
            recovery=max(limits,key=lambda r:r['retry_at']) if limits else None
    except Exception as exc:
        LOG.exception('Option buying input unavailable',extra={'operation':key})
        try:inputs=held_only(state,now)
        except Exception:inputs={}
        from app.services.stock_option_intra.research_data import live_failure
        trading=False;holidays=();error=live_failure(exc,stage=BOOKS[key][1]+' input')
        recovery=recovery if waiting else rate_limit_state(exc,now)
    observed=datetime.now(IST)
    def apply(before):
        result=advance(key,before,inputs,observed,c,trading_day=trading,holidays=holidays)
        if waiting:result['evaluations']=before.get('evaluations',{})
        result.update(checked_at=observed.isoformat(),last_error=error,input_recovery=recovery,symbols_checked=len(inputs),
            data_errors=[{'symbol':s,'reason':b['error']} for s,b in inputs.items() if b.get('error')])
        return result
    persist(key,apply)


def _book_worker(key,stop):
    while not stop.is_set():
        try:
            now=datetime.now(IST)
            if now.weekday()<5 and (555 if key in {'index_swing','stock_swing'} else 540)<=now.hour*60+now.minute<930:
                run_book(key)
                from app.services.admin_system_health import record_scanner_snapshot
                record_scanner_snapshot(BOOKS[key][0],read_payload(BOOKS[key][0]),record_trade_events=False)
            elif key in {'index_swing','stock_swing'} and settings(key).enabled:
                from app.services.runtime_state import get_runtime_state,set_runtime_state
                from app.services.stock_option_intra.research_data import retry_pending
                from .data import prepare_swing_history
                prep_key='single_option_history_preparation_v1:'+key
                previous=get_runtime_state(prep_key,{}) or {}
                waiting=retry_pending(previous,now)
                try:prepared=prepare_swing_history(key,now,allow_download=False,recovery=previous.get('rate_limit')) if waiting else prepare_swing_history(key,now)
                except Exception as exc:
                    from datetime import timedelta
                    from app.services.stock_option_intra.research_data import live_failure
                    prepared={**previous,'state':'retry_wait','checked_at':now.isoformat(),
                        'error':live_failure(exc,stage=BOOKS[key][1]+' history preparation'),
                        'retry_at':(now+timedelta(seconds=60)).isoformat()}
                if waiting and prepared.get('state')!='prepared' and (
                    not retry_pending(prepared,now) or stamp(previous['retry_at'])>stamp(prepared['retry_at'])):
                    # A cache-only progress check must not shorten a stored
                    # retry deadline, including older preparation records.
                    prepared={**prepared,'retry_at':previous['retry_at'],
                        'state':previous.get('state','retry_wait'),'rate_limit':previous.get('rate_limit')}
                set_runtime_state(prep_key,prepared)
        except Exception:LOG.exception('Option buying paper book cycle failed',extra={'operation':key})
        stop.wait(30)


def worker(stop):
    initialized=False
    while not stop.is_set():
        try:
            if not initialized:
                ensure_tables();initialized=True
                # A cold stock-universe/OI backfill must not delay index risk
                # monitoring or the other independently funded option books.
                threads=[threading.Thread(target=_book_worker,args=(key,stop),name='option-book-'+key,daemon=True) for key in BOOKS]
                for thread in threads:thread.start()
        except Exception:LOG.exception('Option buying books service unavailable; retrying')
        stop.wait(30)
    if initialized:
        for thread in threads:thread.join(timeout=2)
