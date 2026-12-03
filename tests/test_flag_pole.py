from datetime import datetime,timedelta
from types import SimpleNamespace
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import delete,select

from app.db import SessionLocal
from app.models import AppRuntimeState,QueryableCandle,StrategyReadModel
from app.services.flag_pole import pattern
from tests.test_lite import login


def candles(age=10,count=75):
    day=datetime(2026,12,2).date();days=[]
    while len(days)<count:
        if day.weekday()<5:days.append(day.isoformat())
        day-=timedelta(days=1)
    rows=[{'date':day,'high':105.,'low':100.,'close':103.} for day in reversed(days)]
    at=len(rows)-1-age
    rows[at].update(high=125.,low=119.,close=124.)
    for row in rows[at+1:]:row.update(high=123.,low=112.,close=120.)
    return rows


def test_flag_pole_matches_requested_boundaries():
    rows=candles();rows[-1]['low']=110.
    value=pattern(rows,60)
    assert value['Pole gain %']==25 and value['Pullback %']==12 and value['Peak age']==10
    assert value['Flag high']==125 and value['Flag low']==110
    assert value['High date']==rows[-11]['date']


@pytest.mark.parametrize('age,expected',[(3,False),(4,True),(20,True),(21,False)])
def test_high_age_is_measured_in_completed_sessions(age,expected):
    assert bool(pattern(candles(age),70))==expected


@pytest.mark.parametrize('change', ['weak_pole','deep_pullback','low_rs','fresh_high','duplicate_day','missing_close','insufficient_history'])
def test_flag_pole_rejects_nonqualifying_or_unsupported_inputs(change):
    rows=candles();rating=70
    if change=='weak_pole':rows[-11]['high']=124.9
    if change=='deep_pullback':rows[-5]['low']=109.9
    if change=='low_rs':rating=59.99
    if change=='fresh_high':rows[-2]['high']=126.
    if change=='duplicate_day':rows[-2]['date']=rows[-1]['date']
    if change=='missing_close':rows[-1]['close']=None
    if change=='insufficient_history':rows=rows[-44:]
    assert pattern(rows,rating) is None


def test_intraday_breakout_and_deep_recovery_are_not_tight_flags():
    rows=candles();rows[-1].update(high=126,close=125.5)
    assert pattern(rows,90) is None


def test_pole_uses_exactly_40_sessions_before_the_high():
    rows=candles(age=20,count=62)
    at=len(rows)-21
    for row in rows[:at]:row.update(high=115.,low=110.,close=112.)
    rows[at-41].update(low=80.)  # Older low cannot manufacture a 25% pole.
    assert pattern(rows,70) is None
    rows[at-40].update(low=100.)
    assert pattern(rows[-61:],70)['Pole gain %']==25


def test_missing_saved_history_is_throttled(client,monkeypatch):
    from app.services import flag_pole as flag,screener_terminal as terminal,terminal_universes
    now=datetime(2026,12,3,10,tzinfo=ZoneInfo('Asia/Kolkata'))
    rs_key='flag-test-rs:'+uuid4().hex;reads=[]
    monkeypatch.setattr(terminal,'rs_record',lambda db:SimpleNamespace(key=rs_key,updated_at=now))
    def instruments():
        reads.append(True)
        return {'RELIANCE':{'instrument_key':'NSE_EQ|MISSING_'+rs_key}},{},{}
    monkeypatch.setattr(terminal,'passive_instruments',instruments)
    monkeypatch.setattr(terminal_universes,'constituents',lambda universe:(('RELIANCE',),universe))
    monkeypatch.setattr(flag,'_SOURCE',None);monkeypatch.setattr(flag,'_NEXT',0)
    with SessionLocal.begin() as db:db.add(AppRuntimeState(key=rs_key,payload={'ratings':{'RELIANCE':70}}))
    try:
        assert not flag.prepare(now)
        assert not flag.prepare(now)
        assert len(reads)==1
    finally:
        with SessionLocal.begin() as db:db.execute(delete(AppRuntimeState).where(AppRuntimeState.key==rs_key))
    rows=candles();rows[-4]['low']=108;rows[-1]['close']=122
    assert pattern(rows,90) is None


def test_flag_is_prepared_from_saved_bars_and_terminal_never_runs_scan(client,monkeypatch):
    from app.services import flag_pole as flag,screener_terminal as terminal,terminal_universes
    from app.services.upstox_client import UpstoxClient
    now=datetime(2026,12,3,10,tzinfo=ZoneInfo('Asia/Kolkata'))
    symbol='RELIANCE';key='NSE_EQ|FLAG_'+uuid4().hex;rs_key='flag-test-rs:'+uuid4().hex
    rows=candles()
    monkeypatch.setattr(terminal,'rs_record',lambda db:SimpleNamespace(key=rs_key,updated_at=now))
    monkeypatch.setattr(terminal,'passive_instruments',lambda:({symbol:{'instrument_key':key,'trading_symbol':symbol,'segment':'NSE_EQ'}},{},{}))
    monkeypatch.setattr(terminal_universes,'constituents',lambda universe:((symbol,),universe))
    monkeypatch.setattr(flag,'_SOURCE',None);monkeypatch.setattr(flag,'_NEXT',0)
    def forbidden(*a,**kw):raise AssertionError('No broker download or interactive pattern evaluation is allowed')
    monkeypatch.setattr(UpstoxClient,'get_historical_candles',forbidden)
    with SessionLocal.begin() as db:
        db.execute(delete(StrategyReadModel).where(StrategyReadModel.strategy_id=='flagPole'))
        db.add(AppRuntimeState(key=rs_key,payload={'as_of':'2026-12-02','ratings':{symbol:65}}))
        for row in rows:
            db.add(QueryableCandle(instrument_key=key,interval='day',bar_time=datetime.fromisoformat(row['date']).replace(tzinfo=now.tzinfo),
                open=row['close'],high=row['high'],low=row['low'],close=row['close'],volume=None,origin='upstox',
                source_event_id=uuid4().hex,observed_at=now,received_at=now,fingerprint=uuid4().hex))
    try:
        assert flag.prepare(now)
        assert not flag.prepare(now)  # bounded preparation; no repeat scan without changes/timeout
        login(client,'user')
        with monkeypatch.context() as m:
            m.setattr(flag,'pattern',forbidden);m.setattr(flag,'prepare',forbidden)
            response=client.get('/api/screeners/terminal/board?group=cash&source=flagPole')
            assert response.status_code==200,response.text
            card=response.json()['cards'][0]
            assert card['total']==1 and card['rows'][0]['watchlist']['Pole gain %']==25
            assert card['rows'][0]['rs_rating']==65
            token=response.json()['version']
            assert client.get('/api/screeners/terminal/board?group=cash&source=flagPole&version='+token).json()['status']=='unchanged'
            assert client.get('/api/scanners/flag-pole').status_code==404
        # Current RS below 60 cannot pass even before the next background scan.
        with SessionLocal.begin() as db:
            r=db.get(AppRuntimeState,rs_key);r.payload={'as_of':'2026-12-02','ratings':{symbol:59}}
        response=client.get('/api/screeners/terminal/board?group=cash&source=flagPole&refresh=true')
        assert response.json()['cards'][0]['total']==0
    finally:
        with SessionLocal.begin() as db:
            db.execute(delete(QueryableCandle).where(QueryableCandle.instrument_key==key))
            db.execute(delete(AppRuntimeState).where(AppRuntimeState.key==rs_key))
            db.execute(delete(StrategyReadModel).where(StrategyReadModel.strategy_id=='flagPole'))
