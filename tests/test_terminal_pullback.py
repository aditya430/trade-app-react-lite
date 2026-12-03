"""Leader Pullback is a passive projection of the existing strategy's checks."""

import asyncio
from copy import deepcopy
from dataclasses import replace
from datetime import date, timedelta

import httpx
import pytest
from sqlalchemy import delete, event

from app.db import SessionLocal, background_engine
from app.models import StrategyReadModel
from app.services import screener_terminal as terminal
from app.services import terminal_boards
from app.services.leader_daily import engine
from app.services.strategy_catalog import BY_ID
from app.services.strategy_read_models import publish

ID = "leaderPullback21"
USER = {"id": 8301, "is_admin": False, "scanner_permissions": [ID]}
STAMP = "2026-12-03T18:00:00+05:30"


@pytest.fixture(autouse=True)
def isolated(monkeypatch):
    monkeypatch.setattr(terminal_boards, "constituents", lambda universe: (("ONE", "TWO", "BAD"), "pullback-test"))
    monkeypatch.setattr(terminal, "passive_instruments", lambda: ({}, {}, {}))
    monkeypatch.setattr(terminal, "rs_record", lambda db: None)
    with SessionLocal.begin() as db:
        db.execute(delete(StrategyReadModel).where(StrategyReadModel.strategy_id == ID))
    yield
    with SessionLocal.begin() as db:
        db.execute(delete(StrategyReadModel).where(StrategyReadModel.strategy_id == ID))


def row(symbol="ONE", **values):
    return {
        "symbol": symbol,
        "rs_rating": 90,
        "signal_date": "2026-12-03",
        "signal_close": 105,
        "ema21": 101,
        "prior_high": 104,
        "sma50": 95,
        "sma200": 85,
        "high_52w": 110,
        "from_high_pct": -4.545,
        "touch_dates": ["2026-12-01", "2026-12-03"],
        "checks": {key: {"passed": True} for key in terminal.PULLBACK_CHECKS},
        **values,
    }


def save(rows):
    publish(
        ID,
        {
            "status": "ok",
            "source_at": STAMP,
            "watchlist": rows,
            "holdings": [{"symbol": "PRIVATE_BOOK", "entry_price": 777}],
            "closed_trades": [{"symbol": "PRIVATE_EXIT", "pnl": 888}],
        },
    )


def card(**options):
    return terminal.board(USER, "cash", source=ID, **options)["cards"][0]


def test_analysis_permissions_and_catalogue_do_not_enable_a_new_strategy():
    original = deepcopy(BY_ID)
    source = next(r for r in terminal.allowed_sources(USER) if r["id"] == ID)
    assert source["members"] == [ID] and source["group"] == "cash"
    assert source["chart_instrument"] == "cash" and source["chart_timeframe"] == "1D"
    assert not any(r["id"] == ID for r in terminal.allowed_sources({**USER, "scanner_permissions": []}))
    with pytest.raises(PermissionError):
        terminal.board({**USER, "scanner_permissions": []}, "cash", source=ID)
    assert BY_ID == original and BY_ID[ID]["execution_instrument"] == "futures"
    missing = card()
    assert missing["status"] == "unavailable" and missing["rows"] == []


@pytest.mark.parametrize("check", terminal.PULLBACK_CHECKS)
@pytest.mark.parametrize("value", [False, None, "true"])
def test_every_saved_signal_check_must_pass_before_counts_and_paging(check, value):
    failed = row("BAD")
    if value is None:
        failed["checks"].pop(check)
    else:
        failed["checks"][check]["passed"] = value
    save([failed, row(), row("TWO")])
    first = card(limit=1)
    assert first["total"] == 2 and first["members"] == ["ONE", "TWO"]
    assert [r["symbol"] for r in first["rows"]] == ["ONE"] and first["has_more"]
    assert card(limit=1, offsets={ID: 1})["rows"][0]["symbol"] == "TWO"
    assert not card(query="BAD")["rows"]
    assert card(rs_above=90)["total"] == 0


def test_paper_status_capacity_and_private_data_are_not_part_of_the_scanner(monkeypatch):
    save(
        [
            row(
                status="Rejected",
                reason="PRIVATE_CAPACITY",
                entry_price=777,
                fills=["PRIVATE_FILL"],
                trade_id="PRIVATE_TRADE",
                source_candles=["PRIVATE_CANDLE"],
                parameters={"max_positions": 0},
            ),
            row("TWO", status="Open"),
        ]
    )
    with SessionLocal() as db:
        before = deepcopy(db.get(StrategyReadModel, ID).__dict__)
    import requests

    from app.services import terminal_refresh
    from app.services.leader_daily import service

    def forbidden(*args, **kwargs):
        pytest.fail("A scanner read must not evaluate, fill, prepare or download")

    monkeypatch.setattr(requests.sessions.Session, "request", forbidden)
    monkeypatch.setattr(engine, "evaluate", forbidden)
    monkeypatch.setattr(service, "run_live_cycle", forbidden)
    monkeypatch.setattr(terminal_refresh, "run", forbidden)
    queries = []

    def capture(conn, cursor, statement, *args):
        queries.append(statement)

    event.listen(background_engine, "before_cursor_execute", capture)
    try:
        result = card(sizes={ID: "all"})
    finally:
        event.remove(background_engine, "before_cursor_execute", capture)
    assert result["total"] == 2 and result["page_size"] == "all"
    assert all("PRIVATE" not in str(r) for r in result["rows"])
    evidence = result["rows"][0]["watchlist"]
    assert evidence["ema21"] == 101 and evidence["touch_dates"] == "2026-12-01, 2026-12-03"
    assert all(key not in str(result["rows"]) for key in ("entry_price", "fills", "pnl", "parameters", "checks"))
    assert all(sql.lstrip().lower().startswith(("select", "with")) for sql in queries)
    assert all(field not in sql for sql in queries for field in ("open_rows", "closed_rows", "leader_daily_trades"))
    with SessionLocal() as db:
        after = db.get(StrategyReadModel, ID).__dict__
    assert {k: v for k, v in before.items() if not k.startswith("_")} == {
        k: v for k, v in after.items() if not k.startswith("_")
    }


def test_real_strategy_evaluation_is_reused_with_no_volume_or_trade_limit_gate():
    day = date(2026, 12, 3)
    days = []
    while len(days) < 260:
        if day.weekday() < 5:
            days.append(day.isoformat())
        day -= timedelta(days=1)
    history = [
        {"time": d, "open": 100 + i, "high": 101 + i, "low": 99 + i, "close": 100 + i, "volume": None}
        for i, d in enumerate(reversed(days))
    ]
    history[-1].update(close=361, high=362)
    history[-1]["low"] = engine.emas([r["close"] for r in history], 21)[-1]
    settings = replace(engine.defaults(ID), enabled=False, max_positions=1)
    signal = engine.evaluate(
        ID,
        "ONE",
        {"daily": history},
        days[0],
        {"as_of": days[0], "rating": 90},
        {"passed": True},
        settings,
        session_dates=[r["time"] for r in history],
    )
    assert signal["status"] == "Qualified" and all(c["passed"] for c in signal["checks"].values())
    signal["status"] = "Rejected"  # Existing paper book can be disabled/full; the signal still qualifies.
    save([signal])
    saved = card()["rows"][0]
    assert saved["watchlist"]["ema21"] == signal["ema21"]
    assert saved["watchlist"]["signal_close"] == signal["signal_close"]
    assert saved["watchlist"]["prior_high"] == signal["prior_high"]


def test_terminal_api_is_available_without_research_book_access(monkeypatch):
    from app.api_server import app
    from app.services import app_auth

    save([row()])
    monkeypatch.setattr(app_auth, "verify_token", lambda token: USER)

    async def check():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test",
            headers={"Authorization": "Bearer isolated-test"},
        ) as client:
            sources = await client.get("/api/screeners/terminal/sources")
            assert sources.status_code == 200 and any(r["id"] == ID for r in sources.json()["sources"])
            response = await client.get("/api/screeners/terminal/board", params={"group": "cash", "source": ID})
            assert response.status_code == 200 and response.json()["cards"][0]["total"] == 1
            assert "PRIVATE" not in response.text
            assert (await client.get("/api/scanners/leader-pullback-21")).status_code == 403
            assert (await client.post("/api/scanners/leader-pullback-21/manual-fill", json={})).status_code == 403

    asyncio.run(check())
