"""Lite EMA analysis shares ingestion/worker budgets and never creates a book."""
from datetime import datetime,timedelta,timezone
from types import SimpleNamespace
from sqlalchemy import delete,select
from app.db import SessionLocal
from app.models import AppRuntimeState,QueryableCandle
from app.services.market_data_store import IST


def test_ema_is_terminal_only_and_preserves_lite_research_boundaries():
    from app.lite_access import RESEARCH,SCREENERS
    from app.services.strategy_catalog import STRATEGIES,BY_ID,ROUTES
    from app.services.terminal_catalog import allowed
    assert 'emaScanner' not in RESEARCH|SCREENERS
    assert 'emaScanner' not in {row['id'] for row in STRATEGIES}
    assert 'emaScanner' not in ROUTES.values() and not BY_ID['emaScanner']['positions']
    source=next(row for row in allowed({'id':431,'is_admin':False,'scanner_permissions':[]}) if row['id']=='emaScanner')
    assert source['cash_only'] and source['chart_timeframe']=='1D'


def test_day_end_check_is_bounded_without_a_new_worker(monkeypatch):
    from app.services import ema_screener as ema,ema_screener_live as live
    calls=[];now=datetime(2026,12,15,18,tzinfo=IST)
    monkeypatch.setattr(live,'_DAILY_NEXT',None)
    monkeypatch.setattr(ema,'prepare',lambda now:calls.append(now) or True)
    assert not live.refresh_completed(now.replace(hour=17))
    assert live.refresh_completed(now)
    assert not live.refresh_completed(now+timedelta(minutes=14))
    assert live.refresh_completed(now+timedelta(minutes=15))
    assert len(calls)==2


def test_recent_canonical_corrections_invalidate_ema_once_but_identical_ohlc_does_not():
    from app.services import candle_projection as projection,ema_screener_revision as revision
    now=datetime.now(timezone.utc);key='NSE_EQ|EMA_REVISION_TEST'
    bar=dict(instrument_key=key,interval='day',bar_time=now-timedelta(days=1),open=100,high=110,low=90,
        close=101,volume=1000,origin='provider',source_event_id='ema-rev-1',fingerprint='101',
        observed_at=now,received_at=now,updated_at=now)
    try:
        with SessionLocal.begin() as db:
            db.execute(delete(QueryableCandle).where(QueryableCandle.instrument_key==key))
            db.execute(delete(AppRuntimeState).where(AppRuntimeState.key==revision.STATE))
            revision.changed(db,[SimpleNamespace(instrument_key=key,interval='day',bar_time=now-timedelta(days=601),updated_at=now)],now)
            assert revision.recent_daily_revision(db) is None
            assert projection.upsert(db,[bar],dirty=False)==1
        with SessionLocal() as db:first=revision.recent_daily_revision(db)
        assert first==now
        later=now+timedelta(seconds=1)
        with SessionLocal.begin() as db:
            projection.upsert(db,[{**bar,'observed_at':later,'received_at':later,'updated_at':later}],dirty=False)
        with SessionLocal() as db:assert revision.recent_daily_revision(db)==first
        later+=timedelta(seconds=1)
        with SessionLocal.begin() as db:
            projection.upsert(db,[{**bar,'close':102,'fingerprint':'102','observed_at':later,'received_at':later,'updated_at':later}],dirty=False)
        with SessionLocal() as db:assert revision.recent_daily_revision(db)==later
    finally:
        with SessionLocal.begin() as db:
            db.execute(delete(QueryableCandle).where(QueryableCandle.instrument_key==key))
            db.execute(delete(AppRuntimeState).where(AppRuntimeState.key==revision.STATE))


def test_api_cache_separates_ema_period_state_and_tier(monkeypatch):
    from app import terminal_api as api
    from app.services.analysis_cache import ReadCache
    calls=[]
    monkeypatch.setattr(api,'BOARD_CACHE',ReadCache(8,name='ema-filter-test'))
    monkeypatch.setattr(api.service,'allowed_sources',lambda user:[{'id':'emaScanner'}])
    def board(user,group,**options):
        calls.append(options);return {'status':'ok','version':str(len(calls)),'filters':options}
    monkeypatch.setattr(api.service,'board',board)
    request=SimpleNamespace(state=SimpleNamespace(user={'id':431,'is_admin':False}))
    first=api.board(request,'cash',source='emaScanner',ema_period=10,ema_state='near')
    assert api.board(request,'cash',source='emaScanner',ema_period=10,ema_state='near')['version']==first['version']
    second=api.board(request,'cash',source='emaScanner',ema_period=50,ema_state='bounce')
    assert second['version']!=first['version'] and len(calls)==2
    assert second['filters']['ema_period']==50 and second['filters']['ema_state']=='bounce'
