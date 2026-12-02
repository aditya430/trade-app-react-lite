"""Pure demo order planning. No network calls, credentials, or order submission.

Cash prices trigger the strategy; futures quotes determine integer quantities.
This module deliberately does not activate the existing execution integration.
"""
from decimal import Decimal, InvalidOperation, ROUND_FLOOR


def _positive(value):
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        raise ValueError("A valid positive price is required") from None
    if not number.is_finite() or number <= 0:
        raise ValueError("A valid positive price is required")
    return number


def build_demo_breakout_plan(*, symbol, side, market_regime, sector_strength,
                            futures_contract, futures_price, cash_entry, cash_stop, cash_t1,
                            sizing_mode=None, amount=None, lots=None, lot_size=None, scanner_id=None):
    side = str(side).strip().lower()
    if side not in {"long", "short"}:
        raise ValueError("Side must be long or short")
    regime = str(market_regime).strip().lower().replace(" ", "_")
    regime = {"super_bearish": "strong_bearish", "super_bullish": "strong_bullish"}.get(regime, regime)
    if regime not in {"bullish", "strong_bullish", "bearish", "strong_bearish", "neutral"}:
        raise ValueError("Market regime is missing or unsupported")
    strength = str(sector_strength).strip().lower()
    if regime != "neutral" and strength not in {"strong", "weak", "neutral"}:
        raise ValueError("Sector strength is unavailable")
    if not str(symbol).strip() or not str(futures_contract or "").strip():
        raise ValueError("Explicit symbol and futures contract mapping required")
    entry, stop, target = map(_positive, (cash_entry, cash_stop, cash_t1))
    if not (stop < entry < target if side == "long" else target < entry < stop):
        raise ValueError("Cash SL/T1 must be on the correct sides of entry")
    favored = ((regime in {"bullish", "strong_bullish"} and side == "long" and strength == "strong")
               or (regime in {"bearish", "strong_bearish"} and side == "short" and strength == "weak"))
    default_allocation = Decimal(50000 if favored else 25000)
    mode = str(sizing_mode or "amount").strip().lower()
    price = _positive(futures_price)
    lot_count = None
    resolved_lot_size = None
    if mode == "lots":
        lot_count = int(_positive(lots or 1))
        try:
            resolved_lot_size = int(_positive(lot_size or 1))
        except ValueError:
            resolved_lot_size = 1
        quantity = int(lot_count * max(resolved_lot_size, 1))
        allocation = price * quantity
    else:
        mode = "amount"
        allocation = _positive(amount if amount is not None else default_allocation)
        quantity = int((allocation / price).to_integral_value(rounding=ROUND_FLOOR))
    if quantity < 1:
        raise ValueError("One futures unit exceeds the allocation; skip trade")
    return {
        "symbol": str(symbol).upper(), "side": side, "market_regime": regime,
        "sector_strength": strength, "futures_contract": str(futures_contract),
        "transaction_type": "BUY" if side == "long" else "SELL",
        "quantity": quantity, "requested_notional": int(allocation),
        "sizing_mode": mode, "configured_amount": float(amount) if amount is not None else None,
        "configured_lots": lot_count, "lot_size": resolved_lot_size, "scanner_id": scanner_id,
        "futures_price_reference": float(price), "estimated_notional": float(price * quantity),
        "cash_entry": float(entry), "cash_stop": float(stop), "cash_t1": float(target),
        "exit_trigger_basis": "cash", "status": "Preview only",
    }


def demo_exit_reason(plan, cash_price):
    """Return a full-exit trigger; never interpret cash SL as futures premium."""
    price = _positive(cash_price)
    stop, target = _positive(plan["cash_stop"]), _positive(plan["cash_t1"])
    sl = "TSL_COST" if plan.get("tsl_moved_at") else "SL"
    if plan["side"] == "long":
        return sl if price <= stop else "T1" if price >= target else None
    if plan["side"] == "short":
        return sl if price >= stop else "T1" if price <= target else None
    raise ValueError("Invalid side")
