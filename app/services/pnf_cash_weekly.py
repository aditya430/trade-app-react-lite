"""Weekly SSSS cash selection. Model actions only; never sends broker orders.

Scores are imported, not reverse engineered. EMA breadth uses the full supplied
750-name universe, including names with unavailable price history in its denominator.
"""
from __future__ import annotations

import hashlib
import io
import math
import re
from datetime import date, timedelta
from typing import Any

from openpyxl import load_workbook

UNIVERSE_SIZE = 750
PORTFOLIO_SIZE = 20
DEFAULT_BREADTH_PCT = 50.0
MIN_COVERAGE_PCT = 95.0
MAX_REPORT_AGE_DAYS = 10
CATEGORIES = {"Leadership", "Trend", "Choppy", "Noise"}


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if math.isfinite(value) else None


def read_report(content: bytes, filename: str) -> dict:
    """Read only the labeled All Stocks table; ignore document instructions."""
    # Accept a bare "YYYYMMDD.xlsx" (date immediately followed by the extension)
    # as well as "YYYYMMDD title.xlsx" / "YYYYMMDD_title.xlsx" / "YYYYMMDD-title.xlsx".
    match = re.match(r"^(\d{8})(?:\s|_|-|\.)", filename)
    if not match:
        raise ValueError("Use a weekly report named YYYYMMDD, optionally followed by a title (e.g. 20260807.xlsx).")
    stamp = match.group(1)
    report_date = date(int(stamp[:4]), int(stamp[4:6]), int(stamp[6:8]))
    workbook = load_workbook(io.BytesIO(content), read_only=True, data_only=True)
    try:
        if "All Stocks" not in workbook.sheetnames:
            raise ValueError("Upload a weekly report with an All Stocks sheet, not the transition matrix.")
        sheet = workbook["All Stocks"]
        if sheet.max_row > 2000 or sheet.max_column > 100:
            raise ValueError("Unexpected report dimensions.")
        source = iter(sheet.iter_rows(values_only=True))
        headers = [str(v or "").strip() for v in next(source)]
        required = ("Company Name", "Structural Score", "Category", "Rank")
        if any(headers.count(name) != 1 for name in required):
            raise ValueError("Expected unique Company Name, Structural Score, Category and Rank columns.")
        indexes = [headers.index(name) for name in required]
        stocks, seen = [], set()
        for line, values in enumerate(source, 2):
            if not any(v is not None for v in values):
                continue
            symbol, score, category, rank = [values[i] for i in indexes]
            symbol = str(symbol or "").strip().upper()
            category = str(category or "").strip()
            numeric_score, numeric_rank = _number(score), _number(rank)
            if not symbol or symbol in seen:
                raise ValueError(f"Blank or duplicate stock at row {line}.")
            if category not in CATEGORIES:
                raise ValueError(f"Unknown category for {symbol}.")
            if score is not None and numeric_score is None:
                raise ValueError(f"Invalid score for {symbol}.")
            if numeric_rank is None or numeric_rank < 1 or numeric_rank != int(numeric_rank):
                raise ValueError(f"Invalid rank for {symbol}.")
            seen.add(symbol)
            stocks.append({"symbol": symbol, "score": numeric_score, "category": category,
                           "rank": int(numeric_rank)})
        if len(stocks) != UNIVERSE_SIZE:
            raise ValueError(f"Expected 750 unique stocks; found {len(stocks)}.")
        scored = [row for row in stocks if row["score"] is not None]
        scored.sort(key=lambda row: (row["rank"], row["symbol"]))
        # Respect publisher ranks, but reject internally inconsistent reports.
        if any(a["score"] < b["score"] for a, b in zip(scored, scored[1:])):
            raise ValueError("Source ranks do not agree with descending structural scores.")
        leaders = scored[:PORTFOLIO_SIZE]
        if [row["rank"] for row in leaders] != list(range(1, PORTFOLIO_SIZE + 1)):
            raise ValueError("The first 20 ranks must be unique, scored and numbered 1 to 20.")
        return {"date": report_date.isoformat(), "filename": filename,
                "sha256": hashlib.sha256(content).hexdigest(), "stocks": stocks}
    finally:
        workbook.close()


def top_twenty(report: dict) -> list[dict]:
    return sorted((row for row in report["stocks"] if row["score"] is not None),
                  key=lambda row: (row["rank"], row["symbol"]))[:PORTFOLIO_SIZE]


def breadth(report: dict, snapshot: dict | None, threshold: float = DEFAULT_BREADTH_PCT) -> dict:
    if not math.isfinite(threshold) or not 0 <= threshold <= 100:
        raise ValueError("Breadth cutoff must be between 0 and 100 percent.")
    rows = report["stocks"]
    snapshot = snapshot or {}
    try:
        session_age = (date.fromisoformat(report["date"]) - date.fromisoformat(snapshot["session_date"])).days
    except (KeyError, ValueError, TypeError):
        session_age = -1
    matches = snapshot.get("report_date") == report["date"] and 0 <= session_age <= 4
    quotes = snapshot.get("rows", {}) if matches else {}
    observed = [quotes.get(row["symbol"], {}) for row in rows]
    valid_rows = [row for row in observed if row.get("valid") is True
                  and _number(row.get("close")) is not None and row["close"] > 0
                  and _number(row.get("ema50")) is not None and row["ema50"] > 0
                  and row.get("session_date") == snapshot.get("session_date")]
    strong = sum(row["close"] > row["ema50"] for row in valid_rows)
    # Coverage/breadth are relative to this report's own universe size, which
    # tracks the real current constituent count rather than a fixed literal.
    coverage = 100 * len(valid_rows) / len(rows) if rows else 0.0
    percent = 100 * strong / len(rows) if rows else 0.0
    valid = len(rows) > 0 and coverage >= MIN_COVERAGE_PCT
    return {"strong_count": strong, "universe_count": len(rows), "percent": percent,
            "coverage_percent": coverage, "missing_count": len(rows) - len(valid_rows),
            "threshold": threshold, "session_date": snapshot.get("session_date"),
            "status": "Good" if valid and percent > threshold else "Weak" if valid else "Unavailable"}


def index_gate(report: dict, snapshot: dict | None) -> dict:
    """Completed weekly close versus the official index's daily EMA-50."""
    snapshot = snapshot or {}
    observation = snapshot.get("index") or {}
    close, ema = _number(observation.get("close")), _number(observation.get("ema50"))
    try:
        age = (date.fromisoformat(report["date"]) - date.fromisoformat(snapshot["session_date"])).days
    except (KeyError, TypeError, ValueError):
        age = -1
    valid = (observation.get("valid") is True
             and observation.get("instrument_key") == "NSE_INDEX|NIFTY TOTAL MKT"
             and snapshot.get("report_date") == report["date"] and 0 <= age <= 4
             and observation.get("session_date") == snapshot.get("session_date")
             and close is not None and close > 0 and ema is not None and ema > 0)
    return {"status": "Good" if valid and close > ema else "Weak" if valid else "Unavailable",
            "close": close if valid else None, "ema50": ema if valid else None,
            "session_date": snapshot.get("session_date")}


def week_key(report_date: str) -> str:
    year, week, _ = date.fromisoformat(report_date).isocalendar()
    return f"{year}-W{week:02d}"


def plan_week(report: dict, holdings: dict, *, threshold: float = DEFAULT_BREADTH_PCT,
              as_of: date, processed_weeks: list[str] = (),
              blocked_entries: list[str] = (), breadth_snapshot: dict | None = None) -> dict:
    """Build one weekly top-20 rotation plan.

    Cash holdings have no price target or stop. A holding exits only when it is
    outside the new top 20 in a fresh ranking. A replacement is added only when
    the index gate is good; otherwise the released allocation stays in cash.
    """
    if len(holdings) > PORTFOLIO_SIZE:
        raise ValueError("The cash model supports at most 20 existing positions.")
    health = breadth(report, breadth_snapshot, threshold)
    gate = index_gate(report, breadth_snapshot)
    report_day = date.fromisoformat(report["date"])
    age = (as_of - report_day).days
    completed = age >= 1
    fresh = completed and age <= MAX_REPORT_AGE_DAYS
    week = week_key(report["date"])
    already_reviewed = week in processed_weeks
    ranking_ready = report.get("source") != "automatic" or (
        report.get("ranking_coverage_percent", 0) >= MIN_COVERAGE_PCT
        and sum((row["score"] or 0) > 0 for row in top_twenty(report)) == PORTFOLIO_SIZE
    )
    rebalance = fresh and ranking_ready and gate["status"] == "Good" and not already_reviewed
    ranked = top_twenty(report)
    selected = {row["symbol"] for row in ranked}
    universe = {row["symbol"] for row in report["stocks"]}
    scored_symbols = {row["symbol"] for row in report["stocks"] if row["score"] is not None}
    unmapped = sorted(set(holdings) - universe)
    if unmapped:
        rebalance = False
    actions = []
    for symbol in sorted(holdings):
        reason = None
        if fresh and ranking_ready and symbol in scored_symbols and symbol not in selected:
            reason = "Outside weekly top 20"
        action = "EXIT" if reason else "HOLD"
        actions.append({"symbol": symbol, "action": action,
                        "target_weight_pct": 0.0 if reason else None,
                        "reason": reason or "Remains held; no target or stop"})
    survivors = sum(row["action"] != "EXIT" for row in actions)
    for row in ranked:
        symbol = row["symbol"]
        if symbol in holdings:
            continue
        eligible = rebalance and symbol not in blocked_entries
        add = eligible and survivors < PORTFOLIO_SIZE
        if add:
            survivors += 1
        actions.append({"symbol": symbol, "action": "ADD" if add else "WAIT",
                        "target_weight_pct": 5.0 if add else None,
                        "reason": "Weekly top 20; Nifty Total Market above EMA-50" if add else "No new entry this review"})
    if not completed:
        message = "Report is not yet completed; wait until the following day."
    elif not fresh:
        message = "Report is stale; hold all positions until a fresh weekly review."
    elif already_reviewed:
        message = "This report week was already reviewed; existing positions remain open."
    elif not ranking_ready:
        message = "Ranking history is insufficient; hold all existing positions."
    elif unmapped:
        message = "Resolve holdings missing from the report before the next rebalance."
    elif gate["status"] != "Good":
        message = "Stocks outside the top 20 exit; no replacements enter until the index is above EMA-50."
    else:
        message = "Replace holdings outside the new top 20; keep continuing holdings unchanged."
    return {"report_date": report["date"], "week": week, "breadth": health, "index_gate": gate,
            "rebalance_allowed": rebalance,
            "review_allowed": fresh and ranking_ready and gate["status"] != "Unavailable" and not already_reviewed and not unmapped,
            "message": message, "actions": actions,
            "unmapped_holdings": unmapped,
            "earliest_action_date": (report_day + timedelta(days=1)).isoformat()}


def apply_plan(state: dict, plan: dict, *, as_of: date, signal_at=None) -> dict:
    """Apply to a model ledger, preserving entry allocation metadata on holds."""
    import copy
    from datetime import datetime, timezone

    from app.services.pnf_cash_performance import exit_record

    signal_at = signal_at or datetime.now(timezone.utc)
    if signal_at.tzinfo is None:
        raise ValueError("Signal timestamp must include a timezone")

    result = copy.deepcopy(state)
    holdings = result.setdefault("holdings", {})
    changed = []
    for row in plan["actions"]:
        symbol, action = row["symbol"], row["action"]
        if action == "EXIT" and symbol in holdings:
            result.setdefault("closed_trades", []).append(exit_record(
                symbol, holdings[symbol], signal_at=signal_at.isoformat(), reason=row["reason"]))
            del holdings[symbol]
            result.setdefault("exited_by_week", {}).setdefault(plan["week"], []).append(symbol)
            changed.append(row)
        elif action in {"ADD", "REBALANCE"} and plan["rebalance_allowed"]:
            holdings.setdefault(symbol, {"entry_report": plan["report_date"],
                                         "entry_signal_at": signal_at.isoformat(), "entry_price": None, "entry_at": None})
            holdings[symbol]["last_target_weight_pct"] = 5.0
            holdings[symbol]["last_allocation_date"] = as_of.isoformat()
            changed.append(row)
    if plan["review_allowed"]:
        result['last_rebalance_at']=signal_at.isoformat()
        result.setdefault("processed_weeks", []).append(plan["week"])
    if changed or plan["review_allowed"]:
        result.setdefault("history", []).append({"date": as_of.isoformat(),
            "report_date": plan["report_date"], "breadth_percent": plan["breadth"]["percent"],
            "threshold": plan["breadth"]["threshold"], "breadth_status": plan["breadth"]["status"],
            "index_gate": plan.get("index_gate"),
            "actions": changed, "holdings_after": sorted(holdings)})
    return result
