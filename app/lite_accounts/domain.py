"""Live selection, exact-instrument plans and actual-fill accounting. No HTTP."""

import math
from copy import deepcopy
from datetime import datetime
from hashlib import sha256
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")
CASH = {"cash": "Weekly Cash", "cashv2": "Weekly Cash 2.0", "vcp": "VCP", "momentum15": "Monthly 15"}
OPTIONS = {
    "monthlyOptionBuying": "Monthly Option Buying",
    "weeklyOptionBuying": "Weekly Leadership Option Buying",
    "niftyEmaOtm": "NIFTY 9/21 EMA OTM",
    "priceActionOptions": "Price Action Options",
    "niftySupertrend": "NIFTY Supertrend",
}
FUTURES = {
    "futuresMomentum": "Monthly Momentum",
    "weeklyMomentum12m": "Weekly Momentum 12M",
    "leaderPullback21": "Leader Pullback to 21 EMA",
}
CATALOG = {
    **{k: dict(label=v, segment="cash") for k, v in CASH.items()},
    **{k: dict(label=v, segment="options") for k, v in OPTIONS.items()},
    **{k: dict(label=v, segment="futures") for k, v in FUTURES.items()},
}

TERMINAL = {"closed", "rejected", "expired", "skipped"}
DEFAULTS = dict(
    armed=False,
    expected_account="",
    static_ip_verified=False,
    cash_sell_authorised=False,
    capital=500000.0,
    daily_loss_limit=7500.0,
    max_positions=5,
    signal_age_seconds=90,
    entry_drift_pct=0.5,
    spread_pct=2.0,
    limit_timeout_seconds=20,
    session_loss_day=None,
    strategies={},
)
STRATEGY_DEFAULT = dict(
    enabled=False, mode="approval", amount=25000.0, lots=1, max_positions=1, cost_per_roundtrip=150.0,
    sizing_mode="lots", lot_fraction=0.25
)


def stamp(v):
    if not v:
        return None
    try:
        t = v if isinstance(v, datetime) else datetime.fromisoformat(str(v).replace("Z", "+00:00"))
        return t.astimezone(IST) if t.tzinfo else None
    except (TypeError, ValueError):
        return None


def number(v):
    try:
        n = float(v)
        return n if not isinstance(v, bool) and math.isfinite(n) else None
    except (ValueError, TypeError):
        return None


def positive(v):
    n = number(v)
    return n if n is not None and n > 0 else None


def identity(row):
    at = row.get("entry_at") or row.get("entry_time") or row.get("entry_date")
    return str(
        row.get("position_id")
        or row.get("trade_id")
        or row.get("id")
        or sha256(f"{row.get('symbol')}|{at}".encode()).hexdigest()
    )[:180]


def source_rows(scanner, model):
    rows = deepcopy(model.open_rows or [])
    closed = deepcopy(model.closed_rows or [])
    if scanner in ("monthlyOptionBuying", "weeklyOptionBuying"):
        rows = [r for r in rows if r.get("book_variant") == "unhedged"]
        closed = [r for r in closed if r.get("book_variant") == "unhedged"]
    return rows, closed


def fresh_signal(row, enabled_at, now, max_age):
    at = stamp(row.get("entry_at") or row.get("entry_time") or row.get("entry_date"))
    enabled = stamp(enabled_at)
    if not at or not enabled or at <= enabled or not 0 <= (now - at).total_seconds() <= max_age:
        return False
    if row.get("entry_mode") == "same_day_ema_reclaim":
        local = now.astimezone(IST)
        if not 915 <= local.hour * 60 + local.minute < 930 or local.date() != at.astimezone(IST).date():
            return False
    if any(word in str(row.get("price_basis") or "").lower() for word in ("user-entered", "manual")):
        return False
    basis = str(row.get("execution_basis") or row.get("execution_evidence") or "").lower()
    if any(word in basis for word in ("approximation", "historical", "backtest", "research")):
        return False
    return not any(
        row.get(k) for k in ("manual_entry", "reconciliation_required", "pending_exit", "pending_exit_reason")
    )


def plan(scanner, row, setting):
    if scanner not in CATALOG:
        raise ValueError("Strategy is not available for live trading")
    option = scanner in OPTIONS
    future = scanner in FUTURES
    p = dict(
        scanner_id=scanner,
        symbol=str(row.get("symbol") or row.get("symbol_name") or "").upper(),
        source_id=identity(row),
        source=deepcopy(row),
        product="NRML" if option else "CNC",
        exchange="NFO" if option else "NSE",
        option=option,
        future=future,
        direction=-1 if str(row.get("side", "")).upper() in ("SHORT", "SELL") else 1,
        sizing=deepcopy(setting),
        entry_quantity=0,
        exit_quantity=0,
        entry_value=0.0,
        exit_value=0.0,
        orders=[],
    )
    if not p["symbol"]:
        raise ValueError("Source symbol is missing")
    legs = row.get("legs") or []
    if legs:
        if len(legs) != 1 or legs[0].get("side") != "BUY":
            raise ValueError("This live release accepts one long option only; spreads and short legs are blocked")
        leg = legs[0]
        p.update(
            instrument_key=leg.get("instrument_key"),
            expiry=str(leg.get("expiry") or row.get("expiry") or "")[:10],
            strike=number(leg.get("strike")),
            kind=leg.get("option_type") or row.get("side"),
            lot_size=positive(leg.get("lot_size") or row.get("lot_size")),
        )
    elif option:
        contract = row.get("contract") if isinstance(row.get("contract"), dict) else {}
        p.update(
            instrument_key=row.get("instrument_key") or contract.get("instrument_key"),
            expiry=str(row.get("expiry") or contract.get("expiry") or "")[:10],
            strike=number(row.get("strike") or contract.get("strike")),
            kind=row.get("option_type") or contract.get("option_type") or row.get("side"),
            lot_size=positive(row.get("lot_size") or contract.get("lot_size")),
        )
    elif future:
        contract = row.get("contract") if isinstance(row.get("contract"), dict) else row.get("entry_contract") or {}
        p.update(
            instrument_key=row.get("futures_instrument_key") or contract.get("instrument_key"),
            expiry=str(row.get("futures_expiry") or contract.get("expiry") or "")[:10],
            lot_size=positive(row.get("lot_size") or contract.get("lot_size")),
            product="NRML",
            exchange="NFO",
        )
        if not p["instrument_key"] or not p["lot_size"]:
            raise ValueError("Exact futures contract and lot size are required")
    else:
        if str(row.get("side") or "LONG").upper() not in ("LONG", "BUY"):
            raise ValueError("Delivery cash live trading supports long positions only")
        q = row.get("entry_quote") or {}
        p["instrument_key"] = row.get("instrument_key") or q.get("instrument_key") or q.get("instrument_token")
    if option and (not p.get("instrument_key") or not p.get("lot_size")):
        raise ValueError("Exact option contract and lot size are required")
    if option and str(row.get("entry_type") or "LONG").upper() in ("SHORT", "SELL"):
        raise ValueError("Short options are unavailable in this release")
    if future and row.get("stop_rule")=="cash_candle_low_close_v1":
        p.update(stop_rule=row["stop_rule"],stop_basis="cash_daily_close",cash_stop_price=row.get("cash_stop_price"),stop_anchor=deepcopy(row.get("stop_anchor")))
    # Weekly Momentum and Pullback store their actual futures fill in
    # entry_price; Monthly Momentum publishes futures_entry_price separately.
    p["reference_price"] = positive(
        (row.get("futures_entry_price") or row.get("entry_price"))
        if future
        else row.get("entry_price") or row.get("buy_price") or row.get("entry")
    )
    if not p["reference_price"]:
        raise ValueError("A fresh source-entry reference is required")
    return p


def executable(p, q, now, side, quantity, config):
    at = stamp(q.get("quoted_at"))
    if q.get("instrument_key") != p["instrument_key"] or not at or not 0 <= (now - at).total_seconds() <= 5:
        raise ValueError("Waiting for a fresh exact-instrument shared quote (maximum 5 seconds)")
    bid, ask = positive(q.get("bid")), positive(q.get("ask"))
    if not bid or not ask or bid > ask:
        raise ValueError("Valid bid/ask is unavailable")
    if side == "BUY" and (ask - bid) / ((bid + ask) / 2) * 100 > config["spread_pct"]:
        raise ValueError("Spread exceeds the configured live limit")
    if (number(q.get("ask_qty" if side == "BUY" else "bid_qty")) or 0) < quantity:
        raise ValueError("Displayed quantity is insufficient; no order sent")
    tick = p["tick_size"]
    price = ask if side == "BUY" else bid
    return round((math.ceil(price / tick) if side == "BUY" else math.floor(price / tick)) * tick, 6)


def after_fill(p):
    """Stops on premium returns are anchored to the broker's actual average fill."""
    if not p["entry_quantity"]:
        return
    p["entry_price"] = p["entry_value"] / p["entry_quantity"]
    source = p["source"]
    base = p["reference_price"]
    if p["scanner_id"] == "gapFiboOptions":
        p["premium_stop"] = source["stop_price"]
        p["premium_target"] = source["target_1"]
    elif source.get("parameters", {}).get("max_entries_per_stock_expiry") == 2:
        from app.services.unhedged_option_call import levels

        p.update(levels(p["entry_price"], int(source.get("entry_number") or 1)))
    else:
        stop = positive(source.get("premium_stop") or source.get("premium_stop_price"))
        if stop:
            p["premium_stop"] = p["entry_price"] * stop / base
        target = positive(source.get("premium_target"))
        if target:
            p["premium_target"] = p["entry_price"] * target / base


def mark_and_reason(p, q, source_closed, now):
    at = stamp(q.get("quoted_at"))
    bid = positive(q.get("bid"))
    ask = positive(q.get("ask"))
    fresh = (
        at
        and 0 <= (now - at).total_seconds() <= 5
        and q.get("instrument_key") == p.get("instrument_key")
        and bid
        and ask
        and bid <= ask
    )
    remaining = p["entry_quantity"] - p["exit_quantity"]
    if fresh:
        mark = ask if p.get("direction", 1) < 0 else bid
        p.update(
            last_bid=bid,
            valuation_at=at.isoformat(),
            gross_pnl=p.get("direction", 1) * (p["exit_value"] - p["entry_value"] + remaining * mark),
        )
        from .policy import cost_lots
        p["estimated_net_pnl"] = p["gross_pnl"] - p["sizing"]["cost_per_roundtrip"] * (
            cost_lots(p)
        )
        if p.get("rule_version"):
            from app.services.unhedged_option_call import trigger

            # Preserve the monotone profit-lock fields on the durable live position.
            proxy = {**p, "legs": [{"instrument_key": p["instrument_key"]}], "entry_quote": {}}
            reason = trigger(proxy, q, now)
            for k in ("premium_stop", "profit_lock_active", "profit_lock_activated_at", "profit_lock_bid"):
                if k in proxy:
                    p[k] = proxy[k]
            if reason:
                return reason
        if p.get("premium_stop") and bid <= p["premium_stop"]:
            return "PREMIUM_STOP"
        if p.get("premium_target") and bid >= p["premium_target"]:
            return "PREMIUM_TARGET"
    local = now.astimezone(IST)
    if p.get("expiry") and p["expiry"] <= local.date().isoformat():
        return "EXPIRY_EXIT"
    source = p["source"]
    params = source.get("parameters") or {}
    flat = params.get("flat_minute") or params.get("square_off_minute")
    if params.get("flat_time"):
        parts = str(params["flat_time"]).split(":")
        flat = int(parts[0]) * 60 + int(parts[1])
    intraday = (
        p["scanner_id"]
        in (
            "niftyEmaOtm",
            "stockOptionIntraBuy",
            "ema921Refinement",
            "stockOptionIntradayV2",
            "niftySupertrend",
            "gapFiboOptions",
        )
        or source.get("profile") == "intraday"
    )
    if intraday and flat and local.hour * 60 + local.minute >= int(flat):
        return "INTRADAY_SQUARE_OFF"
    if source_closed:
        reason = str(source_closed.get("exit_reason") or source_closed.get("reason") or "STRATEGY_EXIT")
        # Premium exits are independently evaluated using actual broker entry.
        premium_stop = reason.upper() in ("PREMIUM_STOP", "OPTION_PREMIUM_STOP", "PREMIUM_PROTECTIVE_STOP") and p.get(
            "premium_stop"
        )
        premium_target = reason.upper() == "PREMIUM_TARGET" and p.get("premium_target")
        if not premium_stop and not premium_target:
            return "SOURCE_" + reason
    return None
