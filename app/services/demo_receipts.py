"""Parse only browser-visible virtual trade-report rows; no HTTP endpoints."""

from datetime import datetime
from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo


def _number(value):
    try:
        n = Decimal(str(value).replace(",", "").strip())
    except InvalidOperation:
        raise ValueError("Invalid trade-report number") from None
    if not n.is_finite() or n <= 0:
        raise ValueError("Non-positive trade-report number")
    return n


def parse_receipt(order_id, fields):
    """Row id is the site's stable receipt id; account name/IP are not retained."""
    if not str(order_id or "").isdigit():
        raise ValueError("Missing stable browser receipt id")
    if str(fields.get("Status", "")).strip().lower() != "executed":
        return None
    side = {"B": "BUY", "S": "SELL"}.get(str(fields.get("Type", "")).strip())
    if side is None:
        raise ValueError("Unknown receipt direction")
    qty = _number(fields.get("Qty"))
    if qty != qty.to_integral_value():
        raise ValueError("Non-integer trade quantity")
    at = datetime.strptime(str(fields.get("O-Time", "")).strip(), "%Y-%m-%d %H:%M:%S").replace(
        tzinfo=ZoneInfo("Asia/Kolkata")
    )
    return dict(
        order_id=str(order_id),
        futures_contract=str(fields.get("Symbol", "")).strip().upper(),
        market=str(fields.get("Market") or fields.get("Segment") or "").strip().upper(),
        transaction_type=side,
        quantity=int(qty),
        fill_price=float(_number(fields.get("Order Price"))),
        net_price=float(_number(fields.get("Net Price"))),
        executed_at=at.isoformat(),
    )


def match_receipt(receipts, *, before_ids, contract, side, quantity, submitted_at, market=None):
    """Match exactly one newly observed fill. Never infer success from a toast."""
    new = [
        r
        for r in receipts
        if r
        and r["order_id"] not in before_ids
        and r["futures_contract"] == contract
        and r["transaction_type"] == side
        and (market is None or r.get("market") == market)
        and datetime.fromisoformat(r["executed_at"]) >= submitted_at
    ]
    if len(new) != 1 or new[0]["quantity"] != quantity:
        raise ValueError("No unique full-fill receipt; reconciliation required, do not retry")
    return new[0]
