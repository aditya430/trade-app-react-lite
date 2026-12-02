"""Transactional cash-fill summaries, delivered independently of market data."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
import logging
from pathlib import Path
import threading
import uuid

from sqlalchemy import and_, or_, select
from app.db import SessionLocal
from app.models import AppRuntimeState

OUTBOX='cash_trade_alert:'
RECEIPT='cash_trade_event:'
WAKE=threading.Event()
LOCK=threading.Lock()
THREAD=None
LOG=logging.getLogger(__name__)


def clock():return datetime.now(timezone.utc)
def digest(value):return sha256(json.dumps(value,sort_keys=True,default=str).encode()).hexdigest()


def scanner_for_root(root):
    from .pnf_cash_store import ROOT
    roots={ROOT:'cash',ROOT/'cash_v2':'cashv2',ROOT/'momentum_10':'momentum10',ROOT/'growth_momentum':'momentum15',ROOT/'vcp':'vcp'}
    return next((scanner for path,scanner in roots.items() if Path(root).resolve()==path.resolve()),None)


def positive(value):
    from math import isfinite
    try:return not isinstance(value,bool) and isfinite(float(value)) and float(value)>0
    except (ValueError,TypeError):return False


def trades(state):
    portfolio=state.get('portfolio') or {}
    rows=[{'symbol':symbol,**row} for symbol,row in (portfolio.get('holdings') or {}).items()]
    return rows+list(portfolio.get('closed_trades') or [])


def identity(row):
    return [row.get('symbol'),row.get('entry_signal_at') or row.get('entry_at') or row.get('entry_report')]


def filled(row,kind):
    return (row.get('origin') not in {'research','backtest'} and positive(row.get('entry_price'))
            and positive(row.get('quantity')) and bool(row.get('entry_at'))
            and (kind=='entry' or positive(row.get('exit_price')) and bool(row.get('exit_at'))))


def enqueue(db,root,before,after):
    scanner=scanner_for_root(root)
    # Importing a pre-existing ledger is not a new execution.
    if not scanner or before.get('legacy_import')!=after.get('legacy_import'):return
    old={digest(identity(row)):row for row in trades(before)}
    events=[]
    fields=('symbol','entry_at','entry_price','quantity','exit_at','exit_price','exit_reason','net_pnl','net_pnl_inr','pnl_inr','return_pct','realized_return_pct')
    for row in trades(after):
        prior=old.get(digest(identity(row)),{})
        for kind in ('entry','exit'):
            if not filled(row,kind) or filled(prior,kind):continue
            event_id=digest([scanner,str(Path(root).resolve()),identity(row),kind])
            key=RECEIPT+event_id
            if db.get(AppRuntimeState,key):continue
            events.append({'kind':kind,'event_id':event_id,'row':{k:deepcopy(row[k]) for k in fields if k in row}})
            db.add(AppRuntimeState(key=key,payload={'scanner':scanner,'kind':kind,'event_id':event_id}))
    # Bounded messages fit Telegram's message limit, even for a full rebalance.
    for start in range(0,len(events),6):
        batch=events[start:start+6];key=OUTBOX+digest([e['event_id'] for e in batch])
        if not db.get(AppRuntimeState,key):
            db.add(AppRuntimeState(key=key,payload={'scanner':scanner,'events':batch,'status':'pending','attempts':0,
                'created_at':clock().isoformat(),'next_attempt_at':clock().isoformat()}))
    return bool(events)


def finish(key,attempt,delivered):
    with SessionLocal.begin() as db:
        record=db.get(AppRuntimeState,key,with_for_update=True)
        if not record or record.payload.get('attempt')!=attempt:return
        value=record.payload
        record.payload={**value,'status':'sent' if delivered else 'pending',
            'delivered_at':clock().isoformat() if delivered else None,
            'next_attempt_at':(clock()+timedelta(seconds=min(300,30*value['attempts']))).isoformat()}


def dispatch_pending(limit=20):
    from .telegram import send_cash_trade_summary
    sent=0
    for _ in range(limit):
        now=clock();attempt=str(uuid.uuid4())
        with SessionLocal.begin() as db:
            payload=AppRuntimeState.payload
            query=select(AppRuntimeState).where(AppRuntimeState.key.like(OUTBOX+'%'),or_(
                and_(payload['status'].as_string()=='pending',payload['next_attempt_at'].as_string()<=now.isoformat()),
                and_(payload['status'].as_string()=='sending',payload['lease_until'].as_string()<=now.isoformat())
            )).order_by(AppRuntimeState.key).limit(1).with_for_update(skip_locked=True)
            record=db.scalar(query)
            if not record:break
            key=record.key;value=deepcopy(record.payload)
            record.payload={**value,'status':'sending','attempt':attempt,'attempts':value.get('attempts',0)+1,
                'lease_until':(now+timedelta(minutes=2)).isoformat()}
        callback=lambda ok,key=key,attempt=attempt:finish(key,attempt,ok)
        try:
            queued=send_cash_trade_summary(scanner=value['scanner'],events=value['events'],
                stable_key=key,delivery_callback=callback)
            if not queued:callback(False)
            sent+=int(bool(queued))
        except Exception:
            callback(False);LOG.exception('Cash Telegram summary will retry')
    return sent


def start_worker():
    global THREAD
    with LOCK:
        if THREAD and THREAD.is_alive():return
        def work():
            while True:
                WAKE.clear()
                try:dispatch_pending()
                except Exception:LOG.exception('Cash Telegram delivery worker will retry')
                WAKE.wait(15)
        THREAD=threading.Thread(target=work,daemon=True,name='cash-telegram-delivery')
        THREAD.start()
