"""Only newly filled Research entries, permission scoped and reset Monday IST."""

from copy import deepcopy
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import event

from app.db import SessionLocal, engine
from app.models import StrategyReadModel
from app.services import research_trade_alerts as alerts

NOW = datetime(2026, 12, 16, 7, tzinfo=timezone.utc)
START = "2026-12-13T18:30:00+00:00"
USER = {
    "id": 74741,
    "is_admin": False,
    "scanner_permissions": ["researchAccess", "cash", "futuresMomentum", "monthlyOptionBuying"],
}
IDS = ["cash", "futuresMomentum", "monthlyOptionBuying", "weeklyOptionBuying", "vcp"]


def row(symbol, at, **kw):
    return {
        "symbol": symbol,
        "trade_id": symbol,
        "entry_at": at,
        "entry_price": 100,
        "quantity": 10,
        "side": "LONG",
        **kw,
    }


@pytest.fixture(autouse=True)
def prepared(monkeypatch):
    import requests

    monkeypatch.setattr(
        requests.sessions.Session,
        "request",
        lambda *a, **kw: pytest.fail("Entry notices must never contact a provider"),
    )
    with SessionLocal.begin() as db:
        db.query(StrategyReadModel).filter(StrategyReadModel.strategy_id.in_(IDS)).delete()
        for scanner, opened, closed in [
            (
                "cash",
                [
                    row("OLD_HELD", "2026-12-10T10:00:00+05:30"),
                    row("MONDAY", "2026-12-14T09:20:00+05:30"),
                    row("NEW_CASH", "2026-12-16T11:00:00+05:30"),
                    row("FUTURE", "2026-12-16T15:00:00+05:30"),
                    row("CANDIDATE", "2026-12-16T11:00:00+05:30", entry_price=None),
                    row("REPLAY", "2026-12-16T11:00:00+05:30", origin="backtest"),
                    row("CLOSED_STATUS", "2026-12-16T11:00:00+05:30", status="Closed"),
                ],
                [row("FAST_EXIT", "2026-12-16T11:05:00+05:30", exit_at="2026-12-16T11:10:00+05:30")],
            ),
            (
                "futuresMomentum",
                [
                    row(
                        "NEW_FUT",
                        "2026-12-16T11:01:00+05:30",
                        futures_entry_price=105,
                        futures_contract="NEW_FUT DEC FUT",
                    )
                ],
                [],
            ),
            (
                "monthlyOptionBuying",
                [row("NEW_OPTION", "2026-12-16T11:02:00+05:30", entry_price=20, book_variant="unhedged")],
                [],
            ),
            ("vcp", [row("PRIVATE", "2026-12-16T11:03:00+05:30")], []),
        ]:
            db.add(
                StrategyReadModel(
                    strategy_id=scanner,
                    versions={"open_rows": "one", "closed_rows": "one"},
                    source_at=NOW,
                    updated_at=NOW,
                    open_rows=opened,
                    closed_rows=closed,
                    watchlist_rows=[row("WATCHLIST", "2026-12-16T11:20:00+05:30")],
                    metadata_json={"private": "diagnostics"},
                    summary={},
                )
            )
    yield
    with SessionLocal.begin() as db:
        db.query(StrategyReadModel).filter(StrategyReadModel.strategy_id.in_(IDS)).delete()


def test_first_visit_after_deployment_recovers_the_current_week():
    result = alerts.history(USER, now=NOW)
    assert result["status"] == "ok"
    assert {r["symbol"] for r in result["events"]} == {"MONDAY", "NEW_CASH", "NEW_FUT", "NEW_OPTION"}
    assert result["after"] == result["week_start"] == START
    assert result["reset_at"] == "2026-12-20T18:30:00+00:00"


def test_all_permitted_segments_only_show_actual_new_week_entries():
    result = alerts.history(USER, after=START, now=NOW)
    stocks = {r["symbol"]: r for r in result["events"]}
    assert set(stocks) == {"MONDAY", "NEW_CASH", "NEW_FUT", "NEW_OPTION"}
    assert stocks["NEW_FUT"]["entry_price"] == 105 and stocks["NEW_OPTION"]["entry_price"] == 20
    assert stocks["NEW_OPTION"]["book"] == "unhedged"
    assert all(r["status"] == "Open" for r in stocks.values())
    assert "FAST_EXIT" not in str(result) and "CLOSED_STATUS" not in str(result)
    assert "WATCHLIST" not in str(result) and "PRIVATE" not in str(result) and "diagnostics" not in str(result)
    # Changing a mark cannot make an existing position a new fill.
    with SessionLocal.begin() as db:
        model = db.get(StrategyReadModel, "cash")
        items = deepcopy(model.open_rows)
        items[0]["ltp"] = 999
        model.open_rows = items
        model.versions = {"open_rows": "two"}
    assert "OLD_HELD" not in {r["symbol"] for r in alerts.history(USER, after=START, now=NOW)["events"]}


def test_legacy_browser_baseline_cannot_hide_current_week_entries():
    since = "2026-12-16T05:30:00+00:00"
    result = alerts.history(USER, after=since, now=NOW)
    first_visit = alerts.history(USER, now=NOW)
    assert result["events"] == first_visit["events"]
    assert result["version"] == first_visit["version"]
    assert result["after"] == START
    assert "OLD_HELD" not in {r["symbol"] for r in result["events"]}


def test_monday_reset_and_utc_boundary():
    monday = datetime(2026, 12, 13, 18, 31, tzinfo=timezone.utc)
    with SessionLocal.begin() as db:
        model = db.get(StrategyReadModel, "cash")
        model.open_rows = [row("SUNDAY", "2026-12-13T23:59:59+05:30"), row("MONDAY_NEW", "2026-12-14T00:00:00+05:30")]
    result = alerts.history(USER, after="2026-12-06T18:30:00+00:00", now=monday)
    assert result["after"] == START and [r["symbol"] for r in result["events"]] == ["MONDAY_NEW"]


def test_permissions_empty_grants_paging_and_unchanged_checks():
    with pytest.raises(PermissionError):
        alerts.history({**USER, "scanner_permissions": ["cash"]}, now=NOW)
    empty = alerts.history({**USER, "scanner_permissions": ["researchAccess"]}, after=START, now=NOW)
    assert empty["events"] == [] and empty["total"] == 0
    first = alerts.history(USER, after=START, now=NOW)
    queries = []

    def capture(conn, cursor, sql, params, context, many):
        queries.append(sql)

    event.listen(engine, "before_cursor_execute", capture)
    try:
        unchanged = alerts.history(USER, after=START, now=NOW + timedelta(minutes=1), version=first["version"])
    finally:
        event.remove(engine, "before_cursor_execute", capture)
    assert unchanged["status"] == "unchanged"
    assert all("open_rows" not in q and "closed_rows" not in q for q in queries)
    assert alerts.history(USER, after=START, now=NOW, offset=25)["events"] == []
    for kwargs in (
        {"after": "wrong"},
        {"after": (NOW + timedelta(seconds=1)).isoformat()},
        {"after": START, "limit": 10000},
    ):
        with pytest.raises(ValueError):
            alerts.history(USER, now=NOW, **kwargs)


def test_same_position_in_open_and_closed_snapshots_is_one_entry():
    with SessionLocal.begin() as db:
        model = db.get(StrategyReadModel, "cash")
        model.closed_rows = [*model.closed_rows, deepcopy(model.open_rows[2])]
    result = alerts.history(USER, after=START, now=NOW)
    assert len([r for r in result["events"] if r["symbol"] == "NEW_CASH"]) == 1


def test_api_read_permission_is_enforced():
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.research_trade_alerts_api import router

    app = FastAPI()
    app.include_router(router)

    @app.middleware("http")
    async def account(request, call_next):
        request.state.user = {**USER, "scanner_permissions": ["cash"]}
        return await call_next(request)

    with TestClient(app) as client:
        assert client.get("/api/research/trade-alerts").status_code == 403


def test_rollovers_and_unfilled_setups_do_not_appear_as_new_trades():
    scanner = {"id": "cash", "name": "Cash", "workspace": "cash"}
    for extra in ({"entry_reason": "expiry_rollover"}, {"rolled_from": "old-trade"}, {"status": "entry_pending"}):
        assert (
            alerts.entry(
                row("EXISTING", "2026-12-16T11:00:00+05:30", **extra), scanner, datetime.fromisoformat(START), NOW
            )
            is None
        )


def test_quote_marks_do_not_rescan_books_but_new_fills_invalidate_counts():
    with SessionLocal.begin() as db:
        for model in db.query(StrategyReadModel).filter(StrategyReadModel.strategy_id.in_(IDS)):
            model.summary = {"open_count": len(model.open_rows), "closed_count": len(model.closed_rows)}
    first = alerts.history(USER, after=START, now=NOW)
    with SessionLocal.begin() as db:
        model = db.get(StrategyReadModel, "cash")
        items = deepcopy(model.open_rows)
        items[0]["last_price"] = 200
        model.open_rows = items
        model.versions = {"open_rows": "quote-change"}
        model.source_at = NOW + timedelta(seconds=10)
    assert (
        alerts.history(USER, after=START, version=first["version"], now=NOW + timedelta(minutes=1))["status"]
        == "unchanged"
    )
    with SessionLocal.begin() as db:
        model = db.get(StrategyReadModel, "cash")
        model.open_rows = [*model.open_rows, row("FILLED", "2026-12-16T12:31:00+05:30")]
        model.summary = {**model.summary, "open_count": len(model.open_rows)}
    fresh = alerts.history(USER, after=START, version=first["version"], now=NOW + timedelta(minutes=2))
    assert fresh["status"] == "ok" and "FILLED" in {r["symbol"] for r in fresh["events"]}


def test_index_books_are_excluded_for_admins_and_cannot_invalidate_the_notice(monkeypatch):
    identity='testIndexAlerts'
    monkeypatch.setattr(alerts,'STRATEGIES',[*alerts.STRATEGIES,{
        'id':identity,'name':'Test Index strategy','workspace':'index','positions':True,'admin_only':False}])
    with SessionLocal.begin() as db:
        db.add(StrategyReadModel(strategy_id=identity,versions={},source_at=NOW,updated_at=NOW,
            open_rows=[row('INDEX_OPEN','2026-12-16T11:01:00+05:30')],
            closed_rows=[row('INDEX_CLOSED','2026-12-16T11:02:00+05:30')],
            watchlist_rows=[],metadata_json={},summary={'open_count':1,'closed_count':1}))
    try:
        admin={**USER,'is_admin':True}
        first=alerts.history(admin,after=START,now=NOW)
        assert not any(e['scanner_id']==identity for e in first['events'])
        assert 'INDEX_OPEN' not in str(first) and 'INDEX_CLOSED' not in str(first)
        with SessionLocal.begin() as db:
            record=db.get(StrategyReadModel,identity)
            record.summary={'open_count':2,'closed_count':1}
            record.versions={'open_rows':'changed'}
        unchanged=alerts.history(admin,after=START,now=NOW+timedelta(minutes=1),version=first['version'])
        assert unchanged['status']=='unchanged'
    finally:
        with SessionLocal.begin() as db:
            db.query(StrategyReadModel).filter_by(strategy_id=identity).delete()


def test_direct_index_projection_is_blocked_but_options_keep_their_own_workspace():
    filled=row('NIFTY','2026-12-16T11:01:00+05:30')
    scanner={'id':'index003','name':'Index v1.0','workspace':'index'}
    assert alerts.entry(filled,scanner,datetime.fromisoformat(START),NOW) is None
    option={'id':'niftyEmaOtm','name':'NIFTY EMA OTM','workspace':'options'}
    assert alerts.entry(filled,option,datetime.fromisoformat(START),NOW)['segment']=='options'


def test_closure_removes_the_entry_and_invalidates_its_count_without_reading_closed_rows():
    with SessionLocal.begin() as db:
        for model in db.query(StrategyReadModel).filter(StrategyReadModel.strategy_id.in_(IDS)):
            model.summary = {"open_count": len(model.open_rows), "closed_count": len(model.closed_rows)}
    first = alerts.history(USER, now=NOW)
    assert "NEW_CASH" in {r["symbol"] for r in first["events"]}
    with SessionLocal.begin() as db:
        model = db.get(StrategyReadModel, "cash")
        closed = next(r for r in model.open_rows if r["symbol"] == "NEW_CASH")
        model.open_rows = [r for r in model.open_rows if r["symbol"] != "NEW_CASH"]
        model.closed_rows = [*model.closed_rows, {**closed, "status": "Closed", "exit_at": NOW.isoformat()}]
        model.summary = {"open_count": len(model.open_rows), "closed_count": len(model.closed_rows)}
    queries=[]
    def capture(conn, cursor, sql, params, context, many):
        queries.append(sql)
    event.listen(engine, "before_cursor_execute", capture)
    try:
        result = alerts.history(USER, now=NOW+timedelta(minutes=1), version=first["version"])
    finally:
        event.remove(engine, "before_cursor_execute", capture)
    assert result["status"] == "ok" and result["total"] == first["total"]-1
    assert "NEW_CASH" not in str(result) and "FAST_EXIT" not in str(result)
    assert all("closed_rows" not in sql for sql in queries)


def test_partial_and_exit_pending_positions_remain_open_until_they_close():
    scanner = {"id": "cash", "name": "Cash", "workspace": "cash"}
    for status in ("Open", "T1_hit", "exit_pending"):
        value=alerts.entry(row("ACTIVE", "2026-12-16T11:00:00+05:30", status=status), scanner, datetime.fromisoformat(START), NOW)
        assert value and value["status"] == "Open"
    for status in ("Closed", " exited ", "Flat", "cancelled", "Expired"):
        assert alerts.entry(row("FINISHED", "2026-12-16T11:00:00+05:30", status=status), scanner, datetime.fromisoformat(START), NOW) is None


@pytest.mark.parametrize("scanner_id", ["monthlyOptionBuying", "weeklyOptionBuying"])
def test_retired_buying_books_never_leak_into_current_unhedged_notices(scanner_id):
    current_side="LONG CE" if scanner_id=="monthlyOptionBuying" else "BULLISH"
    positions=[]
    for symbol in ("SONACOMS", "BOSCHLTF"):
        positions.extend([
            row(symbol, "2026-12-16T11:02:00+05:30", trade_id=symbol+":retired", book_variant="original",
                side="BULL CALL SPREAD", legs=[{"side":"BUY","instrument_key":"legacy-call"}, {"side":"SELL","instrument_key":"legacy-hedge"}]),
            row(symbol, "2026-12-16T11:03:00+05:30", trade_id=symbol+":unhedged", book_variant="unhedged",
                side=current_side, legs=[{"side":"BUY","instrument_key":"current-call"}]),
        ])
    with SessionLocal.begin() as db:
        model=db.get(StrategyReadModel,scanner_id)
        if model is None:
            model=StrategyReadModel(strategy_id=scanner_id,versions={},source_at=NOW,updated_at=NOW,
                open_rows=[],closed_rows=[],watchlist_rows=[],metadata_json={},summary={})
            db.add(model)
        model.open_rows=deepcopy(positions)
    result=alerts.history({**USER,"is_admin":True},now=NOW)
    events=[event for event in result["events"] if event["scanner_id"]==scanner_id]
    assert len(events)==2 and {event["symbol"] for event in events}=={"SONACOMS","BOSCHLTF"}
    assert all(event["book"]=="unhedged" and event["side"]==current_side for event in events)
    assert "BULL CALL SPREAD" not in str(events) and "legacy-hedge" not in str(events)
    with SessionLocal() as db:
        assert db.get(StrategyReadModel,scanner_id).open_rows==positions  # Frozen ledgers are never relabelled or altered.


def test_old_option_projections_require_an_exact_current_book_identity():
    scanner={"id":"monthlyOptionBuying","name":"Monthly Option Buying","workspace":"options"}
    saved=row("EXACT", "2026-12-16T11:00:00+05:30", side="LONG CE")
    for identity in ({"ledger_book":"monthlyOptionBuyingUnhedged"},
                     {"position_id":"monthlyOptionBuyingUnhedged:EXACT:2026-12-29:1"},
                     {"book":"unhedged"}):
        event=alerts.entry({**saved,**identity},scanner,datetime.fromisoformat(START),NOW)
        assert event and event["book"]=="unhedged"
    assert alerts.entry(saved,scanner,datetime.fromisoformat(START),NOW) is None
    assert alerts.entry({**saved,"book_variant":"original","ledger_book":"monthlyOptionBuyingUnhedged"},scanner,datetime.fromisoformat(START),NOW) is None
