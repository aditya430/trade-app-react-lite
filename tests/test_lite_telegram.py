"""Only exact owner replies and authenticated demo receipts may change a Lite book."""

from copy import deepcopy
from datetime import timedelta
from types import SimpleNamespace
import pytest
from sqlalchemy import delete, select
from app import lite_telegram as tg
from app.db import SessionLocal
from app.models import AppRuntimeState
from app.services.telegram_trading.models import TelegramTradingOutbox as Outbox
from app.lite_accounts import service as s, worker as w, demo, demo_market
from app.lite_accounts.models import Account, Intent, Position
from tests.test_demo_accounts import account, position, browser
from tests.test_lite import login


@pytest.fixture(autouse=True)
def telegram_isolated(monkeypatch):
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    monkeypatch.delenv("TELEGRAM_INSIDE_BAR_PRO_CHAT_ID", raising=False)
    with SessionLocal.begin() as db:
        db.execute(delete(Outbox))
        row = db.get(AppRuntimeState, tg.KEY)
        if row:
            db.delete(row)
    tg._CACHE[:] = [0, {}]
    yield
    with SessionLocal.begin() as db:
        db.execute(delete(Outbox))
        row = db.get(AppRuntimeState, tg.KEY)
        if row:
            db.delete(row)
    tg._CACHE[:] = [0, {}]


def enabled():
    tg.save({"enabled": True, "channel_id": "-100123", "owner_id": "123", "bot_token": "private-bot"})


def failed_alert():
    enabled()
    a = account()
    p = position(a, "futuresMomentum")
    i = w.reserve(a, p, "BUY", 20, 100)
    with SessionLocal.begin() as db:
        saved = db.get(Intent, i.id)
        saved.status = "rejected"
        saved.payload = {**saved.payload, "error": "Form failed: token=hidden"}
        tg.enqueue(db, saved, db.get(Position, p.id), "failed")
    with SessionLocal.begin() as db:
        row = db.scalar(select(Outbox))
        row.state = "sent"
        row.payload = {**row.payload, "message_id": "22"}
    return a, p, i


def reply(**updates):
    values = dict(channel="-100123", reply_id="22", sender="123", message_id="23", text="Manually entered", at=s.now())
    return tg.receive_reply(**{**values, **updates})


def test_disabled_has_no_network_or_reader(monkeypatch):
    monkeypatch.setattr(tg, "deliver", lambda: pytest.fail("disabled delivery"))
    assert tg.cycle() == 30


def test_alert_label_gold_source_no_credentials_and_deduplicated():
    a, p, i = failed_alert()
    with SessionLocal.begin() as db:
        tg.enqueue(db, db.get(Intent, i.id), db.get(Position, p.id), "failed")
    with SessionLocal() as db:
        rows = list(db.scalars(select(Outbox)))
        assert len(rows) == 1
        text = rows[0].payload["text"]
        assert "Trade App Lite" in text and "TEST" in text and "Actual price:" not in text
        assert "not a fill" in text and "token=hidden" not in text and "private-bot" not in text
    assert "private-bot" not in str(tg.public())


@pytest.mark.parametrize(
    "updates",
    [
        {"sender": "999"},
        {"channel": "-100999"},
        {"reply_id": "999"},
        {"text": "Manually exited"},
        {"text": "buy TEST"},
        {"at": s.now() - timedelta(days=1)},
    ],
)
def test_spoofed_wrong_stage_or_unrelated_reply_rejected(updates):
    a, p, i = failed_alert()
    assert not reply(**updates)
    with SessionLocal() as db:
        assert not db.get(Position, p.id).payload.get("manual_confirmation")


def test_reply_pauses_without_manufacturing_a_fill_and_is_idempotent():
    a, p, i = failed_alert()
    assert reply() and reply()
    assert w.reserve(a, p, "BUY", 20, 100) is None
    with SessionLocal() as db:
        row = db.get(Position, p.id)
        assert row.payload["entry_quantity"] == 0
        assert row.payload["manual_confirmation"]["state"] == "pending"
        assert db.get(Intent, i.id).status == "manual_pending"


def test_only_exact_receipt_and_net_position_can_verify(browser):
    a, p, i = failed_alert()
    assert reply()
    adapter = demo.Demo(a)
    with SessionLocal() as db:
        i = db.get(Intent, i.id)
    market, contract = demo_market.instrument(p.payload)
    receipt = dict(
        order_id="manual1",
        market=market,
        futures_contract=contract,
        transaction_type="BUY",
        quantity=20,
        fill_price=101.0,
        executed_at=s.now().isoformat(),
    )
    browser.receipts[a.id] = [receipt]
    # A receipt alone does not override a mismatched net account position.
    assert tg.verify_manual(a, adapter, i) is False
    browser.books[a.id] = {(market, contract): 20}
    assert tg.verify_manual(a, adapter, i)
    with SessionLocal() as db:
        row = db.get(Position, p.id)
        assert row.status == "open" and row.payload["entry_price"] == 101
        assert row.payload["manual_confirmation"]["state"] == "verified"
    assert not browser.clicks


def test_ambiguous_and_foreign_receipts_stay_pending(browser):
    a, p, i = failed_alert()
    assert reply()
    with SessionLocal() as db:
        i = db.get(Intent, i.id)
    market, contract = demo_market.instrument(p.payload)
    row = dict(
        order_id="x",
        market=market,
        futures_contract=contract,
        transaction_type="BUY",
        quantity=20,
        fill_price=100,
        executed_at=s.now().isoformat(),
    )
    browser.receipts["OTHER"] = [row]
    assert not tg.verify_manual(a, demo.Demo(a), i)
    browser.receipts[a.id] = [row, {**row, "order_id": "y"}]
    browser.books[a.id] = {(market, contract): 40}
    assert not tg.verify_manual(a, demo.Demo(a), i)


def test_delivery_uses_saved_channel_and_keeps_reply_link(monkeypatch):
    failed_alert()
    with SessionLocal.begin() as db:
        row = db.scalar(select(Outbox))
        row.state = "pending"
    calls = []

    def post(url, **kwargs):
        calls.append(kwargs["json"])
        return SimpleNamespace(raise_for_status=lambda: None, json=lambda: {"ok": True, "result": {"message_id": 77}})

    monkeypatch.setattr(tg.requests, "post", post)
    tg.deliver()
    assert calls[0]["chat_id"] == "-100123"
    with SessionLocal() as db:
        row = db.scalar(select(Outbox))
        assert row.state == "sent" and row.payload["message_id"] == "77"


def test_admin_routes_and_no_secret_response(client):
    login(client, "user")
    for path in ("market-data", "lite-telegram"):
        assert client.get("/api/admin/" + path).status_code == 403
        assert client.patch("/api/admin/" + path, json={}).status_code == 403
    login(client)
    assert client.get("/api/admin/market-data").status_code == 200
    result = client.patch("/api/admin/lite-telegram", json={"bot_token": "private-bot"})
    assert result.status_code == 200 and "private-bot" not in result.text


def test_lite_demo_alert_preserves_cash_closing_stop_basis_and_candle_date():
    a,p,i=failed_alert()
    with SessionLocal.begin() as db:
        saved=db.get(Position,p.id)
        payload=deepcopy(saved.payload)
        payload['source']={**payload.get('source',{}),'stop_rule':'cash_candle_low_close_v1','cash_stop_price':97.25,'stop_anchor':{'date':'2026-12-11'}}
        saved.payload=payload
        tg.enqueue(db,db.get(Intent,i.id),saved,'unknown')
    with SessionLocal() as db:
        messages=[r.payload['text'] for r in db.scalars(select(Outbox))]
    message=next(text for text in messages if 'Closing SL (cash)' in text)
    assert 'Trade App Lite' in message
    assert 'Closing SL (cash): ₹97.25 · candle 2026-12-11 · confirmed daily close only' in message
