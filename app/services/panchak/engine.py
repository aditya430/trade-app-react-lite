"""One-lot NIFTY futures paper lifecycle. No broker/demo order methods."""
from copy import deepcopy
from dataclasses import asdict, dataclass
from datetime import datetime, time, timedelta
from hashlib import sha256
import math
from .calendar import IST, VERSION
from .signals import signal_from_bars
from app.services.sr_rejection.engine import stamp, fresh, book
from app.services.daily_trend.engine import costs

SCANNER='panchak'


@dataclass(frozen=True)
class Settings:
    enabled: bool=True
    kill_switch: bool=False
    initial_capital: float=2500000
    max_risk_pct: float=1
    estimated_margin_pct: float=30
    margin_budget_pct: float=90
    quote_max_age_seconds: int=30
    confirmation_max_age_seconds: int=90
    max_entry_drift_pct: float=.15
    spread_max_pct: float=.2
    entry_end_minute: int=915
    long_enabled: bool=True
    short_enabled: bool=True
    brokerage_per_lot: float=500
    stt_pct: float=.05
    exchange_pct: float=.00183
    sebi_pct: float=.0001
    stamp_pct: float=.002
    gst_pct: float=18


def validate(c):
    for k,v in asdict(c).items():
        if not isinstance(v,(bool,int,float)) or not math.isfinite(v) or v<0:raise ValueError(f'{k} must be a finite nonnegative value')
    for k in ('enabled','kill_switch','long_enabled','short_enabled'):
        if type(getattr(c,k)) is not bool:raise ValueError(f'{k} must be a switch')
    for k in ('quote_max_age_seconds','confirmation_max_age_seconds','entry_end_minute'):
        if type(getattr(c,k)) is not int:raise ValueError(f'{k} must be an integer')
    if not 0<c.max_risk_pct<=10 or c.initial_capital<10000:raise ValueError('Positive planned risk and reference capital required')
    if not 0<c.estimated_margin_pct<=100 or not 0<c.margin_budget_pct<=100:raise ValueError('Margin estimates must be between zero and 100%')
    if not 1<=c.quote_max_age_seconds<=30 or not 5<=c.confirmation_max_age_seconds<=90:raise ValueError('Fresh quote/confirmation limits exceeded')
    if not 570<c.entry_end_minute<=915:raise ValueError('Entry cutoff must be after 09:30 and no later than 15:15 IST')
    return c


def spot_price(quote,now,c):
    try:
        value=float(quote['ltp'])
        return value if fresh(quote,now,c) and math.isfinite(value) and value>0 else None
    except (KeyError,ValueError,TypeError):return None


def _fee(p,price):
    c=Settings(**p['parameters'])
    a,b=(p['entry_price'],price) if p['direction']==1 else (price,p['entry_price'])
    return round(costs(a,b,p['quantity'],1,c),2)


def deadline(cycle_start, expiry, holidays):
    def prior_session(day):
        while day.weekday()>=5 or day.isoformat() in holidays:day-=timedelta(days=1)
        return day
    start=stamp(cycle_start)
    day=start.date()
    if start.time().replace(tzinfo=None)<=time(15,15):day-=timedelta(days=1)
    before_next=datetime.combine(prior_session(day),time(15,15),IST)
    expiry_day=datetime.fromisoformat(expiry).date()-timedelta(days=1)
    before_expiry=datetime.combine(prior_session(expiry_day),time(15,15),IST)
    return min(before_next,before_expiry).isoformat()


def advance(original, inputs, now, c=Settings()):
    c=validate(c);now=stamp(now);state=deepcopy(original or {})
    state.setdefault('open_positions',[]);state.setdefault('closed_trades',[])
    state.setdefault('consumed_cycles',{});state.setdefault('consumed_signals',{});state.setdefault('decisions',{});state.setdefault('sealed_ranges',{})
    state['events']=[]
    state.update(checked_at=now.isoformat(),updated_at=now.isoformat(),last_error=inputs.get('error'),
                 data_errors=inputs.get('data_errors',[]),settings=asdict(c),version=VERSION)
    window=inputs.get('window')
    if window and window.get('range_complete'):
        saved=state['sealed_ranges'].get(window['cycle_id'])
        if saved:window=saved
        elif inputs.get('range_verified'):
            window=state['sealed_ranges'].setdefault(window['cycle_id'],deepcopy(window))
        else:
            window={**window,'range_complete':False,'status':'Awaiting validation',
                'reason':'Final source candles must be verified by the worker before freezing this range.'}
    state['window']=window
    spot=inputs.get('spot_quote') or {}
    for p in list(state['open_positions']):
        stored=Settings(**p['parameters']);q=(inputs.get('quotes') or {}).get(p['instrument_key'],{})
        live_spot=spot_price(spot,now,stored)
        p['index_price_stale']=live_spot is None
        if live_spot is not None:
            p['index_ltp']=live_spot
        price=book(q,now,stored,p['quantity'],p['direction'],False)
        p['price_stale']=price is None
        if price is not None:
            gross=(price-p['entry_price'])*p['quantity']*p['direction']
            p.update(ltp=price,last_price=price,last_price_at=q['quoted_at'],gross_pnl=round(gross,2),
                costs=_fee(p,price),net_pnl=round(gross-_fee(p,price),2),pnl_inr=round(gross-_fee(p,price),2),
                change_pct=round((price/p['entry_price']-1)*p['direction']*100,2))
        reason=p.get('pending_exit_reason')
        if c.kill_switch:reason=reason or 'Admin kill switch'
        if now>=stamp(p['exit_deadline']):reason=reason or 'Before expiry / next Panchak'
        if live_spot is not None:
            if (live_spot-p['index_stop'])*p['direction']<=0:reason=reason or 'Index stop'
            elif (live_spot-p['index_target'])*p['direction']>=0:reason=reason or 'Index target (Panchak range / 5)'
        if not reason:continue
        p['pending_exit_reason']=reason
        if price is None:continue
        p.update(status='closed',exit_at=now.isoformat(),exit_price=price,exit_reason=reason,
                 exit_quote=deepcopy(q),exit_index_quote=deepcopy(spot))
        p['fills'].append({'kind':'exit','at':now.isoformat(),'price':price,'quantity':p['quantity'],'quote':deepcopy(q),'total_round_trip_cost':p['costs']})
        state['open_positions'].remove(p);state['closed_trades'].append(p)
        state['events'].append({'id':p['trade_id']+':closed','type':'closed','time':now.isoformat(),'trade_id':p['trade_id']})
    state['equity']=round(c.initial_capital+sum(p['net_pnl'] for p in state['closed_trades']),2)
    if not window or not window.get('range_complete') or not inputs.get('next_start_at'):return state
    if now>=stamp(inputs['next_start_at']):
        state['watch_reason']='The next Panchak has started; the old setup has expired'
        return state
    if window['cycle_id'] in state['consumed_cycles']:
        state['watch_reason']='This cycle already has a paper entry; see Decisions and the paper ledger'
        return state
    if not inputs.get('trading_day') or not 570<=now.hour*60+now.minute<c.entry_end_minute:return state
    if not c.enabled or c.kill_switch:
        state['watch_reason']='New paper entries disabled; existing exit monitoring continues'
        return state
    blocked=[]
    signal=signal_from_bars(window,inputs.get('minutes',[]),now,observed_at=inputs.get('minute_observed_at'),max_age_seconds=c.confirmation_max_age_seconds,blocked=blocked)
    state['watch_reason']=blocked[0] if blocked else 'Fresh price confirmation observed'
    if not signal:return state
    if signal['setup_id'] in state['consumed_signals']:
        state['watch_reason']='This confirmation has been processed; wait for a genuinely new range crossing'
        return state
    # Consume each confirmation, including rejected quotes. A genuinely new
    # cross may be assessed later, but only one successful entry per cycle.
    reasons=[];direction=signal['direction'];contract=inputs.get('contract') or {}
    if state['open_positions']:reasons.append('One NIFTY position is already open')
    if not (c.long_enabled if direction==1 else c.short_enabled):reasons.append('This direction is disabled')
    try:
        lot=int(contract['lot_size']);expiry=contract['expiry']
        if lot<=0 or float(contract['lot_size'])!=lot or isinstance(contract['lot_size'],bool) or not contract.get('instrument_key') or not contract.get('contract'):raise ValueError()
        if expiry[:7]!=now.strftime('%Y-%m') or expiry<str(now.date()):raise ValueError()
        close_by=deadline(inputs['next_start_at'],expiry,inputs.get('holidays',()))
        if now>=stamp(close_by):reasons.append('The before-expiry / next-Panchak exit deadline has arrived')
    except (ValueError,TypeError,KeyError):
        lot=0;close_by=None;reasons.append('Current-month futures identity, expiry or exchange lot size is unavailable')
    q=(inputs.get('quotes') or {}).get(contract.get('instrument_key'),{})
    fill=book(q,now,c,lot,direction,True) if lot else None
    if fill is None:reasons.append('Fresh executable futures bid/ask, spread ≤0.2% and one-lot depth are required')
    observed_spot=spot_price(spot,now,c)
    if observed_spot is None:reasons.append('Fresh NIFTY spot confirmation is unavailable')
    else:
        if not math.isfinite(float(observed_spot)) or observed_spot<=0:reasons.append('Invalid spot quote')
        elif abs(observed_spot/signal['confirmation_close']-1)*100>c.max_entry_drift_pct:reasons.append('NIFTY moved beyond the entry drift limit')
        elif (observed_spot-signal['index_stop'])*direction<=0 or (signal['index_target']-observed_spot)*direction<=0:reasons.append('The underlying stop or range target has already been crossed')
    planned=None;fee=None;margin=None
    if fill is not None and observed_spot is not None and lot:
        fee=costs(fill,fill,lot,1,c)
        planned=(observed_spot-signal['index_stop'])*direction*lot+fee
        margin=fill*lot*c.estimated_margin_pct/100
        if planned<=0 or planned>state['equity']*c.max_risk_pct/100:reasons.append('One-lot planned loss including costs exceeds the risk budget')
        if margin>state['equity']*c.margin_budget_pct/100:reasons.append('One-lot estimated margin exceeds available funding')
    decision={**signal,'symbol':'NIFTY','status':'Rejected' if reasons else 'Buy' if direction==1 else 'Sell',
        'reasons':reasons,'observed_at':now.isoformat(),'contract':deepcopy(contract),'planned_risk':planned,
        'settings':asdict(c),'spot_quote':deepcopy(spot),'execution_quote':deepcopy(q)}
    state['consumed_signals'][signal['setup_id']]=now.isoformat();state['decisions'][signal['setup_id']]=decision
    if reasons:return state
    state['consumed_cycles'][window['cycle_id']]=signal['setup_id']
    p={**signal,'trade_id':sha256((signal['setup_id']+'|'+contract['instrument_key']).encode()).hexdigest(),
        'symbol':'NIFTY','status':'open','instrument_key':contract['instrument_key'],'futures_instrument_key':contract['instrument_key'],
        'contract':contract['contract'],'futures_contract':contract['contract'],'expiry':expiry,'lot_size':lot,'quantity':lot,'lots':1,
        'entry_at':now.isoformat(),'entry_price':fill,'index_entry':observed_spot,'index_ltp':observed_spot,
        'ltp':fill,'last_price':fill,'last_price_at':q['quoted_at'],'price_stale':False,
        'gross_pnl':0,'costs':round(fee,2),'net_pnl':round(-fee,2),'pnl_inr':round(-fee,2),
        'exit_deadline':close_by,'planned_risk':round(planned,2),'estimated_margin':round(margin,2),
        'parameters':asdict(c),'signal_at_entry':decision,'range_at_entry':deepcopy(window),
        'fills':[{'kind':'entry','at':now.isoformat(),'price':fill,'quantity':lot,'quote':deepcopy(q)}]}
    state['open_positions'].append(p)
    state['events'].append({'id':p['trade_id']+':opened','type':'opened','time':now.isoformat(),'trade_id':p['trade_id']})
    return state
