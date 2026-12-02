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
