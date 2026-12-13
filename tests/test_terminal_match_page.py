"""Combined Terminal pages are passive, permission scoped and bounded before metrics."""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from app.db import SessionLocal
from app.models import StrategyReadModel
from app.services import screener_terminal as terminal
from app.services import terminal_boards as boards
from app.services.terminal_match_page import select_page

NOW = datetime(2026, 12, 9, 12, 30, tzinfo=timezone.utc)
USER = {"id": 431, "is_admin": False, "scanner_permissions": ["vcp", "momentumLeaders", "flagPole"]}


def test_memberships_are_merged_before_paging_with_stable_latest_saved_order():
    definitions = [{"id": "vcp", "members": ["vcp"]}, {"id": "momentumLeaders", "members": ["cash"]}]
    saved = {
        "vcp": SimpleNamespace(source_at=NOW, updated_at=NOW),
        "cash": SimpleNamespace(source_at=NOW - timedelta(days=1), updated_at=NOW),
    }
    first = select_page(definitions, {"vcp": ["BBB", "AAA"]}, [{"symbol": "AAA"}, {"symbol": "CCC"}], saved, {}, 0, 2)
    assert first["total"] == 3 and first["symbols"] == ["AAA", "BBB"] and first["has_more"]
    assert select_page(definitions, {"vcp": ["BBB", "AAA"]}, [{"symbol": "CCC"}], saved, {}, 2, 2)["symbols"] == ["CCC"]
    assert select_page(definitions, {"vcp": ["BBB", "AAA"]}, [], saved, {"BBB": 95, "AAA": 90}, 0, 2)["symbols"] == [
        "BBB",
        "AAA",
    ]


def test_obsolete_rule_memberships_are_not_promoted_to_current_combined_matches():
    source = {"id": "flagPole", "members": ["flagPole"]}
    assert select_page([source], {"flagPole": ["OLD"]}, [], {}, {}, 0, 20, {"flagPole"})["total"] == 0


@pytest.fixture
def prepared(monkeypatch):
    from app.services import terminal_stock_metrics

    symbols = tuple(f"SYM{i:02d}" for i in range(55))
    definitions = [
        {
            "id": "vcp",
            "name": "VCP",
            "members": ["vcp"],
            "group": "cash",
            "terminal": True,
            "chart_instrument": "cash",
            "chart_timeframe": "1D",
        },
        {
            "id": "momentumLeaders",
            "name": "Momentum Leaders",
            "members": ["cash"],
            "group": "cash",
            "terminal": True,
            "chart_instrument": "cash",
            "chart_timeframe": "1D",
        },
        {
            "id": "flagPole",
            "name": "Flag & Pole",
            "members": ["flagPole"],
            "group": "cash",
            "terminal": True,
            "chart_instrument": "cash",
            "chart_timeframe": "1D",
        },
    ]
    monkeypatch.setattr(
        boards, "allowed", lambda user: [s for s in definitions if s["id"] in user["scanner_permissions"]]
    )
    monkeypatch.setattr(boards, "constituents", lambda universe: (symbols, "fixture-universe"))
    monkeypatch.setattr(
        boards,
        "market_members",
        lambda stocks, market: (
            tuple(
                s
                for s in stocks
                if market == "all" or (int(s[-2:]) % 2 == 0 if market == "fno" else int(s[-2:]) % 2 != 0)
            ),
            market,
        ),
    )
    monkeypatch.setattr(terminal, "rs_record", lambda db: None)
    monkeypatch.setattr(
        terminal, "passive_instruments", lambda: ({s: {"instrument_key": "NSE_EQ|" + s} for s in symbols}, {}, {})
    )
    calls = []

    def metrics(db, instruments, session, **options):
        calls.append(set(instruments))
        return {
            s: {"cash_close": 100 + int(s[-2:]), "cash_change_pct": 1.5, "metrics_as_of": "2026-12-09"}
            for s in instruments
        }

    monkeypatch.setattr(terminal_stock_metrics, "read", metrics)
    with SessionLocal.begin() as db:
        db.query(StrategyReadModel).filter(StrategyReadModel.strategy_id.in_(["vcp", "cash", "flagPole"])).delete()
        db.add_all(
            [
                StrategyReadModel(
                    open_rows=[],
                    closed_rows=[],
                    strategy_id="vcp",
                    source_at=NOW,
                    updated_at=NOW,
                    versions={"watchlist_rows": "combined-vcp"},
                    metadata_json={},
                    summary={},
                    watchlist_rows=[
                        {
                            "symbol": s,
                            "rs_rating": 88,
                            "Status": "Forming",
                            "VCP score": 82,
                            "secret": "private",
                            "fills": [{"price": 999}],
                        }
                        for s in symbols[:30]
                    ],
                ),
                StrategyReadModel(
                    open_rows=[],
                    closed_rows=[],
                    strategy_id="cash",
                    source_at=NOW - timedelta(hours=1),
                    updated_at=NOW,
                    versions={"watchlist_rows": "combined-cash"},
                    metadata_json={},
                    summary={},
                    watchlist_rows=[
                        {"symbol": s, "rs_rating": 88, "trigger": 100, "cash_stop": 95, "target_1": 110}
                        for s in symbols[20:]
                    ],
                ),
            ]
        )
    yield calls
    with SessionLocal.begin() as db:
        db.query(StrategyReadModel).filter(StrategyReadModel.strategy_id.in_(["vcp", "cash", "flagPole"])).delete()


def test_global_pagination_retains_all_memberships_and_enriches_only_twenty_visible_stocks(prepared):
    first = terminal.board(USER, "cash", combined=True)
    assert first["matches"]["total"] == 55 and len(first["matches"]["symbols"]) == 20
    assert first["matches"]["symbols"] == [f"SYM{i:02d}" for i in range(20)]
    assert len(prepared[-1]) == 20
    vcp = next(c for c in first["cards"] if c["source"]["id"] == "vcp")
    momentum = next(c for c in first["cards"] if c["source"]["id"] == "momentumLeaders")
    assert vcp["total"] == 30 and len(vcp["members"]) == 30 and len(vcp["rows"]) == 20
    assert momentum["total"] == 35 and len(momentum["members"]) == 35 and not momentum["rows"]
    assert all(
        r["stock_type"] == ("F&O" if int(r["symbol"][-2:]) % 2 == 0 else "Cash")
        for c in first["cards"]
        for r in c["rows"]
    )
    second = terminal.board(USER, "cash", combined=True, match_offset=20)
    assert len(prepared[-1]) == 20 and not set(first["matches"]["symbols"]) & set(second["matches"]["symbols"])
    shared = [c for c in second["cards"] if any(r["symbol"] == "SYM20" for r in c["rows"])]
    assert len(shared) == 2  # every matching pattern survives, not just the first
    assert shared[0]["members"] == vcp["members"]  # paging cannot manufacture Dropped
    assert len(set(r["symbol"] for c in second["cards"] for r in c["rows"])) == 20
    third = terminal.board(USER, "cash", combined=True, match_offset=40)
    assert third["matches"]["symbols"] == [f"SYM{i:02d}" for i in range(40, 55)]
    assert not third["matches"]["has_more"] and len(prepared[-1]) == 15
    assert "secret" not in str(first) and "fills" not in str(first)


def test_filtering_permissions_and_version_checks_still_happen_before_details(prepared, monkeypatch):
    import requests

    monkeypatch.setattr(
        requests.sessions.Session, "request", lambda *a, **kw: pytest.fail("Terminal must not download/evaluate")
    )
    value = terminal.board(USER, "cash", combined=True, market="fno", rs_above=85)
    assert value["matches"]["total"] == 28
    assert all(int(s[-2:]) % 2 == 0 for s in value["matches"]["symbols"])
    count = len(prepared)
    assert (
        terminal.board(USER, "cash", combined=True, market="fno", rs_above=85, version=value["version"])["status"]
        == "unchanged"
    )
    assert len(prepared) == count
    assert terminal.board(USER, "cash", combined=True, rs_above=90)["matches"]["total"] == 0
    only = terminal.board({**USER, "scanner_permissions": ["vcp"]}, "cash", combined=True)
    assert only["matches"]["total"] == 30 and len(only["cards"]) == 1
    with pytest.raises(PermissionError):
        terminal.board({**USER, "scanner_permissions": ["vcp"]}, "cash", combined=True, source="momentumLeaders")


def test_combined_projection_reduces_visible_metrics_and_never_expands_all_pattern_rows(prepared, monkeypatch):
    import json

    legacy = terminal.board(USER, "cash")
    old_metrics = len(prepared[-1])
    calls = []
    read = terminal.card_pages

    def capture(*args, **kwargs):
        calls.append((args, kwargs))
        return read(*args, **kwargs)

    monkeypatch.setattr(terminal, "card_pages", capture)
    combined = terminal.board(USER, "cash", combined=True)
    assert old_metrics == 40 and len(prepared[-1]) == 20
    assert len(json.dumps(combined)) < len(json.dumps(legacy))
    assert calls[0][1]["row_symbols"] == []  # memberships/counts, no wide row projection
    assert calls[0][0][7] == []
    assert calls[1][0][6] == combined["matches"]["symbols"]  # filter before windows/JSON expansion
    assert calls[1][1]["row_symbols"] == combined["matches"]["symbols"]


def test_current_partial_matches_remain_visible_and_old_rules_are_excluded(prepared):
    from app.services.flag_pole import RULES

    with SessionLocal.begin() as db:
        db.add(
            StrategyReadModel(
                open_rows=[],
                closed_rows=[],
                strategy_id="flagPole",
                source_at=NOW,
                updated_at=NOW,
                summary={},
                versions={"watchlist_rows": "partial-flag"},
                watchlist_rows=[{"symbol": "SYM54", "rs_rating": 91, "Flag status": "Forming flag"}],
                metadata_json={
                    "rules": RULES,
                    "screener_diagnostics": {
                        "as_of": "2026-12-09",
                        "eligible": 55,
                        "universe_total": 55,
                        "evaluated": 45,
                        "pending_count": 10,
                        "complete": False,
                    },
                },
            )
        )
    current = terminal.board(USER, "cash", combined=True, match_limit=50)
    assert current["matches"]["total"] == 55 and "SYM54" in current["matches"]["symbols"]
    flag = next(c for c in current["cards"] if c["source"]["id"] == "flagPole")
    assert flag["status"] == "partial" and flag["coverage"]["pending_count"] == 10
    with SessionLocal.begin() as db:
        row = db.get(StrategyReadModel, "flagPole")
        row.metadata_json = {**row.metadata_json, "rules": {"lookback": 40}}
    stale = terminal.board(USER, "cash", combined=True, match_limit=50)
    assert stale["matches"]["total"] == 55 and "SYM54" not in stale["matches"]["symbols"]


@pytest.mark.parametrize("options", [{"match_limit": 5000}, {"match_offset": -1}, {"combined": 1}, {"match_limit": 1}])
def test_combined_pages_are_bounded(prepared, options):
    with pytest.raises(ValueError):
        terminal.board(USER, "cash", **options)


def test_activity_details_load_only_requested_symbols_and_keep_full_memberships(prepared):
    value=terminal.board(USER,"cash",combined=True,detail_symbols=["SYM02","SYM54","OUTSIDE"])
    assert set(value["stock_details"])=={"SYM02","SYM54"}
    assert prepared[-1]=={"SYM02","SYM54"}
    assert value["stock_details"]["SYM54"]["cash_close"]==154
    assert len(next(c for c in value["cards"] if c["source"]["id"]=="vcp")["members"])==30
    assert all(row["symbol"] in {"SYM02","SYM54"} for c in value["cards"] for row in c["rows"])
    assert [c["source"]["id"] for c in value["cards"] if any(row["symbol"]=="SYM54" for row in c["rows"])]==["momentumLeaders"] # real saved RS > 85, without inventing a VCP setup
    new_with_fallback=terminal.board(USER,"cash",source="vcp",rs_above=85,detail_symbols=["SYM02"])
    assert "SYM02" in new_with_fallback["stock_details"] # saved watchlist RS survives a missing RS snapshot
    filtered=terminal.board(USER,"cash",combined=True,market="fno",detail_symbols=["SYM02","SYM03"])
    assert set(filtered["stock_details"])=={"SYM02"}
    with pytest.raises(PermissionError):terminal.board({**USER,"scanner_permissions":["vcp"]},"cash",source="momentumLeaders",detail_symbols=["SYM02"])
    with pytest.raises(PermissionError):terminal.board({**USER,"scanner_permissions":[]},"cash",detail_symbols=["SYM02"])


@pytest.mark.parametrize("symbols",[["SYM01"]*101,"SYM01",[None],[""],["A"*41]])
def test_activity_details_are_bounded_and_validated(prepared,symbols):
    with pytest.raises(ValueError):terminal.board(USER,"cash",detail_symbols=symbols)
