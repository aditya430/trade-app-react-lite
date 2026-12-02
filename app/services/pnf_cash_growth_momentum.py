"""Growth Momentum 15 — monthly, price-only momentum model over the Nifty
Total Market universe. Isolated forward ledger; never sends broker orders.

Rules (as specified):
  Universe        Nifty Total Market ~750 stocks
  Price floor     close >= Rs 20
  Min. history    252 trading sessions
  Trend filter    close > EMA-50 AND EMA-50 > EMA-200
  Quality filter  within 20% of the 52-week (252-session) high
  Score           0.55 * 6-month return + 0.45 * 12-month return
                  + 0.10 * (close / EMA-50 - 1) - 0.15 * distance from 52w high
  Portfolio size  top 15 eligible stocks by score
  Review          monthly, using completed month-end data
  Entry           at the monthly rebalance
  Exit            falls out of the top 15 at the month-end rebalance only
                  (no daily stop; EMA-50 is an entry filter, not an exit)

EMA-50/EMA-200 here use the same "seed from the first close" convention as
the rest of this app's live scanners (pnf_cash_v2.py's _ema), so a stock's
eligibility is computed consistently with everything else that's live in
this app. The React monthly backtest shares the selection math below and discloses
its next-session close fill proxy; quote-based live fills can differ.
"""
from __future__ import annotations

from app.services.paper_execution import paper_cycle

import logging
import threading
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from app.services.pnf_cash_performance import exit_record, positive_price
from app.services.pnf_cash_store import ROOT, change_state, load_state

logger = logging.getLogger(__name__)
IST = ZoneInfo("Asia/Kolkata")
GROWTH_ROOT = ROOT / "growth_momentum"
VERSION = "growth-momentum-15-v1"
# A "Pending entry/exit quote" position only gets its price filled when
# refresh_growth_momentum_prices() happens to run while a fresh (<=15 min
# old) live quote is available -- otherwise it just sits pending until the
# next attempt. The once-a-day worker tick is too sparse for that (it can
# easily land outside market hours every single day), so a separate,
# cheap retry loop checks every PRICE_RETRY_INTERVAL_SECONDS and only
# actually calls refresh when something is still pending. The refresh
# function's own 5-minute throttle (see refresh_growth_momentum_prices)
# already caps how often it hits Upstox, so this loop can check often
# without hammering the API.
_PRICE_THREAD = None
_PRICE_THREAD_LOCK = threading.Lock()
_PRICE_STOP = threading.Event()
PRICE_RETRY_INTERVAL_SECONDS = 120

MIN_HISTORY_SESSIONS = 252
SIX_MONTH_SESSIONS = 126
TWELVE_MONTH_SESSIONS = 252
PRICE_FLOOR = 20.0
HIGH_PROXIMITY_MAX = 0.20
PORTFOLIO_SIZE = 15
INITIAL_CAPITAL = 1_500_000.0
POSITION_BUDGET = INITIAL_CAPITAL / PORTFOLIO_SIZE  # Rs 1,00,000 fixed per position


def _ema(values: list[float], period: int) -> float:
    result = values[0]
    for value in values[1:]:
        result += (value - result) * 2.0 / (period + 1)
    return result


def score_growth_momentum(history: list, cutoff: date) -> dict:
    """As-of-only features computed from daily closes up to and including cutoff."""
    by_day = {}
    for raw_day, raw_close in history:
        day = date.fromisoformat(str(raw_day)[:10])
        if day > cutoff:
            continue
        close = positive_price(raw_close)
        if close is None or (day in by_day and by_day[day] != close):
            raise ValueError("Invalid or conflicting closing prices")
        by_day[day] = close
    ordered = sorted(by_day.items())
    if not ordered or (cutoff - ordered[-1][0]).days > 7:
        raise ValueError("Latest completed session price unavailable")
    closes = [close for _, close in ordered]
    if len(closes) < MIN_HISTORY_SESSIONS + 1:
        raise ValueError(f"Fewer than {MIN_HISTORY_SESSIONS} trading sessions")
    if len(closes) < TWELVE_MONTH_SESSIONS + 1:
        raise ValueError("Insufficient history for the 12-month return")

    return growth_features(closes, ordered[-1][0].isoformat())


def growth_features(closes, price_date, *, ema50=None, ema200=None):
    """Shared selection math; callers validate dates/history before using it."""
    price = closes[-1]
    ema50 = _ema(closes, 50) if ema50 is None else ema50
    ema200 = (_ema(closes, 200) if len(closes) >= 200 else None) if ema200 is None else ema200
    if ema200 is None:
        raise ValueError("Fewer than 200 sessions for EMA-200")

    return_6m = price / closes[-1 - SIX_MONTH_SESSIONS] - 1
    return_12m = price / closes[-1 - TWELVE_MONTH_SESSIONS] - 1
    fifty_two_week_high = max(closes[-TWELVE_MONTH_SESSIONS:])
    distance_from_high = (fifty_two_week_high - price) / fifty_two_week_high if fifty_two_week_high > 0 else 1.0

    score = (0.55 * return_6m + 0.45 * return_12m
             + 0.10 * (price / ema50 - 1) - 0.15 * distance_from_high)
    trend_ok = price > ema50 and ema50 > ema200
    quality_ok = distance_from_high <= HIGH_PROXIMITY_MAX
    price_ok = price >= PRICE_FLOOR
    return {
        "score": score, "price": price, "price_date": price_date,
        "ema50": ema50, "ema200": ema200, "above_ema50": price > ema50,
        "ema50_above_ema200": ema50 > ema200,
        "return_6m_pct": return_6m * 100, "return_12m_pct": return_12m * 100,
        "fifty_two_week_high": fifty_two_week_high, "distance_from_high_pct": distance_from_high * 100,
        "trend_ok": trend_ok, "quality_ok": quality_ok, "price_ok": price_ok,
        "eligible": trend_ok and quality_ok and price_ok, "data_qualified": True,
    }


def build_growth_momentum_ranking(symbols: list[str], histories: dict, cutoff: date) -> dict:
    if not symbols or len(symbols) != len(set(symbols)):
        raise ValueError("Growth Momentum requires a unique, non-empty stock universe")
    rows = []
    for symbol in symbols:
        row = {"symbol": symbol, "eligible": False, "data_qualified": False, "score": None}
        try:
            row.update(score_growth_momentum(histories.get(symbol, []), cutoff))
        except (ValueError, TypeError, OverflowError, IndexError) as exc:
            row["reason"] = str(exc)
        rows.append(row)
    session = max((r.get("price_date") or "" for r in rows), default="")
    for row in rows:
        if row.get("price_date") != session:
            row.update(eligible=False, data_qualified=False, reason="Latest session price unavailable")
    rows.sort(key=lambda r: (not r.get("eligible"),
                             -(r["score"] if r.get("score") is not None else float("-inf")), r["symbol"]))
    for i, row in enumerate(rows, 1):
        row["rank"] = i if row.get("eligible") else None
    selected = [row["symbol"] for row in rows if row.get("eligible")][:PORTFOLIO_SIZE]
    return {"date": cutoff.isoformat(), "version": VERSION, "stocks": rows,
            "selected_symbols": selected, "universe_count": len(rows),
            "eligible_count": sum(1 for row in rows if row.get("eligible")),
            "ranking_coverage_percent": 100 * sum(bool(row.get("data_qualified")) for row in rows) / len(rows)}


def latest_completed_month_end(now: datetime) -> date:
    """The last calendar day of the most recently fully-completed month."""
    if now.tzinfo is None:
        raise ValueError("Monthly scheduler requires a timezone-aware clock")
    today = now.astimezone(IST).date()
    return today.replace(day=1) - timedelta(days=1)


def load_growth_momentum_state(root=GROWTH_ROOT) -> dict:
    return load_state(root)


@paper_cycle('momentum15')
def run_growth_momentum_cycle(*, now: datetime | None = None, root=GROWTH_ROOT,
                              fetcher=None, force: bool = False) -> dict:
    """Monthly review: recompute ranking, exit anyone dropped from top 15,
    enter new top-15 names not already held. Session-aware worker ticks retry
    incomplete reviews. A completed month is never applied twice, even when
    force=True refreshes the input ranking."""
    from app.services.pnf_cash_breadth import fetch_breadth

    now = now or datetime.now(IST)
    if now.tzinfo is None:
        raise ValueError("Timezone-aware clock required")
    # Stamped unconditionally, before any early-return below, so the admin
    # panel can show "last triggered" regardless of whether this run found
    # anything new to do -- that's the signal that the worker/button is
    # actually reaching this function at all.
    change_state(lambda current: current.update(last_monthly_cycle_triggered_at=now.isoformat()), root)
    cutoff = latest_completed_month_end(now)
    state = load_state(root)
    if not force and cutoff.isoformat() in (state.get("processed_months") or []):
        return state

    symbols = _universe_symbols()
    if not symbols:
        return change_state(lambda current: current.update(
            status={"state": "error", "message": "Nifty Total Market universe unavailable"}), root)

    report = {"date": cutoff.isoformat(), "stocks": [{"symbol": s} for s in symbols]}
    try:
        market = (fetcher or fetch_breadth)(report, include_history=True)
        histories = {symbol: row.get("daily_closes", []) for symbol, row in market["rows"].items()}
        ranking = build_growth_momentum_ranking(symbols, histories, cutoff)
        session = market.get("session_date")
        qualified = [r for r in ranking["stocks"] if r.get("data_qualified") and r.get("price_date") == session]
        if not session or len(qualified) / len(symbols) < 0.95:
            raise ValueError("Insufficient fresh qualified history; existing positions preserved")
        ranking["session_date"] = session
    except Exception as exc:
        return change_state(lambda current: current.update(
            status={"state": "error", "message": f"Monthly review unavailable ({type(exc).__name__})"}), root)

    def publish(current):
        if cutoff.isoformat() in current.get("processed_months", []):
            return
        portfolio = current.setdefault("portfolio", {"holdings": {}, "closed_trades": []})
        selected = set(ranking["selected_symbols"])
        qualified = {r["symbol"] for r in ranking["stocks"] if r.get("data_qualified") and r.get("price_date") == ranking["session_date"]}
        for symbol in sorted(set(portfolio["holdings"]) - selected):
            if symbol not in qualified:
                continue
            holding = portfolio["holdings"].pop(symbol)
            portfolio.setdefault("closed_trades", []).append(
                exit_record(symbol, holding, signal_at=now.isoformat(), reason="Dropped from top 15"))
        for symbol in ranking["selected_symbols"]:
            if symbol in portfolio["holdings"] or len(portfolio["holdings"]) >= PORTFOLIO_SIZE or any(t.get("symbol") == symbol and t.get("entry_price") and not t.get("exit_price") for t in portfolio.get("closed_trades", [])):
                continue
            portfolio["holdings"][symbol] = {"entry_signal_at": now.isoformat(), "entry_report": cutoff.isoformat()}
        current.setdefault("generated_reports", {})[cutoff.isoformat()] = ranking
        current["processed_months"] = sorted(set((current.get("processed_months") or [])) | {cutoff.isoformat()})
        portfolio['last_rebalance_at']=now.isoformat()
        current["portfolio"] = portfolio
        current["status"] = {"state": "ready", "last_success_month": cutoff.isoformat(),
                             "completed_at": now.isoformat(),
                             "message": f"{len(ranking['selected_symbols'])} of {ranking['eligible_count']} "
                                        "eligible stocks selected"}
    return change_state(publish, root)


@paper_cycle('momentum15')
def refresh_growth_momentum_prices(*, now: datetime | None = None, root=GROWTH_ROOT, fetcher=None, force: bool = False) -> dict:
    """Fill entry/exit prices from live quotes — mirrors pnf_cash_performance.refresh_prices()."""
    from app.services.pnf_cash_performance import fetch_quotes, mark_prices, timestamp

    now = now or datetime.now(IST)
    from app.services.market_hours import is_market_hours
    if not is_market_hours(now):
        return load_state(root)
    change_state(lambda current: current.update(last_price_refresh_triggered_at=now.isoformat()), root)
    state = load_state(root)
    previous = timestamp(state.get("price_checked_at"))
    if not force and previous and now - previous < timedelta(minutes=5):
        return state
    portfolio = state.get("portfolio", {})
    symbols = set(portfolio.get("holdings", {}))
    symbols.update(t["symbol"] for t in portfolio.get("closed_trades", []) if t.get("status") == "Pending exit price")
    if not symbols:
        return state
    try:
        quotes = (fetcher or fetch_quotes)(sorted(symbols), now=now)
    except Exception:
        return change_state(lambda current: current.update(
            price_error="Latest price request failed; previous prices preserved",
            price_checked_at=now.isoformat()), root)

    if fetcher is None:now=datetime.now(IST)
    def save(current):
        saved = current.setdefault("quotes", {})
        for symbol, quote in quotes.items():
            old_at, new_at = timestamp(saved.get(symbol, {}).get("at")), timestamp(quote.get("at"))
            if new_at and (old_at is None or new_at >= old_at):
                saved[symbol] = quote
        portfolio = current.setdefault("portfolio", {"holdings": {}, "closed_trades": []})
        # mark_prices() only needs generic holding/closed_trade shapes and an
        # allocate() call for new fills — reproduce that sizing here so it
        # uses Growth Momentum's own Rs 1L budget, not Cash v1's Rs 20L ledger.
        _mark_prices_with_budget(portfolio, quotes, now=now)
        current.update(price_checked_at=now.isoformat(),
                       price_error=None if quotes else "No valid timestamped quotes received")
    return change_state(save, root)


def _mark_prices_with_budget(portfolio: dict, quotes: dict, *, now: datetime) -> None:
    from app.services.pnf_cash_performance import mark_prices
    # Pending entries fill on the first fresh quote after the signal; there is
    # no daily stop check to wait for since exits happen only at rebalance.
    mark_prices(portfolio, quotes, now=now, initial_capital=INITIAL_CAPITAL,
                position_budget=POSITION_BUDGET, max_positions=PORTFOLIO_SIZE)


def capital_summary_growth(portfolio: dict) -> dict:
    """Same shape as pnf_cash_performance.capital_summary(), Rs 15L base."""
    from app.services.pnf_cash_performance import capital_summary
    return capital_summary(portfolio, INITIAL_CAPITAL)


def _universe_symbols() -> list[str]:
    """Reuse Cash v1's already-configured Nifty Total Market universe —
    Growth Momentum uses the same 750-stock universe, no separate upload."""
    state = load_state()
    return sorted(set(state.get("auto_config", {}).get("symbols") or []))


def has_pending_growth_momentum_prices(*, root=GROWTH_ROOT) -> bool:
    """True if any holding/closed trade is still waiting on its first
    fresh live quote -- i.e. anything the retry worker still needs to chase."""
    portfolio = load_state(root).get("portfolio", {})
    if any(holding.get("entry_price") is None for holding in portfolio.get("holdings", {}).values()):
        return True
    return any(
        trade.get("status") != "Cancelled before entry" and trade.get("exit_price") is None
        for trade in portfolio.get("closed_trades", [])
    )


def start_growth_momentum_price_retry_worker(*, root=GROWTH_ROOT) -> None:
    """Keep retrying the live-quote refresh, cheaply, while anything is
    still "Pending entry/exit quote" -- rather than waiting for the next
    once-a-day worker tick, which can easily miss market hours entirely.

    Each tick just checks whether anything is pending; refresh_growth_momentum_prices()
    is only actually called (and only then does it hit Upstox, gated by its
    own 5-minute throttle) when there's real work outstanding, and stays
    idle once everything is filled in.
    """
    global _PRICE_THREAD
    with _PRICE_THREAD_LOCK:
        if _PRICE_THREAD is not None and _PRICE_THREAD.is_alive():
            return

        def work() -> None:
            while not _PRICE_STOP.is_set():
                try:
                    if has_pending_growth_momentum_prices(root=root):
                        refresh_growth_momentum_prices(root=root)
                except Exception:
                    logger.exception("Growth Momentum pending-price retry failed")
                _PRICE_STOP.wait(PRICE_RETRY_INTERVAL_SECONDS)

        _PRICE_THREAD = threading.Thread(target=work, daemon=True, name="pnf-growth-momentum-price-retry")
        _PRICE_THREAD.start()
        logger.info("Growth Momentum pending-price retry worker started")
