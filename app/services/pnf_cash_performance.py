"""Cash price-return ledger. Quote-based paper fills, never broker executions."""
from __future__ import annotations

from app.services.paper_execution import paper_cycle
import math
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from app.services.pnf_cash_store import ROOT, change_state, load_state

IST = ZoneInfo("Asia/Kolkata")


INITIAL_CAPITAL = 2_000_000.0
POSITION_BUDGET = 100_000.0


def capital_summary(portfolio: dict, initial_capital: float = INITIAL_CAPITAL) -> dict:
    realized = 0.0
    committed = 0.0
    unrealized = 0.0
    fees = 0.0
    for holding in portfolio.get("holdings", {}).values():
        quantity = holding.get("quantity", 0)
        entry = positive_price(holding.get("entry_price"))
        if entry and quantity:
            fees += float(holding.get("entry_fee") or 0)
            committed += quantity * entry
            mark = positive_price(holding.get("last_price")) or entry
            unrealized += quantity * (mark - entry)
    for trade in portfolio.get("closed_trades", []):
        quantity = trade.get("quantity", 0)
        entry = positive_price(trade.get("entry_price"))
        exit_price = positive_price(trade.get("exit_price"))
        if entry and quantity:
            fees += float(trade.get("entry_fee") or 0) + float(trade.get("exit_fee") or 0)
            if exit_price:
                realized += quantity * (exit_price - entry)
            else:
                committed += quantity * entry
                unrealized += quantity * ((positive_price(trade.get("last_price")) or entry) - entry)
    cash = initial_capital + realized - committed - fees
    equity = initial_capital + realized + unrealized - fees
    return {"capital": initial_capital, "cash": cash, "invested": committed,
            "realized": realized, "unrealized": unrealized, "fees": fees, "equity": equity,
            "return_pct": 100 * (equity / initial_capital - 1)}


def allocate_quantity(portfolio: dict, holding: dict, price: float, *, initial_capital=INITIAL_CAPITAL, position_budget=POSITION_BUDGET) -> int:
    available = max(0, capital_summary(portfolio, initial_capital)["cash"])
    quantity = math.floor(min(position_budget, available) / price)
    holding.update(quantity=quantity, allocation_budget=position_budget,
                   invested_amount=round(quantity * price, 2))
    return quantity


def positive_price(value):
    if isinstance(value, bool):
        return None
    try:
        result = float(value)
    except (ValueError, TypeError):
        return None
    return result if math.isfinite(result) and result > 0 else None


def price_return(entry, end):
    entry, end = positive_price(entry), positive_price(end)
    return 100 * (end / entry - 1) if entry is not None and end is not None else None


def timestamp(value):
    try:
        parsed = datetime.fromisoformat(str(value))
        return parsed if parsed.tzinfo is not None else None
    except (TypeError, ValueError):
        return None


def exit_record(symbol, holding, *, signal_at, reason):
    return {"symbol": symbol, **holding, "exit_signal_at": signal_at,
            "exit_reason": reason, "exit_price": None, "exit_at": None,
            "status": "Cancelled before entry" if holding.get("entry_signal_at") and not holding.get("entry_price")
                      else "Pending exit price"}


def mark_prices(portfolio: dict, quotes: dict, *, now: datetime, initial_capital=INITIAL_CAPITAL, position_budget=POSITION_BUDGET, max_positions=20, allow_entries=True) -> None:
    """Mutate a locked portfolio; missing/stale/pre-signal prices never fill trades."""
    def usable(symbol):
        from app.services.paper_execution import price as current_price
        quote = quotes.get(symbol, {})
        node = {**quote, 'ltp':quote.get('price'), 'quoted_at':quote.get('at'), 'symbol':symbol}
        value = current_price(node, now)
        if value is None:
            holding=portfolio.get('holdings',{}).get(symbol)
            if holding is not None:
                holding.update(quote_status=node.get('_paper_price_issue','Current quote unavailable'),price_stale=True)
                holding.setdefault('unrealized_return_pct',None)
            return None
        if symbol in portfolio.get('holdings',{}):portfolio['holdings'][symbol].update(price_stale=False,quote_status='Fresh')
        return value, timestamp(node['quoted_at'])

    def fresh_after(quote_at, signal):
        signal_at = timestamp(signal)
        from app.services.market_hours import is_market_hours
        return (signal_at is not None and signal_at <= quote_at <= now
                and now - quote_at <= timedelta(seconds=15)
                and is_market_hours(now) and is_market_hours(quote_at)
                and quote_at.astimezone(IST).date() == now.astimezone(IST).date())

    for trade in portfolio.get("closed_trades", []):
        if trade.get("status") == "Cancelled before entry" or trade.get("exit_price") is not None:
            continue
        quote = usable(trade["symbol"])
        if quote is None:
            continue
        price, trade_at = quote
        previous = timestamp(trade.get("last_price_at"))
        if previous is None or trade_at >= previous:
            trade.update(last_price=price, last_price_at=trade_at.isoformat(),
                         previous_close=quotes.get(trade["symbol"], {}).get("previous_close"))
        if not fresh_after(trade_at, trade.get("exit_signal_at")):
            continue
        entry_at = timestamp(trade.get("entry_at"))
        if entry_at and trade_at < entry_at:
            continue
        trade.update(exit_price=price, exit_at=now.isoformat(), exit_observed_at=trade_at.isoformat(), exit_quote=dict(quotes.get(trade["symbol"],{})),
                     exit_price_basis="Simulated: first fresh quote observed after signal",
                     realized_return_pct=price_return(trade.get("entry_price"), price),
                     status="Closed" if positive_price(trade.get("entry_price")) else "Closed; entry price missing")

    for symbol, holding in portfolio.get("holdings", {}).items():
        quote = usable(symbol)
        if quote is None:
            continue
        price, trade_at = quote
        entry_at = timestamp(holding.get("entry_at"))
        if entry_at and trade_at < entry_at:
            continue
        previous = timestamp(holding.get("last_price_at"))
        if previous and trade_at < previous:
            continue
        holding.update(last_price=price, last_price_at=trade_at.isoformat())
        previous_close = positive_price(quotes.get(symbol, {}).get("previous_close"))
        if previous_close:
            holding.update(previous_close=previous_close, daily_change_pct=price_return(previous_close, price))
        if allow_entries and not holding.get("entry_price") and fresh_after(trade_at, holding.get("entry_signal_at")):
            exposure = sum(bool(h.get("entry_price")) for h in portfolio.get("holdings", {}).values())
            exposure += sum(bool(t.get("entry_price")) and not t.get("exit_price") for t in portfolio.get("closed_trades", []))
            if exposure >= max_positions:
                continue
            if allocate_quantity(portfolio, holding, price, initial_capital=initial_capital, position_budget=position_budget) < 1:
                continue
            holding.update(entry_price=price, entry_at=now.isoformat(), entry_observed_at=trade_at.isoformat(), entry_quote=dict(quotes.get(symbol,{})),
                           price_basis="Simulated: first fresh quote observed after signal")
        holding["unrealized_return_pct"] = price_return(holding.get("entry_price"), price)


def set_entry_price(portfolio: dict, symbol: str, price: float, entry_at: datetime) -> None:
    if symbol not in portfolio.get("holdings", {}) or positive_price(price) is None:
        raise ValueError("Select an existing holding and enter a positive purchase price.")
    current = datetime.now(IST)
    if entry_at.tzinfo is None or not 0 <= (current-entry_at).total_seconds() <= 15:
        raise ValueError("Only a currently observed price can be recorded; historical or future fills are not accepted.")
    entry_at = current
    holding = portfolio["holdings"][symbol]
    if holding.get("entry_price"):
        raise ValueError("This position already has an entry price; it has not been overwritten.")
    if allocate_quantity(portfolio, holding, float(price)) < 1:
        raise ValueError("Insufficient model cash for one share within the ₹1 lakh allocation.")
    holding.update(entry_price=float(price), entry_at=entry_at.isoformat(), price_basis="User-entered purchase price")
    mark_at = timestamp(holding.get("last_price_at"))
    holding["unrealized_return_pct"] = price_return(price, holding.get("last_price")) if mark_at and mark_at >= entry_at else None


def position_money(holding: dict) -> dict:
    quantity = holding.get("quantity")
    entry = positive_price(holding.get("entry_price"))
    end = positive_price(holding.get("exit_price")) or positive_price(holding.get("last_price"))
    return {"Allocation ₹": POSITION_BUDGET, "Quantity": quantity,
            "Invested ₹": quantity * entry if quantity is not None and entry else None,
            "P&L ₹": quantity * (end - entry) if quantity is not None and entry and end else None}


def performance_rows(portfolio: dict, latest_report_date: str | None = None) -> list[dict]:
    """One row per open holding and closed trade.

    When ``latest_report_date`` is given, a holding first added in that
    review week is marked "New this week" and its stock name is suffixed
    with " *", so a fresh entry is visually distinct for exactly one week.
    """
    rows = []
    for symbol, holding in portfolio.get("holdings", {}).items():
        entry = holding.get("entry_price")
        is_new = latest_report_date is not None and holding.get("entry_report") == latest_report_date
        rows.append({"Stock": f"{symbol} *" if is_new else symbol,
                     "Status": ("New this week · " if is_new else "") +
                               ("Open" if entry else "Pending entry quote" if holding.get("entry_signal_at") else "Entry price needed"),
                     "Entry price": entry, "Entry time": holding.get("entry_at"),
                     "Latest price": holding.get("last_price"), "Price time": holding.get("last_price_at"),
                     "Exit price": None, "Exit time": None, "Unrealized return %": holding.get("unrealized_return_pct"),
                     "Realized return %": None, "Price basis": holding.get("price_basis"), "Exit reason": None, **position_money(holding)})
    for trade in reversed(portfolio.get("closed_trades", [])):
        rows.append({"Stock": trade["symbol"], "Status": trade["status"],
                     "Entry price": trade.get("entry_price"), "Entry time": trade.get("entry_at"),
                     "Latest price": None, "Price time": None, "Exit price": trade.get("exit_price"),
                     "Exit time": trade.get("exit_at"), "Unrealized return %": None,
                     "Realized return %": trade.get("realized_return_pct"),
                     "Price basis": trade.get("exit_price_basis", trade.get("price_basis")),
                     "Exit reason": trade.get("exit_reason"), **position_money(trade)})
    return rows


def fetch_quotes(symbols: list[str], *, now: datetime) -> dict:
    from app.services.instrument_master import get_master_rows
    from app.services.pnf_cash_breadth import resolve_instruments
    from app.services.upstox_client import UpstoxClient

    keys = resolve_instruments(symbols, get_master_rows())
    reverse = {key: symbol for symbol, key in keys.items()}
    client = UpstoxClient()
    from app.services.monthly_options_data import _quotes
    try: observed = _quotes(client,list(reverse))
    except Exception: observed = {}
    result = {}
    for key,symbol in reverse.items():
        q=observed.get(key,{'instrument_key':key})
        result[symbol] = {**q, 'instrument_key':key, 'price':q.get('ltp'), 'at':q.get('quoted_at'),
                          'previous_close':q.get('previous_close')}
    return result


@paper_cycle('cash')
def refresh_prices(*, now=None, root=ROOT, fetcher=None, force=False) -> dict:
    now = now or datetime.now(IST)
    state = load_state(root)
    if state.get("auto_config", {}).get("enabled") is False:
        return state
    previous = timestamp(state.get("cash_price_checked_at"))
    if not force and previous and now - previous < timedelta(minutes=5):
        return state
    portfolio = state["portfolio"]
    symbols = set(portfolio.get("holdings", {}))
    symbols.update(t["symbol"] for t in portfolio.get("closed_trades", []) if t.get("status") == "Pending exit price")
    generated = state.get("generated_reports", {})
    if generated:
        symbols.update(r["symbol"] for r in generated[max(generated)]["stocks"][:20])
    if not symbols:
        return state
    try:
        quotes = (fetcher or fetch_quotes)(sorted(symbols), now=now)
    except Exception:
        return change_state(lambda current: current.update(cash_price_error="Latest price request failed; previous prices preserved",
                                                           cash_price_checked_at=now.isoformat()), root)
    if fetcher is None:now=datetime.now(IST)
    def save(current):
        if current.get("auto_config", {}).get("enabled") is False:
            return
        saved = current.setdefault("cash_quotes", {})
        for symbol, quote in quotes.items():
            old_at, new_at = timestamp(saved.get(symbol, {}).get("at")), timestamp(quote.get("at"))
            if new_at and (old_at is None or new_at >= old_at):
                saved[symbol] = quote
        # Use the newest state so a simultaneous exit cannot be resurrected.
        mark_prices(current["portfolio"], quotes, now=now)
        current.update(cash_price_checked_at=now.isoformat(), cash_price_error=None if quotes else "No valid timestamped quotes received")
    return change_state(save, root)
