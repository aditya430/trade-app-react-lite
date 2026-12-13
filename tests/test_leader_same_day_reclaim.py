from copy import deepcopy
from dataclasses import replace
from datetime import date, datetime, timedelta

import pytest

from app.services.leader_daily import data, engine as e, live_engine as live
from app.services.leader_daily.reclaim import MODE, window

DAY = '2026-11-18'
ENTRY = '2026-11-19'
CONFIG = e.defaults('leaderPullback21')
CASH = 'NSE_EQ|TEST'
CONTRACT = dict(instrument_key='NSE_FO|TESTNOV', contract='TEST NOV FUT',
                expiry='2026-11-24', lot_size=50, tick_size=.05)


def at(clock='15:15:00', day=ENTRY):
    return datetime.fromisoformat(day + 'T' + clock + '+05:30')


def fixture():
    day = date.fromisoformat(DAY)
    days = []
    while len(days) < 280:
        if day.weekday() < 5:
            days.append(day.isoformat())
        day -= timedelta(days=1)
    days.reverse()
    def candle(day, value):
        return dict(time=day, open=value+.1, high=value+.5, low=value-.5, close=value, volume=1000)
    stock = [candle(day, 100+i*.15) for i, day in enumerate(days)]
    index = [candle(day, 200+i*.2) for i, day in enumerate(days)]
    return dict(session=DAY, index=index, futures={},
                stocks={'TEST':dict(cash_key=CASH, daily=stock, contracts=[deepcopy(CONTRACT)], sector='Test')},
                ratings={'TEST':dict(rating=90, as_of=DAY, source='Recorded app RS snapshot')})


def prepared(inputs=None):
    return live.daily({}, inputs or fixture(), at('16:00:00', DAY), CONFIG)


def quote(key, value, now):
    return dict(instrument_key=key, ltp=value, bid=value, ask=value+.1,
                bid_qty=1000, ask_qty=1000, quoted_at=now.isoformat())


def quotes(state, now=None, candle='red'):
    now = now or at()
    ema = next(iter(state['setups'].values()))['ema21_previous']
    value = ema+.2
    cash = quote(CASH, value, now)
    cash['session_ohlc'] = dict(open=value+(1 if candle=='red' else 0 if candle=='doji' else -.1),
                                low=ema-.5, high=ema+2)
    return {CASH:cash, live.INDEX:quote(live.INDEX, 400, now),
            CONTRACT['instrument_key']:quote(CONTRACT['instrument_key'], 200, now)}


@pytest.mark.parametrize('colour', ['red', 'doji', 'green'])
def test_same_day_touch_enters_without_prior_high_close_or_candle_colour(colour):
    state = prepared()
    row = next(iter(state['setups'].values()))
    assert row['scheduled_entry_date'] == ENTRY and row['selection_session'] == DAY
    qs = quotes(state, candle=colour)
    assert qs[CASH]['ltp'] < fixture()['stocks']['TEST']['daily'][-1]['close']
    out = live.live(state, qs, at(), CONFIG)
    p = out['open_positions'][0]
    assert p['entry_at'] == at().isoformat() and p['entry_price'] == 200.1
    assert p['entry_mode'] == MODE and p['signal_at_entry']['signal_date'] == ENTRY
    assert p['signal_at_entry']['signal_provisional'] and p['signal_at_entry']['same_day_touch']
    assert p['signal_at_entry']['cash_signal_quote'] == qs[CASH]
    assert p['initial_stop'] is None and p['stop_price'] is None
    assert p['cash_stop_price'] == qs[CASH]['session_ohlc']['low'] and p['parameters']['ema_exit_closes'] == 2
    assert p['signal_at_entry']['source_candles'][-1]['time'] == DAY
    assert len(p['signal_at_entry']['source_candles']) <= CONFIG.touch_sessions


@pytest.mark.parametrize('clock, expected', [('15:14:59',False),('15:15:00',True),('15:29:59',True),('15:30:00',False)])
def test_closing_window_is_exact_and_never_backfills(clock, expected):
    state = prepared(); now = at(clock)
    out = live.live(state, quotes(state, now), now, CONFIG)
    assert bool(out['open_positions']) is expected
    if clock == '15:30:00':
        assert next(iter(out['setups'].values()))['status'] == 'Expired'


def test_below_ema_waits_and_enters_when_reclaim_is_observed_later_that_day():
    state = prepared(); qs = quotes(state)
    ema = next(iter(state['setups'].values()))['ema21_previous']
    qs[CASH]['ltp'] = ema-.2
    state = live.live(state, qs, at(), CONFIG)
    assert not state['open_positions']
    now = at('15:24:00')
    state = live.live(state, quotes(state, now), now, CONFIG)
    assert state['open_positions'][0]['entry_at'] == now.isoformat()


def test_previous_close_below_ema_can_reclaim_even_with_gap_above_today():
    inputs = fixture(); stock = inputs['stocks']['TEST']['daily']
    prior = e.emas([r['close'] for r in stock[:-1]],21)[-1]
    stock[-1].update(open=prior-.4, high=prior-.2, low=prior-.7, close=prior-.5)
    state = prepared(inputs); qs = quotes(state)
    qs[CASH]['session_ohlc'] = dict(open=qs[CASH]['ltp'], low=qs[CASH]['ltp'], high=qs[CASH]['ltp']+1)
    assert live.live(state, qs, at(), CONFIG)['open_positions']


@pytest.mark.parametrize('bad', ['stale','future','wrong_cash','no_depth','wrong_future','missing_cash','equal_ema'])
def test_unverified_prices_and_missing_depth_never_create_fills(bad):
    state = prepared(); qs = quotes(state)
    if bad=='stale':qs[CASH]['quoted_at'] = (at()-timedelta(seconds=16)).isoformat()
    elif bad=='future':qs[CASH]['quoted_at'] = (at()+timedelta(seconds=1)).isoformat()
    elif bad=='wrong_cash':qs[CASH]['instrument_key']='NSE_EQ|OTHER'
    elif bad=='no_depth':qs[CONTRACT['instrument_key']]['ask_qty']=1
    elif bad=='wrong_future':qs[CONTRACT['instrument_key']]['instrument_key']='NSE_FO|OTHER'
    elif bad=='missing_cash':qs.pop(CASH)
    else:qs[CASH]['ltp']=next(iter(state['setups'].values()))['ema21_previous']
    assert not live.live(state, qs, at(), CONFIG)['open_positions']


@pytest.mark.parametrize('bad', ['rs','stale_rs','stock_history','market','stock_trend'])
def test_original_completed_session_selection_still_blocks_non_leaders(bad):
    inputs = fixture()
    if bad=='rs':inputs['ratings']['TEST']['rating']=84
    elif bad=='stale_rs':inputs['ratings']['TEST']['as_of']='2026-11-17'
    elif bad=='stock_history':inputs['stocks']['TEST']['daily'].pop(-10)
    elif bad=='market':inputs['index'][-1].update(close=1, open=1, low=.5)
    else:inputs['stocks']['TEST']['daily'][-1].update(close=1,open=1,low=.5)
    assert not prepared(inputs)['setups']


def test_new_entries_are_idempotent_and_same_day_reentry_is_consumed():
    state = prepared(); state = live.live(state, quotes(state), at(), CONFIG)
    before = deepcopy(state['open_positions'][0]); count = len(state['events'])
    state = live.live(state, quotes(state,at('15:16:00')),at('15:16:00'),CONFIG)
    assert len(state['open_positions'])==1 and len(state['events'])==count
    assert state['open_positions'][0]['parameters']==before['parameters']
    state['open_positions'][0]['pending_exit']={'reason':'bounce_candle_low_close'}
    qs=quotes(state,at('15:17:00'));qs[CONTRACT['instrument_key']].update(bid=180,ask=180.1,ltp=180)
    state=live.live(state,qs,at('15:17:00'),CONFIG)
    state=live.live(state,quotes(state,at('15:18:00')),at('15:18:00'),CONFIG)
    assert not state['open_positions'] and len(state['closed_trades'])==1


def test_legacy_entries_keep_their_original_window_and_disabled_entries_stay_disabled():
    legacy={'scheduled_entry_date':ENTRY,'parameters':{'entry_window_seconds':60}}
    assert window(legacy)==(at('15:14:00'),at('15:15:00'))
    state=prepared()
    assert not live.live(state,quotes(state),at(),replace(CONFIG,enabled=False))['open_positions']


def test_quote_adapter_only_requests_prepared_candidates_in_closing_window(monkeypatch):
    state=prepared(); demands=[];calls=[];now=at()
    monkeypatch.setattr(data,'live_calendar',lambda n:(set(),True))
    monkeypatch.setattr('app.services.leader_daily.service.settings',lambda s:CONFIG)
    monkeypatch.setattr('app.services.live_quotes.collect_stream_market_quote_nodes',lambda keys:{})
    monkeypatch.setattr('app.services.market_data_store.STORE.demand',lambda keys,*a,**k:demands.extend(keys))
    class Client:
        def get_market_quotes(self,keys):calls.append(keys);return {'data':{}}
    monkeypatch.setattr('app.services.upstox_client.UpstoxClient',Client)
    monkeypatch.setattr(data,'_LIVE_QUOTE_AT',-1e9)
    monkeypatch.setattr(data,'_LIVE_QUOTE_CACHE',{})
    assert data.live_inputs(state,at('14:00:00'))[0]=={} and not calls
    data.live_inputs(state,now);data.live_inputs(state,now)
    expected={CASH,CONTRACT['instrument_key'],live.INDEX}
    assert set(demands)==expected and len(calls)==1 and set(calls[0])==expected


def test_same_day_setup_does_not_roll_into_the_next_session():
    state=prepared(); now=at('15:20:00','2026-11-20')
    out=live.live(state,quotes(state,now),now,CONFIG)
    assert not out['open_positions']
    assert next(iter(out['setups'].values()))['status']=='Expired'


def test_restart_and_concurrent_ticks_persist_one_fill_with_frozen_exits(monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from uuid import uuid4
    from sqlalchemy import select
    from app.db import SessionLocal
    from app.models import AppRuntimeState, LeaderDailySetup, LeaderDailyTrade, TradeEvent
    from app.services.leader_daily import service
    symbol='RECLAIM'+uuid4().hex[:8].upper()
    key='test:same-day-reclaim:'+symbol
    inputs=fixture();inputs['stocks'][symbol]=inputs['stocks'].pop('TEST')
    inputs['ratings'][symbol]=inputs['ratings'].pop('TEST')
    monkeypatch.setattr(service,'state_key',lambda scanner:key)
    service.ensure_tables()
    try:
        service.persist('leaderPullback21',lambda state:live.daily(state,inputs,at('16:00:00',DAY),CONFIG))
        def tick(_):
            return service.persist('leaderPullback21',lambda state:live.live(state,quotes(state),at(),CONFIG))
        with ThreadPoolExecutor(max_workers=2) as pool:list(pool.map(tick,range(2)))
        snapshot=service.read_payload('leaderPullback21')
        assert snapshot['watchlist'][0]['status']=='Entered'
        assert snapshot['watchlist'][0]['entry_mode']==MODE
        restored=service.read_state('leaderPullback21')
        assert len(restored['open_positions'])==1
        p=restored['open_positions'][0]
        assert p['signal_at_entry']['cash_signal_quote']['instrument_key']==CASH
        assert len(p['signal_at_entry']['source_candles'])<=CONFIG.touch_sessions
        assert p['stop_rule']=='cash_candle_low_close_v1' and p['stop_price'] is None
        assert p['parameters']['ema_exit_closes']==2
        with SessionLocal() as db:
            assert len(list(db.scalars(select(LeaderDailyTrade).where(LeaderDailyTrade.symbol==symbol))))==1
            assert len(list(db.scalars(select(TradeEvent).where(TradeEvent.symbol==symbol))))==1
    finally:
        with SessionLocal.begin() as db:
            for model in (TradeEvent,LeaderDailyTrade,LeaderDailySetup):
                for row in db.scalars(select(model).where(model.symbol==symbol)):db.delete(row)
                db.flush()
            row=db.get(AppRuntimeState,key)
            if row:db.delete(row)
