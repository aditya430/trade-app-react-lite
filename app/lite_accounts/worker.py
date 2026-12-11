"""One account dispatcher, shared signals/quotes, durable intent-before-submit.

Unknown submissions remain blocked until authenticated broker evidence resolves
them. Pausing an account stops entries, never reconciliation or protective exits.
"""

import logging
import threading
from copy import deepcopy
from datetime import timedelta
from hashlib import sha256

from sqlalchemy import cast, func, or_, select
from sqlalchemy.dialects.postgresql import JSONB, JSONPATH

from app.db import SessionLocal
from app.models import StrategyReadModel

from . import service as s
from .domain import (
    CATALOG,
    after_fill,
    executable,
    fresh_signal,
    identity,
    mark_and_reason,
    plan,
    positive,
    stamp,
)
from .models import Account, Fill, Intent, Position
from .policy import cost_lots
from .upstox import DeferredSubmission, Rejected, Upstox

LOG = logging.getLogger(__name__)
LOCK = threading.Lock()
ORDER_DONE = {"complete", "cancelled", "rejected"}


def recent_positions(db, aid, now):
    return list(
        db.scalars(
            select(Position)
            .where(
                Position.account_id == aid,
                or_(Position.status.not_in(s.TERMINAL), Position.created_at >= now - timedelta(days=45)),
            )
            .order_by(Position.created_at)
        )
    )


def sources(selected=None, held=()):
    selected = set(selected or CATALOG)
    ids = [p.source_id for p in held]
    dates = [p.payload.get("source", {}).get("entry_at") for p in held]
    with SessionLocal() as db:
        closed = StrategyReadModel.closed_rows
        if db.bind.dialect.name == "postgresql":
            path = "$[*] ? (@.id == $ids[*] || @.trade_id == $ids[*] || @.position_id == $ids[*] || @.entry_at == $dates[*])"
            closed = func.jsonb_path_query_array(
                cast(closed, JSONB), cast(path, JSONPATH), cast({"ids": ids, "dates": dates}, JSONB)
            )
        rows = db.execute(
            select(
                StrategyReadModel.strategy_id,
                StrategyReadModel.open_rows,
                closed,
                StrategyReadModel.watchlist_rows,
                StrategyReadModel.updated_at,
            ).where(StrategyReadModel.strategy_id.in_(selected))
        ).all()
        return {
            sid: dict(open=opened, closed=history, watch=watch, updated_at=at.isoformat())
            for sid, opened, history, watch, at in rows
        }


def quotes(keys):
    from app.services.market_data_store import STORE

    # This is the one existing shared stream. Dispatch never starts sockets or
    # downloads history for individual accounts.
    STORE.demand(keys, "lite-account-risk", priority=150, ttl=30)
    nodes = STORE.quote_nodes(keys, max_age=5)
    from app.services.monthly_options_data import quote_node

    return {key: quote_node(node) for key, node in nodes.items()}


def resolve(p):
    from datetime import datetime

    from app.services.instrument_master import display_cash_rows, stored_master_rows

    rows = stored_master_rows() if p["option"] or p["future"] else display_cash_rows()
    found = [
        r
        for r in rows
        if (
            r.get("instrument_key") == p.get("instrument_key")
            if p.get("instrument_key")
            else r.get("segment") == "NSE_EQ" and r.get("trading_symbol") == p["symbol"]
        )
    ]
    if len(found) != 1:
        raise ValueError("Unique exact-contract instrument mapping unavailable")
    contract = found[0]
    key = contract["instrument_key"]
    lot = positive(contract.get("lot_size")) or 1
    segment = contract.get("segment")
    kind = contract.get("instrument_type")
    if p["option"] or p["future"]:
        if segment != "NSE_FO" or (p["option"] and kind not in ("CE", "PE")) or (p["future"] and kind != "FUT"):
            raise ValueError("Source instrument type does not match the exact contract")
        raw = contract.get("expiry")
        expiry = (
            stamp(raw).date().isoformat()
            if stamp(raw)
            else str(raw)[:10]
            if "-" in str(raw)
            else datetime.fromtimestamp(float(raw) / 1000, s.now().tzinfo).date().isoformat()
        )
        if expiry != p.get("expiry") or expiry < s.now().date().isoformat() or lot != p["lot_size"]:
            raise ValueError("Exact expiry or lot size does not match the source")
        if p["option"] and (
            positive(contract.get("strike_price")) != p.get("strike")
            or str(p.get("kind", "")).upper().split()[-1] != kind
        ):
            raise ValueError("Exact strike or option side does not match the source")
    elif segment != "NSE_EQ":
        raise ValueError("Cash requires the NSE equity instrument")
    tick = positive(contract.get("tick_size"))
    if not tick:
        raise ValueError("Exchange tick size is unavailable")
    # Instrument master tick_size is in paise in Upstox BOD JSON.
    p.update(
        instrument_key=key,
        lot_size=int(lot),
        tick_size=tick / 100,
        broker_symbol=contract.get("trading_symbol"),
        product="D",
        exchange="NSE" if segment == "NSE_EQ" else "NFO",
    )
    return p


def ingest(a, src, now):
    if not a.armed:
        return
    with SessionLocal.begin() as db:
        held = recent_positions(db, a.id, now)
        for sid, setting in a.config.get("strategies", {}).items():
            if not setting.get("enabled") or sid not in s.supported(a.broker):
                continue
            view = src.get(sid, {})
            version = stamp(view.get("updated_at"))
            if not version or not 0 <= (now - version).total_seconds() <= 120:
                continue
            for row in view.get("open", []):
                if sid in ("monthlyOptionBuying", "weeklyOptionBuying") and row.get("book_variant") != "unhedged":
                    continue
                if not fresh_signal(row, setting.get("enabled_at"), now, a.config["signal_age_seconds"]):
                    continue
                source_id = identity(row)
                pid = sha256(f"{a.id}|{sid}|{source_id}".encode()).hexdigest()
                if any(p.id == pid for p in held):
                    continue
                try:
                    payload = resolve(plan(sid, row, setting))
                    if sid in ("monthlyOptionBuying", "weeklyOptionBuying"):
                        sequence = [
                            p
                            for p in held
                            if p.scanner_id == sid
                            and p.payload.get("symbol") == payload["symbol"]
                            and p.payload.get("expiry") == payload["expiry"]
                            and p.payload.get("entry_quantity", 0) > 0
                        ]
                        if not sequence and int(row.get("entry_number") or 1) != 1:
                            continue
                        if len(sequence) >= 2:
                            continue
                        if sequence and (
                            sequence[-1].status != "closed"
                            or sequence[-1].payload.get("exit_reason") != "PREMIUM_TARGET"
                        ):
                            continue
                        payload["entry_number"] = 1 + len(sequence)
                        payload["source"]["entry_number"] = payload["entry_number"]
                        if any(
                            p.scanner_id == sid
                            and p.status not in s.TERMINAL
                            and p.payload.get("symbol") == payload["symbol"]
                            and p.payload.get("expiry") == payload["expiry"]
                            for p in held
                        ):
                            continue
                    status = "pending_entry" if setting["mode"] == "automatic" else "awaiting_approval"
                except ValueError as exc:
                    payload = {"source": row, "symbol": row.get("symbol"), "error": str(exc)}
                    status = "skipped"
                p = Position(
                    id=pid, account_id=a.id, scanner_id=sid, source_id=source_id, status=status, payload=payload
                )
                db.add(p)
                held.append(p)
                s.audit(db, a.id, "signal_reserved", position_id=pid, scanner_id=sid, state=status)


def current_atm(first, now):
    """Select then-current ATM from shared saved catalogue and fresh shared quotes."""
    from app.services.instrument_master import display_read

    @display_read
    def choose():
        from app.services.fetcher import get_instrument_key
        from app.services.futures_dashboard import (
            _contract_kind,
            _contract_label,
            _derivative_rows,
            _instrument_key,
            _lot_size,
            _strike,
        )
        from app.services.unhedged_option_call import atm_call

        cash = quotes({get_instrument_key(first["symbol"])})
        underlying = next(iter(cash.values()), {})
        if not positive(underlying.get("ltp")):
            return None
        contracts = []
        for expiry, row in _derivative_rows(first["symbol"], now.date()):
            if expiry.isoformat() != first["expiry"] or str(row.get("segment")) != "NSE_FO":
                continue
            if _contract_kind(row) not in ("CE", "CALL"):
                continue
            contracts.append(
                dict(
                    instrument_key=_instrument_key(row),
                    expiry=expiry.isoformat(),
                    strike=_strike(row),
                    lot_size=_lot_size(row),
                    option_type="CE",
                    contract=_contract_label(row, first["symbol"], expiry, "CE", _strike(row)),
                )
            )
        selected = atm_call(contracts, underlying["ltp"], first["expiry"])
        if not selected:
            return None
        quote = quotes({selected["instrument_key"]}).get(selected["instrument_key"], {})
        ask = positive(quote.get("ask"))
        return (selected, quote, ask) if ask else None

    return choose()


def target_reentries(a, src, now, selector=current_atm):
    if not a.armed:
        return
    from datetime import date, time
    from zoneinfo import ZoneInfo

    from app.services.market_hours import saved_exchange_holidays
    from app.services.monthly_options import expiry_schedule, previous_session
    from app.services.unhedged_option_call import levels

    holidays = saved_exchange_holidays()
    with SessionLocal() as db:
        history = recent_positions(db, a.id, now)
    for first in history:
        sid = first.scanner_id
        old = first.payload
        if sid not in ("monthlyOptionBuying", "weeklyOptionBuying") or first.status != "closed":
            continue
        if old.get("exit_reason") != "PREMIUM_TARGET" or old.get("entry_number", 1) != 1:
            continue
        setting = a.config.get("strategies", {}).get(sid, {})
        enabled = stamp(setting.get("enabled_at"))
        closed_at = stamp(old.get("closed_at"))
        if not setting.get("enabled") or not closed_at or not enabled or closed_at <= enabled:
            continue
        related = [
            p
            for p in history
            if p.scanner_id == sid
            and p.payload.get("symbol") == old["symbol"]
            and p.payload.get("expiry") == old["expiry"]
            and (p.payload.get("entry_quantity", 0) > 0 or p.status not in s.TERMINAL)
        ]
        if len(related) >= 2:
            continue
        expiry = date.fromisoformat(old["expiry"])
        local = now.astimezone(ZoneInfo("Asia/Kolkata"))
        if not time(9, 30) <= local.time().replace(tzinfo=None) < time(15, 15):
            continue
        if sid == "monthlyOptionBuying":
            close_day, _ = expiry_schedule(expiry, holidays)
            if local.date() > close_day or local.date() == close_day and local.time().replace(tzinfo=None) >= time(11):
                continue
        elif local.date() >= previous_session(expiry, holidays):
            continue
        view = src.get(sid, {})
        version = stamp(view.get("updated_at"))
        if not version or not 0 <= (now - version).total_seconds() <= 120:
            continue
        parent_id = old.get("source_parent_id") or first.source_id
        source_closed = next((r for r in view.get("closed", []) if identity(r) == parent_id), None)
        if source_closed and str(source_closed.get("exit_reason") or "").upper() not in (
            "PREMIUM_STOP",
            "PREMIUM_TARGET",
        ):
            continue
        candidates = [r for r in view.get("open", []) + view.get("watch", []) if r.get("symbol") == old["symbol"]]
        if not candidates:
            continue
        if (
            sid == "weeklyOptionBuying"
            and old["source"].get("lineage_id")
            and not any(r.get("lineage_id") == old["source"]["lineage_id"] for r in candidates)
        ):
            continue
        selected = selector(old, now)
        if not selected:
            continue
        contract, quote, ask = selected
        row = {
            **old["source"],
            **levels(ask, 2),
            "entry_at": now.isoformat(),
            "entry_price": ask,
            "position_id": first.id + ":target-reentry",
            "legs": [{**contract, "side": "BUY"}],
            "entry_quote": quote,
            "reentry_from": first.id,
            "book_variant": "unhedged",
        }
        payload = resolve(plan(sid, row, setting))
        payload.update(source_parent_id=parent_id, entry_number=2)
        pid = sha256(f"{a.id}|{sid}|{first.id}:target-reentry".encode()).hexdigest()
        with SessionLocal.begin() as db:
            if db.get(Position, pid):
                continue
            db.add(
                Position(
                    id=pid,
                    account_id=a.id,
                    scanner_id=sid,
                    source_id=first.id + ":target-reentry",
                    status="pending_entry" if setting["mode"] == "automatic" else "awaiting_approval",
                    payload=payload,
                )
            )
            s.audit(db, a.id, "actual_target_reentry_reserved", position_id=pid, parent_position_id=first.id)


def risk(a, p, all_positions, quote, now, pending_orders=None):
    if p.account_id != a.id:
        raise ValueError("Position belongs to a different account")
    all_positions = [x for x in all_positions if x.account_id == a.id]
    cfg = a.config
    setting = cfg["strategies"].get(p.scanner_id, {})
    if not a.armed or not setting.get("enabled"):
        raise ValueError("New entries are paused")
    if not fresh_signal(p.payload["source"], setting.get("enabled_at"), now, cfg["signal_age_seconds"]):
        raise ValueError("Signal expired; historical entries are never replayed")
    from .policy import admission
    admission(a, p, all_positions)
    active = [
        x
        for x in all_positions
        if x.status not in s.TERMINAL
        and x.id != p.id
        and (x.payload.get("entry_quantity", 0) > 0 or x.status in ("entering", "exiting"))
    ]
    if len(active) >= cfg["max_positions"]:
        raise ValueError("Account position limit reached")
    if sum(x.scanner_id == p.scanner_id for x in active) >= setting["max_positions"]:
        raise ValueError("Strategy position limit reached")
    day = now.astimezone(__import__("zoneinfo").ZoneInfo("Asia/Kolkata")).date()
    pnl = 0.0
    for x in all_positions:
        v = x.payload
        exit_at = stamp(v.get("closed_at"))
        if x.status != "closed" or exit_at and exit_at.date() == day:
            pnl += v.get("estimated_net_pnl", 0) or 0
    if pnl <= -cfg["daily_loss_limit"]:
        raise ValueError("Account daily loss limit reached")
    payload = p.payload
    price = positive(quote.get("ask" if payload["direction"] > 0 else "bid"))
    if not price:
        raise ValueError("Waiting for a fresh executable shared quote")
    if abs(price / payload["reference_price"] - 1) * 100 > cfg["entry_drift_pct"]:
        raise ValueError("Entry drift exceeds the account limit")
    from .policy import quantity as sized_quantity
    quantity = sized_quantity(a, payload, setting, price)
    if quantity <= 0:
        raise ValueError("Configured sizing cannot fund a unit or exchange lot")
    if pending_orders is None:
        with SessionLocal() as db:
            pending_orders = list(
                db.scalars(select(Intent).where(Intent.account_id == a.id, Intent.status.not_in(ORDER_DONE)))
            )
    # Accepted/uncertain entry orders reserve capital even before fills arrive.
    # Otherwise several strategies in one dispatch could each spend the same cash.
    used = 0.0
    for x in active:
        value = (x.payload.get("entry_price") or x.payload.get("reference_price") or 0) * max(
            0, x.payload.get("entry_quantity", 0) - x.payload.get("exit_quantity", 0)
        )
        value += sum(
            max(0, i.quantity - i.payload.get("filled_quantity", 0)) * i.payload["price"]
            for i in pending_orders
            if i.account_id == a.id and i.position_id == x.id and not i.payload["exit"]
        )
        used += value * (0.3 if x.payload.get("future") else 1)
    needed = price * quantity * (0.3 if payload["future"] else 1)
    if used + needed > cfg["capital"]:
        raise ValueError("Account capital allocation limit reached")
    return quantity


def reserve(a, p, side, quantity, price, exit_reason=None):
    with SessionLocal.begin() as db:
        current_account = db.get(Account, a.id, with_for_update=True)
        current = db.get(Position, p.id, with_for_update=True)
        if not current_account or not current or current.account_id != a.id or p.account_id != a.id:
            raise ValueError("Position does not belong to this account")
        if not exit_reason and (not current_account.armed or current_account.updated_at != a.updated_at):
            return None
        if current.payload.get("manual_confirmation", {}).get("state") == "pending":
            return None
        if not exit_reason:
            from .policy import admission
            admission(current_account, current, list(db.scalars(select(Position).where(Position.account_id == a.id, Position.status.not_in(s.TERMINAL)))))
        existing = list(db.scalars(select(Intent).where(Intent.position_id == p.id)))
        if any(i.status not in ORDER_DONE for i in existing):
            return None
        if exit_reason and existing:
            latest = max(existing, key=lambda i: i.created_at)
            if (
                latest.status == "rejected"
                and latest.payload.get('exit')
                and stamp(latest.updated_at)
                and (s.now() - stamp(latest.updated_at)).total_seconds() < 30
            ):
                return None
        if existing:
            latest = max(existing, key=lambda i: i.created_at)
            if (
                latest.payload.get("deferred")
                and bool(latest.payload.get('exit')) == bool(exit_reason)
                and stamp(latest.updated_at)
                and (s.now() - stamp(latest.updated_at)).total_seconds() < (30 if exit_reason else 15)
            ):
                return None
        # Every attempt has a durable unique tag. A new exit attempt is allowed
        # only after the preceding broker order has a confirmed terminal state.
        key = sha256(f"{a.id}|{p.id}|{side}|{len(existing)}".encode()).hexdigest()
        payload = dict(
            instrument_key=p.payload["instrument_key"],
            product=p.payload["product"],
            price=price,
            order_ids=[],
            exit=exit_reason is not None,
            reason=exit_reason,
            filled_quantity=0,
        )
        intent = Intent(
            id=key,
            account_id=a.id,
            position_id=p.id,
            tag="L" + key[:31],
            side=side,
            quantity=quantity,
            status="reserved",
            payload=payload,
        )
        db.add(intent)
        current.status = "exiting" if exit_reason else "entering"
        if not exit_reason and a.broker == "demo" and current.payload.get("future"):
            setting = current_account.config["strategies"][current.scanner_id]
            current.payload = {**current.payload, "sizing": deepcopy(setting),
                               "fractional_demo_sizing": setting.get("sizing_mode", "lots") != "lots"}
        if exit_reason:
            current.payload = {**current.payload, "pending_exit": exit_reason}
        s.audit(db, a.id, "order_reserved", position_id=p.id, intent_id=key, side=side, quantity=quantity)
        db.flush()
        db.expunge(intent)
        return intent


def verify_demo_source(position, account, now):
    """Recheck the selected futures source after ticket preparation; no downloads."""
    from .domain import FUTURES
    if position.scanner_id not in FUTURES:
        return
    with SessionLocal() as db:
        opened = StrategyReadModel.open_rows
        if db.bind.dialect.name == 'postgresql':
            opened = func.jsonb_path_query_array(cast(opened, JSONB),
                cast('$[*] ? (@.id == $id || @.trade_id == $id || @.position_id == $id)', JSONPATH),
                cast({'id':position.source_id}, JSONB))
        saved = db.execute(select(opened, StrategyReadModel.updated_at).where(
            StrategyReadModel.strategy_id == position.scanner_id)).first()
    if not saved or not stamp(saved.updated_at) or not 0 <= (now-stamp(saved.updated_at)).total_seconds() <= 120:
        raise DeferredSubmission('Current source position unavailable; no demo entry')
    row = next((row for row in saved[0] if identity(row) == position.source_id), None)
    setting = account.config['strategies'].get(position.scanner_id,{})
    if not row or not fresh_signal(row,setting.get('enabled_at'),now,account.config['signal_age_seconds']):
        raise DeferredSubmission('Source position closed, expired or unavailable; no demo entry')
    current = plan(position.scanner_id,row,setting)
    if any(current.get(field)!=position.payload.get(field) for field in ('symbol','instrument_key','expiry','lot_size','direction')):
        raise DeferredSubmission('Source contract or direction changed; no substitute demo entry')


def submit(adapter, intent):
    with SessionLocal.begin() as db:
        row = db.get(Intent, intent.id, with_for_update=True)
        if row.account_id != intent.account_id:
            raise ValueError("Order intent belongs to a different account")
        if row.status != "reserved":
            return
        row.status = "submitting"  # committed before the irreversible HTTP/browser click
    try:
        ids = adapter.submit(intent)
        state = "accepted"
        error = None
    except DeferredSubmission as exc:
        with SessionLocal.begin() as db:
            row = db.get(Intent, intent.id, with_for_update=True)
            row.status = "cancelled"
            row.payload = {**row.payload, "deferred": True, "error": str(exc)}
            position = db.get(Position, row.position_id, with_for_update=True)
            position.status = "open" if row.payload["exit"] else "pending_entry"
            position.payload = {**position.payload, "entry_wait": str(exc)}
            from app.lite_telegram import enqueue
            enqueue(db, row, position, "deferred")
            s.audit(db, intent.account_id, "order_not_submitted", intent_id=intent.id, reason=str(exc))
        return
    except Rejected as exc:
        ids = []
        state = "rejected"
        error = str(exc)
    except Exception:
        ids = []
        state = "unknown"
        error = "Submission outcome unknown; reconcile before retrying"
    with SessionLocal.begin() as db:
        row = db.get(Intent, intent.id, with_for_update=True)
        row.status = state
        row.payload = {**row.payload, "order_ids": ids, "error": error}
        if state == "rejected":
            position = db.get(Position, row.position_id, with_for_update=True)
            position.status = (
                "open"
                if position.payload.get("entry_quantity", 0) > position.payload.get("exit_quantity", 0)
                else "rejected"
            )
            position.payload = {**position.payload, "execution_error": error}
        if state in ("unknown", "rejected"):
            from app.lite_telegram import enqueue
            enqueue(db, row, db.get(Position, row.position_id), "unknown" if state == "unknown" else "failed")
        s.audit(db, intent.account_id, "order_" + state, intent_id=intent.id)


def reconcile(a, adapter):
    with SessionLocal() as db:
        pending = list(db.scalars(select(Intent).where(Intent.account_id == a.id, Intent.status.not_in(ORDER_DONE))))
    for intent in pending:
        if intent.status == "manual_pending":
            if a.broker == "demo":
                from app.lite_telegram import verify_manual
                next_at = stamp(intent.payload.get("manual_retry_at"))
                if not next_at or s.now() >= next_at:
                    try:
                        verified = verify_manual(a, adapter, intent)
                    except Exception:
                        verified = False
                        LOG.warning("Manual Demo receipt verification deferred for account %s", a.id)
                    if not verified:
                        with SessionLocal.begin() as db:
                            current = db.get(Intent, intent.id)
                            current.payload = {**current.payload, "manual_retry_at": (s.now()+timedelta(seconds=30)).isoformat()}
                            position = db.get(Position, current.position_id)
                            position.payload = {**position.payload, "entry_wait": "Manual reply received; retries paused. Awaiting one exact Demo receipt and matching account net position."}
            continue
        if intent.status == "reserved":
            # A crash before submit is distinguishable from a crash during it.
            # Do not send a stale entry after restart; only a current risk cycle
            # can create a fresh replacement after this local reservation ends.
            with SessionLocal.begin() as db:
                row = db.get(Intent, intent.id)
                row.status = "cancelled"
                position = db.get(Position, row.position_id, with_for_update=True)
                position.status = (
                    "open"
                    if position.payload.get("entry_quantity", 0) > position.payload.get("exit_quantity", 0)
                    else "expired"
                )
            continue
        ids = intent.payload.get("order_ids", [])
        if not ids:
            matches = adapter.find(intent.tag)
            ids = [str(r["order_id"]) for r in matches]
            if not ids:
                continue  # absence is not proof that a timed-out POST failed
        details = [adapter.order(oid) for oid in ids]
        trades = [t for oid in ids for t in adapter.trades(oid)]
        record_fills(intent, details, trades, ids)
        if any(str(r.get("status", "")).lower() not in ORDER_DONE for r in details):
            created = stamp(intent.created_at)
            if created and (s.now() - created).total_seconds() > a.config["limit_timeout_seconds"]:
                for row in details:
                    if str(row.get("status", "")).lower() not in ORDER_DONE:
                        adapter.cancel(str(row["order_id"]))


def record_fills(intent, details, trades, ids):
    with SessionLocal.begin() as db:
        row = db.get(Intent, intent.id, with_for_update=True)
        position = db.get(Position, row.position_id, with_for_update=True)
        if row.account_id != intent.account_id or position.account_id != row.account_id:
            raise ValueError("Fill does not belong to this account's position")
        for detail in details:
            if detail.get("instrument_token") and detail["instrument_token"] != row.payload["instrument_key"]:
                raise ValueError("Broker order instrument differs from the reserved contract")
            if detail.get("transaction_type") and detail["transaction_type"] != row.side:
                raise ValueError("Broker order direction differs from the reserved order")
            if detail.get("tag") and detail["tag"] != row.tag:
                raise ValueError("Broker order tag differs from the reserved intent")
        p = deepcopy(position.payload)
        previous_entry = p.get("entry_quantity", 0)
        exit_order = row.payload["exit"]
        for t in trades:
            if str(t.get("order_id")) not in ids or str(t.get("transaction_type")).upper() != row.side:
                raise ValueError("Broker fill does not match the reserved account order")
            trade_id = str(t.get("trade_id") or "")
            if not trade_id:
                raise ValueError("Broker trade ID is missing")
            fid = sha256(f"{row.account_id}|{t['order_id']}|{trade_id}".encode()).hexdigest()
            if db.get(Fill, fid):
                continue
            qty = positive(t.get("quantity"))
            price = positive(t.get("average_price"))
            if not qty or qty != int(qty) or not price:
                raise ValueError("Invalid broker fill")
            filled = row.payload.get("filled_quantity", 0)
            # Re-read already recorded quantities rather than trusting a stale
            # HTTP worker snapshot when callbacks or a restart overlap.
            existing = list(db.scalars(select(Fill).where(Fill.intent_id == row.id)))
            if sum(f.payload["quantity"] for f in existing) + qty > row.quantity:
                raise ValueError("Broker fill exceeds reserved quantity")
            db.add(
                Fill(
                    id=fid,
                    account_id=row.account_id,
                    intent_id=row.id,
                    payload=dict(order_id=str(t["order_id"]), trade_id=trade_id, quantity=int(qty), price=price),
                )
            )
            db.flush()
            prefix = "exit" if exit_order else "entry"
            p[prefix + "_quantity"] = p.get(prefix + "_quantity", 0) + int(qty)
            p[prefix + "_value"] = p.get(prefix + "_value", 0) + qty * price
        all_fills = list(db.scalars(select(Fill).where(Fill.intent_id == row.id)))
        total = sum(f.payload["quantity"] for f in all_fills)
        states = [str(r.get("status", "")).lower() for r in details]
        # Terminal broker state with unaccounted trades remains unresolved.
        reported = sum(int(r.get("filled_quantity") or 0) for r in details)
        if reported > total:
            row.status = "accepted"
        elif states and all(status in ORDER_DONE for status in states):
            row.status = "complete" if total else "rejected" if "rejected" in states else "cancelled"
        else:
            row.status = "accepted"
        row.payload = {**row.payload, "order_ids": ids, "filled_quantity": total}
        if p.get("entry_quantity"):
            if p["entry_quantity"] != previous_entry:
                locked = p.get("premium_stop") if p.get("profit_lock_active") else None
                after_fill(p)
                if locked is not None:
                    p["premium_stop"] = max(locked, p.get("premium_stop") or 0)
            if p.get("exit_quantity", 0) >= p["entry_quantity"]:
                p.update(
                    exit_price=p["exit_value"] / p["exit_quantity"],
                    closed_at=s.now().isoformat(),
                    exit_reason=p.get("pending_exit") or row.payload.get("reason") or "STRATEGY_EXIT",
                )
                p["gross_pnl"] = p.get("direction", 1) * (p["exit_value"] - p["entry_value"])
                p["estimated_net_pnl"] = p["gross_pnl"] - p["sizing"]["cost_per_roundtrip"] * (
                    cost_lots(p)
                )
                position.status = "closed"
            elif row.status in ORDER_DONE:
                position.status = "open"
        elif row.status in ORDER_DONE:
            position.status = "rejected"
        position.payload = p
        if total > intent.payload.get("filled_quantity", 0):
            from app.lite_telegram import enqueue
            enqueue(db, row, position, "filled")
        elif row.status in ("rejected", "cancelled") and not total:
            from app.lite_telegram import enqueue
            enqueue(db, row, position, "failed")


def run_account(a, src, quote_map, adapter, now, clock=None):
    reconcile(a, adapter)
    now = clock() if clock else now
    ingest(a, src, now)
    target_reentries(a, src, now)
    with SessionLocal() as db:
        positions = recent_positions(db, a.id, now)
    for position in positions:
        now = clock() if clock else now
        if position.status in s.TERMINAL:
            continue
        p = deepcopy(position.payload)
        sid = position.scanner_id
        q = quote_map.get(p.get("instrument_key"), {})
        at = stamp(q.get("quoted_at"))
        if clock and (not at or not 0 <= (now - at).total_seconds() <= 5):
            q = quotes({p["instrument_key"]}).get(p["instrument_key"], {})
            now = clock()
        view = src.get(sid, {})
        closed = next(
            (r for r in view.get("closed", []) if identity(r) == p.get("source_parent_id", position.source_id)), None
        )
        if p.get("entry_quantity", 0) > p.get("exit_quantity", 0):
            reason = p.get("pending_exit") or mark_and_reason(p, q, closed, now)
            with SessionLocal.begin() as db:
                current = db.get(Position, position.id, with_for_update=True)
                if current.payload.get("pending_exit"):
                    p["pending_exit"] = current.payload["pending_exit"]
                    reason = p["pending_exit"]
                current.payload = p
            if reason:
                side = "BUY" if p["direction"] < 0 else "SELL"
                qty = p["entry_quantity"] - p.get("exit_quantity", 0)
                try:
                    price = executable(p, q, now, side, qty, a.config)
                except ValueError:
                    continue
                intent = reserve(a, position, side, qty, price, reason)
                if intent:
                    submit(adapter, intent)
                    if a.broker == "demo":
                        reconcile(a, adapter)
            continue
        if position.status not in {"pending_entry", "awaiting_approval"}:
            continue
        if closed or not fresh_signal(
            p["source"], a.config["strategies"].get(sid, {}).get("enabled_at"), now, a.config["signal_age_seconds"]
        ):
            with SessionLocal.begin() as db:
                current = db.get(Position, position.id)
                current.status = "expired"
            continue
        if position.status == "awaiting_approval":
            continue
        try:
            with SessionLocal() as db:
                current_positions = recent_positions(db, a.id, now)
            qty = risk(a, position, current_positions, q, now)
            side = "BUY" if p["direction"] > 0 else "SELL"
            price = executable(p, q, now, side, qty, a.config)
            intent = reserve(a, position, side, qty, price)
            if intent:
                submit(adapter, intent)
                if a.broker == "demo":
                    # Demo market tickets return executed receipts immediately.
                    # Account/strategy siblings can then use their actual net
                    # quantities without a second browser or extra report reads.
                    reconcile(a, adapter)
        except ValueError as exc:
            with SessionLocal.begin() as db:
                current = db.get(Position, position.id)
                current.payload = {**current.payload, "entry_wait": str(exc)}


def cycle(adapter_factory=None):
    if not LOCK.acquire(False):
        return
    try:
        from app.services.market_hours import is_market_hours

        from .demo import reap

        reap()
        if not is_market_hours():
            return
        now = s.now()
        with SessionLocal() as db:
            active = set(db.scalars(select(Position.account_id).where(Position.status.not_in(s.TERMINAL))))
            accounts = list(db.scalars(select(Account).where((Account.armed.is_(True)) | Account.id.in_(active))))
            held = list(db.scalars(select(Position).where(Position.status.not_in(s.TERMINAL))))
        if not accounts:
            return
        selected = {sid for a in accounts for sid, cfg in a.config.get("strategies", {}).items() if cfg.get("enabled")}
        selected.update(p.scanner_id for p in held)
        with SessionLocal() as db:
            targets = list(
                db.scalars(
                    select(Position).where(
                        Position.status == "closed",
                        Position.account_id.in_([a.id for a in accounts]),
                        Position.created_at >= now - timedelta(days=45),
                        Position.scanner_id.in_(("monthlyOptionBuying", "weeklyOptionBuying")),
                    )
                )
            )
        src = sources(selected, held + targets)
        keys = {p.payload.get("instrument_key") for p in held}
        for a in accounts:
            for sid, cfg in a.config.get("strategies", {}).items():
                if not cfg.get("enabled"):
                    continue
                for row in src.get(sid, {}).get("open", []):
                    try:
                        keys.add(resolve(plan(sid, row, cfg))["instrument_key"])
                    except (ValueError, TypeError):
                        continue
        quote_map = quotes(keys - {None})
        for a in accounts:
            adapter = None
            try:
                if adapter_factory:
                    adapter = adapter_factory(a)
                elif a.broker == "upstox":
                    adapter = Upstox(a)
                else:
                    from .demo import Demo

                    adapter = Demo(a)
                if a.verified_identity != a.expected_identity:
                    raise ValueError("Account verification required; exits retain pending state")
                run_account(a, src, quote_map, adapter, s.now(), clock=s.now)
            except Exception as exc:
                LOG.warning("Account cycle unavailable: %s (%s)", a.id, type(exc).__name__)
                with SessionLocal.begin() as db:
                    current = db.get(Account, a.id)
                    health = {
                        "state": "attention",
                        "message": str(exc)[:200]
                        if isinstance(exc, ValueError)
                        else "Connection unavailable; retrying reconciliation",
                    }
                    if current.health != health:
                        current.health = health
            finally:
                if adapter:
                    adapter.close()
    finally:
        LOCK.release()
