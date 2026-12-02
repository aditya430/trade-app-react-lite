"""F&O leadership/trend/noise shortlist — reuses Cash's own live weekly ranking.

Cash's automatic weekly ranking (pnf_cash_ranking.build_ranking) already
computes a per-stock annualized momentum `score` for every symbol. This
module reuses that live, already-computed score directly — no separate
scoring, no extra data fetch — intersected with the F&O equity universe, and
splits it into three tiers using a score threshold rather than the coarse
score > 0 / score <= 0 split Cash uses for its own "Positive trend" /
"Flat / declining" category:

  Leadership = score >= NOISE_SCORE_CUTOFF AND also in Cash's own top-20 rank.
  Trend      = score >= NOISE_SCORE_CUTOFF, rank outside the top 20.
  Noise      = score < NOISE_SCORE_CUTOFF (or no usable score) — this is the
               "choppy" bucket: momentum too weak to call a real trend, not
               just outright declining.

Long breakout signals are meant to be filtered against Leadership + Trend;
short breakout signals are meant to be filtered against Noise. This updates
automatically whenever Cash's own weekly cycle runs; there is nothing
separate to schedule, and no new table or state root is needed.

NOISE_SCORE_CUTOFF is a judgment call set per your request — adjust it if a
different threshold is wanted.
"""
from __future__ import annotations

from datetime import datetime, timezone
import logging
import math
import threading

from app.services.pnf_cash_store import load_state

logger = logging.getLogger(__name__)

LEADERSHIP_RANK_CUTOFF = 20
NOISE_SCORE_CUTOFF = 0.15
# Entry: price above the prior week's high, but not chased further than this.
MAX_ENTRY_DRIFT_PCT = 1.0
ENTRY_SETUP = "Prior-week high breakout"
WEEK_HIGH_STATE_KEY = "fo_leadership_week_high_levels_v1"
SCAN_STATUS_KEY = "fo_leadership_scan_status_v1"
STATUS_MAX_AGE_SECONDS = 30 * 60
_ENTRY_LOCK = threading.Lock()


def load_fo_leadership_trend_list() -> dict:
    from app.services.instrument_master import get_equity_fo_underlyings

    state = load_state()
    reports = state.get("generated_reports", {})
    if not reports:
        empty = {
            "date": None, "stocks": [], "leadership_count": 0, "trend_count": 0,
            "noise_count": 0, "fo_universe_count": 0,
            "long_symbols": set(), "short_symbols": set(),
            "message": (state.get("auto_status", {}) or {}).get("message")
                       or "Cash's weekly ranking has not run yet.",
        }
        return empty

    latest_date = max(reports)
    report = reports[latest_date]
    fo_universe = set(get_equity_fo_underlyings())

    rows = []
    for row in report.get("stocks", []):
        symbol = str(row.get("symbol") or "").upper()
        if symbol not in fo_universe:
            continue
        rank = row.get("rank")
        score = row.get("score")
        if score is None or not math.isfinite(float(score)):
            continue  # no usable price history — exclude entirely, same as "Unavailable"
        score = float(score)
        if score >= NOISE_SCORE_CUTOFF:
            tier = "Leadership" if (rank is not None and rank <= LEADERSHIP_RANK_CUTOFF) else "Trend"
        else:
            tier = "Noise"
        rows.append({"symbol": symbol, "rank": rank, "score": score,
                     "category": row.get("category"), "tier": tier})
    rows.sort(key=lambda r: (r["rank"] is None, r["rank"] or 0))

    long_symbols = {r["symbol"] for r in rows if r["tier"] in ("Leadership", "Trend")}
    short_symbols = {r["symbol"] for r in rows if r["tier"] == "Noise"}
    return {
        "date": latest_date, "stocks": rows,
        "updated_at": report.get("generated_at"),
        "ranking_status": (state.get("auto_status") or {}).get("status"),
        "ranking_error": (state.get("auto_status") or {}).get("error"),
        "leadership_count": sum(r["tier"] == "Leadership" for r in rows),
        "trend_count": sum(r["tier"] == "Trend" for r in rows),
        "noise_count": sum(r["tier"] == "Noise" for r in rows),
        "fo_universe_count": len(fo_universe),
        "long_symbols": long_symbols,
        "short_symbols": short_symbols,
    }


def _latest_session_date(current: datetime):
    from datetime import time, timedelta
    day = current.date()
    if current.weekday() >= 5 or current.time().replace(tzinfo=None) < time(9, 15):
        day -= timedelta(days=1)
        while day.weekday() >= 5:
            day -= timedelta(days=1)
    return day


def _ranking_week(ranking_date: str):
    """Monday..ranking date of the completed week the ranking was built from."""
    from datetime import date, timedelta
    end = date.fromisoformat(str(ranking_date)[:10])
    return end - timedelta(days=end.weekday()), end


def previous_week_high_levels(symbols, ranking_date: str, *, client=None) -> dict[str, dict]:
    """High (entry level) and low (stop) of each symbol over the ranking week's daily candles."""
    from datetime import timedelta
    from app.services.candle_cache import get_historical_candles_cached
    from app.services.fetcher import IST, _extract_candles
    from app.services.instrument_master import get_master_rows
    from app.services.market_hours import now_ist
    from app.services.pnf_cash_breadth import resolve_instruments
    from app.services.upstox_client import UpstoxClient

    client = client or UpstoxClient()
    start, end = _ranking_week(ranking_date)
    levels: dict[str, dict] = {}
    for symbol, key in resolve_instruments(sorted(symbols), get_master_rows()).items():
        try:
            # Request through today, as the collector does, so the shared cache merges cleanly.
            payload = get_historical_candles_cached(client, key, "day", str(start - timedelta(days=7)),
                                                    str(max(end, now_ist().date())))
        except Exception:
            logger.warning("Prior-week candles unavailable for %s", symbol, exc_info=True)
            continue
        bars = [bar for bar in _extract_candles(payload)
                if bar.get("high") is not None and bar.get("low") is not None
                and start <= bar["ts"].astimezone(IST).date() <= end]
        if bars:
            levels[symbol] = {"level": max(float(bar["high"]) for bar in bars),
                              "low": min(float(bar["low"]) for bar in bars),
                              "instrument_key": key, "bars": len(bars)}
    return levels


def load_week_high_levels(data: dict, *, client=None) -> dict:
    """Prior-week highs and lows for the current ranking, computed once per ranking date."""
    from app.services.runtime_state import get_runtime_state, set_runtime_state

    ranking_date = data.get("date")
    symbols = set(data.get("long_symbols") or ())
    state = get_runtime_state(WEEK_HIGH_STATE_KEY, default={}) or {}
    if not ranking_date:
        return {}
    cached = state.get("levels") or {}
    if any("low" not in info for info in cached.values()):
        cached, state = {}, {}  # saved before stops existed
    if state.get("ranking_date") == ranking_date and symbols <= set(cached):
        return state
    week_start, week_end = _ranking_week(ranking_date)
    state = {"ranking_date": ranking_date, "week_start": week_start.isoformat(), "week_end": week_end.isoformat(),
             "levels": {**(cached if state.get("ranking_date") == ranking_date else {}),
                        **previous_week_high_levels(symbols - set(cached) if state.get("ranking_date") == ranking_date
                                                    else symbols, ranking_date, client=client)}}
    state["missing"] = sorted(symbols - set(state["levels"]))
    set_runtime_state(WEEK_HIGH_STATE_KEY, state)
    return state


def leadership_entry_health(data: dict, levels: dict, *, authenticated: bool,
                            now: datetime | None = None) -> dict:
    """Explain missing entries using the actual ranking and prior-week levels."""
    from app.services.pnf_cash_auto import latest_completed_friday

    now = now or datetime.now(timezone.utc)
    expected = latest_completed_friday(now).isoformat()
    reasons = []
    if not authenticated:
        reasons.append("Upstox login required; fresh rankings and prices cannot be collected")
    if not data.get("date"):
        reasons.append("Weekly Cash ranking has not been generated")
    elif data["date"] < expected:
        reasons.append(f"Weekly ranking is stale: {data['date']}; expected week ending {expected}")
    candidates = data.get("long_symbols") or set()
    ready_levels = {s: v for s, v in ((levels or {}).get("levels") or {}).items() if s in candidates}
    if candidates and not reasons and (levels or {}).get("ranking_date") != data.get("date"):
        reasons.append("Prior-week highs have not been loaded for the current ranking")
    elif candidates and not reasons and not ready_levels:
        reasons.append("Prior-week daily candles are unavailable for every candidate")
    reason = "; ".join(reasons) or (
        f"{len(candidates)} Leadership/Trend candidates; entry when price trades above the prior week's high "
        f"(up to {MAX_ENTRY_DRIFT_PCT:g}% above it) between 09:15 and 15:15 IST")
    return {"status": "blocked" if reasons else "ready", "reason": reason,
            "expected_week": expected, "ranking_date": data.get("date"),
            "levels_week": [levels.get("week_start"), levels.get("week_end")] if levels else None,
            "candidate_count": len(candidates), "level_count": len(ready_levels),
            "missing_levels": sorted(candidates - set(ready_levels))}


def check_weekly_leadership_prices(prices, *, now: datetime | None = None) -> dict[str, list[dict]]:
    """Cash quote notifications wake the futures-only execution worker."""
    from app.services.weekly_leadership_futures import run_cycle
    return run_cycle(now)


def close_departed_leaders(data: dict, prices) -> list[str]:
    """Ranking exits are executed only against verified held futures quotes."""
    from app.services.weekly_leadership_futures import run_cycle
    return [r['symbol'] for r in run_cycle().get('exited',[]) if r.get('exit_reason')=='left_leadership']


def _candidate_prices(symbols, levels: dict) -> dict[str, float]:
    """Latest cash LTPs: live quote cache first, one batched Upstox quote for the rest."""
    from app.services.live_quotes import load_live_quote_snapshot
    from app.services.upstox_client import UpstoxClient

    prices: dict[str, float] = {}
    try:
        quotes = load_live_quote_snapshot().get("quotes") or {}
        for symbol in symbols:
            price = (quotes.get(symbol) or {}).get("spot_price")
            if price not in (None, ""):
                prices[symbol] = float(price)
    except Exception:
        logger.warning("Live quote cache unavailable for leadership entries", exc_info=True)
    missing = [s for s in symbols if s not in prices]
    keys = {(levels.get(s) or {}).get("instrument_key"): s for s in missing}
    keys.pop(None, None)
    unresolved = [s for s in missing if s not in keys.values()]
    if unresolved:
        from app.services.instrument_master import get_master_rows
        from app.services.pnf_cash_breadth import resolve_instruments
        keys.update({key: symbol for symbol, key in resolve_instruments(unresolved, get_master_rows()).items()})
    if keys:
        try:
            payload = UpstoxClient().get_quote(",".join(keys)) or {}
            for node in (payload.get("data") or {}).values():
                symbol = keys.get(str(node.get("instrument_token")))
                if symbol and isinstance(node.get("last_price"), (int, float)) and node["last_price"] > 0:
                    prices[symbol] = float(node["last_price"])
        except Exception:
            logger.warning("Leadership quote request failed", exc_info=True)
    return prices


def sync_fo_leadership_trades(*, now: datetime | None = None) -> dict:
    """Sync prior-week-high breakouts against the weekly Leadership/Trend ranking.

    Behaviour:
    - A Leadership/Trend symbol trading above the high of the ranking week
      (and no more than MAX_ENTRY_DRIFT_PCT above it) enters a long at the
      observed LTP. The live quote worker runs the same check between scans.
    - Exit when price trades below the low of the ranking week (the stop
      moves up to each new ranking week's low), or at the first sync after a
      new Friday ranking if the stock is no longer Leadership/Trend.
    """
    from app.services.market_hours import is_market_hours
    from app.services.pnf_shortlist_trade_stints import list_stints
    from app.services.runtime_state import get_runtime_state, set_runtime_state
    from app.services.upstox_client import UpstoxClient

    now = now or datetime.now(timezone.utc)
    data = load_fo_leadership_trend_list()
    authenticated = UpstoxClient().is_authenticated()
    try:
        levels = load_week_high_levels(data) if authenticated else (get_runtime_state(WEEK_HIGH_STATE_KEY, default={}) or {})
    except Exception:
        logger.exception("Prior-week high levels could not be loaded")
        levels = get_runtime_state(WEEK_HIGH_STATE_KEY, default={}) or {}
    health = leadership_entry_health(data, levels, authenticated=authenticated, now=now)

    ranking_date = data.get("date")

    # On a fresh Friday ranking, close positions that left Leadership/Trend.
    # This runs once per new ranking_date, tracked in runtime state.
    if ranking_date and authenticated:
        last_reviewed = (get_runtime_state("fo_leadership_ranking_expired_v1", default={}) or {}).get("date")
        if last_reviewed != ranking_date:
            held = {s["symbol"] for s in list_stints(source="leadership_trend", side="long", active_only=True, limit=500)}
            departed = held - set(data.get("long_symbols") or ())
            closed = close_departed_leaders(data, _candidate_prices(departed, {}) if departed else {})
            if closed:
                logger.info("Leadership exit (left Leadership/Trend at ranking %s): %s", ranking_date, ", ".join(closed))
            set_runtime_state("fo_leadership_ranking_expired_v1", {"date": ranking_date})

    entry_ready = health["status"] == "ready"
    if entry_ready and not is_market_hours(now):
        health.update(status="waiting", reason="Market closed; the next session checks prices against the prior week's high and low")
    set_runtime_state(SCAN_STATUS_KEY, {**health, "candidates": sorted(data.get("long_symbols") or ()),
                                        "checked_at": now.isoformat()})
    if authenticated and is_market_hours(now):
        held = {s["symbol"] for s in list_stints(source="leadership_trend", side="long", active_only=True, limit=500)}
        symbols = held | (set(data.get("long_symbols") or ()) if health["status"] == "ready" else set())
        if symbols:
            check_weekly_leadership_prices(_candidate_prices(symbols, levels.get("levels") or {}), now=now)
    return health


# ---------------------------------------------------------------------------
# Telegram alert dispatch (fires when tier membership changes)
# ---------------------------------------------------------------------------

_LEADERSHIP_TG_STATE_KEY = "fo_leadership_tg_state_v1"


def dispatch_fo_leadership_telegram_alerts() -> None:
    """Alert when stocks enter or leave the Leadership/Trend tier vs last known state."""
    from app.services.runtime_state import get_runtime_state, set_runtime_state
    from app.services.telegram import send_fo_leadership_entry_alert, send_fo_leadership_exit_alert
    from app.services.telegram_alert_settings import is_fo_leadership_alerts_enabled

    if not is_fo_leadership_alerts_enabled():
        return

    current = load_fo_leadership_trend_list()
    if not current.get("stocks"):
        return

    current_tiers: dict[str, str] = {r["symbol"]: r["tier"] for r in current["stocks"]}
    current_meta: dict[str, dict] = {r["symbol"]: r for r in current["stocks"]}

    saved = get_runtime_state(_LEADERSHIP_TG_STATE_KEY, default={}) or {}
    prev_date = saved.get("date")
    current_date = current.get("date")

    if prev_date == current_date:
        return

    prev_tiers: dict[str, str] = saved.get("tiers") or {}

    for symbol, tier in current_tiers.items():
        prev = prev_tiers.get(symbol)
        if tier in ("Leadership", "Trend") and prev not in ("Leadership", "Trend"):
            row = current_meta[symbol]
            try:
                send_fo_leadership_entry_alert(
                    symbol=symbol, tier=tier,
                    rank=row.get("rank"), score=row.get("score"),
                    stable_key=f"fo_leader_entry:{symbol}:{current_date}",
                )
            except Exception:
                pass
        elif tier == "Noise" and prev in ("Leadership", "Trend"):
            try:
                send_fo_leadership_exit_alert(
                    symbol=symbol, prev_tier=prev,
                    stable_key=f"fo_leader_exit:{symbol}:{current_date}",
                )
            except Exception:
                pass

    set_runtime_state(_LEADERSHIP_TG_STATE_KEY, {"date": current_date, "tiers": current_tiers})
