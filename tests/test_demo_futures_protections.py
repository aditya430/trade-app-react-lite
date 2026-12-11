from contextlib import contextmanager
from copy import deepcopy
from datetime import timedelta

import pytest

from app.db import SessionLocal
from app.lite_accounts import demo
from app.lite_accounts import service as s
from app.lite_accounts import worker as w
from app.lite_accounts.domain import FUTURES
from app.lite_accounts.models import Intent, Position
from app.lite_accounts.upstox import DeferredSubmission
from app.models import StrategyReadModel
from tests.test_demo_accounts import account, position
from tests.test_demo_accounts import browser as demo_browser_fixture

REAL_VERIFY = w.verify_demo_source


@pytest.fixture
def browser(monkeypatch):
    return demo_browser_fixture.__wrapped__(monkeypatch)


@contextmanager
def saved_source(p):
    with SessionLocal.begin() as db:
        row = db.get(StrategyReadModel, p.scanner_id)
        previous = {c.name: deepcopy(getattr(row, c.name)) for c in row.__table__.columns} if row else None
        if not row:
            row = StrategyReadModel(
                strategy_id=p.scanner_id,
                open_rows=[],
                closed_rows=[],
                watchlist_rows=[],
                metadata_json={},
                summary={},
                versions={},
                updated_at=s.now(),
            )
            db.add(row)
        row.open_rows = [p.payload["source"]]
        row.updated_at = s.now()
    try:
        yield
    finally:
        with SessionLocal.begin() as db:
            row = db.get(StrategyReadModel, p.scanner_id)
            if previous:
                for key, value in previous.items():
                    setattr(row, key, value)
            elif row:
                db.delete(row)


@pytest.mark.parametrize("sid", sorted(FUTURES))
def test_each_futures_source_is_checked_for_missing_closed_stale_or_substituted_contract(sid):
    a = account()
    p = position(a, sid)
    with saved_source(p):
        REAL_VERIFY(p, a, s.now())
        for changes in (
            {"futures_instrument_key": "NSE_FO|WRONG"},
            {"side": "SHORT"},
            {"futures_expiry": "2099-01-01"},
        ):
            with SessionLocal.begin() as db:
                row = db.get(StrategyReadModel, sid)
                row.open_rows = [{**p.payload["source"], **changes}]
            with pytest.raises(DeferredSubmission):
                REAL_VERIFY(p, a, s.now())
        with SessionLocal.begin() as db:
            row = db.get(StrategyReadModel, sid)
            row.open_rows = []
        with pytest.raises(DeferredSubmission):
            REAL_VERIFY(p, a, s.now())
        with SessionLocal.begin() as db:
            row = db.get(StrategyReadModel, sid)
            row.open_rows = [p.payload["source"]]
            row.updated_at = s.now() - timedelta(seconds=121)
        with pytest.raises(DeferredSubmission):
            REAL_VERIFY(p, a, s.now())


@pytest.mark.parametrize("sid", sorted(FUTURES))
def test_paper_close_during_demo_ticket_preparation_prevents_click(browser, monkeypatch, sid):
    from app.services import demo_browser

    monkeypatch.setattr(w, "verify_demo_source", REAL_VERIFY)
    a = account()
    p = position(a, sid)
    with saved_source(p):

        def prepare(*args, **kwargs):
            with SessionLocal.begin() as db:
                db.get(StrategyReadModel, sid).open_rows = []
            return 100

        monkeypatch.setattr(demo_browser, "_prepare_ticket", prepare)
        intent = w.reserve(a, p, "BUY", 20, 100)
        w.submit(demo.Demo(a), intent)
        with SessionLocal() as db:
            result = db.get(Intent, intent.id)
            assert result.status == "cancelled" and result.payload["deferred"]
            assert "Source position" in result.payload["error"]
        assert not browser.clicks


@pytest.mark.parametrize("sid", sorted(FUTURES))
def test_entry_deferral_cannot_hold_back_protective_exit(sid):
    a = account()
    p = position(a, sid)
    first = w.reserve(a, p, "BUY", 20, 100)
    with SessionLocal.begin() as db:
        intent = db.get(Intent, first.id)
        intent.status = "cancelled"
        intent.payload = {**intent.payload, "deferred": True}
        row = db.get(Position, p.id)
        row.status = "open"
        row.payload = {**row.payload, "entry_quantity": 20, "entry_value": 2000, "entry_price": 100}
    assert w.reserve(a, p, "SELL", 20, 99, "SOURCE_PROTECTIVE_STOP") is not None
