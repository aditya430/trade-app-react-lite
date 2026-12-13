"""Lite demo receipts and owner replies; one optional reader, durable bounded outbox.

No Telegram text can place a trade or replace authenticated Demo fill evidence.
"""

import asyncio
import json
import os
import re
import threading
import time
from datetime import timedelta
from hashlib import sha256
from zoneinfo import ZoneInfo

import requests
from sqlalchemy import delete, select
from app.db import SessionLocal
from app.models import AppRuntimeState
from app.services.telegram_trading.models import TelegramTradingOutbox as Outbox
from .lite_accounts import service as accounts
from .lite_accounts.models import Account, Intent, Position, Fill

KEY = "lite-telegram:v1"
_LOCK = threading.RLock()
_CACHE = [0, {}]
_THREAD = None
_STOP = threading.Event()
_RUNTIME = {"state": "disabled"}
_LAST_CLEAN = 0


def config():
    with _LOCK:
        if time.monotonic() < _CACHE[0]:
            return dict(_CACHE[1])
        with SessionLocal() as db:
            row = db.get(AppRuntimeState, KEY)
            data = dict(row.payload) if row else {}
        _CACHE[:] = [time.monotonic() + 10, data]
        return data


def secrets():
    value = config().get("credentials")
    data = json.loads(accounts.cipher().decrypt(value.encode())) if value else {}
    data.setdefault("bot_token", os.getenv("TELEGRAM_BOT_TOKEN", ""))
    return data


def public():
    data = config()
    creds = secrets()
    return {
        "enabled": data.get("enabled", False),
        "channel_id": data.get("channel_id") or os.getenv("TELEGRAM_INSIDE_BAR_PRO_CHAT_ID", ""),
        "owner_id": data.get("owner_id", ""),
        "discussion_id": data.get("discussion_id", ""),
        "bot_saved": bool(creds.get("bot_token")),
        "reader_saved": bool(creds.get("telegram_api_id") and creds.get("telegram_api_hash")),
        "reader_connected": bool(creds.get("telegram_session")),
        "runtime": dict(_RUNTIME),
    }


def save(payload):
    allowed = {
        "enabled",
        "channel_id",
        "owner_id",
        "discussion_id",
        "bot_token",
        "telegram_api_id",
        "telegram_api_hash",
    }
    if not isinstance(payload, dict) or set(payload) - allowed:
        raise ValueError("Invalid Lite Telegram setting")
    if "enabled" in payload and type(payload["enabled"]) is not bool:
        raise ValueError("Enabled must be true or false")
    for key in ("channel_id", "owner_id", "discussion_id"):
        if key in payload and payload[key] and not re.fullmatch(r"-?\d{1,20}", str(payload[key])):
            raise ValueError("Use numeric Telegram IDs")
    secret = secrets()
    if any(
        payload.get(k) and payload[k].strip() != str(secret.get(k, ""))
        for k in ("telegram_api_id", "telegram_api_hash")
    ):
        secret.pop("telegram_session", None)
    for key in ("bot_token", "telegram_api_id", "telegram_api_hash"):
        value = payload.get(key)
        if value:
            if not isinstance(value, str) or len(value) > 500:
                raise ValueError("Invalid Telegram credential")
            secret[key] = value.strip()
    if secret.get("telegram_api_id") and not str(secret["telegram_api_id"]).isdigit():
        raise ValueError("Telegram application ID must be numeric")
    _persist({k: v for k, v in payload.items() if k in ("enabled", "channel_id", "owner_id", "discussion_id")}, secret)
    return public()


def _persist(values, secret=None):
    with SessionLocal.begin() as db:
        row = db.get(AppRuntimeState, KEY, with_for_update=True)
        if not row:
            row = AppRuntimeState(key=KEY, payload={})
            db.add(row)
        row.payload = {
            **row.payload,
            **values,
            **({"credentials": accounts.seal(secret)} if secret is not None else {}),
        }
    with _LOCK:
        _CACHE[0] = 0


def client_for(credentials):
    # Reuses Main's Telethon StringSession reader/sign-in approach, without its
    # trading-call parser, OCR, Kite executor or unrelated strategy workers.
    from telethon import TelegramClient
    from telethon.sessions import StringSession

    if not credentials.get("telegram_api_id") or not credentials.get("telegram_api_hash"):
        raise ValueError("Save the Telegram application ID and hash first")
    return TelegramClient(
        StringSession(credentials.get("telegram_session", "")),
        int(credentials["telegram_api_id"]),
        credentials["telegram_api_hash"],
        catch_up=True,
    )


async def _login(payload):
    from telethon.errors import SessionPasswordNeededError

    creds = secrets()
    client = client_for(creds)
    try:
        await client.connect()
        if payload.get("action") == "start":
            phone = str(payload.get("phone", ""))
            if not re.fullmatch(r"\+\d{8,16}", phone):
                raise ValueError("Use your phone number with country code")
            result = await client.send_code_request(phone)
            creds.update(
                telegram_phone=phone, telegram_code_hash=result.phone_code_hash, telegram_session=client.session.save()
            )
            _persist({}, creds)
            return {"message": "Code sent. Enter it privately in Admin."}
        if payload.get("action") != "finish":
            raise ValueError("Unknown login action")
        try:
            if payload.get("password"):
                await client.sign_in(password=str(payload["password"]))
            else:
                await client.sign_in(
                    phone=creds.get("telegram_phone"),
                    code=str(payload.get("code", "")),
                    phone_code_hash=creds.get("telegram_code_hash"),
                )
        except SessionPasswordNeededError:
            creds["telegram_session"] = client.session.save()
            _persist({}, creds)
            return {"message": "Enter your Telegram two-step password; it is never stored."}
        if not await client.is_user_authorized():
            raise ValueError("Telegram login did not complete")
        me = await client.get_me()
        creds["telegram_session"] = client.session.save()
        creds.pop("telegram_phone", None)
        creds.pop("telegram_code_hash", None)
        _persist({"owner_id": config().get("owner_id") or str(me.id)}, creds)
        return {"message": "Lite Telegram reader connected"}
    finally:
        await client.disconnect()


def login(payload):
    try:
        return asyncio.run(_login(payload))
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError(
            "Telegram sign-in needs attention (" + type(exc).__name__ + "); no code/password was logged"
        ) from None


def safe(value):
    text = str(value or "").split("Call log:", 1)[0]
    text = re.sub(r"https?://\S+", "[URL omitted]", text)
    text = re.sub(r"(?i)(password|token|secret|authorization)\s*[:=]\s*\S+", r"\1=[redacted]", text)
    return " ".join(text.split())[:400]


def enqueue(db, intent, position, status):
    account = db.get(Account, intent.account_id)
    cfg = config()
    if not account or account.broker != "demo" or not cfg.get("enabled"):
        return
    channel = cfg.get("channel_id") or os.getenv("TELEGRAM_INSIDE_BAR_PRO_CHAT_ID", "")
    if not channel:
        return
    payload = position.payload
    filled = intent.payload.get("filled_quantity", 0)
    key = sha256(f"lite:{intent.id}:{status}:{filled}".encode()).hexdigest()
    if db.get(Outbox, key):
        return
    action = "Exited" if intent.payload["exit"] else "Entered"
    prefix = "exit" if intent.payload["exit"] else "entry"
    price = (
        payload.get(prefix + "_value", 0) / payload[prefix + "_quantity"] if payload.get(prefix + "_quantity") else None
    )
    failure = status in ("failed", "unknown", "deferred")
    label = ("Exit" if intent.payload["exit"] else "Entry") + " failed" if failure else action
    if status == "unknown":
        retry = "Paused until receipt reconciliation; no blind resubmission."
    elif status == "deferred":
        retry = "No order submitted. Retry after 15 seconds at a new fresh executable quote. Entry requires the original signal to remain fresh (maximum 90 seconds); otherwise it expires."
    elif failure and intent.payload["exit"]:
        retry = "Exit remains monitored. Rejected exits retry after 60 seconds at a new fresh executable quote; a confirmed cancelled order may retry on the next risk cycle."
    elif failure:
        retry = "No automatic retry for a rejected or cancelled entry. A separate fresh strategy signal is required."
    else:
        retry = "Actual verified demo receipt."
    message = f"Trade App Lite · {label}\nAccount: {account.name} ({account.expected_identity})\nStock: {payload.get('symbol')} | Side: {intent.side}\nStrategy: {position.scanner_id}\nContract: {payload.get('expiry') or 'Cash'} | Units: {filled if not failure else intent.quantity}\n"
    message += (
        f"Actual price: ₹{price:,.2f}\n"
        if price and not failure
        else f"Attempted limit: ₹{intent.payload['price']:,.2f} (not a fill)\n"
    )
    source=payload.get("source",{})
    if source.get("stop_rule")=="cash_candle_low_close_v1":
        level=source.get("cash_stop_price")
        if type(level) in (int,float):message+=f"Closing SL (cash): ₹{level:,.2f} · candle {(source.get('stop_anchor') or {}).get('date')} · confirmed daily close only\n"
    if source.get('trailing_rule')=='cash_atr_2r_close_v1':
        message+='Initial cash anchor above; +2R activation, 2.5 × daily ATR14 closing trail; follows verified source exits.\n'
    message += f"Recorded (IST): {accounts.now().astimezone(ZoneInfo('Asia/Kolkata')).strftime('%d %b %Y %H:%M:%S')}\n"
    message += f"{safe(intent.payload.get('error'))}\n{retry}\nReply “Manually entered” or “Manually exited” to this alert after taking the exact trade. Retries pause; only a verified Demo receipt updates the book."
    db.add(
        Outbox(
            id=key,
            destination=str(channel),
            payload={
                "intent_id": intent.id,
                "account_id": account.id,
                "position_id": position.id,
                "text": message,
                "attempts": 0,
            },
            state="pending",
        )
    )


def receive_reply(*, channel, reply_id, sender, message_id, text, at):
    match = re.fullmatch(r"\s*manually (entered|exited)[.!]?\s*", text, re.I)
    cfg = config()
    if not cfg.get("enabled") or not match or str(sender) != str(cfg.get("owner_id")):
        return False
    if str(channel) != str(cfg.get("channel_id") or os.getenv("TELEGRAM_INSIDE_BAR_PRO_CHAT_ID", "")):
        return False
    with SessionLocal.begin() as db:
        # Bounded, indexed state filter; only already delivered Lite alerts count.
        alert = db.scalar(
            select(Outbox)
            .where(
                Outbox.destination == str(channel),
                Outbox.state == "sent",
                Outbox.payload["message_id"].as_string() == str(reply_id),
            )
            .limit(1)
        )
        if not alert:
            return False
        intent = db.get(Intent, alert.payload["intent_id"])
        account = db.get(Account, intent.account_id, with_for_update=True)
        intent = db.get(Intent, intent.id, with_for_update=True)
        position = db.get(Position, intent.position_id, with_for_update=True)
        if (
            account.broker != "demo"
            or intent.account_id != alert.payload["account_id"]
            or position.account_id != account.id
        ):
            return False
        action = match.group(1).lower()
        newer = list(
            db.scalars(
                select(Intent)
                .where(Intent.position_id == position.id, Intent.created_at > intent.created_at)
                .order_by(Intent.created_at.desc())
            )
        )
        if newer:
            latest = newer[0]
            if bool(latest.payload["exit"]) != bool(intent.payload["exit"]) or latest.payload.get("filled_quantity", 0):
                return False
            intent = db.get(Intent, latest.id, with_for_update=True)
        if (action == "exited") != bool(intent.payload["exit"]):
            return False
        if at < intent.created_at or intent.payload.get("filled_quantity", 0) >= intent.quantity:
            return False
        existing = position.payload.get("manual_confirmation", {})
        if existing.get("state") == "pending":
            return existing.get("intent_id") == intent.id
        if action == "entered" and position.payload.get("entry_quantity", 0):
            return False
        position.payload = {
            **position.payload,
            "manual_confirmation": {
                "state": "pending",
                "intent_id": intent.id,
                "action": action,
                "message_id": str(message_id),
                "at": at.isoformat(),
            },
        }
        intent.status = "manual_pending"
        position.status = "exiting" if action == "exited" else "entering"
        accounts.audit(
            db, account.id, "telegram_manual_pending", intent_id=intent.id, message_id=str(message_id), action=action
        )
    return True


def verify_manual(account, adapter, intent):
    from .lite_accounts.domain import stamp
    from .lite_accounts.demo_market import instrument, read_positions
    from .lite_accounts import demo, worker

    with SessionLocal() as db:
        position = db.get(Position, intent.position_id)
        market, contract = instrument(position.payload)
        siblings = list(
            db.scalars(
                select(Position).where(Position.account_id == account.id, Position.status.not_in(accounts.TERMINAL))
            )
        )
    matches = [
        r
        for r in adapter.receipts()
        if r.get("market") == market
        and r.get("futures_contract") == contract
        and r.get("transaction_type") == intent.side
        and r.get("quantity") == intent.quantity
        and stamp(r.get("executed_at"))
        and stamp(r["executed_at"]) >= stamp(intent.created_at)
    ]
    # Demo receipt trade IDs equal order IDs. Probe only candidate primary keys;
    # the durable account fill ledger is never loaded into memory for a reply.
    fingerprints = {sha256(f"{account.id}|{r['order_id']}|{r['order_id']}".encode()).hexdigest(): r for r in matches}
    with SessionLocal() as db:
        used = set(db.scalars(select(Fill.id).where(Fill.id.in_(fingerprints)))) if fingerprints else set()
    matches = [r for key,r in fingerprints.items() if key not in used]
    if len(matches) != 1:
        return False
    receipt = matches[0]

    def net():
        with demo.session(account) as page:
            return read_positions(page)

    actual = demo.execute(net)
    expected = sum(
        p.payload.get("direction", 1) * (p.payload.get("entry_quantity", 0) - p.payload.get("exit_quantity", 0))
        for p in siblings
        if instrument(p.payload) == (market, contract)
    )
    expected += intent.quantity * (1 if intent.side == "BUY" else -1)
    if actual.get((market, contract), 0) != expected:
        return False
    oid = str(receipt["order_id"])
    worker.record_fills(
        intent,
        [
            {
                "status": "complete",
                "filled_quantity": intent.quantity,
                "instrument_token": intent.payload["instrument_key"],
                "transaction_type": intent.side,
            }
        ],
        [
            {
                "order_id": oid,
                "trade_id": oid,
                "transaction_type": intent.side,
                "quantity": receipt["quantity"],
                "average_price": receipt["fill_price"],
            }
        ],
        [oid],
    )
    with SessionLocal.begin() as db:
        current = db.get(Position, position.id, with_for_update=True)
        current.payload = {
            **current.payload,
            "manual_confirmation": {
                **current.payload.get("manual_confirmation", {}),
                "state": "verified",
                "order_id": oid,
            },
        }
        accounts.audit(db, account.id, "telegram_manual_verified", intent_id=intent.id, order_id=oid)
    return True


def deliver():
    cfg = config()
    if not cfg.get("enabled"):
        return
    token = secrets().get("bot_token")
    if not token:
        return
    with SessionLocal() as db:
        rows = list(db.scalars(select(Outbox).where(Outbox.state == "pending").order_by(Outbox.created_at).limit(1)))
    for row in rows:
        if row.destination != str(cfg.get("channel_id") or os.getenv("TELEGRAM_INSIDE_BAR_PRO_CHAT_ID", "")):
            with SessionLocal.begin() as db:
                db.get(Outbox, row.id).state = "cancelled"
            continue
        if row.payload.get("retry_at", 0) > time.time():
            continue
        try:
            response = requests.post(
                "https://api.telegram.org/bot" + token + "/sendMessage",
                json={"chat_id": row.destination, "text": row.payload["text"], "disable_web_page_preview": True},
                timeout=5,
            )
            response.raise_for_status()
            result = response.json()
            if not result.get("ok"):
                raise ValueError("Telegram delivery rejected")
            with SessionLocal.begin() as db:
                saved = db.get(Outbox, row.id, with_for_update=True)
                saved.state = "sent"
                saved.payload = {**saved.payload, "message_id": str(result["result"]["message_id"])}
        except Exception:
            with SessionLocal.begin() as db:
                saved = db.get(Outbox, row.id)
                attempts = int(saved.payload.get("attempts", 0)) + 1
                saved.payload = {
                    **saved.payload,
                    "attempts": attempts,
                    "retry_at": time.time() + min(900, 15 * 2 ** min(attempts, 6)),
                }
                if attempts >= 8:
                    saved.state = "failed"
    global _LAST_CLEAN
    if time.monotonic() - _LAST_CLEAN > 3600:
        with SessionLocal.begin() as db:
            db.execute(
                delete(Outbox).where(
                    Outbox.state.in_(("sent", "failed")), Outbox.created_at < accounts.now() - timedelta(days=35)
                )
            )
        _LAST_CLEAN = time.monotonic()


async def reader_session(generation):
    from telethon import events, utils

    client = client_for(secrets())
    try:
        await client.connect()
        if not await client.is_user_authorized():
            raise ValueError("Reader login required")

        async def receive(message):
            cfg = config()
            target = str(cfg.get("channel_id") or os.getenv("TELEGRAM_INSIDE_BAR_PRO_CHAT_ID", ""))
            chat = str(message.chat_id)
            reply = message.reply_to_msg_id
            if str(message.sender_id) != str(cfg.get("owner_id")) or not reply:
                return
            if chat != target:
                if chat != str(cfg.get("discussion_id")):
                    return
                root_id = getattr(message.reply_to, "reply_to_top_id", None) or reply
                root = await client.get_messages(int(chat), ids=int(root_id))
                forward = getattr(root, "fwd_from", None)
                if (
                    not forward
                    or not forward.from_id
                    or str(utils.get_peer_id(forward.from_id)) != target
                    or not forward.channel_post
                ):
                    return
                reply = forward.channel_post
            return await asyncio.to_thread(
                receive_reply,
                channel=target,
                reply_id=reply,
                sender=message.sender_id,
                message_id=message.id,
                text=message.raw_text or "",
                at=message.date,
            )

        replaying = True
        live_high = {}

        @client.on(events.NewMessage())
        async def on_new(event):
            message = event.message
            handled = await receive(message)
            if handled and re.fullmatch(r"\s*manually (entered|exited)[.!]?\s*", message.raw_text or "", re.I):
                chat = str(message.chat_id)
                live_high[chat] = max(message.id, live_high.get(chat, 0))
                if not replaying:
                    cursors = dict(config().get("reply_cursors", {}))
                    cursors[chat] = max(message.id, int(cursors.get(chat, 0)))
                    _persist({"reply_cursors": cursors})

        # Recover only replies in the configured destinations. Each page is
        # bounded; no market-data download or Telegram trading-call parser runs.
        cfg = config()
        targets = [str(cfg.get("channel_id") or os.getenv("TELEGRAM_INSIDE_BAR_PRO_CHAT_ID", ""))]
        if cfg.get("discussion_id"):
            targets.append(str(cfg["discussion_id"]))
        for target in filter(None, targets):
            cursor = int(config().get("reply_cursors", {}).get(target, 0))
            while not _STOP.is_set():
                messages = [
                    m async for m in client.iter_messages(int(target), limit=100, min_id=cursor, reverse=bool(cursor))
                ]
                for message in sorted(messages, key=lambda m: m.id):
                    await receive(message)
                    cursor = max(cursor, message.id)
                cursors = dict(config().get("reply_cursors", {}))
                cursors[target] = cursor
                _persist({"reply_cursors": cursors})
                if len(messages) < 100 or not cfg.get("reply_cursors", {}).get(target):
                    break
                await asyncio.sleep(15)
        replaying = False
        if live_high:
            cursors = dict(config().get("reply_cursors", {}))
            for chat, value in live_high.items():
                cursors[chat] = max(value, int(cursors.get(chat, 0)))
            _persist({"reply_cursors": cursors})
        _RUNTIME.update(state="connected")
        while not _STOP.is_set() and config().get("enabled") and config().get("credentials") == generation:
            await asyncio.sleep(2)
    finally:
        await client.disconnect()


def reader():
    while not _STOP.is_set():
        try:
            cfg = config()
            if cfg.get("enabled") and secrets().get("telegram_session"):
                asyncio.run(reader_session(cfg.get("credentials")))
            else:
                _RUNTIME.update(state="disabled")
        except Exception as exc:
            _RUNTIME.update(state="unavailable", reason=type(exc).__name__)
        _STOP.wait(30)


def cycle():
    # Disabled is a cached, cheap branch. No network or reader connection.
    global _THREAD
    if not config().get("enabled"):
        _STOP.set()
        return 30
    with _LOCK:
        if secrets().get("telegram_session") and (_THREAD is None or not _THREAD.is_alive()):
            _STOP.clear()
            _THREAD = threading.Thread(target=reader, name="lite-telegram-reader", daemon=True)
            _THREAD.start()
    deliver()
    return 5


def stop():
    _STOP.set()
    if _THREAD:
        _THREAD.join(timeout=3)
