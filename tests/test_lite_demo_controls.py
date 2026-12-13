"""Admission preferences never change research rules, frozen fills or other accounts."""

from copy import deepcopy
import pytest
from app.lite_accounts import service as s, worker as w, demo
from app.lite_accounts.models import Account, Position
from app.db import SessionLocal
from tests.test_demo_accounts import account, position, browser


@pytest.mark.parametrize("mode,value,expected", [("amount", 50000, 500), ("lots", 2, 150), ("lot_fraction", 0.25, 18)])
def test_demo_sizing_whole_units(mode, value, expected):
    a = account()
    p = position(a, "futuresMomentum", lot_size=75)
    setting = {
        **a.config["strategies"][p.scanner_id],
        "sizing_mode": mode,
        mode if mode != "lot_fraction" else "lot_fraction": value,
    }
    a.config = {**a.config, "strategies": {**a.config["strategies"], p.scanner_id: setting}}
    assert w.risk(a, p, [p], {"bid": 100, "ask": 100}, s.now(), pending_orders=[]) == expected


def test_duplicate_toggle_is_account_scoped_and_exit_remains_allowed():
    a = account()
    p = position(a, "futuresMomentum")
    other = position(a, "weeklyMomentum12m", entry_quantity=20)
    other.status = "open"
    with pytest.raises(ValueError, match="Duplicate stock"):
        w.risk(a, p, [p, other], {"ask": 100}, s.now(), pending_orders=[])
    b = account("B")
    other.account_id = b.id
    assert w.risk(a, p, [p, other], {"ask": 100}, s.now(), pending_orders=[]) == 20
    other.account_id = a.id
    a.config = {**a.config, "prevent_duplicate_stocks": False}
    assert w.risk(a, p, [p, other], {"ask": 100}, s.now(), pending_orders=[]) == 20


def test_reservation_serialization_blocks_same_stock():
    a = account()
    p = position(a, "futuresMomentum")
    q = position(a, "weeklyMomentum12m")
    assert w.reserve(a, p, "BUY", 20, 100)
    with pytest.raises(ValueError, match="Duplicate stock"):
        w.reserve(a, q, "BUY", 20, 100)


def test_rollover_option_affects_new_admission_only():
    a = account(new_trades_only=True)
    p = position(a, "futuresMomentum")
    frozen = deepcopy(p.payload)
    p.payload = {**p.payload, "source": {**p.payload["source"], "roll_count": 1}}
    with pytest.raises(ValueError, match="rollover"):
        w.risk(a, p, [p], {"ask": 100}, s.now(), pending_orders=[])
    assert p.payload["reference_price"] == frozen["reference_price"]
    with SessionLocal.begin() as db:
        row = db.get(Position, p.id)
        row.payload = {**row.payload, "entry_quantity": 20}
        row.status = "open"
    assert w.reserve(a, p, "SELL", 20, 100, "ORIGINAL_EXIT")


def test_fractional_demo_fill_and_frozen_cost(browser):
    a = account()
    s.save(
        {"config": {"strategies": {"futuresMomentum": {"sizing_mode": "lot_fraction", "lot_fraction": 0.25}}}},
        "test",
        a.id,
    )
    with SessionLocal.begin() as db:
        db.get(Account, a.id).armed = True
    with SessionLocal() as db:
        a = db.get(Account, a.id)
    p = position(a, "futuresMomentum", lot_size=75)
    adapter = demo.Demo(a)
    intent = w.reserve(a, p, "BUY", 18, 100)
    w.submit(adapter, intent)
    w.reconcile(a, adapter)
    with SessionLocal() as db:
        row = db.get(Position, p.id)
        assert row.status == "open" and row.payload["entry_quantity"] == 18
        assert row.payload["fractional_demo_sizing"]
    assert browser.clicks[0][1]["quantity"] == 18


def test_settings_reject_fraction_on_live_and_invalid_fraction():
    a = account()
    for value in (-1, 0, float("nan"), True):
        with pytest.raises(ValueError):
            s.save({"config": {"strategies": {"futuresMomentum": {"lot_fraction": value}}}}, "test", a.id)


def test_same_day_reclaim_demo_admission_ends_at_1530_even_for_fresh_signal():
    from datetime import datetime,timedelta
    from zoneinfo import ZoneInfo
    from app.lite_accounts.domain import fresh_signal
    t=datetime(2026,11,19,15,29,40,tzinfo=ZoneInfo('Asia/Kolkata'))
    row={'entry_at':t.isoformat(),'entry_mode':'same_day_ema_reclaim','execution_basis':'live_quote_paper'}
    enabled=(t-timedelta(minutes=2)).isoformat()
    assert fresh_signal(row,enabled,t+timedelta(seconds=5),90)
    assert not fresh_signal(row,enabled,t.replace(minute=30,second=0),90)


def test_cash_candle_sl_is_display_metadata_not_an_intraday_futures_stop():
    from datetime import datetime
    from zoneinfo import ZoneInfo
    from app.lite_accounts.domain import mark_and_reason
    now=datetime(2026,12,14,10,tzinfo=ZoneInfo('Asia/Kolkata'))
    p={'symbol':'TEST','scanner_id':'leaderPullback21','option':False,'future':True,'direction':1,'instrument_key':'NSE_FO|TEST','source':{},'sizing':{'cost_per_roundtrip':0,'lots':1},'entry_quantity':50,'exit_quantity':0,'entry_value':10000,'exit_value':0,'cash_stop_price':97,'stop_rule':'cash_candle_low_close_v1','lot_size':50}
    q={'instrument_key':'NSE_FO|TEST','bid':90,'ask':90.1,'quoted_at':now.isoformat()}
    assert mark_and_reason(p,q,None,now) is None
    assert mark_and_reason(p,q,{'exit_reason':'bounce_candle_low_close'},now)=='SOURCE_bounce_candle_low_close'


def test_atr_trailing_exit_follows_the_verified_source_not_intraday_cash_levels():
    from datetime import datetime
    from zoneinfo import ZoneInfo
    from app.lite_accounts.domain import mark_and_reason
    now=datetime(2026,12,14,10,tzinfo=ZoneInfo('Asia/Kolkata'))
    p={'symbol':'TEST','scanner_id':'leaderPullback21','option':False,'future':True,'direction':1,'instrument_key':'NSE_FO|TEST','source':{'trailing_rule':'cash_atr_2r_close_v1'},'sizing':{'cost_per_roundtrip':0,'lots':1},'entry_quantity':50,'exit_quantity':0,'entry_value':10000,'exit_value':0,'cash_stop_price':95,'cash_trailing_stop_price':111,'stop_rule':'cash_candle_low_close_v1','lot_size':50}
    q={'instrument_key':'NSE_FO|TEST','bid':90,'ask':90.1,'quoted_at':now.isoformat()}
    assert mark_and_reason(p,q,None,now) is None
    assert mark_and_reason(p,q,{'exit_reason':'atr_trailing_close'},now)=='SOURCE_atr_trailing_close'
