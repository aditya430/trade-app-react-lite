"""Versioned +2R cash-close ATR trail. One incremental update per completed bar."""
from copy import deepcopy
from datetime import date,timedelta
from .engine import atr,close_at,previous_session,sessions
from .candle_stop import number,valid as valid_candle_stop

RULE='cash_atr_2r_close_v1'
VERSION='leader-pullback-atr-trail-v5'
PERIOD=14
MULTIPLE=2.5
ACTIVATION_R=2.0
FIELDS=('trailing_rule','cash_entry_reference','initial_risk_cash','trail_activation_r','trail_atr_period',
        'trail_atr_multiple','cash_trailing_stop_price','trailing_state','trailing_stop_session',
        'trailing_unavailable_reason','last_candle_stop_session','trailing_data_pending')


def active(row):return row.get('trailing_rule')==RULE


def seed(history):
    value=atr(history,PERIOD)
    return {'atr':value,'previous_close':history[-1]['close'],'through':history[-1]['time']} if history and value else None


def fields(setup,now):
    value=number(setup.get('signal_close'))
    if not valid_candle_stop(setup) or value is None:raise ValueError('Verified cash entry reference and candle-low stop required')
    risk=value-setup['cash_stop_price']
    state=deepcopy(setup.get('trailing_seed') or {})
    state.update(active=False,highest_close=None,activated_session=None)
    return dict(trailing_rule=RULE,cash_entry_reference=value,initial_risk_cash=risk,
        trail_activation_r=ACTIVATION_R,trail_atr_period=PERIOD,trail_atr_multiple=MULTIPLE,
        cash_trailing_stop_price=setup['cash_stop_price'],trailing_state=state,trailing_stop_session=str(now.date()),
        trailing_unavailable_reason='Cash entry reference is not above the initial stop; +2R trailing is unavailable. Initial closing stop and EMA exit remain active.' if risk<=0 else None)


def carry(position):return {key:deepcopy(position[key]) for key in FIELDS if key in position}


def pending(position,intent):
    # Catch-up must retain the earliest confirmed exit, including the EMA exit.
    current=position.get('pending_exit')
    if not current or current.get('signal_session') and intent['signal_session']<current['signal_session']:
        position['pending_exit']=intent
        position['pending_exit_reason']='Confirmed daily cash exit; waiting for a fresh executable held-futures bid'


def completed_closes(position,cash,day,now,holidays=()):
    if not valid_candle_stop(position):return 'Frozen qualifying cash candle low unavailable; no substitute stop is reconstructed'
    if position.get('pending_exit'):return None
    entry_day=position.get('root_entry_date') or str(position['entry_at'])[:10]
    state=position.get('trailing_state') or {}
    cursor=position.get('last_candle_stop_session') or previous_session(entry_day,holidays)
    if not number(state.get('atr')) or not number(state.get('previous_close')):
        # Recovery reuses the existing canonical input window; never downloads.
        prior=previous_session(entry_day,holidays)
        history=[row for row in cash if row['time']<=prior]
        recovered=seed(history) if history and history[-1]['time']==prior and cursor==prior else None
        if recovered:state={**recovered,'active':False,'highest_close':None,'activated_session':None}
    ready=bool(number(state.get('atr')) and number(state.get('previous_close')) and state.get('through')==cursor)
    if not ready:position['trailing_data_pending']='Recorded ATR seed or cursor unavailable; published stop and EMA exit remain active while saved history is repaired.'
    period=position['trail_atr_period'];multiple=position['trail_atr_multiple']
    level=number(position.get('cash_trailing_stop_price'))
    if level is None:return 'Published cash trailing stop unavailable; no lower stop is substituted'
    first=max(entry_day,str(date.fromisoformat(cursor)+timedelta(days=1)))
    byday={row['time']:row for row in cash}
    for session in sessions(first,day,holidays):
        if close_at(session)>now:break
        bar=byday.get(session)
        if bar is None:
            position['trailing_data_pending']=f'Missing completed cash candle {session}; published stop retained until repaired'
            return position['trailing_data_pending']
        close=bar['close']
        position['candle_stop_check']=dict(session=session,close=close,cash_stop_price=level,checked_at=now.isoformat())
        # Today's close is compared with the level published before this session.
        if close<level:
            reason='atr_trailing_close' if state.get('active') else 'bounce_candle_low_close'
            position['last_candle_stop_session']=session
            pending(position,dict(reason=reason,signal_session=session,cash_close=close,cash_stop_price=level,created_at=now.isoformat()))
            break
        if not ready:continue  # Check the retained level; never disable initial/EMA protection or invent ATR.
        tr=max(bar['high']-bar['low'],abs(bar['high']-state['previous_close']),abs(bar['low']-state['previous_close']))
        height=(state['atr']*(period-1)+tr)/period
        highest=max(state.get('highest_close') or close,close)
        risk=position['initial_risk_cash']
        if risk>0 and close>=position['cash_entry_reference']+position['trail_activation_r']*risk:
            if not state.get('active'):state['activated_session']=session
            state['active']=True
        if state.get('active'):
            level=max(level,position['cash_entry_reference'],round(highest-multiple*height,8))
        state.update(atr=height,previous_close=close,highest_close=highest,through=session)
        position.update(cash_trailing_stop_price=level,trailing_stop_session=session,last_candle_stop_session=session,
            trailing_state=state,trailing_data_pending=None)
    return None
