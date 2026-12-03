"""Saved high screens: exact windows, bounded refresh and corrected history."""

import asyncio
from copy import deepcopy
from datetime import date, datetime, time, timedelta
from uuid import uuid4
from zoneinfo import ZoneInfo

import httpx
import pytest
from sqlalchemy import delete, event

from app.db import SessionLocal
from app.models import AppRuntimeState, QueryableCandle, StrategyReadModel
from app.services import high_breakouts as high

IST = ZoneInfo("Asia/Kolkata")
NOW = datetime(2026, 12, 3, 16, tzinfo=IST)


def add(db, key, day, *, top=100, close=99, at=None, revision=None):
    at = at or datetime.combine(day, time(9, 15), IST)
    revision = revision or NOW - timedelta(minutes=2)
    db.add(
        QueryableCandle(
            instrument_key=key,
            interval="day",
            bar_time=at,
            open=close,
            high=top,
            low=min(close, top) - 1,
            close=close,
            volume=None,
            observed_at=revision,
            received_at=revision,
            updated_at=revision,
            source_event_id=uuid4().hex,
            fingerprint=uuid4().hex,
            origin="provider",
        )
    )


@pytest.fixture
def saved(monkeypatch):
    from app.services import market_hours, terminal_boards, terminal_universes
    from app.services import screener_terminal as terminal

    key = "NSE_EQ|HIGH_" + uuid4().hex
    monkeypatch.setattr(high, "_NEXT", 0)
    monkeypatch.setattr(high, "_CUTOFF", None)
    monkeypatch.setattr(market_hours, "saved_exchange_holidays", lambda: set())
    monkeypatch.setattr(
        terminal,
        "passive_instruments",
        lambda: ({"TEST": {"instrument_key": key, "trading_symbol": "TEST", "segment": "NSE_EQ"}}, {}, {}),
    )
    for module in (terminal_universes, terminal_boards):
        monkeypatch.setattr(module, "constituents", lambda universe: (("TEST",), universe))
    # Every provider transport is forbidden, including instrument discovery.
    import requests

    monkeypatch.setattr(
        requests.sessions.Session, "request", lambda *a, **kw: pytest.fail("Saved screeners cannot contact a provider")
    )
    with SessionLocal.begin() as db:
        db.execute(delete(AppRuntimeState).where(AppRuntimeState.key == high.STATE))
        db.execute(delete(StrategyReadModel).where(StrategyReadModel.strategy_id.in_(high.IDS)))
        for day in high.expected_sessions(NOW.date() - timedelta(weeks=52), NOW.date(), set()):
            add(db, key, day)
        add(db, key, date(2020, 1, 2))
        add(db, key, NOW.date(), top=115, close=110)
    yield key
    with SessionLocal.begin() as db:
        db.execute(delete(QueryableCandle).where(QueryableCandle.instrument_key == key))
        db.execute(delete(AppRuntimeState).where(AppRuntimeState.key == high.STATE))
        db.execute(delete(StrategyReadModel).where(StrategyReadModel.strategy_id.in_(high.IDS)))


def results():
    with SessionLocal() as db:
        return {sid: db.get(StrategyReadModel, sid).watchlist_rows for sid in high.IDS}


def state(key):
    with SessionLocal() as db:
        return db.get(AppRuntimeState, high.STATE).payload["instruments"][key]


def refresh(monkeypatch, now):
    monkeypatch.setattr(high, "_NEXT", 0)
    monkeypatch.setattr(high, "_CUTOFF", None)
    return high.prepare(now)


def test_saved_highs_exclude_breakout_candle_and_label_ath_coverage(saved):
    assert high.prepare(NOW)
    rows = results()
    assert rows["high52Breakout"][0]["Prior 52-week high"] == 100
    assert rows["athBreakout"][0]["Prior saved high"] == 100
    assert rows["athBreakout"][0]["History from"] == "2020-01-02"
    assert rows["athBreakout"][0]["History sessions"] > 240
    assert rows["athBreakout"][0]["History coverage"] == "Saved history only; lifetime unverified"
    assert rows["athBreakout"][0]["Breakout date"] == str(NOW.date())


def test_ath_uses_all_saved_years_not_only_the_last_year(saved):
    with SessionLocal.begin() as db:
        row = db.get(QueryableCandle, (saved, "day", datetime(2020, 1, 2, 9, 15, tzinfo=IST)))
        row.high = 200
    assert high.prepare(NOW)
    assert len(results()["high52Breakout"]) == 1 and results()["athBreakout"] == []


@pytest.mark.parametrize("close", [100, 99])
def test_equal_highs_and_wicks_are_not_confirmed_close_breakouts(saved, close):
    with SessionLocal.begin() as db:
        row = db.get(QueryableCandle, (saved, "day", datetime.combine(NOW.date(), time(9, 15), IST)))
        row.close = close
        row.open = close
        row.low = close - 1
        row.high = 120
    high.prepare(NOW)
    assert all(not rows for rows in results().values())


def test_missing_session_cannot_masquerade_as_52_week_coverage(saved):
    with SessionLocal.begin() as db:
        db.execute(
            delete(QueryableCandle).where(
                QueryableCandle.instrument_key == saved,
                QueryableCandle.bar_time == datetime(2026, 8, 10, 9, 15, tzinfo=IST),
            )
        )
    high.prepare(NOW)
    assert results()["high52Breakout"] == [] and len(results()["athBreakout"]) == 1


def test_short_history_only_qualifies_as_explicitly_scoped_saved_high(saved):
    with SessionLocal.begin() as db:
        db.execute(
            delete(QueryableCandle).where(
                QueryableCandle.instrument_key == saved, QueryableCandle.bar_time < datetime(2026, 12, 1, tzinfo=IST)
            )
        )
    high.prepare(NOW)
    assert results()["high52Breakout"] == []
    row = results()["athBreakout"][0]
    assert row["History from"] == "2026-12-01" and row["History sessions"] == 3


def test_unfinished_today_and_future_candles_are_excluded(saved, monkeypatch):
    with SessionLocal.begin() as db:
        add(db, saved, date(2027, 1, 4), top=1000, close=999)
    high.prepare(NOW.replace(hour=10))
    assert results()['athBreakout'][0]['High status'] == 'Near ATH'
    assert all(not rows or rows[0]["High status"].startswith("Near ") for rows in results().values())
    assert all(not rows or rows[0]["Scan date"] == "2026-12-02" and rows[0]["Breakout date"] is None for rows in results().values())
    refresh(monkeypatch, NOW)
    assert len(results()["athBreakout"]) == 1
    assert results()["athBreakout"][0]["Prior saved high"] == 100


def test_new_observation_wins_duplicate_midnight_open_stamps(saved):
    with SessionLocal.begin() as db:
        row = db.get(QueryableCandle, (saved, "day", datetime(2026, 8, 10, 9, 15, tzinfo=IST)))
        row.high = 500
        add(db, saved, date(2026, 8, 10), at=datetime(2026, 8, 10, tzinfo=IST), revision=NOW - timedelta(minutes=1))
    high.prepare(NOW)
    assert results()["athBreakout"][0]["Prior saved high"] == 100
    assert (
        state(saved)["summary"]["history_count"]
        == len(high.expected_sessions(NOW.date() - timedelta(weeks=52), NOW.date(), set())) + 2
    )


def test_unchanged_history_and_process_restart_do_not_reaggregate(saved, monkeypatch):
    high.prepare(NOW)
    snapshots = results()
    queries = []

    def capture(conn, cursor, statement, *args):
        queries.append(statement)

    with SessionLocal() as db:
        bind = db.get_bind()
    event.listen(bind, "before_cursor_execute", capture)
    try:
        assert not high.prepare(NOW + timedelta(seconds=30))
        assert not refresh(monkeypatch, NOW + timedelta(seconds=40))  # Another process's persisted backoff.
        assert not any("queryable_candles" in q for q in queries)
        queries.clear()
        assert refresh(monkeypatch, NOW + timedelta(minutes=6))
    finally:
        event.remove(bind, "before_cursor_execute", capture)
    assert any("ORDER BY updated_at DESC LIMIT 1" in q for q in queries)
    assert not any("WITH daily AS" in q for q in queries)
    assert results() == snapshots
    assert all("payload" not in q for q in queries if q.lstrip().startswith("UPDATE app_runtime_state"))


def test_new_session_updates_ath_incrementally(saved, monkeypatch):
    high.prepare(NOW)
    count = state(saved)["summary"]["history_count"]
    tomorrow = NOW + timedelta(days=1)
    with SessionLocal.begin() as db:
        add(db, saved, tomorrow.date(), top=125, close=120, revision=tomorrow - timedelta(minutes=1))
    assert refresh(monkeypatch, tomorrow)
    value = state(saved)
    assert value["full_rebuild"] is False and value["summary"]["history_count"] == count + 1
    assert results()["athBreakout"][0]["Prior saved high"] == 115
    assert results()["high52Breakout"][0]["Prior 52-week high"] == 115


def test_old_correction_rebuilds_only_changed_instrument(saved, monkeypatch):
    high.prepare(NOW)
    later = NOW + timedelta(minutes=6)
    with SessionLocal.begin() as db:
        row = db.get(QueryableCandle, (saved, "day", datetime(2020, 1, 2, 9, 15, tzinfo=IST)))
        row.high = 500
        row.updated_at = later - timedelta(seconds=1)
    refresh(monkeypatch, later)
    assert state(saved)["full_rebuild"] is True
    assert results()["athBreakout"] == [] and len(results()["high52Breakout"]) == 1


def test_older_backfill_changes_ath_coverage_and_level(saved, monkeypatch):
    high.prepare(NOW)
    later = NOW + timedelta(minutes=6)
    with SessionLocal.begin() as db:
        add(db, saved, date(2010, 1, 4), top=300, close=299, revision=later - timedelta(seconds=1))
    refresh(monkeypatch, later)
    assert state(saved)["summary"]["history_from"] == "2010-01-04"
    assert state(saved)["summary"]["prior_high"] == 300 and not results()["athBreakout"]


def test_calendar_change_rechecks_coverage_without_candle_change(saved, monkeypatch):
    from app.services import market_hours

    holiday = date(2026, 8, 10)
    with SessionLocal.begin() as db:
        db.execute(
            delete(QueryableCandle).where(
                QueryableCandle.instrument_key == saved,
                QueryableCandle.bar_time == datetime.combine(holiday, time(9, 15), IST),
            )
        )
    high.prepare(NOW)
    assert results()["high52Breakout"] == []
    monkeypatch.setattr(market_hours, "saved_exchange_holidays", lambda: {str(holiday)})
    refresh(monkeypatch, NOW + timedelta(seconds=30))
    assert len(results()["high52Breakout"]) == 1


def test_bad_ohlc_never_creates_a_high_breakout(saved):
    with SessionLocal.begin() as db:
        row = db.get(QueryableCandle, (saved, "day", datetime(2026, 8, 10, 9, 15, tzinfo=IST)))
        row.low = 101
    high.prepare(NOW)
    assert all(not rows for rows in results().values())


def test_stale_current_daily_candle_removes_old_breakouts(saved, monkeypatch):
    high.prepare(NOW)
    refresh(monkeypatch, NOW + timedelta(days=1))
    assert all(not rows for rows in results().values())


def test_api_only_reads_prepared_candidates_without_trades_or_scans(saved, monkeypatch):
    from app.api_server import app
    from app.services import app_auth
    from app.services import strategy_read_models as models
    from app.services.strategy_catalog import STRATEGIES

    high.prepare(NOW)
    before = deepcopy(results())
    user = {"id": 93782, "username": "high-screen-test", "is_admin": False, "scanner_permissions": []}
    monkeypatch.setattr(app_auth, "verify_token", lambda token: user if token == "test" else None)
    monkeypatch.setattr(high, "prepare", lambda *a, **kw: pytest.fail("GET cannot prepare a screener"))
    monkeypatch.setattr(high, "summarize", lambda *a, **kw: pytest.fail("GET cannot aggregate history"))
    assert not set(high.IDS) & {r["id"] for r in STRATEGIES}
    assert not set(high.IDS) & set(models.ALIASES.values())

    async def read():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test", headers={"Authorization": "Bearer test"}
        ) as client:
            for identity in high.IDS:
                response = await client.get(
                    "/api/screeners/terminal/board?group=cash&source=" + identity + "&refresh=true"
                )
                assert response.status_code == 200, response.text
                row = response.json()["cards"][0]["rows"][0]
                assert row["watchlist"]["History sessions"] > 240
                assert "entry" not in row and "stop" not in row and "target" not in row
                assert (await client.get("/api/scanners/" + identity)).status_code == 404
            assert (await client.get("/api/dashboard/summary")).status_code in (403, 404)
            assert (
                await client.get("/api/screeners/terminal/sources", headers={"Authorization": ""})
            ).status_code == 401

    asyncio.run(read())
    assert results() == before


def test_current_year_broker_calendar_does_not_make_prior_christmas_a_gap(saved, monkeypatch):
    from app.services import market_hours
    from app.services.cash_analysis_calendar import reference

    monkeypatch.setattr(market_hours, "saved_exchange_holidays", lambda: set(reference()["years"]["2026"]["closed"]))
    high.prepare(NOW)
    assert len(results()["high52Breakout"]) == 1
    summary = state(saved)["summary"]
    assert summary["year_covered"] == summary["year_expected"]
    with SessionLocal() as db:
        diagnostics = db.get(StrategyReadModel, "high52Breakout").metadata_json["screener_diagnostics"]
    assert diagnostics["counts"] == {"missing_history": 0, "matches": 1}


def test_old_cache_is_rebuilt_immediately_after_calendar_fix(saved):
    with SessionLocal.begin() as db:
        db.add(
            AppRuntimeState(
                key=high.STATE,
                payload={"version": 1, "cutoff": str(NOW.date()), "calendar": [], "instruments": {}},
                updated_at=NOW - timedelta(seconds=30),
            )
        )
    assert high.prepare(NOW)
    assert len(results()["high52Breakout"]) == 1
    with SessionLocal() as db:
        assert db.get(AppRuntimeState, high.STATE).payload["version"] == high.CACHE_VERSION


def test_real_gap_has_compact_saved_diagnostics_and_exact_stock_explanation(saved, monkeypatch):
    from app.services import terminal_boards

    with SessionLocal.begin() as db:
        db.execute(
            delete(QueryableCandle).where(
                QueryableCandle.instrument_key == saved,
                QueryableCandle.bar_time == datetime(2026, 8, 10, 9, 15, tzinfo=IST),
            )
        )
    high.prepare(NOW)
    monkeypatch.setattr(high, "prepare", lambda *a, **kw: pytest.fail("No scans in GET"))
    user = {"id": 93782, "username": "high-screen-test", "is_admin": False, "scanner_permissions": []}
    queries = []

    def capture(conn, cursor, statement, *args):
        queries.append(statement)

    with SessionLocal() as db:
        bind = db.get_bind()
    event.listen(bind, "before_cursor_execute", capture)
    try:
        result = terminal_boards.board(user, "cash", source="high52Breakout", query="TEST")
        card = result["cards"][0]
        assert not card["rows"]
        assert "incomplete prior 52-week history" in card["reason"]
        assert "1 incomplete histories" in card["coverage_message"]
        assert not any("queryable_candles" in q for q in queries)
        queries.clear()
        assert (
            terminal_boards.board(user, "cash", source="high52Breakout", query="TEST", version=result["version"])[
                "status"
            ]
            == "unchanged"
        )
        assert not any("#>" in q or "screener_diagnostics" in q for q in queries)
    finally:
        event.remove(bind, "before_cursor_execute", capture)


def test_exact_stock_search_explains_universe_exclusion(saved, monkeypatch):
    from app.services import screener_terminal, terminal_boards

    high.prepare(NOW)
    monkeypatch.setattr(
        screener_terminal,
        "passive_instruments",
        lambda: ({"TEST": {"instrument_key": saved}, "ICIL": {"instrument_key": "NSE_EQ|ICIL"}}, {}, {}),
    )
    user = {"id": 93782, "is_admin": False, "scanner_permissions": []}
    card = terminal_boards.board(user, "cash", source="high52Breakout", query="ICIL")["cards"][0]
    assert "ICIL is outside the saved Nifty 500 universe" in card["reason"]


def test_exact_stock_search_shows_close_prior_high_and_rs_filter(saved):
    from app.services import terminal_boards

    high.prepare(NOW)
    user = {"id": 93782, "is_admin": False, "scanner_permissions": []}
    card = terminal_boards.board(user, "cash", source="high52Breakout", query="TEST", minimum_rs=85)["cards"][0]
    assert "close 110.00; prior high 100.00" in card["reason"]
    assert "excluded by the selected RS filter" in card["reason"]


def test_unknown_calendar_year_cannot_claim_complete_52_week_history():
    value = {"history_count": 260, "history_through": "2027-12-03", "close": 110, "year_ready": True, "year_high": 100}
    assert high.eligibility(value, "high52Breakout", date(2027, 12, 3), False) == "calendar_unavailable"


@pytest.mark.parametrize(
    "close,top,tag",
    [
        (110, 115, "Breakout"),
        (100, 100, "Near"),
        (97, 100, "Near"),
        (96.99, 100, None),
        (99, 105, None),
        (100, 103, "Near"),
        (100, 104, None),
    ],
)
def test_near_high_threshold_and_latest_wick_are_explicit(saved, close, top, tag):
    with SessionLocal.begin() as db:
        row = db.get(QueryableCandle, (saved, "day", datetime.combine(NOW.date(), time(9, 15), IST)))
        row.open = close
        row.close = close
        row.low = close - 1
        row.high = top
    high.prepare(NOW)
    for identity, rows in results().items():
        if tag is None:
            assert rows == []
        else:
            row = rows[0]
            expected = "Breakout" if tag == "Breakout" else "Near 52W" if identity == "high52Breakout" else "Near ATH"
            assert row["High status"] == expected
            assert row["Scan date"] == str(NOW.date())
            assert row["Breakout date"] == (str(NOW.date()) if tag == "Breakout" else None)
            assert row["Screening high"] == (100 if tag == "Breakout" else max(100, top))


def test_new_near_rule_reuses_compact_cache_without_reaggregating_history(saved, monkeypatch):
    high.prepare(NOW)
    with SessionLocal.begin() as db:
        row = db.get(AppRuntimeState, high.STATE)
        row.payload = {**row.payload, "rules_version": high.RULE_VERSION - 1}
    queries = []

    def capture(conn, cursor, statement, *args):
        queries.append(statement)

    with SessionLocal() as db:
        bind = db.get_bind()
    event.listen(bind, "before_cursor_execute", capture)
    try:
        assert refresh(monkeypatch, NOW + timedelta(seconds=30))
    finally:
        event.remove(bind, "before_cursor_execute", capture)
    assert not any("WITH daily AS" in q for q in queries)


def test_near_state_reaches_public_card_and_missing_history_still_cannot_qualify(saved):
    from app.services import terminal_boards

    with SessionLocal.begin() as db:
        row = db.get(QueryableCandle, (saved, "day", datetime.combine(NOW.date(), time(9, 15), IST)))
        row.open = 98
        row.close = 98
        row.low = 97
        row.high = 100
    high.prepare(NOW)
    user = {"id": 93782, "is_admin": False, "scanner_permissions": []}
    for identity in high.IDS:
        card = terminal_boards.board(user, "cash", source=identity)["cards"][0]
        assert card["rows"][0]["watchlist"]["High status"].startswith("Near ")
        assert card["rows"][0]["watchlist"]["Scan date"] == str(NOW.date())
        assert "1 within 3%" in card["coverage_message"]


@pytest.mark.parametrize("bad_high",[float("nan"),0.0])
def test_invalid_current_high_does_not_poison_compact_cache(saved,bad_high):
    with SessionLocal.begin() as db:
        row=db.get(QueryableCandle,(saved,"day",datetime.combine(NOW.date(),time(9,15),IST)))
        row.high=bad_high
    assert high.prepare(NOW)
    assert all(not rows for rows in results().values())
    assert state(saved)["summary"]["current_high"] is None
