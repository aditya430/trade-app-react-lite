"""Intraday read-model retention: daily history is permanent, minute data is short-lived."""
from datetime import datetime, timedelta, timezone

from app.services import candle_retention as r

NOW = datetime(2026, 12, 1, 12, tzinfo=timezone.utc)


def row(interval, age_days):
    return {"interval": interval, "bar_time": NOW - timedelta(days=age_days), "received_at": NOW}


def test_daily_weekly_monthly_are_always_kept():
    for interval in ("day", "week", "month"):
        assert r.keep(row(interval, 3650))


def test_one_minute_kept_for_two_days_and_other_intraday_for_35():
    assert r.keep(row("1minute", 1)) and not r.keep(row("1minute", 3))
    for interval in ("5minute", "5minute_complete", "15minute_complete", "1hourly_complete", "4hourly_complete"):
        assert r.keep(row(interval, 34)) and not r.keep(row(interval, 36))


def test_age_uses_receipt_time_not_wall_clock():
    old = {"interval": "1minute", "bar_time": NOW - timedelta(days=400), "received_at": NOW - timedelta(days=400)}
    assert r.keep(old)
    assert r.keep({"interval": "1minute", "bar_time": None, "received_at": NOW})


def test_prune_never_runs_in_market_hours():
    market = datetime(2026, 12, 1, 5, 0, tzinfo=timezone.utc)  # 10:30 IST, Tuesday
    assert r.in_market_hours(market)
    assert r.prune_step(lambda: (_ for _ in ()).throw(AssertionError("no DB access")), market) == 0
    assert not r.in_market_hours(datetime(2026, 12, 5, 5, 0, tzinfo=timezone.utc))  # Saturday
