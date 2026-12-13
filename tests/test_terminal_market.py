from datetime import datetime,timezone
import pytest
from app.db import SessionLocal
from app.models import StrategyReadModel
from app.services import screener_terminal as terminal,terminal_boards
ADMIN={"id":731,"is_admin":True,"scanner_permissions":[]}
def save(identity,rows):
    from app.services.strategy_read_models import publish
    publish(identity,{"status":"ok","watchlist":rows,"source_at":"2026-12-03T18:00:00+05:30"})
@pytest.fixture(autouse=True)
def prepared(monkeypatch):
    symbols=tuple(["SHARED","ALLOWED"]+[f"C{i:03d}" for i in range(100)])
    monkeypatch.setattr(terminal_boards,"constituents",lambda universe:(symbols,"test-members"))
    monkeypatch.setattr(terminal,"rs_record",lambda db:None)
    with SessionLocal.begin() as db:db.query(StrategyReadModel).filter(StrategyReadModel.strategy_id.in_(["cash","athBreakout"])).delete()
    yield
    with SessionLocal.begin() as db:db.query(StrategyReadModel).filter(StrategyReadModel.strategy_id.in_(["cash","athBreakout"])).delete()

def test_all_stock_default_keeps_cash_only_ath_candidates_and_fno_filter_is_optional(monkeypatch):
    cash={s:{"instrument_key":"NSE_EQ|"+s} for s in ("C000","SHARED")}
    fo={"SHARED":[{"instrument_key":"NSE_FO|SHARED"}]}
    monkeypatch.setattr(terminal,"passive_instruments",lambda:(cash,fo,{}))
    save("athBreakout",[{"symbol":s,"price":100,"High status":"Near ATH"} for s in cash])
    default=terminal.board(ADMIN,"cash",source="athBreakout")
    assert default["market"]=="all"
    assert {row["symbol"] for row in default["cards"][0]["rows"]}==set(cash)
    selected=terminal.board(ADMIN,"cash",source="athBreakout",market="fno",limit=1)
    card=selected["cards"][0]
    assert card["total"]==1 and [row["symbol"] for row in card["rows"]]==["SHARED"]
    assert not card["has_more"]
    assert selected["version"]!=default["version"]
    excluded=terminal.board(ADMIN,"cash",source="athBreakout",market="fno",query="C000")["cards"][0]
    assert "F&O-only filter" in excluded["reason"]
    fo["C000"]=[{"instrument_key":"NSE_FO|C000"}]
    assert terminal.board(ADMIN,"cash",source="athBreakout",market="fno",version=selected["version"],limit=1)["status"]=="ok"
    with pytest.raises(ValueError):terminal.board(ADMIN,"cash",market="unsupported")


def test_fno_filter_applies_before_momentum_pagination(monkeypatch):
    monkeypatch.setattr(terminal,"passive_instruments",lambda:({}, {"ALLOWED":[{}]}, {}))
    save("cash",[{"symbol":f"C{i:03d}","rs_rating":95} for i in range(30)]+[{"symbol":"ALLOWED","rs_rating":60,"score":.2,"rank":31}])
    unfiltered=terminal.board(ADMIN,"cash",source="momentumLeaders")["cards"][0]
    assert len(unfiltered["rows"])==20 and "ALLOWED" not in {r["symbol"] for r in unfiltered["rows"]}
    selected=terminal.board(ADMIN,"cash",source="momentumLeaders",market="fno")["cards"][0]
    assert selected["matching_total"]==1 and [row["symbol"] for row in selected["rows"]]==["ALLOWED"]
