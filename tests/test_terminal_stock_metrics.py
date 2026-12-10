from datetime import date,timedelta
import pytest
from app.services.terminal_stock_metrics import calculate


def candles(count=64):
    day=date(2026,8,1);rows=[]
    while len(rows)<count:
        if day.weekday()<5:
            n=len(rows);rows.append({'date':str(day),'high':102+n,'low':99+n,'close':100+n,'volume':200 if n>=count-10 else 100})
        day+=timedelta(days=1)
    return rows


def test_stock_metrics_have_explicit_denominators_and_warmup():
    rows=candles();result=calculate(rows)
    assert result['momentum_3m_pct']==pytest.approx(63)
    assert result['volume_10d_vs_avg_pct']==200
    assert result['range_10w_low']==113 and result['range_10w_high']==165
    assert result['range_10w_pct']==pytest.approx((165/113-1)*100)
    short=calculate(rows[-10:])
    assert all(short[key] is None for key in ('momentum_3m_pct','range_10w_pct','volume_10d_vs_avg_pct'))


def test_missing_volume_zero_baseline_and_interrupted_dates_remain_unavailable():
    rows=candles();rows[-1]['volume']=None
    assert calculate(rows)['volume_10d_vs_avg_pct'] is None
    for row in rows:row['volume']=0
    assert calculate(rows)['volume_10d_vs_avg_pct'] is None
    rows[0]['date']='2020-01-01'
    assert calculate(rows)['momentum_3m_pct'] is None


def test_completed_daily_studies_volume_denominators_and_strict_warmup():
    rows=candles(251)
    result=calculate(rows,studies=True)
    assert result['average_volume_10d']==200
    assert result['average_volume_20d']==150
    assert result['rvol20']==pytest.approx(200/145)
    assert result['rsi14']==100
    assert result['ema20']==pytest.approx(rows[-1]['close']-9.5)
    assert result['ema50']==pytest.approx(rows[-1]['close']-24.5)
    assert calculate(rows[-100:],studies=True)['ema20'] is None
    assert calculate(rows[-250:],studies=True)['ema50'] is None
    assert calculate(rows[-70:],studies=True)['rsi14'] is None
    assert calculate(rows)['ema50'] is None # legacy small metric read remains cheap


def test_missing_volume_gaps_and_flat_rsi_do_not_manufacture_values():
    rows=candles(251)
    for row in rows:row['close']=100
    assert calculate(rows,studies=True)['rsi14']==50
    rows[-1]['volume']=None
    result=calculate(rows,studies=True)
    assert result['average_volume_20d'] is None and result['rvol20'] is None
    rows[-251]['date']='2020-01-01'
    assert calculate(rows,studies=True)['ema50'] is None


def test_visible_studies_read_one_bounded_canonical_query_and_reuse_scalar_cache(monkeypatch):
    from datetime import datetime,time,timezone
    from sqlalchemy import event
    from app.db import SessionLocal
    from app.models import QueryableCandle
    from app.services import terminal_stock_metrics as metrics
    monkeypatch.setattr(metrics,'_CACHE',metrics.OrderedDict())
    key='NSE_EQ|TERMINAL-STUDIES-TEST'
    rows=candles(300);stamp=datetime(2026,12,10,tzinfo=timezone.utc)
    with SessionLocal() as db,db.begin():
        db.query(QueryableCandle).filter(QueryableCandle.instrument_key==key).delete()
        db.add_all([QueryableCandle(instrument_key=key,interval='day',bar_time=datetime.combine(date.fromisoformat(row['date']),time(0),timezone.utc),
            open=row['close'],high=row['high'],low=row['low'],close=row['close'],volume=row['volume'],origin='provider',
            source_event_id='terminal-studies-test',fingerprint='terminal-studies-test',observed_at=stamp,received_at=stamp) for row in rows])
    calls=[]
    with SessionLocal() as db:
        engine=db.get_bind()
        def capture(conn,cursor,statement,parameters,*args):
            if 'FROM unnest' in statement:calls.append(parameters)
        event.listen(engine,'before_cursor_execute',capture)
        try:
            end=date.fromisoformat(rows[-1]['date'])
            first=metrics.read(db,{'TEST':key},end,studies=True)['TEST']
            assert first['ema50']==pytest.approx(rows[-1]['close']-24.5)
            assert first['rsi14']==100 and first['average_volume_10d']==200
            assert calls[-1]['bar_limit']==251 and calls[-1]['keys']==[key]
            assert metrics.read(db,{'TEST':key},end,studies=True)['TEST']==first
            assert len(calls)==1
            assert not any(isinstance(v,list) for v in first.values()) # scalar memo only
            metrics.read(db,{'TEST':key},end)
            assert calls[-1]['bar_limit']==70 and len(calls)==2
        finally:event.remove(engine,'before_cursor_execute',capture)
    with SessionLocal() as db,db.begin():db.query(QueryableCandle).filter(QueryableCandle.instrument_key==key).delete()
