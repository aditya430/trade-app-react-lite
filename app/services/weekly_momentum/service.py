"""Independent futures paper ledger; no demo or broker order submission."""
from app.services.paper_execution import paper_cycle
import copy
import csv
import io
import json
import logging
import threading
from dataclasses import asdict
from datetime import datetime

from .engine import SCANNER, VERSION, IST, Settings, advance, stamp, validate

STATE = 'weekly_momentum_12m_paper_v1'
LOCK = threading.Lock()
LOG = logging.getLogger(__name__)


def settings():
    from app.services.runtime_state import get_runtime_state
    from app.services.scanner_parameter_settings import PARAMETER_STATE_KEY
    values = (get_runtime_state(PARAMETER_STATE_KEY, {}) or {}).get('values', {})
    return validate(Settings(**{k: values.get(f'{SCANNER}.{k}', v) for k, v in asdict(Settings()).items()}))


def ensure_tables():
    from app.db import engine
    from app.models import Base, WeeklyMomentumSetup, WeeklyMomentumTrade
    Base.metadata.create_all(engine, tables=[WeeklyMomentumSetup.__table__, WeeklyMomentumTrade.__table__])


def persist(transform):
    from sqlalchemy import select, text
    from app.db import SessionLocal
    from app.models import AppRuntimeState, WeeklyMomentumSetup, WeeklyMomentumTrade, TradeEvent
    with SessionLocal() as db, db.begin():
        if db.bind.dialect.name == 'postgresql':
            db.execute(text('SELECT pg_advisory_xact_lock(hashtext(:key))'), {'key': STATE})
        record = db.execute(select(AppRuntimeState).where(AppRuntimeState.key == STATE).with_for_update()).scalar_one_or_none()
        before = record.payload if record else {}
        result = transform(copy.deepcopy(before))
        from app.services.paper_execution import track_state
        track_state(result)
        now = stamp(result.get('updated_at') or datetime.now(IST))
        for key, value in result.get('setups', {}).items():
            if before.get('setups', {}).get(key) == value: continue
            row = db.get(WeeklyMomentumSetup, key)
            attrs = dict(symbol=value['symbol'], signal_date=value['signal_date'],
                         status=value['status'], settings_version=value['settings_version'], observed_at=now, payload=value)
            if row:
                for k, v in attrs.items(): setattr(row, k, v)
            else: db.add(WeeklyMomentumSetup(setup_id=key, **attrs))
        db.flush()
        previous = {p['trade_id']: p for p in before.get('closed_trades', []) + before.get('open_positions', [])}
        positions = result.get('closed_trades', []) + result.get('open_positions', [])
        for p in positions:
            if previous.get(p['trade_id']) == p: continue
            row = db.get(WeeklyMomentumTrade, p['trade_id'])
            attrs = dict(setup_id=p['setup_id'], symbol=p['symbol'], status=p['status'], entry_at=stamp(p['entry_at']),
                         exit_at=stamp(p['exit_at']) if p.get('exit_at') else None, payload=p)
            if row:
                for k, v in attrs.items(): setattr(row, k, v)
            else: db.add(WeeklyMomentumTrade(trade_id=p['trade_id'], **attrs))
            db.flush()  # Release closed-symbol uniqueness before the next admission.
        by_id = {p['trade_id']: p for p in positions}
        for event in result.get('events', []):
            if db.get(TradeEvent, event['id']): continue
            p = by_id[event['trade_id']]; opened = event['type'] == 'opened'
            db.add(TradeEvent(event_key=event['id'], scanner_id=SCANNER, trade_key=p['trade_id'], symbol=p['symbol'],
                event_type='paper_opened' if opened else 'paper_closed', previous_state='watchlist' if opened else 'open',
                current_state='open' if opened else 'closed', event_time=stamp(event['time']), observed_at=now,
                side=p['side'], price=p['entry_price'] if opened else p['exit_price'], entry_price=p['entry_price'], details=p))
        result['events'] = []  # Events are durable in TradeEvent, not replayed on each refresh.
        if record: record.payload = result
        else: db.add(AppRuntimeState(key=STATE, payload=result))
    return result


def read_state():
    from app.db import SessionLocal
    from app.models import AppRuntimeState
    with SessionLocal() as db:
        row = db.get(AppRuntimeState, STATE)
        return copy.deepcopy(row.payload) if row else {}


def analytics(rows):
    values = [p['net_pnl'] for p in rows]; wins = [v for v in values if v > 0]; losses = [v for v in values if v < 0]
    return {'closed_trades': len(values), 'wins': len(wins), 'losses': len(losses), 'net_pnl': sum(values),
            'win_rate': len(wins)/len(values)*100 if values else None,
            'profit_factor': sum(wins)/-sum(losses) if losses else None,
            'average_trade': sum(values)/len(values) if values else None,
            'max_profit': max(wins) if wins else None, 'max_loss': min(losses) if losses else None}


def read_payload():
    from .research import metadata
    state=read_state();config=settings();setups=list(state.get('setups',{}).values())
    recent=sorted(setups,key=lambda r:(r['signal_date'],-r.get('rank',999)),reverse=True)
    watch=[r for r in recent if r['signal_date']==state.get('review_date')]
    closed=sorted(state.get('closed_trades',[]),key=lambda r:r['exit_at'],reverse=True)
    def thin(row):
        row={k:v for k,v in row.items() if k not in {'source_closes','source_review'}}
        if row.get('signal_at_entry'):row['signal_at_entry']=thin(row['signal_at_entry'])
        return row
    opened=[thin(p) for p in state.get('open_positions',[])]
    watch=[thin(p) for p in watch];closed=[thin(p) for p in closed]
    return {'scanner_id':SCANNER,'version':VERSION,'mode':'paper_only','settings':asdict(config),
        'status':'unavailable' if state.get('last_error') else 'partial' if state.get('data_errors') else 'ok' if state.get('updated_at') else 'not_started',
        'updated_at':state.get('updated_at'),'as_of':state.get('updated_at'),'checked_at':state.get('checked_at'),
        'review_date':state.get('review_date'),'execution_date':state.get('execution_date'),
        'market_gate':state.get('market_gate',{}),'watchlist':watch,'recent_decisions':[thin(p) for p in recent[:100]],
        'rows':opened+watch,'audit_rows':[thin(p) for p in state.get('evaluations',{}).values()],
        'open_positions':opened,'holdings':opened,
        'closed_trades':closed,'analytics':analytics(closed),'equity':state.get('equity',config.initial_capital),
        'initial_capital':config.initial_capital,'research':metadata(),
        'health':{'checked_at':state.get('checked_at'),'error':state.get('last_error'),'symbols_checked':state.get('symbols_checked',0),'data_errors':state.get('data_errors',[]),'history_status':state.get('history_status',{})},
        'message':'Weekly 252-session return ranking; actual one-lot futures paper fills. No broker/demo orders. Research is separate from the live paper ledger.'}


def detail(key):
    from app.db import SessionLocal
    from app.models import WeeklyMomentumSetup, WeeklyMomentumTrade
    with SessionLocal() as db:
        row = db.get(WeeklyMomentumTrade, key) or db.get(WeeklyMomentumSetup, key)
        return row.payload if row else None


def ledger_rows():
    from sqlalchemy import select
    from app.db import SessionLocal
    from app.models import WeeklyMomentumTrade
    with SessionLocal() as db: return [r.payload for r in db.scalars(select(WeeklyMomentumTrade).order_by(WeeklyMomentumTrade.entry_at))]


def csv_text(rows):
    fields = list(dict.fromkeys(k for r in rows for k in r)) or ['symbol', 'side', 'entry_at', 'entry_price', 'exit_at', 'exit_price', 'net_pnl']
    out = io.StringIO(); writer = csv.DictWriter(out, fieldnames=fields); writer.writeheader()
    for row in rows: writer.writerow({k: json.dumps(v, sort_keys=True) if isinstance(v, (dict, list)) else v for k, v in row.items()})
    return out.getvalue()


@paper_cycle('weeklyMomentum12m')
def run_cycle():
    from .data import load_inputs
    now=datetime.now(IST)
    if now.weekday()>=5 or not 540<=now.hour*60+now.minute<930 or not LOCK.acquire(False):return
    try:
        c=settings();inputs,review,trading,holidays=load_inputs(read_state(),now,c)
        observed=datetime.now(IST)
        def apply(state):
            result=advance(state,inputs,review,observed,c,trading_day=trading,holidays=holidays)
            result.update(checked_at=observed.isoformat(),last_error=None,symbols_checked=len(review.get('evaluations',[])),data_errors=review.get('data_errors',[]),history_status=review.get('history_status',{}))
            return result
        persist(apply)
        try:
            from app.services.admin_system_health import record_scanner_snapshot
            record_scanner_snapshot(SCANNER,read_payload(),record_trade_events=False)
        except Exception:LOG.exception('Weekly Momentum health publication failed')
    except Exception as exc:
        LOG.exception('Weekly Momentum input cycle failed')
        from app.services.daily_trend.data import input_error
        reason=input_error(exc)
        def fail(state):
            for p in state.get('open_positions',[]):p['price_stale']=True
            state.update(last_error=reason,checked_at=datetime.now(IST).isoformat())
            return state
        persist(fail)
    finally:LOCK.release()


def worker(stop):
    initialized = False
    while not stop.is_set():
        try:
            if not initialized: ensure_tables(); initialized = True
            run_cycle()
        except Exception: LOG.exception('Weekly Momentum 12M service unavailable; retrying')
        stop.wait(30)
