from datetime import datetime,timedelta
from sqlalchemy import select
from app.services import weekly_leadership_options as w
from app.services.weekly_leadership_pullback import daily_pullback,stock_exit,RULE_VERSION
from app.services.market_hours import IST
from tests.test_weekly_leadership_options import _db,contracts

NOW=datetime(2026,11,20,10,tzinfo=IST)

def bars():
    days=[];day=NOW.date()-timedelta(days=1)
    while len(days)<65:
        if day.weekday()<5:days.append(day)
        day-=timedelta(days=1)
    result=[dict(time=f'{d}T15:30:00+05:30',open=100,high=102,low=98,close=100) for d in reversed(days)]
    result[-6]['low']=90
    result[-1].update(open=100,low=99,high=106,close=105)
    return result

def test_completed_daily_touch_reclaim_and_confirmed_swing():
    signal,reason=daily_pullback(bars(),'2026-11-19')
    assert reason is None and signal['cash_stop']==90
    assert signal['touched_emas']==[9,21]
    assert signal['swing_confirmation_date']<signal['signal_date']
    # A current intraday candle cannot replace the previous completed confirmation.
    partial={**bars()[-1],'time':'2026-11-20T10:00:00+05:30','low':1,'close':2}
    assert daily_pullback(bars()+[partial],'2026-11-19')[0]==signal

def test_stale_signal_and_no_reclaim_are_blocked():
    assert daily_pullback(bars()[:-1],'2026-11-19')[0] is None
    data=bars();data[-1].update(low=90,close=95)
    assert daily_pullback(data,'2026-11-19')[0] is None
    data=bars();data[-6]['low']=98
    assert daily_pullback(data,'2026-11-19')[0] is None

def test_stock_exit_uses_fresh_exact_stock_quote_and_legacy_rules_remain():
    p=dict(rule_version=RULE_VERSION,cash_instrument_key='NSE_EQ|A',cash_stop=90,cash_target=110)
    q=dict(instrument_key='NSE_EQ|A',quoted_at=NOW.isoformat(),ltp=90)
    assert stock_exit(p,q,NOW)=='STOP'
    assert stock_exit(p,{**q,'ltp':110},NOW)=='TARGET'
    assert stock_exit(p,{**q,'instrument_key':'NSE_EQ|B'},NOW) is None
    assert stock_exit(p,q,NOW+timedelta(seconds=16)) is None
    assert stock_exit({**p,'rule_version':'legacy_spread'},q,NOW) is None

def inputs():
    return {'AAA':dict(cash_quote=dict(instrument_key='NSE_EQ|A',ltp=105,quoted_at=NOW.isoformat()),daily=bars(),contracts=contracts(),zones=[])}

def quote(at=NOW,bid=9.5):
    return {'105':dict(instrument_key='105',bid=bid,ask=10,ltp=bid,bid_qty=100,ask_qty=100,quoted_at=at.isoformat())}

def ready(monkeypatch):
    # Explicit current ranking for these pre-existing entry/exit lifecycle tests.
    from app.services.pnf_cash_auto import latest_completed_friday
    week=latest_completed_friday(NOW).isoformat()
    ranking={'ranking_date':week,'expected_week':week,'reason':None,
             'stocks':{s:{'tier':'Leadership','score':.25,'rank':i+1,'ranking_date':week} for i,s in enumerate(['AAA',*[f'B{n}' for n in range(1,6)]])}}
    monkeypatch.setattr('app.services.option_buying_eligibility.load_ranking',lambda *a,**k:ranking)
    monkeypatch.setattr('app.services.telegram.send_weekly_option_alert',lambda **k:None)
    db,Trade=_db()
    from app.models import PnfShortlistTradeStint as Stint
    db.scalars(select(Stint)).one().last_seen_at=NOW;db.commit()
    return db,Trade
