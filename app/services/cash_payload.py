"""Read-only normalization of cash rankings, fills, and pending intentions."""
from __future__ import annotations

import math
from datetime import datetime
from zoneinfo import ZoneInfo


def number(value):
    try:
        result = float(value)
        return result if not isinstance(value, bool) and math.isfinite(result) else None
    except (TypeError, ValueError):
        return None


def normalize_position(source):
    row = dict(source)
    entry, last, exit_price, quantity = (number(row.get(k)) for k in ("entry_price", "last_price", "exit_price", "quantity"))
    if last is None:
        last = number(row.get("current_price"))
    row.update(side="LONG", cmp=entry, last_price=last)
    previous_close = number(row.get("previous_close"))
    row["change_pct"] = round((last / previous_close - 1) * 100, 2) if last is not None and previous_close and previous_close > 0 else None
    if entry and entry > 0:
        if last is not None:
            row["unrealized_return_pct"] = round((last / entry - 1) * 100, 2)
        end = exit_price if exit_price is not None else last
        if quantity is not None and end is not None:
            gross = (end - entry) * quantity
            row["pnl_inr"] = round(gross, 2)
            native_net = number(row.get("net_pnl")) if exit_price is not None else None
            row["net_pnl_inr"] = round(native_net if native_net is not None else gross - (number(row.get("entry_fee")) or 0) - (number(row.get("exit_fee")) or 0), 2)
        if exit_price is not None:
            recorded = number(row.get("return_pct"))
            if recorded is None:
                recorded = number(row.get("realized_return_pct"))
            row["return_pct"] = round(recorded if recorded is not None else (exit_price / entry - 1) * 100, 2)
    return row


def activity_rebalance_at(state, portfolio):
    """Recorded review execution, including delayed fills from that batch."""
    zone=ZoneInfo('Asia/Kolkata')
    def stamp(value):
        try:
            at=datetime.fromisoformat(str(value).replace('Z','+00:00'))
            return at.replace(tzinfo=zone) if at.tzinfo is None else at.astimezone(zone)
        except (ValueError,TypeError):return None
    reviews=[portfolio.get('last_rebalance_at'),state.get('last_rebalance_at')]
    reviews += [r.get('reviewed_at') for r in portfolio.get('reviews',[]) if isinstance(r,dict)]
    reviews += [r.get('date') for r in portfolio.get('history',[]) if isinstance(r,dict) and
        (not r.get('actions') or any(a.get('action') in {'ADD','REBALANCE'} or str(a.get('reason','')).startswith('Outside weekly top 20') for a in r.get('actions',[])))]
    reviews += [h.get('last_allocation_date') for h in (portfolio.get('holdings') or {}).values()]
    status=state.get('status') if isinstance(state.get('status'),dict) else {}
    if status.get('last_success_month'):reviews.append(status.get('completed_at'))
    review=max((at for value in reviews if (at:=stamp(value))),default=None)
    if review is None:return None
    # A weekend review creates intentions. Count the actual Monday/holiday
    # session fills, without moving the date for unrelated later daily stops.
    fills=[review]
    for row in list((portfolio.get('holdings') or {}).values())+list(portfolio.get('closed_trades') or []):
        for signal,event in (('entry_signal_at','entry_at'),('exit_signal_at','exit_at')):
            intended,filled=stamp(row.get(signal)),stamp(row.get(event))
            if intended and filled and intended.date()==review.date():fills.append(filled)
    return max(fills).isoformat()


def cash_payload(state, *, fallback_market=lambda: (None, {})):
    reports = {**(state.get("reports") or {}), **(state.get("generated_reports") or {})}
    report = reports[max(reports)] if reports else {}
    if isinstance(state.get("report"), dict) and str(state["report"].get("date") or "") >= str(report.get("date") or ""):
        report = state["report"]
    report_date = report.get("date")
    observations = {**(state.get("breadth") or {}), **(state.get("auto_breadth") or {})}
    market = observations.get(report_date) or {}
    if not market:
        fallback_date, candidate = fallback_market()
        if fallback_date == report_date:
            market = candidate
    watchlist = []
    for source in report.get("stocks", [])[:20]:
        row = dict(source)
        observed = (market.get("rows") or {}).get(row.get("symbol"), {})
        row["weekly_close"] = row.get("price") if row.get("price") is not None else observed.get("close")
        row["daily_ema50"] = number(row.get("ema50") or observed.get("ema50"))
        for key in ("score", "ema200", "daily_ema50"):
            value = number(row.get(key))
            if key in row:
                row[key] = round(value, 2) if value is not None else None
        watchlist.append(row)
    portfolio = state.get("portfolio") or {}
    rebalance=activity_rebalance_at(state,portfolio)
    open_rows, new_rows, closed = [], [], []
    for symbol, source in (portfolio.get("holdings") or {}).items():
        row = normalize_position({**source, "symbol": symbol})
        (open_rows if row.get("entry_price") else new_rows).append(row)
    ledger = list(portfolio.get("closed_trades") or [])
    # Old action logs are not trades; only a complete legacy fill is eligible.
    ledger += [a for item in portfolio.get("history", []) for a in item.get("actions", [])
               if a.get("entry_price") and a.get("exit_price") and a.get("exit_at")]
    seen = set()
    for source in ledger:
        if not source.get("entry_price"):
            continue
        row = normalize_position(source)
        if row.get("exit_price") is None:
            row["status"] = "Pending exit quote"
            open_rows.append(row)
            continue
        key = (row.get("symbol"), row.get("entry_at"), row.get("exit_at"), row.get("entry_price"), row.get("exit_price"))
        if key not in seen:
            seen.add(key)
            closed.append(row)
    breadth = report.get("breadth") or {}
    if "gate_good" in breadth:
        passed = bool(breadth["gate_good"])
        detail = f"EMA-50 breadth {breadth.get('percent')}% · minimum 50%, fresh and qualified coverage at least 95%"
    else:
        index = market.get("index") or {}
        passed = index.get("above_ema50")
        if passed is None and index.get("valid") and number(index.get("close")) is not None and number(index.get("ema50")) is not None:
            passed = float(index["close"]) > float(index["ema50"])
        detail = "Nifty Total Market 750 above daily EMA-50 at the ranking session"
    gate = report.get("market_gate") or {"passed": passed, "status": "Passed" if passed is True else "Not passed" if passed is False else "Unavailable", "detail": detail}
    return {"cash_portfolio": True, "revision": state.get("revision"), "report_date": report_date,"activity_rebalance_at":rebalance, "watchlist": watchlist,
            "holdings": open_rows, "new_entries": new_rows, "closed_trades": closed, "market_gate": gate}


def cash_analysis_payload(scanner, state):
    """Project already prepared cash candidates, including the VCP scanner snapshot.

    The portfolio report is not the VCP candidate store. This adapter performs
    no ranking, history load, quote request or execution.
    """
    payload = cash_payload(state)
    snapshot = state.get('scanner_snapshot')
    if scanner in {'vcp', 'momentum10', 'momentum15'} and isinstance(snapshot, dict) and isinstance(snapshot.get('rows'), list):
        watch = [dict(row) for row in snapshot['rows'] if isinstance(row, dict)]
        if scanner == 'vcp':
            occupied = {row.get('symbol') for row in payload['holdings'] + payload['new_entries']}
            watch = [row for row in watch if (row.get('symbol') or row.get('Symbol')) not in occupied]
        payload.update(watchlist=watch, source_at=snapshot.get('updated_at') or snapshot.get('through'),
                       analysis_status=snapshot.get('status'), data_through=snapshot.get('through'))
    return payload
