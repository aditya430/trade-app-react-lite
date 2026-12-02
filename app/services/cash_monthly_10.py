"""Monthly 10: independent, capital-limited cash paper ledger."""
from __future__ import annotations

from app.services.paper_execution import paper_cycle
from datetime import date, datetime
from zoneinfo import ZoneInfo

from app.services.pnf_cash_store import ROOT, load_state, change_state
from app.services.pnf_cash_performance import mark_prices, exit_record, fetch_quotes, positive_price
from app.services.pnf_cash_growth_momentum import _ema, latest_completed_month_end
from app.services.cash_daily_history import completed_day, asof_market

IST = ZoneInfo("Asia/Kolkata")
MONTHLY10_ROOT = ROOT / "momentum_10"
INITIAL_CAPITAL = 500_000.0
POSITION_BUDGET = 50_000.0
MAX_POSITIONS = 10


def score_momentum10(history, cutoff):
    by_day = {}
    for stamp, raw in history:
        day = str(stamp)[:10]
        if day > cutoff.isoformat():
            continue
        price = positive_price(raw)
        if price is None or (day in by_day and by_day[day] != price):
            raise ValueError("Invalid price history")
        by_day[day] = price
    ordered = sorted(by_day.items())
    if len(ordered) < 253 or (cutoff - date.fromisoformat(ordered[-1][0])).days > 4:
        raise ValueError("Fresh qualified price history unavailable")
    closes = [p for _, p in ordered]
    return momentum10_features(closes, ordered[-1][0])


def momentum10_features(closes, price_date, *, ema100=None):
    """Shared skip-month return and stock gate, after input qualification."""
    close = closes[-1]
    ema = _ema(closes, 100) if ema100 is None else ema100
    score = closes[-22] / closes[-148] - 1
    return {"price": close, "price_date": price_date, "ema100": ema, "score": score,
            "eligible": close >= 20 and close > ema, "data_qualified": True}


def build_ranking(symbols, histories, index_history, cutoff):
    rows = []
    for symbol in symbols:
        row = {"symbol": symbol, "score": None, "eligible": False, "data_qualified": False}
        try:
            row.update(score_momentum10(histories.get(symbol, []), cutoff))
        except (TypeError, ValueError, IndexError):
            row["reason"] = "Fresh qualified price history unavailable"
        rows.append(row)
    index = sorted([r for r in index_history if str(r[0])[:10] <= cutoff.isoformat()], key=lambda r: str(r[0]))
    index_valid = len(index) >= 100 and (cutoff - date.fromisoformat(str(index[-1][0])[:10])).days <= 4
    closes = [positive_price(r[1]) for r in index]
    index_valid = index_valid and all(p is not None for p in closes)
    passed = closes[-1] > _ema(closes, 100) if index_valid else None
    session = str(index[-1][0])[:10] if index_valid else None
    if session:
        for row in rows:
            if row.get("price_date") != session:
                row.update(eligible=False, data_qualified=False, reason="Latest session price unavailable")
    fresh = [r for r in rows if r.get("data_qualified") and r.get("price_date") == session]
    rows.sort(key=lambda r: (not r["eligible"], -(r["score"] or 0), r["symbol"]))
    for rank, row in enumerate(rows, 1):
        row["rank"] = rank if row["eligible"] else None
    return {"date": cutoff.isoformat(), "session_date": session, "stocks": rows,
            "selected_symbols": [r["symbol"] for r in rows if r["eligible"]][:MAX_POSITIONS],
            "ranking_ready": bool(symbols) and len(fresh) / len(symbols) >= .95 and index_valid,
            "market_gate": {"passed": passed, "status": "Passed" if passed else "Not passed" if passed is False else "Unavailable",
                            "detail": "Nifty Total Market 750 must be above its daily EMA-100"}}


@paper_cycle('momentum10')
def run_monthly10_cycle(payload, *, now=None, root=MONTHLY10_ROOT, quote_fetcher=None):
    from app.services.market_hours import is_market_hours
    now = now or datetime.now(IST)
    change_state(lambda current: current.update(last_scanner_check_at=now.isoformat()), root)
    cutoff = completed_day(now)
    if payload.get("requested_date") != cutoff.isoformat():
        return load_state(root)
    month = latest_completed_month_end(now)
    state = load_state(root)
    ranking = None
    if month.isoformat() not in state.get("processed_months", []):
        ranking = build_ranking(sorted(payload["histories"]), payload["histories"], payload.get("index_history", []), month)
    current_rank = build_ranking(sorted(payload["histories"]), payload["histories"], payload.get("index_history", []), date.fromisoformat(payload["through"]))
    market = asof_market(payload, cutoff)

    def review(current):
        portfolio = current.setdefault("portfolio", {})
        holdings = portfolio.setdefault("holdings", {})
        closed = portfolio.setdefault("closed_trades", [])
        if ranking and ranking["ranking_ready"] and month.isoformat() not in current.get("processed_months", []):
            selected = set(ranking["selected_symbols"])
            qualified = {r["symbol"] for r in ranking["stocks"] if r.get("data_qualified") and r.get("price_date") == ranking["session_date"]}
            for symbol in list(holdings):
                if symbol in qualified and symbol not in selected:
                    closed.append(exit_record(symbol, holdings.pop(symbol), signal_at=now.isoformat(), reason="Outside monthly top 10"))
            if ranking["market_gate"]["passed"]:
                for symbol in ranking["selected_symbols"]:
                    if len(holdings) >= MAX_POSITIONS or symbol in holdings or any(t.get("symbol") == symbol and t.get("entry_price") and not t.get("exit_price") for t in closed):
                        continue
                    holdings[symbol] = {"entry_signal_at": now.isoformat(), "entry_report": month.isoformat(), "side": "LONG"}
            current.setdefault("generated_reports", {})[month.isoformat()] = ranking
            current.setdefault("processed_months", []).append(month.isoformat())
            portfolio['last_rebalance_at']=now.isoformat()
            current.pop("review_error", None)
        elif ranking and not ranking["ranking_ready"]:
            current["review_error"] = "Monthly history or index gate unavailable; holdings preserved"
        for symbol, holding in list(holdings.items()):
            bar = market["rows"].get(symbol, {})
            if not holding.get("entry_price"):
                if current_rank["market_gate"]["passed"] is not True:
                    del holdings[symbol]
                continue
            if bar.get("valid") and bar["session_date"] >= str(holding.get("entry_at") or "")[:10] and float(bar["close"]) <= float(holding["entry_price"]) * .90:
                closed.append(exit_record(symbol, holdings.pop(symbol), signal_at=now.isoformat(), reason="Daily close at or below 10% stop"))
        current.update(version="monthly10-live-v1", market_gate=current_rank["market_gate"], updated_at=now.isoformat())
    state = change_state(review, root)
    if is_market_hours(now):
        portfolio = state.get("portfolio", {})
        symbols = set(portfolio.get("holdings", {})) | {r["symbol"] for r in portfolio.get("closed_trades", []) if r.get("entry_price") and not r.get("exit_price")}
        if symbols:
            quotes = (quote_fetcher or fetch_quotes)(sorted(symbols), now=now)
            if quote_fetcher is None:now=datetime.now(IST)
            def fill(current):
                mark_prices(current["portfolio"], quotes, now=now, initial_capital=INITIAL_CAPITAL,
                            position_budget=POSITION_BUDGET, max_positions=MAX_POSITIONS,
                            allow_entries=current.get("market_gate", {}).get("passed") is True)
            state = change_state(fill, root)
    return state
