"""Daily-only Cash chart repair; fake provider and isolated archive database."""
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
import requests
from sqlalchemy import select, func

from tests.test_market_archive import archive, drain, NOW
from tests.test_market_history_download import history, Client, payload
from app.models import QueryableCandle as Candle, CandleRollupDirty, MarketHistoryJob as Job, MarketHistoryTask as Task
from app.services import cash_chart_history as cash
from app.services.market_archive import history_store as store

KEY='NSE_EQ|ABC'
FIRST=date(2026,11,16); LAST=date(2026,11,17)


@pytest.fixture
def saved(history,monkeypatch):
    for model in (Candle,CandleRollupDirty):model.__table__.create(history.engine,checkfirst=True)
    monkeypatch.setattr(cash,'bounds',lambda years,now:(FIRST,LAST))
    monkeypatch.setattr('app.services.candle_cache.get_cached_candle_snapshot',lambda *args:None)
    monkeypatch.setattr('app.services.market_hours.saved_exchange_holidays',lambda:set())
    return history


def tick(a,client,now=NOW,owner='cash-owner'):
    return cash.step(owner,now,factory=a.factory,client_factory=lambda:client,force=True,clock_fn=lambda:now)


def seed(a,days):
    with a.factory() as db,db.begin():
        for day in days:
            at=datetime.combine(day,datetime.min.time(),cash.IST)
            db.add(Candle(instrument_key=KEY,interval='day',bar_time=at,open=100,high=102,low=99,close=101,
                volume=1000,origin='provider',source_event_id=str(day),fingerprint=str(day),observed_at=NOW,received_at=NOW))


def test_ranges_never_fetch_stored_sessions_and_are_bounded():
    ranges=cash.missing_ranges(date(2016,1,1),date(2026,1,1),{date(2020,2,3)})
    assert all((b-a).days<=364 and a.weekday()<5 and b.weekday()<5 for a,b in ranges)
    assert all(not a<=date(2020,2,3)<=b for a,b in ranges)
    assert not cash.missing_ranges(FIRST,LAST,[],[(FIRST,LAST)])
    assert not cash.missing_ranges(date(2026,11,14),date(2026,11,15),[])


def test_bounds_completed_session_and_leap_year(monkeypatch):
    monkeypatch.setattr('app.services.market_hours.saved_exchange_holidays',lambda:set())
    assert cash.bounds(3,datetime(2024,2,29,5,tzinfo=timezone.utc))==(date(2021,2,28),date(2024,2,28))
    for value in (True,2,11,'5',5.0):
        with pytest.raises(ValueError):cash.bounds(value,NOW)


def test_saved_reads_do_not_queue_or_contact_provider(saved):
    a=saved;seed(a,[FIRST,LAST])
    rows,info=cash.read(KEY,1,NOW,factory=a.factory)
    assert len(rows)==2 and info['state']=='ready'
    assert cash.request(KEY,'ABC',1,NOW,factory=a.factory)['state']=='ready'
    with a.factory() as db:assert db.scalar(select(func.count()).select_from(Job))==0


def test_shared_job_only_downloads_missing_daily_gap_and_keeps_bulk_control(saved):
    a=saved;seed(a,[FIRST]);client=Client()
    bulk,_=store.create('admin',NOW,FIRST,LAST,factory=a.factory)
    first=cash.request(KEY,'ABC',1,NOW,factory=a.factory)
    assert cash.request(KEY,'ABC',1,NOW,factory=a.factory)['job_id']==first['job_id']
    tick(a,client);assert not client.calls
    tick(a,client);tick(a,client)
    assert client.calls==[(KEY,'day',str(LAST),str(LAST))]
    assert store.current(a.factory)['id']==bulk
    rows,info=cash.read(KEY,1,NOW,factory=a.factory)
    assert len(rows)==2 and info['state']=='ready'
    tick(a,client);assert len(client.calls)==1


def test_archive_originals_are_reused_without_login(saved):
    a=saved
    import importlib
    capture=importlib.import_module("app.services.market_archive.capture")
    capture.capture_rest(f'/historical-candle/{KEY}/day/{LAST}/{FIRST}',payload(KEY,'day',str(FIRST),str(LAST)),observed_at=NOW.timestamp(),received_at=NOW.timestamp())
    drain(a)
    with a.factory() as db,db.begin():db.query(Candle).delete()
    client=Client();client.access_token=''
    cash.request(KEY,'ABC',1,NOW,factory=a.factory);tick(a,client)
    assert not client.calls
    assert cash.read(KEY,1,NOW,factory=a.factory)[1]['state']=='ready'


def test_empty_history_is_checkpointed_and_never_auto_retried(saved):
    a=saved;client=Client(lambda *args:{'status':'success','data':{'candles':[]}})
    cash.request(KEY,'ABC',1,NOW,factory=a.factory)
    tick(a,client);tick(a,client);tick(a,client)
    assert cash.coverage(KEY,1,NOW,factory=a.factory)['state']=='no_history'
    assert not cash.request(KEY,'ABC',1,NOW,factory=a.factory)['pending']
    assert len(client.calls)==1


def test_expired_login_does_not_repeat_provider_calls_until_token_changes(saved):
    def denied(*args):
        response=requests.Response();response.status_code=401
        raise requests.HTTPError('redacted',response=response)
    a=saved;client=Client(denied)
    cash.request(KEY,'ABC',1,NOW,factory=a.factory)
    tick(a,client);tick(a,client)
    assert cash.status(KEY,factory=a.factory)['state']=='waiting_login'
    tick(a,client,NOW+timedelta(seconds=61));assert len(client.calls)==1
    client.access_token='new token';client.answer=payload
    tick(a,client,NOW+timedelta(seconds=122));assert len(client.calls)==2


def test_another_importer_fills_gap_before_fetch_so_no_duplicate(saved):
    a=saved;client=Client();cash.request(KEY,'ABC',1,NOW,factory=a.factory)
    tick(a,client);seed(a,[FIRST,LAST]);tick(a,client);tick(a,client)
    assert not client.calls
    assert cash.coverage(KEY,1,NOW,factory=a.factory)['state']=='ready'


def test_other_worker_cannot_consume_leased_queue(saved):
    a=saved;client=Client();cash.request(KEY,'ABC',1,NOW,factory=a.factory)
    tick(a,client)
    assert tick(a,client,owner='other') is None
    assert not client.calls


def test_ten_year_daily_read_exceeds_old_540_day_limit_and_rolls_up(saved,monkeypatch):
    a=saved;monkeypatch.setattr(cash,'bounds',lambda years,now:(date(2016,1,1),LAST))
    seed(a,[date(2016,1,4),date(2020,1,6),LAST])
    rows,info=cash.read(KEY,10,NOW,factory=a.factory)
    assert len(rows)==3 and rows[0][0].startswith('2016-01-04')
    assert info['years']==10 and not info['has_older']
    weekly,_=cash.read(KEY,10,NOW,'1W',factory=a.factory)
    assert len(weekly)==3


def test_ten_year_download_uses_bounded_daily_ranges_once(saved,monkeypatch):
    a=saved;monkeypatch.setattr(cash,'bounds',lambda years,now:(date(2016,11,18),LAST))
    client=Client();cash.request(KEY,'ABC',10,NOW,factory=a.factory)
    for _ in range(15):tick(a,client)
    assert 10<=len(client.calls)<=11
    assert all(interval=='day' and (date.fromisoformat(end)-date.fromisoformat(begin)).days<=364
        for _,interval,begin,end in client.calls)
    rows,info=cash.read(KEY,10,NOW,factory=a.factory)
    assert len(rows)>2500 and rows[0][0].startswith('2016') and info['state']=='ready'
    assert cash.request(KEY,'ABC',10,NOW,factory=a.factory)['state']=='ready'
    tick(a,client);assert len(client.calls)<=11


def test_reconnect_can_resume_immediately_without_retrying_same_bad_token(saved):
    a=saved;client=Client();client.access_token=''
    cash.request(KEY,'ABC',1,NOW,factory=a.factory);tick(a,client);tick(a,client)
    assert not client.calls
    client.access_token='reconnected token'
    assert cash.request(KEY,'ABC',1,NOW+timedelta(seconds=1),retry=True,factory=a.factory)['pending']
    tick(a,client,NOW+timedelta(seconds=1))
    assert len(client.calls)==1


def test_ema_warmup_reuses_at_most_251_saved_sessions_without_expanding_coverage(saved):
    a=saved
    days=[];day=LAST
    while len(days)<300:
        if day.weekday()<5:days.append(day)
        day-=timedelta(days=1)
    seed(a,days)
    normal,normal_info=cash.read(KEY,1,NOW,factory=a.factory)
    warmed,info=cash.read(KEY,1,NOW,factory=a.factory,warmup_sessions=251)
    assert len(normal)==2 and len(warmed)==251
    assert info['warmup_sessions']==249
    assert info['saved_candles']==normal_info['saved_candles']==2
    assert info['requested_from']==str(FIRST) and info['available_from']==str(FIRST)
    with a.factory() as db:
        assert db.scalar(select(func.count()).select_from(Job))==0
        assert db.scalar(select(func.count()).select_from(Candle))==300
