from copy import deepcopy
from dataclasses import replace

import pytest

from app.services.leader_daily import engine as e, live_engine as live
from app.services.leader_daily.candle_stop import RULE
from app.services.leader_daily.trailing_stop import VERSION
from tests.test_leader_same_day_reclaim import CONFIG, CONTRACT, CASH, DAY, ENTRY, at, fixture, prepared, quote, quotes


def opened():
    state = prepared()
    return live.live(state, quotes(state), at(), CONFIG)


def completed(state, closes, *, missing=()):
    inputs = fixture()
    stock = inputs['stocks']['TEST']['daily']
    for i, (day, close) in enumerate(closes.items()):
        if day not in missing:
            stock.append(dict(time=day, open=close+.3, high=close+1, low=close-2, close=close, volume=1000))
        inputs['index'].append(dict(time=day, open=300+i, high=302+i, low=299+i, close=301+i, volume=1000))
    inputs['session'] = max(closes)
    inputs['ratings']['TEST']['as_of'] = inputs['session']
    successor = {**CONTRACT, 'instrument_key':'NSE_FO|TESTDEC', 'contract':'TEST DEC FUT', 'expiry':'2026-12-29'}
    inputs['stocks']['TEST']['contracts'].append(successor)
    return live.daily(state, inputs, at('16:00:00',inputs['session']), CONFIG)


def historical_touch():
    state=prepared(); row=next(iter(state['setups'].values()))
    days=[r['time'] for r in row['source_candles'][-2:]]
    row['recent_touch_dates']=days
    for i,r in enumerate(row['source_candles'][-2:]):r['low']=130+i
    qs=quotes(state);price=row['ema21_previous']*1.04
    qs[CASH].update(ltp=price,session_ohlc=dict(open=price,low=price-.1,high=price+1))
    return state,qs,days


def test_most_recent_touch_low_is_used_instead_of_lowest_low_or_percentage():
    state,qs,days=historical_touch()
    p=live.live(state,qs,at(),CONFIG)['open_positions'][0]
    assert p['cash_stop_price']==131 and p['stop_anchor']['date']==days[-1]
    assert p['stop_anchor']['kind']=='recent_touch' and not p['stop_anchor']['provisional']
    assert p['stop_price'] is None and p['initial_stop'] is None
    assert p['stop_rule']==RULE and p['version']==VERSION


def test_today_touch_takes_precedence_over_previous_touch_candles():
    state,_,_=historical_touch();qs=quotes(state)
    p=live.live(state,qs,at(),CONFIG)['open_positions'][0]
    assert p['cash_stop_price']==qs[CASH]['session_ohlc']['low']
    assert p['stop_anchor']['kind']=='same_day_touch' and p['stop_anchor']['date']==ENTRY
    assert p['stop_anchor']['observed_at']==at().isoformat()


def test_prior_below_ema_reclaim_uses_today_observed_low_even_without_a_touch_today():
    state,qs,_=historical_touch();row=next(iter(state['setups'].values()))
    row['previous_cash_close']=row['ema21_previous']-.5
    p=live.live(state,qs,at(),CONFIG)['open_positions'][0]
    assert p['stop_anchor']['kind']=='same_day_reclaim'
    assert p['cash_stop_price']==qs[CASH]['session_ohlc']['low'] and p['stop_anchor']['date']==ENTRY


@pytest.mark.parametrize('missing',['today_low','historical_candle'])
def test_missing_anchor_blocks_entry_without_a_percentage_fallback(missing):
    state,qs,_=historical_touch();row=next(iter(state['setups'].values()))
    if missing=='today_low':
        row['previous_cash_close']=row['ema21_previous']-.5
        qs[CASH].pop('session_ohlc')
    else:row['source_candles']=[]
    out=live.live(state,qs,at(),CONFIG)
    assert not out['open_positions'] and next(iter(out['setups'].values()))['cash_stop_price'] is None
    assert 'candle low unavailable' in next(iter(out['setups'].values()))['reason']


def test_intraday_breach_and_more_than_six_percent_futures_drop_do_not_exit():
    state=opened();p=state['open_positions'][0];anchor=deepcopy(p['stop_anchor'])
    t=at('15:25:00');qs=quotes(state,t)
    qs[CONTRACT['instrument_key']].update(bid=175,ask=175.1,ltp=175)
    qs[CASH].update(ltp=p['cash_stop_price']-3)
    qs[CASH]['session_ohlc']['low']=p['cash_stop_price']-4
    out=live.live(state,qs,t,CONFIG)
    assert len(out['open_positions'])==1 and not out['closed_trades']
    assert out['open_positions'][0]['stop_anchor']==anchor


@pytest.mark.parametrize('offset,exits',[(-.01,True),(0,False),(.01,False)])
def test_entry_day_completed_close_is_strict_and_never_uses_the_final_candle_low(offset,exits):
    state=opened();p=state['open_positions'][0];level=p['cash_stop_price']
    out=completed(state,{ENTRY:level+offset})
    p=out['open_positions'][0]
    assert bool(p.get('pending_exit')) is exits
    assert p['cash_stop_price']==level and p['last_candle_stop_session']==ENTRY
    if exits:
        assert p['pending_exit']['reason']=='bounce_candle_low_close'
        assert p['pending_exit']['signal_session']==ENTRY and not out['closed_trades']


def test_confirmed_exit_survives_missing_quotes_and_fills_exact_futures_bid_next_session():
    state=opened();level=state['open_positions'][0]['cash_stop_price']
    state=completed(state,{ENTRY:level-.1})
    t=at('09:30:00','2026-11-20')
    state=live.live(state,{},t,CONFIG)
    assert len(state['open_positions'])==1 and state['open_positions'][0]['pending_exit']
    qs=quotes(state,t);qs[CONTRACT['instrument_key']].update(bid=190,ask=190.1,ltp=190)
    out=live.live(state,qs,t,CONFIG)
    closed=out['closed_trades'][0]
    assert closed['exit_price']==190 and closed['exit_price']!=level
    assert closed['exit_at']==t.isoformat() and closed['exit_reason']=='bounce_candle_low_close'
    assert not out['open_positions'] and closed['stop_rule']==RULE


def test_missing_entry_day_candle_blocks_later_close_substitution_then_repairs_in_order():
    state=opened();level=state['open_positions'][0]['cash_stop_price']
    out=completed(state,{ENTRY:level-.1,'2026-11-20':level-1},missing={ENTRY})
    p=out['open_positions'][0]
    assert not p.get('pending_exit') and ENTRY in p['signal_data_pending']
    repaired=completed(out,{ENTRY:level-.1,'2026-11-20':level-1})
    assert repaired['open_positions'][0]['pending_exit']['signal_session']==ENTRY


def test_original_two_close_ema_exit_and_minimum_holding_period_remain_active():
    state=opened();level=state['open_positions'][0]['cash_stop_price'];close=level+.01
    days=[ENTRY,'2026-11-20','2026-11-23','2026-11-24']
    state=completed(state,{day:close for day in days[:3]})
    assert not state['open_positions'][0].get('pending_exit')
    state=completed(state,{day:close for day in days})
    assert state['open_positions'][0]['pending_exit']['reason']=='ema21_2_close_exit'


def test_rollover_keeps_cash_anchor_and_cursor_without_futures_basis_translation():
    state=opened();p=state['open_positions'][0];anchor=deepcopy(p['stop_anchor']);level=p['cash_stop_price']
    closes={day:level+4 for day in [ENTRY,'2026-11-20','2026-11-23']}
    state=completed(state,closes);p=state['open_positions'][0]
    assert p['rollover_due']
    successor=p['rollover_contract'];t=at('09:30:00','2026-11-24');qs=quotes(state,t)
    qs[successor['instrument_key']]=quote(successor['instrument_key'],210,t)
    out=live.live(state,qs,t,CONFIG);new=out['open_positions'][0]
    assert out['closed_trades'][0]['exit_reason']=='rollover'
    assert new['futures_instrument_key']==successor['instrument_key'] and new['stop_price'] is None
    assert new['cash_stop_price']==level and new['stop_anchor']==anchor
    assert new['last_candle_stop_session']=='2026-11-23'


def test_legacy_open_trade_retains_its_frozen_six_percent_stop():
    state=prepared();setup=deepcopy(next(iter(state['setups'].values())))
    setup['version']=e.RECLAIM_VERSION;setup['parameters']['same_day_reclaim']=False
    for key in ('stop_rule','cash_stop_price','stop_anchor'):setup.pop(key,None)
    p=live.open_live(state,setup,CONTRACT,200.1,at(),replace(CONFIG,same_day_reclaim=False),quote(CONTRACT['instrument_key'],200,at()))
    for row in state['setups'].values():row['status']='Entered'
    assert p['initial_stop']==188.05 and not p.get('stop_rule')
    t=at('15:25:00');qs=quotes(state,t);qs[CONTRACT['instrument_key']].update(bid=180,ask=180.1,ltp=180)
    out=live.live(state,qs,t,CONFIG)
    assert out['closed_trades'][0]['exit_reason']=='protective_stop' and out['closed_trades'][0]['exit_price']==180


def test_pending_closing_exit_survives_restart_and_concurrent_exit_ticks(monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from uuid import uuid4
    from sqlalchemy import select
    from app.db import SessionLocal
    from app.models import AppRuntimeState,LeaderDailySetup,LeaderDailyTrade,TradeEvent
    from app.services.leader_daily import service
    symbol='CSTOP'+uuid4().hex[:8].upper();key='test:candle-stop:'+symbol
    monkeypatch.setattr(service,'state_key',lambda scanner:key)
    service.ensure_tables()
    state=opened();level=state['open_positions'][0]['cash_stop_price']
    state=completed(state,{ENTRY:level-.1})
    for row in [*state['open_positions'],*state['setups'].values()]:row['symbol']=symbol
    state['evaluations']={};state['events']=[]
    try:
        service.persist('leaderPullback21',lambda _:deepcopy(state))
        restored=service.read_state('leaderPullback21');p=restored['open_positions'][0]
        assert p['pending_exit']['signal_session']==ENTRY and p['cash_stop_price']==level
        t=at('09:30:00','2026-11-20');qs=quotes(state,t)
        def tick(_):return service.persist('leaderPullback21',lambda current:live.live(current,qs,t,CONFIG))
        with ThreadPoolExecutor(max_workers=2) as pool:list(pool.map(tick,range(2)))
        restored=service.read_state('leaderPullback21')
        assert not restored['open_positions'] and len(restored['closed_trades'])==1
        assert restored['closed_trades'][0]['exit_price']==200
        with SessionLocal() as db:
            trades=list(db.scalars(select(LeaderDailyTrade).where(LeaderDailyTrade.symbol==symbol)))
            events=list(db.scalars(select(TradeEvent).where(TradeEvent.symbol==symbol)))
            assert len(trades)==len(events)==1
            assert trades[0].payload['stop_anchor']['low']==level and events[0].event_type=='paper_closed'
    finally:
        with SessionLocal.begin() as db:
            for model in (TradeEvent,LeaderDailyTrade,LeaderDailySetup):
                for row in db.scalars(select(model).where(model.symbol==symbol)):db.delete(row)
                db.flush()
            record=db.get(AppRuntimeState,key)
            if record:db.delete(record)
