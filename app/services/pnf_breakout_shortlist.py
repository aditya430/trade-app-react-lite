"""F&O breakout shortlist — the Cash v2.0 stock-quality filter applied to the F&O universe.

Cash v2.0's edge comes from a pre-filter, not from picking trades directly:
rank by volatility-adjusted momentum (50% 26-week + 50% 52-week return x
efficiency, divided by 13-week annualized volatility), require price above
daily EMA-200 and >= Rs20, cap at two names per sector, keep the top names.

This module runs that exact same formula (score_history_v2 / select_candidates
/ cash_sector, reused unchanged from pnf_cash_v2.py) against the F&O equity
universe instead of the 750-stock Cash universe. It does not place trades and
does not touch the Cash or Cash v2.0 portfolios — it only produces a ranked,
sector-capped shortlist that the Breakout desk can use to restrict which
symbols its existing PnF pattern signals are allowed to trigger on.

Persistence follows the same pattern as pnf_cash_store.py: one row in the
app_runtime_state table (via load_state/change_state), guarded by the same
revision check and Postgres advisory lock, so no new table is needed.
"""
from __future__ import annotations

from datetime import date, datetime
from zoneinfo import ZoneInfo

from app.services.pnf_cash_store import ROOT, change_state, load_state
from app.services.pnf_cash_v2 import (
    cash_sector,
    score_history_v2,
    score_history_v2_short,
    select_candidates,
    MAX_PER_SECTOR,
)

IST = ZoneInfo("Asia/Kolkata")
SHORTLIST_ROOT = ROOT / "breakout_shortlist"
VERSION = "breakout-shortlist-v1-cash-v2-formula"

# A screening list feeding pattern signals can afford to be wider than a
# capital-allocated portfolio (Cash v2.0 caps at 10 positions). The F&O
# universe is much smaller than the 750-stock Cash universe (roughly 200
# names), so a top-10 cut would leave very few names for PnF patterns to
# ever fire on. Default to a wider cut; still capped at two per sector.
DEFAULT_SHORTLIST_SIZE = 25


def load_shortlist_state(root=SHORTLIST_ROOT) -> dict:
    return load_state(root)


def _fo_symbols() -> list[str]:
    from app.services.instrument_master import get_equity_fo_underlyings

    return get_equity_fo_underlyings()


def build_shortlist(symbols: list[str], histories: dict, cutoff: date, session_date: str,
                    *, side: str = "long", limit: int = DEFAULT_SHORTLIST_SIZE, sector_lookup=None) -> dict:
    """Score every F&O symbol with the Cash v2.0 formula (or its downtrend mirror) and cap by sector.

    side="long" uses score_history_v2 (uptrend quality, price above EMA-200).
    side="short" uses score_history_v2_short (downtrend quality, price below
    EMA-200) — a genuinely mirrored formula, not a sign-flip of the long
    score, since the long formula clips growth at zero and cannot rank
    downtrends on its own.

    Unlike Cash v2.0's own weekly review, this list carries no capital, no
    market-breadth entry gate and no reinvestment — it is purely a quality
    filter for the Breakout desk's existing PnF signals.
    """
    if side not in ("long", "short"):
        raise ValueError("side must be 'long' or 'short'")
    scorer = score_history_v2 if side == "long" else score_history_v2_short
    trend_key = "above_ema200" if side == "long" else "below_ema200"
    trend_reason = "At or below daily EMA-200" if side == "long" else "At or above daily EMA-200"
    lookup = sector_lookup or cash_sector
    rows, skipped = [], []
    for symbol in symbols:
        history = histories.get(symbol, [])
        sector = lookup(symbol) or "Unclassified"
        row = {"symbol": symbol, "sector": sector, "sector_known": sector != "Unclassified",
               "eligible": False, "data_qualified": False, "score": None}
        try:
            row.update(scorer(history, cutoff, session_date))
            row["reason"] = ("Sector not verified" if not row["sector_known"] else
                             "Price below ₹20" if row["price"] < 20 else
                             trend_reason if not row[trend_key] else
                             "Nonpositive momentum score" if row["score"] <= 0 else "Eligible")
        except (ValueError, TypeError, OverflowError, IndexError) as exc:
            row["reason"] = str(exc)
            skipped.append(symbol)
        rows.append(row)
    rows.sort(key=lambda row: (not row["data_qualified"], -float(row.get("score") or 0), row["symbol"]))
    for rank, row in enumerate(rows, 1):
        row["rank"] = rank if row["data_qualified"] else None
    selected = select_candidates(rows, limit=limit)
    selected_rank = {row["symbol"]: rank for rank, row in enumerate(selected, 1)}
    for row in rows:
        row["selected_rank"] = selected_rank.get(row["symbol"])
    qualified = [row for row in rows if row["data_qualified"]]
    return {"date": cutoff.isoformat(), "session_date": session_date, "version": VERSION, "side": side,
            "shortlist_size": limit, "max_per_sector": MAX_PER_SECTOR,
            "stocks": rows, "shortlisted_symbols": list(selected_rank),
            "universe_count": len(rows), "qualified_count": len(qualified),
            "unresolved_count": len(skipped), "unresolved_symbols": sorted(skipped)}


def run_breakout_shortlist_cycle(*, now: datetime | None = None, root=SHORTLIST_ROOT,
                                 limit: int = DEFAULT_SHORTLIST_SIZE, fetcher=None) -> dict:
    """Weekly refresh: reuse the same completed-Friday cadence as Cash and Cash v2.0."""
    from app.services.pnf_cash_auto import latest_completed_friday
    from app.services.pnf_cash_breadth import fetch_breadth

    now = now or datetime.now(IST)
    if now.tzinfo is None:
        raise ValueError("Timezone-aware clock required")
    cutoff = latest_completed_friday(now)
    state = load_state(root)
    if state.get("shortlist_long", {}).get("date") == cutoff.isoformat():
        return state

    symbols = _fo_symbols()
    if not symbols:
        return change_state(lambda current: current.update(
            status={"state": "error", "message": "F&O universe unavailable from the instrument master"}), root)

    report = {"date": cutoff.isoformat(), "stocks": [{"symbol": s} for s in symbols]}
    try:
        market = (fetcher or fetch_breadth)(report, include_history=True)
        histories = {symbol: row.get("daily_closes", []) for symbol, row in market["rows"].items()}
        shortlist_long = build_shortlist(symbols, histories, cutoff, market["session_date"], side="long", limit=limit)
        shortlist_short = build_shortlist(symbols, histories, cutoff, market["session_date"], side="short", limit=limit)
    except Exception as exc:
        return change_state(lambda current: current.update(
            status={"state": "error", "message": f"Weekly F&O shortlist unavailable ({type(exc).__name__})"}), root)

    def publish(current):
        current["shortlist_long"] = shortlist_long
        current["shortlist_short"] = shortlist_short
        current.pop("shortlist", None)  # superseded by the long/short split above
        current["status"] = {"state": "ready", "updated_at": now.isoformat(),
                             "message": f"{len(shortlist_long['shortlisted_symbols'])} long / "
                                        f"{len(shortlist_short['shortlisted_symbols'])} short of "
                                        f"{shortlist_long['universe_count']} F&O stocks shortlisted"}
    return change_state(publish, root)
