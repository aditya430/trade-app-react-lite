"""Independent paper ledger. A single transaction owns every lifecycle transition."""
from __future__ import annotations
from app.services.paper_execution import paper_cycle
import copy, csv, io, json, logging, threading
from dataclasses import asdict, replace
from app.services.instrument_master import display_read
from datetime import date, datetime, timedelta
from .engine import SCANNER, VERSION, Settings, advance, evaluate, ident, _stamp, IST

STATE='gap_fibo_paper_v1'
VALIDATION='gap_fibo_validation_v1'
LOCK=threading.Lock()
LOG=logging.getLogger(__name__)
PAUSE_MESSAGE='Gap + Fibo is paused while shared market-data recovery is investigated. Candidate scans and automatic history downloads are off. Existing positions retain protective quote monitoring.'


def collection_paused():
    from app.services.scanner_parameter_settings import PARAMETER_STATE_KEY
    from app.services.runtime_state import get_runtime_state
    value=(get_runtime_state(PARAMETER_STATE_KEY,{}) or {}).get('values',{}).get(f'{SCANNER}.collection_paused',True)
    return value if isinstance(value,bool) else str(value).strip().lower() in {'1','true','yes','on'}


def settings():
    from app.services.scanner_parameter_settings import PARAMETER_STATE_KEY
    from app.services.runtime_state import get_runtime_state
    values=(get_runtime_state(PARAMETER_STATE_KEY,{}) or {}).get('values',{})
    return Settings(**{key:values.get(f'{SCANNER}.{key}',value) for key,value in asdict(Settings()).items()})


def publish_health():
    # A diagnostics/read-model failure must not be reported as a market-data
    # failure or disable a successfully persisted paper-cycle result.
    try:
        from app.services.admin_system_health import record_scanner_snapshot
        record_scanner_snapshot('gap-fibo',read_payload(),record_trade_events=False)
    except Exception:
        LOG.exception('Gap + Fibo health publication failed')


def fingerprint(config):
    from .five_minute_data import DATA_VERSION
    values=asdict(config);values.pop('enabled');values.pop('kill_switch')
    return ident(VERSION,DATA_VERSION,json.dumps(values,sort_keys=True))


def ensure_tables():
    from app.db import engine
    from app.models import Base, GapFiboSignal, GapFiboTrade, GapFiboFill
    Base.metadata.create_all(engine,tables=[GapFiboSignal.__table__,GapFiboTrade.__table__,GapFiboFill.__table__])


def persist(transform, *, charts=None):
    from sqlalchemy import select,text
    from app.db import SessionLocal
    from app.models import AppRuntimeState,GapFiboSignal,GapFiboTrade,GapFiboFill,TradeEvent
    with SessionLocal() as db, db.begin():
        if db.bind.dialect.name=='postgresql':db.execute(text('SELECT pg_advisory_xact_lock(hashtext(:key))'),{'key':STATE})
        record=db.execute(select(AppRuntimeState).where(AppRuntimeState.key==STATE).with_for_update()).scalar_one_or_none()
        previous=record.payload if record else {}
        updated=transform(copy.deepcopy(previous))
        old_positions={p['id']:p for p in previous.get('closed_trades',[])+previous.get('open_positions',[])}
        now=_stamp(updated.get('updated_at') or datetime.now(IST))
        positions=updated.get('closed_trades',[])+updated.get('open_positions',[])
        signals={r['signal_key']:r for r in updated.get('decisions',[]) if r.get('signal_key')}
        for p in positions:
            if old_positions.get(p['id'])!=p:signals.setdefault(p['signal_key'],p['signal_at_entry'])
        for key,value in signals.items():
            row=db.get(GapFiboSignal,key)
            # Consumed / terminal identities never become armed again in storage.
            terminal={'Buy','Expired','Invalidated'}
            if row and row.state in terminal and value['status']=='Armed':continue
            attrs=dict(symbol=value['symbol'],session_date=date.fromisoformat(value['signal_time'][:10]),instrument_key=value['instrument_key'],state=value['status'],observed_at=now,payload=value)
            if row:
                for k,v in attrs.items():setattr(row,k,v)
            else:db.add(GapFiboSignal(signal_id=key,**attrs))
        db.flush()
        # Flush closures before openings: the partial unique index enforces one open symbol.
        for p in positions:
            if old_positions.get(p['id'])==p:continue
            row=db.get(GapFiboTrade,p['id'])
            attrs=dict(signal_id=p['signal_key'],symbol=p['symbol'],session_date=date.fromisoformat(p['entry_at'][:10]),instrument_key=p['instrument_key'],status=p['status'],entry_at=_stamp(p['entry_at']),exit_at=_stamp(p['exit_at']) if p.get('exit_at') else None,payload=p)
            if row:
                for k,v in attrs.items():setattr(row,k,v)
            else:db.add(GapFiboTrade(trade_id=p['id'],**attrs))
            db.flush()
            for fill in p['fills']:
                if not db.get(GapFiboFill,fill['id']):db.add(GapFiboFill(fill_id=fill['id'],trade_id=p['id'],observed_at=_stamp(fill['time']),payload=fill))
        by_id={p['id']:p for p in positions}
        for event in updated.get('events',[]):
            key=ident(SCANNER,event['id'])
            if db.get(TradeEvent,key):continue
            p=by_id[event['trade_id']];opened=event['type']=='opened';partial=event['type']=='partial_closed';fill=event['fill']
            db.add(TradeEvent(event_key=key,scanner_id=SCANNER,trade_key=p['id'],symbol=p['symbol'],event_type='paper_opened' if opened else 'paper_partial_closed' if partial else 'paper_closed',previous_state='watchlist' if opened else 'open',current_state='open' if opened or partial else 'closed',event_time=_stamp(event['time']),observed_at=_stamp(event['time']),side=p['side'],price=fill['price'],entry_price=p['entry_price'],details={**p,'event_fill':fill,**({'exit_price':fill['price'],'exit_reason':fill['reason'],'net_pnl':fill['net_pnl']} if partial else {})}))
            updated.setdefault('notifications',{}).setdefault(event['id'],{'event':event,'symbol':p['symbol'],'contract':p['contract'],'side':p['side'],'stop':p['initial_stop'],'target_1':p['target_1'],'target_2':p['target_2'],'trade_net_pnl':p['net_pnl'],'status':'pending'})
        if charts:
            for symbol,value in charts.items():
                # Charts are separate rows: Home snapshots never download candle history.
                key=f'gap_fibo_chart:{symbol}:{now.date()}'
                chart=db.get(AppRuntimeState,key)
                safe=copy.deepcopy(value);session=now.date().isoformat()
                safe.pop('contracts',None);safe.pop('underlying_quote',None)
                for name in ('underlying_bars','futures_bars'):safe[name]=[b for b in safe.get(name,[]) if b['time'][:10]==session]
                for option in safe.get('options',{}).values():
                    option['bars']=[b for b in option.get('bars',[]) if b['time'][:10]==session];option.pop('quote',None)
                if chart:
                    if chart.payload!=safe:chart.payload=safe
                else:db.add(AppRuntimeState(key=key,payload=safe))
        if record:record.payload=updated
        else:db.add(AppRuntimeState(key=STATE,payload=updated))
    return updated


def read_payload():
    from .five_minute_data import DATA_VERSION
    from app.services.runtime_state import get_runtime_state
    state=get_runtime_state(STATE,{}) or {};config=settings();validation=get_runtime_state(VALIDATION,{}) or {}
    paused=collection_paused() or not config.enabled
    from .research import statistics
    columns={'id','signal_key','symbol','side','kind','status','contract','instrument_key','expiry','strike','entry_at','entry_time','exit_at','exit_time','entry_price','exit_price','ltp','daily_change_pct','change_pct','return_pct','lots','remaining_lots','lot_size','quantity','stop_price','target_1','target_2','gross_pnl','realized_pnl','unrealized_pnl','net_pnl','pnl_inr','exit_reason','version','config_fingerprint','signal_time'}
    closed=[{k:v for k,v in p.items() if k in columns} for p in state.get('closed_trades',[])]
    from .preparation import status as preparation_status
    preparation=preparation_status();history_ready=preparation.get('history_ready') and preparation.get('outside_live_window')
    live_status='unavailable' if state.get('last_error') else 'partial' if state.get('data_errors') else 'ok' if state.get('updated_at') else 'not_started'
    preparing=bool(not paused and preparation.get('outside_live_window') and preparation.get('state'))
    recovery=state.get('input_recovery')
    current_error=preparation.get('error') if preparing else None if recovery else state.get('last_error')
    status='paused' if paused else 'ok' if history_ready else 'preparing' if preparing else 'partial' if recovery else live_status
    message=(PAUSE_MESSAGE if paused else 'Completed history is prepared for the next session; live inputs and entry verification remain required after the open.' if history_ready else
        f"Automatic history preparation: {preparation.get('completed',0)}/{preparation.get('total',0)} downloads complete. Missing provider candles remain pending." if preparing else
        state.get('last_error') or 'Independent options paper ledger. Entry ask and exit bid; no broker/demo orders. Scores rank evidence, not success probability.')
    return {k:v for k,v in {**state,'preparation':preparation,'current_error':state.get('last_error') if paused else current_error,'input_recovery':None if paused else recovery,
        'live_data_model':{'version':DATA_VERSION,'candles':'completed 5-minute OHLC; shared minutes when complete, otherwise broker-native 5m','vwap':'5-minute HLC3 × volume','execution':'fresh exact-contract bid/ask and depth','history_limit_30m':450},
        'collection_paused':paused,'entry_readiness':'paused' if paused else state.get('entry_readiness'),
        'preparing_history':preparing,'live_evaluation_status':'paused' if paused else live_status,'analytics':statistics(state,state.get('equity_curve',[]),config.initial_capital),'status':status,'mode':'paper_only','settings':asdict(config),'validation':validation,
        'watchlist':state.get('watchlist',[]),'open_positions':state.get('open_positions',[]),'closed_trades':closed,
        'message':message}.items() if k not in {'notifications','consumed','armed','traded_sessions','decisions','equity_curve'}}


def read_state():
    from app.services.runtime_state import get_runtime_state
    return get_runtime_state(STATE,{}) or {}


def signal_detail(key):
    from app.db import SessionLocal
    from app.models import GapFiboSignal
    with SessionLocal() as db:
        row=db.get(GapFiboSignal,key)
        return row.payload if row else None


def trade_detail(key):
    from app.db import SessionLocal
    from app.models import GapFiboTrade
    with SessionLocal() as db:
        row=db.get(GapFiboTrade,key)
        return row.payload if row else None


def ledger_rows():
    from sqlalchemy import select
    from app.db import SessionLocal
    from app.models import GapFiboTrade
    with SessionLocal() as db:return [r.payload for r in db.scalars(select(GapFiboTrade).order_by(GapFiboTrade.entry_at)).all()]


def csv_text(rows):
    fields=list(dict.fromkeys(k for r in rows for k in r));out=io.StringIO();writer=csv.DictWriter(out,fieldnames=fields)
    writer.writeheader()
    for r in rows:writer.writerow({k:json.dumps(v,sort_keys=True) if isinstance(v,(dict,list)) else v for k,v in r.items()})
    return out.getvalue()


@display_read
def chart_data(symbol,session,signal_key=None):
    from app.services.runtime_state import get_runtime_state
    date.fromisoformat(session)
    if not symbol or len(symbol)>40 or not all(c.isalnum() or c in '-_&' for c in symbol):raise ValueError('Invalid symbol')
    value=get_runtime_state(f'gap_fibo_chart:{symbol}:{session}',{}) or {}
    row=signal_detail(signal_key) if signal_key else None
    if row and (row['symbol']!=symbol or row['signal_time'][:10]!=session):raise ValueError('Signal does not match this symbol/session')
    if not row:
        candidates=[r for r in read_state().get('watchlist',[])+ledger_rows() if r['symbol']==symbol and (r.get('signal_time') or '')[:10]==session]
        row=candidates[-1] if candidates else {}
    token=row.get('instrument_key');option=(value.get('options') or {}).get(token,{})
    trades=[p for p in ledger_rows() if p['symbol']==symbol and p['instrument_key']==token and p['entry_at'][:10]==session]
    from app.services.chart_history import chart_payload,page_info
    from app.services.chart_timeframes import candles_from_payload
    from app.services.option_buying_books.data import key_for
    end = datetime.now(IST).date(); start = end-timedelta(days=365)
    history_info=[]
    def display(key, fallback):
        if not key:return fallback
        payload = chart_payload(key, '5minute', start, end)
        history_info.append((payload or {}).get('_chart_history',{}))
        return candles_from_payload(payload['data']['candles']) if payload and payload['data']['candles'] else fallback
    underlying_key = value.get('underlying_key')
    if not underlying_key:
        try:underlying_key = key_for(symbol)
        except ValueError:pass  # Legacy stored charts may predate catalogue metadata.
    underlying = display(underlying_key, value.get('underlying_bars', []))
    premium = display(token, option.get('bars', []))
    from app.services.chart_instruments import current_future
    future_warning=None
    try:future=current_future(symbol,end)
    except ValueError as exc:future={};future_warning=str(exc)
    # Current display series is independent of frozen signal/execution evidence.
    saved_future=value.get('futures_contract') or {}
    fallback=value.get('futures_bars',[]) if future.get('instrument_key')==saved_future.get('instrument_key') else []
    futures = display(future.get('instrument_key'),fallback)
    message = None if underlying and premium else 'Stored chart history is unavailable for this exact instrument. Collection remains paused.'
    if premium and str(premium[-1]['time'])[:10] < end.isoformat():message = f"Exact option history reaches {str(premium[-1]['time'])[:10]}; collection remains paused. No substitute contract is drawn."
    if not futures:future_warning=future_warning or 'Current futures candles are not yet available; no cash substitute is drawn'
    message='; '.join(filter(None,[message,future_warning])) or None
    return {'symbol':symbol,'session':session,'chart_session':end.isoformat(),'history':page_info(history_info),'underlying':underlying,'futures':futures,'option':premium,
            'signal':row,'trades':trades,'kind':value.get('kind'),'contract':row.get('contract'),'futures_contract':future,
            'message':message}



def verify_live_inputs():
    from .data import load_inputs
    from .validation import correctness_replay
    from app.services.runtime_state import set_runtime_state
    now=datetime.now(IST);config=settings()
    if collection_paused() or not config.enabled:
        return {'ready':False,'status':'paused','message':PAUSE_MESSAGE,'checked_candidates':0,'complete_candidates':0,'diagnostics':[]}
    proof=correctness_replay()
    inputs,trading=load_inputs(read_state(),now,config);observed=datetime.now(IST)
    if collection_paused() or not settings().enabled:
        return {'ready':False,'status':'paused','message':PAUSE_MESSAGE,'checked_candidates':0,'complete_candidates':0,'diagnostics':[]}
    rows=[evaluate(symbol,s,observed,config) for symbol,s in inputs.items()]
    essentials={'previous_underlying','underlying_open','underlying_quote','contract','option_identity','previous_option','option_open','atr','liquidity'}
    complete=[r for r in rows if essentials.issubset(r['checks']) and all(r['checks'][k]['passed'] is True for k in essentials)]
    result={'verified_at':observed.isoformat(),'session':observed.date().isoformat(),'fingerprint':fingerprint(config),'correctness':proof,
            'ready':trading and proof['passed'] and bool(complete),'complete_candidates':len(complete),'checked_candidates':len(rows),
            'message':'Live exact-contract input checks passed. Automatic paper entries follow the strategy Enabled setting.' if trading and complete and proof['passed'] else 'Not ready: verify during market hours with complete previous/opening candles, fresh bid/ask depth and a qualifying gap candidate.',
            'diagnostics':[{'symbol':r['symbol'],'reasons':r['reasons']} for r in rows if r not in complete]}
    set_runtime_state(VALIDATION,result);return result


def deliver_alerts():
    """Claim durable outbox rows; Telegram's persistent stable-key cache adds delivery dedup."""
    from app.services.telegram import _send,TELEGRAM_CHANNEL_OPTION_BUYING
    from html import escape
    claimed=[];now=datetime.now(IST)
    def claim(state):
        for key,item in state.get('notifications',{}).items():
            if item['status']=='delivered' or item.get('attempt_at') and (now-_stamp(item['attempt_at'])).total_seconds()<90:continue
            item['attempt_at']=now.isoformat();claimed.append((key,copy.deepcopy(item)))
        return state
    persist(claim)
    for key,item in claimed:
        fill=item['event']['fill'];label={'opened':'New paper entry','partial_closed':'Partial paper exit','closed':'Paper exit'}[item['event']['type']]
        message=f"<b>Gap + Fibo · {label}</b>\n{escape(item['symbol'])} · {escape(str(item['contract']))}\n{fill['lots']} lot(s) at ₹{fill['price']:.2f}"
        if fill['kind']=='exit':
            net=item['trade_net_pnl'] if item['event']['type']=='closed' else fill['net_pnl']
            message+=f"\n{escape(fill['reason'].replace('_',' '))} · {'Trade' if item['event']['type']=='closed' else 'Fill'} net P&amp;L ₹{net:.2f}"
        else:message+=f"\nBuy {item['side']} · Stop ₹{item['stop']:.2f} · R2 ₹{item['target_1']:.2f} · R3 ₹{item['target_2']:.2f}"
        def callback(ok,event_key=key):
            def update(state):
                if event_key in state.get('notifications',{}):state['notifications'][event_key]['status']='delivered' if ok else 'pending'
                return state
            persist(update)
        _send(message,stable_key=f'gap-fibo:{key}',ttl=365*86400,channel=TELEGRAM_CHANNEL_OPTION_BUYING,delivery_callback=callback)


@paper_cycle('gapFiboOptions')
def run_cycle(now=None):
    from app.services.runtime_state import get_runtime_state
    from .data import load_inputs
    now=now or datetime.now(IST)
    if now.weekday()>=5 or not 555<=now.hour*60+now.minute<930 or not LOCK.acquire(False):return
    config=None
    try:
        config=settings();old=read_state()
        if collection_paused() or not config.enabled:
            from .data import held_only
            inputs=held_only(old,now) if old.get('open_positions') else {}
            observed=datetime.now(IST)
            def pause(state):
                watch=copy.deepcopy(state.get('watchlist',[]))
                if state.get('data_errors'):state['paused_data_errors']=copy.deepcopy(state['data_errors'])
                if state.get('last_error'):state['paused_last_error']=state['last_error']
                if state.get('input_recovery'):state['paused_input_recovery']=copy.deepcopy(state['input_recovery'])
                if state.get('open_positions'):state=advance(state,inputs,observed,replace(config,enabled=False))
                consumed=set(state.get('consumed',[]))
                for row in watch:
                    if row.get('status')=='Armed':
                        row.update(status='Expired',reasons=['Strategy paused; armed trigger cancelled'])
                        if row.get('signal_key'):
                            consumed.add(row['signal_key']);state.setdefault('decisions',[]).append(copy.deepcopy(row))
                state.update(watchlist=watch,armed={},consumed=sorted(consumed),checked_at=observed.isoformat(),
                    entry_readiness='paused',input_recovery=None,last_error=None,data_errors=[])
                return state
            persist(pause);deliver_alerts()
            validation=get_runtime_state(VALIDATION,{}) or {}
            if validation.get('ready'):
                from app.services.runtime_state import set_runtime_state
                set_runtime_state(VALIDATION,{**validation,'ready':False,'message':'Collection paused. Verify live inputs again after resuming.'})
            publish_health()
            return
        from app.services.stock_option_intra.research_data import retry_pending,rate_limit_state
        recovery=old.get('input_recovery')
        if retry_pending(recovery,now) and recovery.get('family','').startswith('history'):
            from .data import held_only
            fallback=held_only(old,now);observed=datetime.now(IST)
            def waiting(state):
                watch=state.get('watchlist',[])
                result=advance(state,fallback,observed,replace(config,enabled=False))
                result.update(watchlist=watch,checked_at=observed.isoformat(),input_recovery=recovery)
                return result
            persist(waiting);return
        inputs,trading=load_inputs(old,now,config);observed=datetime.now(IST)
        limits=[value for s in inputs.values() if s.get('error') and (value:=rate_limit_state(s['error'],observed))]
        recovery=max(limits,key=lambda r:r['retry_at']) if limits else None
        validation=get_runtime_state(VALIDATION,{}) or {}
        current=settings();paused_now=collection_paused() or not current.enabled
        ready=validation.get('ready') and validation.get('fingerprint')==fingerprint(config)==fingerprint(current)
        # A pause or parameter edit during a slow input read must take effect
        # before that in-flight evaluation can create another paper entry.
        effective=replace(config,enabled=bool(config.enabled and ready and not paused_now))
        def apply(state):
            result=advance(state,inputs,observed,effective,trading_day=trading)
            result.update(last_error=None,input_recovery=recovery,checked_at=observed.isoformat(),entry_readiness='paused' if paused_now else 'enabled' if effective.enabled else 'verification_required',
                data_errors=[{'symbol':symbol,**s['error']} for symbol,s in inputs.items() if s.get('error')])
            return result
        persist(apply,charts=inputs)
        from .research import record_observation
        record_observation(inputs,observed);deliver_alerts()
        publish_health()
    except Exception as exc:
        LOG.exception('Gap + Fibo market-data cycle failed')
        from app.services.stock_option_intra.research_data import live_failure,rate_limit_state
        reason=live_failure(exc,stage='Gap + Fibo input')
        observed=datetime.now(IST);fallback={}
        try:
            from .data import held_only
            fallback=held_only(read_state(),observed)
        except Exception:LOG.exception('Gap + Fibo held premium quotes unavailable')
        observed=datetime.now(IST)
        def fail(state):
            if fallback and config is not None:
                # The regular-session guard still applies; actual fresh bids
                # are required. Disable entries regardless of prior readiness.
                state=advance(state,fallback,observed,replace(config,enabled=False))
            else:
                for p in state.get('open_positions',[]):p['quote_stale']=True
            state.update(last_error=reason,input_recovery=rate_limit_state(exc,observed),checked_at=observed.isoformat())
            return state
        persist(fail)
    finally:LOCK.release()


def worker(stop):
    initialized=False
    while not stop.is_set():
        delay=15
        try:
            if not initialized:ensure_tables();initialized=True
            run_cycle()
            from .preparation import step
            delay=step()
        except Exception:LOG.exception('Gap + Fibo service unavailable; retrying next cycle')
        stop.wait(min(30,max(1,delay)))
