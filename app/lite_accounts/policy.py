"""Demo admission and sizing only. Frozen trades and source rules stay unchanged."""

import math
from .domain import FUTURES


def entry_kind(source):
    if source.get("entry_kind") == "rollover" or source.get("rolled_from") or source.get("rolled_at"):
        return "rollover"
    if any(float(source.get(k) or 0) > 0 for k in ("roll_count", "rollover_count")):
        return "rollover"
    return "new"


def admission(account, position, others):
    if account.broker != "demo" or position.scanner_id not in FUTURES:
        return
    if account.config.get("new_trades_only", False) and entry_kind(position.payload["source"]) == "rollover":
        raise ValueError("New trades only: rollover replacement skipped; existing exits continue")
    if account.config.get("prevent_duplicate_stocks", True):
        symbol = position.payload["symbol"].upper()
        for row in others:
            if row.id == position.id or row.account_id != account.id or row.scanner_id not in FUTURES:
                continue
            if row.status in ("closed", "rejected", "expired", "skipped"):
                continue
            held = row.payload.get("entry_quantity", 0) > row.payload.get("exit_quantity", 0)
            if (held or row.status in ("entering", "exiting")) and row.payload.get("symbol", "").upper() == symbol:
                raise ValueError(
                    "Duplicate stock blocked for this demo account; another futures strategy holds or reserves it"
                )


def quantity(account, payload, setting, price):
    if not (payload["option"] or payload["future"]):
        return int(setting["amount"] // price)
    mode = setting.get("sizing_mode", "lots")
    if account.broker == "demo" and payload["future"]:
        if mode == "amount":
            return math.floor(setting["amount"] / price)
        if mode == "lot_fraction":
            return math.floor(payload["lot_size"] * setting.get("lot_fraction", 0.25))
    return int(setting["lots"] * payload["lot_size"])


def cost_lots(payload):
    if not (payload["option"] or payload["future"]):
        return 1
    # Legacy positions retain the frozen whole-lot cost. New fractional demo
    # positions use their executed units, without changing previously frozen books.
    if payload.get("fractional_demo_sizing"):
        return payload.get("entry_quantity", 0) / payload["lot_size"]
    return payload["sizing"]["lots"]
