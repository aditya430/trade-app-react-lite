from copy import deepcopy
from datetime import datetime
import pytest
from app.services.leader_daily import trailing_stop as trail,candle_stop,engine as e,live_engine as live
from tests.test_leader_same_day_reclaim import fixture,prepared,quotes,quote,at,CONFIG,CONTRACT,ENTRY,DAY
from tests.test_leader_candle_stop import completed


def position(*,level=95,entry=100,height=2,previous=99):
    setup={'stop_rule':candle_stop.RULE,'cash_stop_price':level,'stop_anchor':{'date':DAY,'low':level},
        'signal_close':entry,'trailing_seed':{'atr':height,'previous_close':previous,'through':DAY}}
    return {**setup,**trail.fields(setup,at()),'entry_at':at().isoformat(),'root_entry_date':ENTRY,
        'last_candle_stop_session':DAY}


def bar(day,close,low=None,high=None):
    return {'time':day,'open':close,'close':close,'low':close-1 if low is None else low,'high':close+1 if high is None else high}


def run(p,rows,day=None,clock='16:00:00'):
    day=day or rows[-1]['time']
    assert trail.completed_closes(p,rows,day,at(clock,day)) is None
    return p


@pytest.mark.parametrize('close,active',[(109.99,False),(110,True),(110.01,True)])
def test_activation_requires_completed_cash_close_at_two_initial_r(close,active):
    p=position();run(p,[bar(ENTRY,close)],clock='15:20:00')
    assert not p['trailing_state']['active'] and p['cash_trailing_stop_price']==95
    run(p,[bar(ENTRY,close)])
    assert p['trailing_state']['active'] is active
    assert p['initial_risk_cash']==5 and p['cash_entry_reference']==100 and p['cash_stop_price']==95
    assert p['cash_trailing_stop_price']>=100 if active else p['cash_trailing_stop_price']==95


def test_ratchet_uses_highest_completed_cash_close_and_never_widens_on_atr_spike():
    p=position();p['trailing_state'].update(active=True,highest_close=116,previous_close=116)
    p['cash_trailing_stop_price']=111
    run(p,[bar(ENTRY,115,low=110,high=125)])
    assert p['cash_trailing_stop_price']==111 and p['trailing_state']['highest_close']==116
    state=deepcopy(p)
    run(p,[bar(ENTRY,115,low=110,high=125)])
    assert p==state  # The same daily bar never updates ATR twice.
    run(p,[bar(ENTRY,115,low=110,high=125),bar('2026-11-20',125)])
    assert p['cash_trailing_stop_price']>111 and p['trailing_state']['highest_close']==125


def test_price_floor_at_activation_is_cash_entry_reference_not_futures_entry():
    p=position(height=10);p['entry_price']=200
    run(p,[bar(ENTRY,110)])
    assert p['cash_trailing_stop_price']==100 and p['cash_trailing_stop_price']!=p['entry_price']


def test_today_is_checked_against_previous_level_not_a_retroactively_tightened_stop():
    p=position(height=4,previous=111);p['trailing_state'].update(active=True,highest_close=120)
    p['cash_trailing_stop_price']=110
    first=bar(ENTRY,110.1,low=110,high=110.2);run(p,[first])
    assert not p.get('pending_exit') and p['cash_trailing_stop_price']>110.1
    published=p['cash_trailing_stop_price'];run(p,[first,bar('2026-11-20',110.1)])
    assert p['pending_exit']['reason']=='atr_trailing_close' and p['pending_exit']['cash_stop_price']==published


def test_equality_does_not_trigger_and_missing_sessions_do_not_skip_to_newer_bars():
    p=position();p['trailing_state'].update(active=True,highest_close=116)
    p['cash_trailing_stop_price']=111
    run(p,[bar(ENTRY,111)])
    assert not p.get('pending_exit')
    before=p['cash_trailing_stop_price']
    issue=trail.completed_closes(p,[bar('2026-11-23',120)],'2026-11-23',at('16:00:00','2026-11-23'))
    assert '2026-11-20' in issue and p['cash_trailing_stop_price']==before
    assert p['last_candle_stop_session']==ENTRY


def test_zero_r_does_not_change_entry_or_fabricate_a_trailing_activation():
    p=position(level=100,entry=100);run(p,[bar(ENTRY,120)])
    assert p['cash_trailing_stop_price']==100 and not p['trailing_state']['active']
    assert 'unavailable' in p['trailing_unavailable_reason']


def test_incremental_wilder_atr_matches_existing_calculation_and_survives_restart():
    state=prepared();p=live.live(state,quotes(state),at(),CONFIG)['open_positions'][0]
    assert p['version']==trail.VERSION and p['trailing_rule']==trail.RULE
    assert p['stop_price'] is None and p['initial_stop'] is None
    history=fixture()['stocks']['TEST']['daily']
    close=p['cash_entry_reference']+2
    rows=[bar(ENTRY,close),bar('2026-11-20',close+1)]
    run(p,rows[:1]);restarted=deepcopy(p);run(restarted,rows)
    assert restarted['trailing_state']['atr']==pytest.approx(e.atr(history+rows,14))
    run(p,rows);assert restarted==p


def test_initial_candle_stop_v4_trades_never_gain_a_trail():
    state=prepared();setup=deepcopy(next(iter(state['setups'].values())))
    setup['version']=candle_stop.VERSION;setup.update(signal_close=100,cash_stop_price=95,stop_anchor={'date':DAY,'low':95})
    p=live.open_live(state,setup,CONTRACT,200,at(),CONFIG,quote(CONTRACT['instrument_key'],200,at()))
    assert 'trailing_rule' not in p and p['cash_stop_price']==95
    assert candle_stop.completed_closes(p,[bar(ENTRY,120)],ENTRY,at('16:00:00')) is None
    assert p['cash_stop_price']==95 and 'cash_trailing_stop_price' not in p


def test_confirmed_trailing_exit_waits_for_exact_fresh_futures_bid_and_deduplicates():
    state=prepared();state=live.live(state,quotes(state),at(),CONFIG);p=state['open_positions'][0]
    p['trailing_state'].update(active=True,highest_close=p['cash_entry_reference']+5)
    p['cash_trailing_stop_price']=p['cash_entry_reference']+1
    state=completed(state,{ENTRY:p['cash_entry_reference']})
    assert state['open_positions'][0]['pending_exit']['reason']=='atr_trailing_close'
    now=at('09:30:00','2026-11-20');state=live.live(state,{},now,CONFIG)
    assert state['open_positions'] and not state['closed_trades']
    q=quotes(state,now);q[CONTRACT['instrument_key']].update(bid=190,ask=190.1,ltp=190)
    state=live.live(state,q,now,CONFIG);state=live.live(state,q,now,CONFIG)
    assert len(state['closed_trades'])==1 and state['closed_trades'][0]['exit_price']==190
    assert state['closed_trades'][0]['exit_reason']=='atr_trailing_close'


def test_old_ema_exit_retains_earlier_signal_when_daily_data_catches_up():
    state=prepared();state=live.live(state,quotes(state),at(),CONFIG);entry=state['open_positions'][0]['cash_entry_reference']
    state['open_positions'][0]['trailing_state']['atr']=5 # Wide ATR keeps the trail at entry while EMA weakens.
    state=completed(state,{ENTRY:entry+3,'2026-11-20':entry+.01,'2026-11-23':entry+.01,
        '2026-11-24':entry+.01,'2026-11-25':entry-.1})
    assert state['open_positions'][0]['pending_exit']['reason']=='ema21_2_close_exit'
    assert state['open_positions'][0]['pending_exit']['signal_session']=='2026-11-24'


def test_rollover_preserves_original_r_atr_high_water_and_published_cash_level():
    state=prepared();state=live.live(state,quotes(state),at(),CONFIG);p=state['open_positions'][0]
    state=completed(state,{ENTRY:p['cash_entry_reference']+2,'2026-11-20':p['cash_entry_reference']+3,'2026-11-23':p['cash_entry_reference']+4})
    p=state['open_positions'][0];before=trail.carry(p);successor=p['rollover_contract'];now=at('09:30:00','2026-11-24');q=quotes(state,now)
    q[successor['instrument_key']]=quote(successor['instrument_key'],210,now)
    state=live.live(state,q,now,CONFIG);rolled=state['open_positions'][0]
    assert rolled['rolled_from'] and trail.carry(rolled)==before
    assert rolled['futures_instrument_key']==successor['instrument_key'] and rolled['stop_price'] is None
    assert state['setups'][rolled['setup_id']]['status']=='Entered'


def test_missing_atr_seed_never_disables_the_published_initial_stop():
    p=position();p['trailing_state']['atr']=None
    run(p,[bar(ENTRY,94)])
    assert p['pending_exit']['reason']=='bounce_candle_low_close' and p['cash_trailing_stop_price']==95
    p=position();p['trailing_state']['atr']=None
    run(p,[bar(ENTRY,120)])
    assert not p.get('pending_exit') and p['cash_trailing_stop_price']==95 and p['trailing_data_pending']


def test_existing_v4_candle_low_trade_does_not_upgrade_during_rollover():
    state=prepared();setup=deepcopy(next(iter(state['setups'].values())))
    setup['version']=candle_stop.VERSION;setup.update(signal_close=140.55,cash_stop_price=131,stop_anchor={'date':DAY,'low':131})
    for candidate in state['setups'].values():candidate['status']='Entered'
    p=live.open_live(state,setup,CONTRACT,200,at(),CONFIG,quote(CONTRACT['instrument_key'],200,at()))
    state=completed(state,{ENTRY:145,'2026-11-20':146,'2026-11-23':147});p=state['open_positions'][0]
    successor=p['rollover_contract'];now=at('09:30:00','2026-11-24');q=quotes(state,now);q[successor['instrument_key']]=quote(successor['instrument_key'],210,now)
    state=live.live(state,q,now,CONFIG);rolled=state['open_positions'][0]
    assert rolled['version']==candle_stop.VERSION and rolled['cash_stop_price']==131 and 'trailing_rule' not in rolled
