"""Daily Inside Bar futures rolls: two observed fills, atomic contract lineage."""

from __future__ import annotations

from copy import deepcopy
from datetime import date, time, timedelta
from hashlib import sha256

from sqlalchemy import select, text

from app.models import InsideBarRsiRvolTrade as Trade
from app.models import TradeEvent
from app.services.market_hours import now_ist
from app.services.paper_execution import paper_cycle, price

VERSION = "ib-futures-roll-v1"
ACTIVE = ("Open", "T1_Hit")


def expiry_day(value):
    try:
        return date.fromisoformat(str(value)[:10])
    except (ValueError, TypeError):
        return None


def state(trade, now, holidays=()):
    expiry = expiry_day(trade.get("futures_expiry"))
    if not expiry:
        return "unknown"
    if now.date() > expiry:
        return "expired"
    from app.services.monthly_options import previous_session

    deadline = previous_session(expiry, holidays)
    return (
        "due"
        if now.date() > deadline or (now.date() == deadline and now.time().replace(tzinfo=None) >= time(15, 15))
        else "not_due"
    )


def serial(row):
    result = deepcopy(row.entry_snapshot or {})
    for column in row.__table__.columns:
        if column.name in ("entry_snapshot", "exit_snapshot"):
            continue
        value = getattr(row, column.name)
        result[column.name] = (
            value.isoformat()
            if hasattr(value, "isoformat")
            else float(value)
            if hasattr(value, "__float__") and not isinstance(value, (int, bool))
            else value
        )
    result["side"] = "SHORT" if row.entry_trigger == "breakdown" else "LONG"
    if row.status in ACTIVE:
        result["pnl_inr"] = (row.entry_snapshot or {}).get("pnl_inr")
    result["last_price"] = result.get("last_price", float(row.entry_price))
    result["target_2r"] = result.get("target_2")
    return result


def record(db, row, kind, now, details):
    key = sha256(f"{VERSION}:{row.id}:{kind}".encode()).hexdigest()
    if not db.get(TradeEvent, key):
        db.add(
            TradeEvent(
                event_key=key,
                scanner_id="ibrScanner",
                trade_key=f"ib:{row.id}",
                symbol=row.symbol,
                event_type=f"rollover_{kind}",
                previous_state="open" if kind == "closed" else "watchlist",
                current_state=kind,
                event_time=now,
                observed_at=now,
                side="SHORT" if row.entry_trigger == "breakdown" else "LONG",
                entry_price=row.entry_price,
                price=details.get("exit_price", details.get("entry_price")),
                details=details,
            )
        )


def apply(db, plans, now):
    """Quotes are fetched outside the transaction, then revalidated under the book lock."""
    if db.bind.dialect.name == "postgresql":
        db.execute(text("SELECT pg_advisory_xact_lock(73402819)"))
    result = {"opened": [], "closed": [], "pending": []}
    for plan in plans:
        row = db.scalar(select(Trade).where(Trade.id == plan["id"]).with_for_update())
        if not row or row.origin != "live" or row.status not in ACTIVE:
            continue
        snap = deepcopy(row.entry_snapshot or {})
        # Another worker or an accounting correction may have changed this leg.
        if snap.get("futures_instrument_key") != plan.get("held_key") or str(row.futures_expiry) != plan.get(
            "held_expiry"
        ):
            continue
        issue = plan.get("issue")
        if row.futures_expiry is None:
            issue = "Recorded contract expiry requires accounting review"
        elif now.date() > row.futures_expiry:
            issue = "Expired contract requires accounting review; no historical rollover fill created"
        contract = plan.get("contract") or {}
        remaining = int(row.remaining_lots or 0)
        if remaining <= 0:
            issue = "Recorded whole-lot quantity requires review"
        if remaining > int(row.lots or 0) or int(row.lot_size or 0) <= 0:
            issue = "Recorded whole-lot quantity requires review"
        if not issue and (
            not contract.get("instrument_key")
            or not expiry_day(contract.get("expiry"))
            or expiry_day(contract["expiry"]) <= row.futures_expiry
            or int(contract.get("lot_size") or 0) <= 0
        ):
            issue = "Next listed futures contract unavailable"
        long = row.entry_trigger != "breakdown"
        out_side, in_side = ("bid", "ask") if long else ("ask", "bid")
        old_q, new_q = plan.get("old_quote") or {}, plan.get("new_quote") or {}
        old = (
            price(
                old_q,
                now,
                key=plan["held_key"],
                side=out_side,
                quantity=int(row.lot_size or 0) * remaining,
                after=row.entry_at,
            )
            if not issue
            else None
        )
        new = (
            price(
                new_q, now, key=contract["instrument_key"], side=in_side, quantity=int(contract["lot_size"]) * remaining
            )
            if not issue
            else None
        )
        if not issue and (old is None or new is None):
            issue = "Fresh executable quotes and depth required for both rollover legs"
        if issue:
            snap.update(rollover_state="pending", rollover_issue=issue, rollover_checked_at=now.isoformat())
            row.entry_snapshot = snap
            result["pending"].append({"id": row.id, "symbol": row.symbol, "reason": issue})
            continue
        spread = new - old

        def translated(value):
            return round(float(value) + spread, 4) if value is not None else None

        levels = [translated(row.stop_price), translated(row.target_1), translated(row.target_2)]
        if any(value is not None and value <= 0 for value in levels):
            snap.update(
                rollover_state="pending",
                rollover_issue="Translated levels are invalid",
                rollover_checked_at=now.isoformat(),
            )
            row.entry_snapshot = snap
            result["pending"].append({"id": row.id, "symbol": row.symbol, "reason": "Translated levels are invalid"})
            continue
        cost_per_lot = float(snap.get("cost_per_lot", 500))
        prior_partial = (
            (float(row.t1_exit_price) - float(row.entry_price))
            * (1 if long else -1)
            * int(row.lot_size)
            * int(row.t1_closed_lots or 0)
            if row.t1_exit_price
            else 0
        )
        gross = prior_partial + (old - float(row.entry_price)) * (1 if long else -1) * int(row.lot_size) * remaining
        row.costs_inr = round(cost_per_lot * int(row.lots), 2)
        row.pnl_inr = round(gross - float(row.costs_inr), 2)
        row.pnl_points = round((old - float(row.entry_price)) * (1 if long else -1), 4)
        row.exit_price = old
        row.exit_at = now
        row.exit_reason = "ROLLOVER"
        row.status = "Closed"
        row.remaining_lots = 0
        row.exit_snapshot = {
            "reason": "ROLLOVER",
            "execution_price": old,
            "exit_quote": deepcopy(old_q),
            "next_contract": contract,
            "rollover_version": VERSION,
            "gross_pnl_inr": round(gross, 2),
            "costs_inr": float(row.costs_inr),
            "net_pnl_inr": float(row.pnl_inr),
        }
        old_state = "T1_Hit" if row.t1_hit_at else "Open"
        mark = price(
            new_q, now, key=contract["instrument_key"], side=out_side, quantity=int(contract["lot_size"]) * remaining
        )
        next_snap = {
            **snap,
            "futures_instrument_key": contract["instrument_key"],
            "futures_contract": contract["contract"],
            "futures_expiry": contract["expiry"],
            "lot_size": int(contract["lot_size"]),
            "entry_quote": deepcopy(new_q),
            "execution_basis": "futures",
            "entry_price": new,
            "last_price": mark,
            "stop_price": levels[0],
            "target_1": levels[1],
            "target_2r": levels[2],
            "initial_stop_price": translated(snap.get("initial_stop_price")),
            "rollover_state": "current",
            "rollover_issue": None,
            "rollover_version": VERSION,
            "cost_per_lot": cost_per_lot,
            "rolled_from": row.id,
            "lineage_id": snap.get("lineage_id", row.id),
            "original_entry_at": snap.get("original_entry_at", row.entry_at.isoformat()),
            "rollover_count": int(snap.get("rollover_count") or 0) + 1,
            "rollover_price_adjustment": round(spread, 4),
            "price_stale": mark is None,
            "last_price_at": new_q.get("quoted_at"),
            "pnl_inr": round(
                (mark - new) * (1 if long else -1) * int(contract["lot_size"]) * remaining - cost_per_lot * remaining, 2
            )
            if mark is not None
            else None,
        }
        successor = Trade(
            origin="live",
            symbol=row.symbol,
            futures_contract=contract["contract"],
            futures_expiry=expiry_day(contract["expiry"]),
            lot_size=int(contract["lot_size"]),
            lots=remaining,
            remaining_lots=remaining,
            signal_timeframe=row.signal_timeframe,
            inside_bar_high=row.inside_bar_high,
            inside_bar_low=row.inside_bar_low,
            rsi_at_entry=row.rsi_at_entry,
            rvol_at_entry=row.rvol_at_entry,
            entry_trigger=row.entry_trigger,
            entry_price=new,
            stop_price=levels[0],
            target_1=levels[1],
            target_2=levels[2],
            capital_at_entry=row.capital_at_entry,
            capital_tier=row.capital_tier,
            status=old_state,
            entry_at=now,
            t1_hit_at=now if row.t1_hit_at else None,
            entry_snapshot=next_snap,
            costs_inr=round(cost_per_lot * remaining, 2),
        )
        db.add(successor)
        db.flush()
        closed, opened = serial(row), serial(successor)
        closed["last_price"] = old
        opened["change_pct"] = 0
        record(db, row, "closed", now, closed)
        record(db, successor, "open", now, opened)
        result["closed"].append(closed)
        result["opened"].append(opened)
    return result


@paper_cycle("ibrScanner")
def rollover_positions(trades, now=None):
    from app.db import SessionLocal
    from app.services.futures_dashboard import resolve_stock_future
    from app.services.market_hours import is_market_hours
    from app.services.monthly_options import trading_day
    from app.services.monthly_options_data import _quotes, market_calendar
    from app.services.upstox_client import UpstoxClient

    supplied = now
    now = now_ist(now)
    candidates = [
        t
        for t in trades
        if (
            (t.get("execution_basis") == "futures" and t.get("futures_instrument_key"))
            or (expiry_day(t.get("futures_expiry")) and expiry_day(t["futures_expiry"]) < now.date())
        )
        and (
            not expiry_day(t.get("futures_expiry")) or now.date() >= expiry_day(t["futures_expiry"]) - timedelta(days=7)
        )
    ]
    if not candidates:
        from app.services.runtime_state import set_runtime_state

        # Clear an earlier pending warning once no leg needs a roll.
        set_runtime_state(
            "ib_futures_rollover_v1",
            {"checked_at": now_ist(supplied).isoformat(), "pending": [], "rolled": 0, "status": "ready"},
        )
        return {"opened": [], "closed": [], "pending": []}
    client = UpstoxClient()
    plans = []
    keys = set()
    holidays = None
    for trade in candidates:
        plan = {
            "id": trade["id"],
            "held_key": trade.get("futures_instrument_key"),
            "held_expiry": str(trade.get("futures_expiry")),
        }
        if state(trade, now) == "expired":
            plan["issue"] = "Expired contract requires accounting review; no historical rollover fill created"
        elif not is_market_hours(now):
            plan["issue"] = "Rollover waits for the exchange session"
        else:
            try:
                if holidays is None:
                    holidays = market_calendar(client, now)
                if not trading_day(now.date(), holidays) or state(trade, now, holidays) != "due":
                    continue
                contract = resolve_stock_future(
                    trade["symbol"], now.date(), after_expiry=expiry_day(trade["futures_expiry"])
                )
                if not contract:
                    plan["issue"] = "Next listed futures contract unavailable"
                else:
                    plan["contract"] = contract
                    keys.update((plan["held_key"], contract["instrument_key"]))
            except Exception:
                plan["issue"] = "Rollover contract or exchange calendar unavailable"
        plans.append(plan)
    try:
        quotes = _quotes(client, sorted(keys)) if keys else {}
    except Exception:
        quotes = {}
    for plan in plans:
        plan["old_quote"] = quotes.get(plan["held_key"], {})
        plan["new_quote"] = quotes.get((plan.get("contract") or {}).get("instrument_key"), {})
    checked = now_ist(supplied)
    with SessionLocal() as db, db.begin():
        result = apply(db, plans, checked)
    pending = {p["id"]: p for p in result["pending"]}
    from app.services import operations_monitor
    from app.services.runtime_state import set_runtime_state

    set_runtime_state(
        "ib_futures_rollover_v1",
        {
            "checked_at": checked.isoformat(),
            "pending": result["pending"],
            "rolled": len(result["opened"]),
            "status": "pending" if result["pending"] else "ready",
        },
    )
    for item in result["pending"]:
        operations_monitor.error("Daily Inside Bar:rollover", "Rollover pending", f"{item['symbol']}: {item['reason']}")
    for trade in trades:
        if trade.get("id") in pending:
            trade.update(rollover_state="pending", status="Rollover pending", execution_status="Rollover pending")
    return result
