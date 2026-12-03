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
    from app.services.cash_analysis_calendar import build
    calendar=build()
    day=datetime(2026,12,2).date();days=[]
    while len(days)<count:
        if calendar.session(day):days.append(day.isoformat())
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
    if change=='insufficient_history':rows=rows[-24:]
    assert pattern(rows,rating) is None


def test_intraday_breakout_and_deep_recovery_are_not_tight_flags():
    rows=candles();rows[-1].update(high=126,close=125.5)
    assert pattern(rows,90) is None


def test_pole_uses_exactly_20_sessions_before_the_high():
    rows=candles(age=20,count=42)
    at=len(rows)-21
    for row in rows[:at]:row.update(high=115.,low=110.,close=112.)
    rows[at-21].update(low=80.)  # Older low cannot manufacture a 25% pole.
    assert pattern(rows,70) is None
    rows[at-20].update(low=100.)
    assert pattern(rows[-41:],70)['Pole gain %']==25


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


@pytest.fixture
def flag_inputs(monkeypatch):
    from app.services import flag_pole as flag
    from app.services import screener_terminal as terminal
    from app.services import terminal_universes

    now = datetime(2026, 12, 3, 10, tzinfo=ZoneInfo("Asia/Kolkata"))
    names = ("APOLLOHOSP", "PNB")
    keys = {s: "NSE_EQ|FLAG_" + uuid4().hex for s in names}
    rs_key = "flag-test-rs:" + uuid4().hex
    monkeypatch.setattr(flag, "_SOURCE", None)
    monkeypatch.setattr(flag, "_NEXT", 0)
    monkeypatch.setattr(terminal, "rs_record", lambda db: SimpleNamespace(key=rs_key, updated_at=now))
    monkeypatch.setattr(
        terminal, "passive_instruments", lambda: ({s: {"instrument_key": k} for s, k in keys.items()}, {}, {})
    )
    monkeypatch.setattr(terminal_universes, "constituents", lambda universe: (names, universe))
    from app.services import terminal_boards
    monkeypatch.setattr(terminal_boards, "constituents", lambda universe: (names, universe))
    with SessionLocal.begin() as db:
        db.execute(delete(StrategyReadModel).where(StrategyReadModel.strategy_id == "flagPole"))
        db.add(AppRuntimeState(key=rs_key, payload={"as_of": "2026-12-02", "ratings": {s: 70 for s in names}}))
        for key in keys.values():
            for row in candles():
                db.add(
                    QueryableCandle(
                        instrument_key=key,
                        interval="day",
                        bar_time=datetime.fromisoformat(row["date"]).replace(hour=9, minute=15, tzinfo=now.tzinfo),
                        open=row["close"],
                        high=row["high"],
                        low=row["low"],
                        close=row["close"],
                        origin="test",
                        source_event_id=uuid4().hex,
                        fingerprint=uuid4().hex,
                        observed_at=now,
                        received_at=now,
                    )
                )
    yield now, keys, rs_key
    with SessionLocal.begin() as db:
        db.execute(delete(QueryableCandle).where(QueryableCandle.instrument_key.in_(list(keys.values()))))
        db.execute(delete(AppRuntimeState).where(AppRuntimeState.key == rs_key))
        db.execute(delete(StrategyReadModel).where(StrategyReadModel.strategy_id == "flagPole"))


def flag_rows():
    with SessionLocal() as db:
        row = db.get(StrategyReadModel, "flagPole")
        return row.watchlist_rows, row.metadata_json, row.source_at


def test_midnight_and_market_open_daily_duplicates_do_not_drop_a_stock(flag_inputs):
    from app.services import flag_pole as flag

    now, keys, _ = flag_inputs
    with SessionLocal.begin() as db:
        duplicate = candles()[-5]
        db.add(
            QueryableCandle(
                instrument_key=keys["APOLLOHOSP"],
                interval="day",
                bar_time=datetime.fromisoformat(duplicate["date"]).replace(tzinfo=now.tzinfo),
                open=duplicate["close"],
                high=500,
                low=duplicate["low"],
                close=duplicate["close"],
                origin="test",
                source_event_id=uuid4().hex,
                fingerprint=uuid4().hex,
                observed_at=now - timedelta(minutes=1),
                received_at=now - timedelta(minutes=1),
            )
        )
    assert flag.prepare(now)
    rows, metadata, _ = flag_rows()
    assert {r["symbol"] for r in rows} == set(keys)
    assert metadata["status"] == "ok"


def test_partial_after_close_refresh_preserves_complete_watchlist_without_false_drops(flag_inputs, monkeypatch):
    from app.services import flag_pole as flag
    from app.services import terminal_boards

    now, keys, rs_key = flag_inputs
    assert flag.prepare(now)
    initial, _, source = flag_rows()
    later = now.replace(hour=17, minute=23)
    with SessionLocal.begin() as db:
        db.get(AppRuntimeState, rs_key).payload = {"as_of": "2026-12-03", "ratings": {s: 70 for s in keys}}
        db.add(
            QueryableCandle(
                instrument_key=keys["PNB"],
                interval="day",
                bar_time=later.replace(hour=9, minute=15),
                open=120,
                high=123,
                low=112,
                close=120,
                origin="test",
                source_event_id=uuid4().hex,
                fingerprint=uuid4().hex,
                observed_at=later,
                received_at=later,
            )
        )
    monkeypatch.setattr(flag, "_NEXT", 0)
    assert flag.prepare(later)
    rows, metadata, current_source = flag_rows()
    assert rows == initial and current_source == source
    assert metadata["status"] == "partial"
    assert metadata["screener_diagnostics"]["current_candidates"] == 1
    card = terminal_boards.board({"id": 123, "is_admin": False, "scanner_permissions": []}, "cash", source="flagPole")[
        "cards"
    ][0]
    assert card["status"] == "partial"
    assert "APOLLOHOSP" in card["coverage_message"]
    assert "last complete" in card["coverage_message"].lower()
    # A later completed refresh can replace it normally.
    with SessionLocal.begin() as db:
        db.add(
            QueryableCandle(
                instrument_key=keys["APOLLOHOSP"],
                interval="day",
                bar_time=later.replace(hour=9, minute=15),
                open=120,
                high=123,
                low=112,
                close=120,
                origin="test",
                source_event_id=uuid4().hex,
                fingerprint=uuid4().hex,
                observed_at=later,
                received_at=later,
            )
        )
    monkeypatch.setattr(flag, "_NEXT", 0)
    assert flag.prepare(later + timedelta(minutes=6))
    rows, metadata, _ = flag_rows()
    assert len(rows) == 2 and metadata["status"] == "ok"
    assert metadata["as_of"] == "2026-12-03"


@pytest.mark.parametrize("close,high,expected",[(126,128,"Flag breakout"),(125,128,None),(124,128,None),(120,123,"Forming flag")])
def test_forming_and_confirmed_flag_breakout_states(close,high,expected):
    from app.services.flag_pole import screen
    rows=candles()
    # Append a completed breakout session after the established flag.
    day=datetime.fromisoformat(rows[-1]["date"])+timedelta(days=1)
    rows.append({"date":day.date().isoformat(),"high":high,"low":119.,"close":close})
    value=screen(rows,70)
    assert (value or {}).get("Flag status")==expected
    if expected=="Flag breakout":
        assert value["Flag as of"]==rows[-2]["date"]
        assert value["Breakout date"]==rows[-1]["date"]
        assert value["Flag high"]==125 and value["Breakout close"]==126
    assert screen(rows,59) is None


def test_flag_breakout_needs_qualifying_previous_pattern_and_invalid_bars_fail():
    from app.services.flag_pole import screen
    rows=candles()
    rows[-5]["low"]=108  # Prior flag exceeded the 12% pullback limit.
    rows.append({"date":"2026-12-03","high":128.,"low":119.,"close":126.})
    assert screen(rows,90) is None
    rows=candles()
    rows.append({"date":"2026-12-03","high":125.,"low":119.,"close":126.})
    assert screen(rows,90) is None


@pytest.mark.parametrize("prior_age",[4,20])
def test_breakout_keeps_the_full_previous_flag_age_window(prior_age):
    from app.services.flag_pole import screen
    rows=candles(age=prior_age,count=41)
    rows.append({"date":"2026-12-03","high":128.,"low":119.,"close":126.})
    value=screen(rows,70)
    assert value["Flag status"]=="Flag breakout"
    assert value["Peak age"]==prior_age+1


def test_prepared_breakout_badge_survives_public_card_projection(flag_inputs):
    from app.services import flag_pole as flag,terminal_boards
    now,keys,rs_key=flag_inputs
    later=now.replace(hour=17,minute=23)
    with SessionLocal.begin() as db:
        db.get(AppRuntimeState,rs_key).payload={"as_of":"2026-12-03","ratings":{s:70 for s in keys}}
        for symbol,key in keys.items():
            breakout=symbol=="APOLLOHOSP"
            db.add(QueryableCandle(instrument_key=key,interval="day",bar_time=later.replace(hour=9,minute=15),
                open=120,high=128 if breakout else 123,low=119 if breakout else 112,close=126 if breakout else 120,
                origin="test",source_event_id=uuid4().hex,fingerprint=uuid4().hex,observed_at=later,received_at=later))
    assert flag.prepare(later)
    card=terminal_boards.board({"id":123,"is_admin":False,"scanner_permissions":[]},"cash",source="flagPole")["cards"][0]
    assert card["status"]=="ok"
    states={r["symbol"]:r["watchlist"]["Flag status"] for r in card["rows"]}
    assert states=={"APOLLOHOSP":"Flag breakout","PNB":"Forming flag"}



def test_only_pole_lookback_changes_and_minimum_warmup_is_derived():
    from app.services.flag_pole import RULES,MIN_FLAG_BARS,FLAG_WINDOW,SCAN_WINDOW,screen
    assert RULES==dict(pole_sessions=20,minimum_pole_pct=25,minimum_peak_age=4,
        maximum_peak_age=20,maximum_pullback_pct=12,minimum_rs=60)
    assert (MIN_FLAG_BARS,FLAG_WINDOW,SCAN_WINDOW)==(25,41,42)
    assert pattern(candles(age=4,count=25),60)
    assert pattern(candles(age=4,count=24),60) is None
    previous=candles(age=4,count=25)
    previous.append({"date":"2026-12-03","high":128.,"low":119.,"close":126.})
    assert screen(previous,60)["Flag status"]=="Flag breakout"


def test_old_40_session_results_are_not_retained_after_lookback_change(flag_inputs,monkeypatch):
    from app.services import flag_pole as flag
    from app.services.strategy_read_models import publish
    now,keys,_=flag_inputs
    publish("flagPole",{"status":"ok","as_of":"2026-12-02","source_at":now.isoformat(),
        "watchlist":[{"symbol":"OLD_ONLY","price":100}],"rules":{**flag.RULES,"pole_sessions":40}})
    with SessionLocal.begin() as db:
        db.execute(delete(QueryableCandle).where(QueryableCandle.instrument_key==keys["APOLLOHOSP"]))
    assert flag.prepare(now)
    rows,metadata,_=flag_rows()
    assert metadata["rules"]["pole_sessions"]==20 and metadata["status"]=="partial"
    assert {row["symbol"] for row in rows}=={"PNB"}
    assert not metadata["screener_diagnostics"]["retained_previous"]
