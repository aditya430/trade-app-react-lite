"""Shared display valuation for legacy books; never fills or evaluates trades."""
from .valuation import money


def position_pnl(entry, mark, side, lot_size, lots=1):
    """Directional percentage and lot-scaled rupees, as on the strategy page."""
    entry, mark = money(entry), money(mark)
    if not entry or entry <= 0 or mark is None or mark <= 0:
        return None, None
    direction = -1 if str(side or "").lower() == "short" else 1
    count = max(money(lots) or 1, 1)
    size = money(lot_size)
    return (round((mark - entry) / entry * 100 * direction, 2),
            round((mark - entry) * direction * size * count, 2) if size and size > 0 else None)


def breakout_open_valuation(row, *, prices=None, lot_sizes=None, lot_resolver=None):
    """D-Breakout uses cash movement scaled by one real F&O lot, not futures premium.

    Both the Dashboard worker and the strategy response use this projection.
    A placeholder lot size of 1 must never turn rupee P&L into per-share P&L.
    """
    if lot_resolver is None:
        from .futures_dashboard import stored_stock_future_lot_size
        lot_resolver = stored_stock_future_lot_size
    symbol = str(row.get("symbol") or row.get("symbol_name") or "").upper()
    snapshot = row.get("entry_snapshot") or {}
    mark = next((value for item in (
        (prices or {}).get(symbol), row.get("last_price"), row.get("ltp"),
        snapshot.get("ltp"), snapshot.get("last_ltp"),
    ) if (value := money(item)) is not None and value > 0), None)
    stored = next((value for item in (
        snapshot.get("futures_lot_size"), snapshot.get("lot_size"), snapshot.get("lot_size_used"),
        row.get("pnl_lot_size"), row.get("futures_lot_size"), row.get("lot_size"), row.get("lot_size_used"),
        (lot_sizes or {}).get(symbol),
    ) if (value := money(item)) is not None and value > 1), None)
    size = lot_resolver(symbol, stored)
    change, net = position_pnl(row.get("entry_price"), mark, row.get("side"), size)
    return {"last_price": mark, "change_pct": change, "net_pnl_inr": net, "pnl_lot_size": size}


def index_open_net_pnl(row):
    """Recorded T1 profit plus remaining futures lots at their saved mark.

    Preserve the Index engine's convention: costs are booked on final exit.
    Missing entry/mark/size or an unrecorded T1 execution stays unavailable.
    """
    if str(row.get("status") or "").lower() != "open":
        return None
    entry, mark = money(row.get("futures_entry_price")), money(row.get("futures_last_price"))
    entry, mark = round(entry, 2) if entry is not None else None, round(mark, 2) if mark is not None else None
    size = money(row.get("futures_lot_size") or row.get("lot_size"))
    lots = money(row.get("lots"))
    if not all(value is not None and value > 0 for value in (entry, mark, size, lots)):
        return None
    lots, size = int(lots), int(size)
    booked = min(max(int(money(row.get("t1_closed_lots")) or 0), 0), lots) if row.get("t1_hit_at") else 0
    t1 = money(row.get("futures_t1_exit_price"))
    t1 = round(t1, 2) if t1 is not None else None
    if booked and (t1 is None or t1 <= 0):
        return None
    points = booked * ((t1 or 0) - entry) + (lots - booked) * (mark - entry)
    direction = 1 if str(row.get("side") or "").upper() == "LONG" else -1
    return round(points * direction * size, 2)


def open_row(row, scanner):
    """Repair old saved projections too, without waiting for a strategy visit."""
    if scanner == "breakoutScanner":
        return {**row, **breakout_open_valuation(row)}
    if scanner in {"index003", "futuresIndexPnf"}:
        # Older full-page snapshots have a computed amount but omit lot size.
        # Keep it until the worker republishes the complete valuation inputs.
        if not (row.get("futures_lot_size") or row.get("lot_size")) and money(row.get("net_pnl_inr")) is not None:
            return row
        return {**row, "net_pnl_inr": index_open_net_pnl(row)}
    return row


def closed_row(row, scanner):
    if scanner == "breakoutScanner" and money(row.get("net_pnl_inr")) is None:
        size = breakout_open_valuation(row)["pnl_lot_size"]
        change, net = position_pnl(row.get("entry_price"), row.get("exit_price"), row.get("side"), size)
        return {**row, "return_pct": change, "net_pnl_inr": net, "pnl_lot_size": size}
    return row
