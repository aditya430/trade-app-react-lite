"""Cash v2 weekly model. Isolated forward ledger; never sends broker orders."""
from __future__ import annotations

from app.services.paper_execution import paper_cycle
import copy
import csv
import json
import math
import statistics
from collections import Counter
from datetime import date, datetime, timedelta
from pathlib import Path
from functools import lru_cache
from zoneinfo import ZoneInfo

from app.services.pnf_cash_store import ROOT, change_state, load_state
from app.services.pnf_cash_performance import positive_price, timestamp

IST = ZoneInfo("Asia/Kolkata")
V2_ROOT = ROOT / "cash_v2"
VERSION = "cash-v2.0-13returns-sector2"
INITIAL_CAPITAL = 2_000_000.0
MAX_POSITIONS = 10
MAX_PER_SECTOR = 2
FEE_RATE = 0.001  # 10 basis points per side; explicit model cost assumption.
MIN_FRESH_COVERAGE_PCT = 95.0
SECTOR_SOURCE = "https://www.niftyindices.com/IndexConstituent/ind_niftytotalmarket_list.csv"
SECTOR_AS_OF = "2026-09-24"


@lru_cache(maxsize=1)
def _cash_sectors() -> dict:
    path = Path(__file__).resolve().parents[1] / "data" / "cash_v2_total_market_sectors.csv"
    with path.open(newline="", encoding="utf-8-sig") as source:
        return {row["Symbol"].strip().upper(): row["Industry"].strip() for row in csv.DictReader(source)
                if row.get("Symbol") and row.get("Industry")}


def cash_sector(symbol: str) -> str:
    # Exact source punctuation aliases only. HEG/HEGAM is not guessed.
    aliases = {"BAJAJ_AUTO": "BAJAJ-AUTO", "NAM_INDIA": "NAM-INDIA"}
    symbol = str(symbol).strip().upper()
    return _cash_sectors().get(aliases.get(symbol, symbol), "Unclassified")


def load_total_market_universe(*, timeout: float = 15.0) -> list[dict]:
    """Symbol + sector for every current Nifty Total Market constituent.

    Tries a live fetch from the official public source (SECTOR_SOURCE) first,
    so the universe tracks real additions/removals over time. Falls back to
    the bundled snapshot (cash_v2_total_market_sectors.csv, as of
    SECTOR_AS_OF) if the live fetch fails — no network, source format
    change, or the same rename ambiguities noted in cash_sector's aliases.
    This is the zero-upload replacement for a manually uploaded reference
    report's stock list; it carries no scores or ranks, only membership.
    """
    import io

    try:
        import requests

        response = requests.get(SECTOR_SOURCE, timeout=timeout)
        response.raise_for_status()
        reader = csv.DictReader(io.StringIO(response.content.decode("utf-8-sig")))
        rows = [{"symbol": row["Symbol"].strip().upper(), "sector": row["Industry"].strip()}
                for row in reader if row.get("Symbol") and row.get("Industry")]
        deduped = {row["symbol"]: row for row in rows}
        if len(deduped) >= 500:
            from app.services.market_archive import capture
            capture('public_report',response.content,source='niftyindices',dataset='total_market_constituents',media='text/csv',context={'source_url':SECTOR_SOURCE,'publication_time_known':False})
            return list(deduped.values())
    except Exception:
        pass
    path = Path(__file__).resolve().parents[1] / "data" / "cash_v2_total_market_sectors.csv"
    with path.open(newline="", encoding="utf-8-sig") as source:
        rows = [{"symbol": row["Symbol"].strip().upper(), "sector": row["Industry"].strip()}
                for row in csv.DictReader(source) if row.get("Symbol") and row.get("Industry")]
    return list({row["symbol"]: row for row in rows}.values())


def _ema(values: list[float], period: int) -> float:
    result = values[0]
    for value in values[1:]:
        result += (value - result) * 2.0 / (period + 1)
    return result


def score_history_v2(history: list, cutoff: date, session_date: str) -> dict:
    """As-of-only features; exactly 13 completed weekly returns for volatility."""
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
    if not ordered or ordered[-1][0].isoformat() != session_date:
        raise ValueError("Latest completed session price unavailable")
    if len(ordered) < 260:
        raise ValueError("Fewer than 260 daily sessions")
    # Quarantine unresolved discontinuities without manufacturing adjusted prices.
    if any(b / a >= 2.0 or b / a <= 0.5 for (_, a), (_, b) in zip(ordered, ordered[1:])):
        raise ValueError("Unverified 2-for-1 or larger price discontinuity")
    weekly = {}
    for day, close in ordered:
        weekly[day - timedelta(days=day.weekday())] = close
    weeks = sorted(weekly)[-53:]
    if len(weeks) < 53 or any((b-a).days != 7 for a, b in zip(weeks, weeks[1:])):
        raise ValueError("Need 53 consecutive completed weekly closes")
    prices = [weekly[week] for week in weeks]
    scores, details = {}, {}
    for lookback in (26, 52):
        window = prices[-lookback-1:]
        growth = window[-1] / window[0] - 1
        path = sum(abs(b-a) for a, b in zip(window, window[1:]))
        efficiency = abs(window[-1]-window[0]) / path if path else 0.0
        scores[lookback] = max(0.0, growth) * efficiency
        details[f"return_{lookback}w_pct"] = growth * 100
        details[f"efficiency_{lookback}w"] = efficiency
    returns = [b / a - 1 for a, b in zip(prices[-14:], prices[-13:])]
    vol = statistics.pstdev(returns) * math.sqrt(52)
    closes = [close for _, close in ordered]
    ema50, ema200 = _ema(closes, 50), _ema(closes, 200)
    price = closes[-1]
    score = (0.5*scores[26]+0.5*scores[52]) / max(vol, 0.10)
    return {"score": score,
            "price": price, "price_date": session_date, "ema50": ema50, "ema200": ema200,
            "above_ema50": price > ema50, "above_ema200": price > ema200,
            "volatility_13w": vol, "volatility_observations": len(returns),
            "eligible": score > 0 and price >= 20 and price > ema200, "data_qualified": True, **details}


def score_history_v2_short(history: list, cutoff: date, session_date: str) -> dict:
    """Mirror of score_history_v2 for downtrend quality, not a sign-flip of its output.

    score_history_v2's growth term is max(0.0, growth) — clipped at zero, so
    it structurally cannot rank downtrends; a falling stock just scores 0,
    same as a flat one. This function computes the same shape of score
    (blended 26w/52w move x directional efficiency, divided by 13-week
    volatility) but rewards downward moves instead: max(0.0, -growth). Price
    must be below (not above) EMA-200 to be eligible, confirming a real
    downtrend rather than a weak uptrend. Same ₹20 floor as the long side.
    """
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
    if not ordered or ordered[-1][0].isoformat() != session_date:
        raise ValueError("Latest completed session price unavailable")
    if len(ordered) < 260:
        raise ValueError("Fewer than 260 daily sessions")
    if any(b / a >= 2.0 or b / a <= 0.5 for (_, a), (_, b) in zip(ordered, ordered[1:])):
        raise ValueError("Unverified 2-for-1 or larger price discontinuity")
    weekly = {}
    for day, close in ordered:
        weekly[day - timedelta(days=day.weekday())] = close
    weeks = sorted(weekly)[-53:]
    if len(weeks) < 53 or any((b-a).days != 7 for a, b in zip(weeks, weeks[1:])):
        raise ValueError("Need 53 consecutive completed weekly closes")
    prices = [weekly[week] for week in weeks]
    scores, details = {}, {}
    for lookback in (26, 52):
        window = prices[-lookback-1:]
        growth = window[-1] / window[0] - 1
        path = sum(abs(b-a) for a, b in zip(window, window[1:]))
        efficiency = abs(window[-1]-window[0]) / path if path else 0.0
        scores[lookback] = max(0.0, -growth) * efficiency
        details[f"return_{lookback}w_pct"] = growth * 100
        details[f"efficiency_{lookback}w"] = efficiency
    returns = [b / a - 1 for a, b in zip(prices[-14:], prices[-13:])]
    vol = statistics.pstdev(returns) * math.sqrt(52)
    closes = [close for _, close in ordered]
    ema50, ema200 = _ema(closes, 50), _ema(closes, 200)
    price = closes[-1]
    score = (0.5*scores[26]+0.5*scores[52]) / max(vol, 0.10)
    return {"score": score,
            "price": price, "price_date": session_date, "ema50": ema50, "ema200": ema200,
            "above_ema50": price > ema50, "above_ema200": price > ema200,
            "below_ema200": price < ema200,
            "volatility_13w": vol, "volatility_observations": len(returns),
            "eligible": score > 0 and price >= 20 and price < ema200, "data_qualified": True, **details}


def select_candidates(rows: list[dict], limit: int = MAX_POSITIONS) -> list[dict]:
    selected, counts = [], Counter()
    for row in sorted(rows, key=lambda row: (-float(row.get("score") or 0), row["symbol"])):
        if not row.get("eligible") or not row.get("sector_known") or float(row.get("score") or 0) <= 0:
            continue
        if counts[row["sector"]] >= MAX_PER_SECTOR:
            continue
        selected.append(row)
        counts[row["sector"]] += 1
        if len(selected) >= limit:
            break
    return selected


def build_report(symbols: list[str], histories: dict, cutoff: date, session_date: str,
                 sector_lookup=None) -> dict:
    SECTOR_UNCLASSIFIED = "Unclassified"
    # Universe size tracks the real current constituent count, not a fixed
    # literal — Nifty Total Market drifts a little around its nominal 750.
    if not symbols or len(symbols) != len(set(symbols)):
        raise ValueError("Cash v2 requires a unique, non-empty stock universe")
    session = date.fromisoformat(session_date)
    if not 0 <= (cutoff-session).days <= 4:
        raise ValueError("Completed weekly closing session is unavailable")
    lookup = sector_lookup or cash_sector
    rows, fresh_count = [], 0
    for symbol in symbols:
        history = histories.get(symbol, [])
        valid_days = [str(day)[:10] for day, value in history
                      if str(day)[:10] <= cutoff.isoformat() and positive_price(value)]
        fresh_count += bool(valid_days and max(valid_days) == session_date)
        sector = lookup(symbol) or SECTOR_UNCLASSIFIED
        row = {"symbol": symbol, "sector": sector, "sector_known": sector != SECTOR_UNCLASSIFIED,
               "eligible": False, "data_qualified": False, "score": None}
        try:
            row.update(score_history_v2(history, cutoff, session_date))
            row["reason"] = ("Sector not verified; new entry blocked" if not row["sector_known"] else
                             "Price below ₹20" if row["price"] < 20 else
                             "At or below daily EMA-200" if not row["above_ema200"] else
                             "Nonpositive momentum score" if row["score"] <= 0 else "Eligible")
        except (ValueError, TypeError, OverflowError, IndexError) as exc:
            row["reason"] = str(exc)
        rows.append(row)
    rows.sort(key=lambda row: (not row["data_qualified"], -float(row.get("score") or 0), row["symbol"]))
    for rank, row in enumerate(rows, 1):
        row["rank"] = rank if row["data_qualified"] else None
    selected = select_candidates(rows)
    selected_rank = {row["symbol"]: rank for rank, row in enumerate(selected, 1)}
    for row in rows:
        row["selected_rank"] = selected_rank.get(row["symbol"])
        if row.get("eligible") and row["sector_known"] and row["symbol"] not in selected_rank:
            row["reason"] = "Outside sector-capped top 10"
    qualified = [row for row in rows if row["data_qualified"]]
    above = sum(row["above_ema50"] for row in qualified)
    coverage = fresh_count / len(symbols) * 100
    percent = above / len(qualified) * 100 if qualified else None
    ready = (coverage >= MIN_FRESH_COVERAGE_PCT
             and len(qualified)/len(symbols)*100 >= MIN_FRESH_COVERAGE_PCT)
    return {"date": cutoff.isoformat(), "session_date": session_date, "version": VERSION,
            "stocks": rows, "selected_symbols": list(selected_rank),
            "breadth": {"above_count": above, "qualified_count": len(qualified), "percent": percent,
                        "gate_good": ready and percent is not None and percent >= 50.0,
                        "fresh_coverage_pct": coverage, "qualified_history_coverage_pct": len(qualified)/len(symbols)*100,
                        "ranking_ready": ready},
            "known_sector_count": sum(row["sector_known"] for row in rows), "universe_count": len(rows),
            "sector_source": SECTOR_SOURCE, "sector_as_of": SECTOR_AS_OF}


def capital_summary_v2(portfolio: dict) -> dict:
    cash = float(portfolio.get("cash", INITIAL_CAPITAL))
    market_value = 0.0
    for holding in portfolio.get("holdings", {}).values():
        if holding.get("entry_price"):
            mark = positive_price(holding.get("last_price")) or holding["entry_price"]
            market_value += holding["quantity"] * mark
    equity = cash + market_value
    realized = sum(float(row.get("net_pnl") or 0) for row in portfolio.get("closed_trades", []))
    return {"capital": INITIAL_CAPITAL, "cash": cash, "market_value": market_value, "equity": equity,
            "realized": realized, "return_pct": (equity/INITIAL_CAPITAL-1)*100}


def review_portfolio(portfolio: dict, report: dict, *, now: datetime) -> dict:
    """Create current-time intentions from a completed week, never backdated fills."""
    result = copy.deepcopy(portfolio)
    result.setdefault("cash", INITIAL_CAPITAL)
    holdings = result.setdefault("holdings", {})
    if report["date"] in result.setdefault("processed_weeks", []):
        return result
    age = (now.astimezone(IST).date()-date.fromisoformat(report["date"])).days
    if not 1 <= age <= 10 or not report["breadth"]["ranking_ready"]:
        return result
    rows = {row["symbol"]: row for row in report["stocks"]}
    selected = set(report["selected_symbols"])
    gate = report["breadth"]["gate_good"]
    events = []
    # Freeze sizing with signal-week closes. Later fills cannot use later equity
    # to enlarge this week's instructions or silently change portfolio risk.
    signal_equity = float(result["cash"])
    sizing_ready = True
    for symbol, holding in holdings.items():
        if holding.get("entry_price"):
            stock_row = rows.get(symbol, {})
            weekly_mark = positive_price(stock_row.get("price"))
            if not stock_row.get("data_qualified") or stock_row.get("price_date") != report["session_date"] or weekly_mark is None:
                sizing_ready = False
            else:
                signal_equity += holding["quantity"]*weekly_mark
    entry_budget = max(signal_equity, 0.0)/MAX_POSITIONS if sizing_ready else None
    for symbol, holding in list(holdings.items()):
        row = rows.get(symbol, {})
        if not holding.get("entry_price") and (symbol not in selected or not gate or not sizing_ready):
            events.append({"symbol": symbol, "action": "CANCEL", "reason": "Pending entry no longer permitted"})
            del holdings[symbol]
        elif holding.get("entry_price") and row.get("data_qualified") and row.get("sector_known") and symbol not in selected:
            holding.setdefault("exit_signal_at", now.isoformat())
            holding["exit_reason"] = "Outside weekly sector-capped top 10"
            holding["status"] = "Pending exit quote"
            events.append({"symbol": symbol, "action": "EXIT", "reason": holding["exit_reason"]})
    if gate and sizing_ready:
        for symbol in report["selected_symbols"]:
            if symbol in holdings:
                continue
            row = rows[symbol]
            holdings[symbol] = {"entry_signal_at": now.isoformat(), "entry_report": report["date"],
                "entry_price": None, "entry_at": None, "sector": row["sector"], "entry_rank": row["selected_rank"],
                "entry_score": row["score"], "status": "Pending entry quote",
                "allocation_budget": entry_budget, "sizing_equity": signal_equity,
                "sizing_date": report["session_date"],
                "entry_reason": "Weekly volatility-adjusted top 10; above EMA-200; breadth at least 50%; sector cap passed"}
            events.append({"symbol": symbol, "action": "ADD", "reason": holdings[symbol]["entry_reason"]})
    result["processed_weeks"].append(report["date"])
    result['last_rebalance_at']=now.isoformat()
    result.setdefault("reviews", []).append({"report_date": report["date"], "reviewed_at": now.isoformat(),
        "breadth": report["breadth"], "sizing_equity": signal_equity if sizing_ready else None,
        "sizing_ready": sizing_ready, "sizing_basis": "Completed review-session prices" if sizing_ready else
        "New entries withheld: completed review-session mark missing for an existing position",
        "entry_budget": entry_budget, "actions": events})
    return result


def mark_prices_v2(portfolio: dict, quotes: dict, *, now: datetime) -> dict:
    holdings = portfolio.setdefault("holdings", {})
    portfolio.setdefault("cash", INITIAL_CAPITAL)
    fresh_symbols = set()
    def usable(symbol, signal):
        quote = quotes.get(symbol, {})
        from app.services.paper_execution import price as current_price
        node={**quote,'ltp':quote.get('price'),'quoted_at':quote.get('at'),'symbol':symbol}
        price=current_price(node,now)
        observed,signaled=timestamp(node.get('quoted_at')),timestamp(signal)
        holding = holdings.get(symbol, {})
        holding["quote_checked_at"] = now.isoformat()
        if not price or not observed:
            holding["quote_status"] = node.get("_paper_price_issue") or "Missing timestamped quote"
            return None
        if not signaled or not signaled <= observed <= now:
            holding["quote_status"] = "Quote before signal or after current time"
            return None
        if now-observed > timedelta(seconds=15):
            holding["quote_status"] = "Stale quote; over 15 seconds old"
            return None
        market_at = observed.astimezone(IST)
        minute = market_at.hour*60+market_at.minute
        if market_at.weekday() >= 5 or not 555 <= minute <= 930:
            holding["quote_status"] = "Quote outside weekday cash trading session"
            return None
        previous = timestamp(holdings.get(symbol, {}).get("last_price_at"))
        if previous and observed < previous:
            holding["quote_status"] = "Quote older than the last observed mark"
            return None
        holding["quote_status"] = "Fresh"
        fresh_symbols.add(symbol)
        return price, observed
    # Mark fresh observed prices; sizing remains frozen at weekly review.
    for symbol, holding in holdings.items():
        quote = usable(symbol, holding.get("entry_signal_at"))
        if quote:
            price, observed = quote
            previous = timestamp(holding.get("last_price_at"))
            if previous is None or observed >= previous:
                holding.update(last_price=price, last_price_at=observed.isoformat())
                previous_close = positive_price(quotes.get(symbol, {}).get("previous_close"))
                if previous_close:
                    holding.update(previous_close=previous_close, daily_change_pct=(price / previous_close - 1) * 100)
    for symbol, holding in list(holdings.items()):
        if not holding.get("exit_signal_at") or not holding.get("entry_price"):
            continue
        quote = usable(symbol, holding["exit_signal_at"])
        if not quote:
            continue
        price, observed = quote
        proceeds = holding["quantity"] * price
        fee = proceeds * FEE_RATE
        gross = proceeds - holding["quantity"]*holding["entry_price"]
        net = gross - float(holding.get("entry_fee") or 0) - fee
        portfolio["cash"] += proceeds-fee
        portfolio.setdefault("closed_trades", []).append({"symbol": symbol, **holding,
            "exit_price": price, "exit_at": now.isoformat(), "exit_observed_at":observed.isoformat(), "exit_quote":dict(quotes.get(symbol,{})), "exit_fee": fee,
            "gross_pnl": gross, "net_pnl": net,
            "return_pct": net/(holding["quantity"]*holding["entry_price"]+float(holding.get("entry_fee") or 0))*100,
            "return_basis": "Net P&L divided by entry notional plus entry model cost",
            "status": "Closed", "exit_price_basis": "Model: first fresh observed quote after exit signal"})
        del holdings[symbol]
    filled = [holding for holding in holdings.values() if holding.get("entry_price")]
    sectors = Counter(holding.get("sector") for holding in filled)
    for symbol, holding in sorted(holdings.items(), key=lambda item: (item[1].get("entry_rank", 999), item[0])):
        if holding.get("entry_price") or len(filled) >= MAX_POSITIONS:
            continue
        if sectors[holding["sector"]] >= MAX_PER_SECTOR:
            continue
        quote = usable(symbol, holding.get("entry_signal_at"))
        if not quote:
            continue
        price, observed = quote
        budget = float(holding.get("allocation_budget") or 0)
        quantity = math.floor(min(budget, max(portfolio["cash"], 0))/(price*(1+FEE_RATE)))
        if quantity < 1:
            continue
        notional = quantity*price
        fee = notional*FEE_RATE
        portfolio["cash"] -= notional+fee
        holding.update(entry_price=price, entry_at=now.isoformat(), entry_observed_at=observed.isoformat(), entry_quote=dict(quotes.get(symbol,{})), quantity=quantity,
            allocation_budget=budget, entry_fee=fee, status="Open",
            price_basis="Model: first fresh observed quote after entry signal")
        filled.append(holding)
        sectors[holding["sector"]] += 1
    return {"fresh_quote_count": len(fresh_symbols)}


def load_v2_state(root: Path = V2_ROOT) -> dict:
    return load_state(root)


@paper_cycle('cashv2')
def run_cash_v2_cycle(*, now: datetime | None = None, source_root: Path = ROOT,
                      root: Path = V2_ROOT, quote_fetcher=None) -> dict:
    """Collector-only: reuse completed cash history cache, then refresh forward marks."""
    from app.services.pnf_cash_auto import latest_completed_friday
    from app.services.pnf_cash_performance import fetch_quotes
    now = now or datetime.now(IST)
    if now.tzinfo is None:
        raise ValueError("Timezone-aware clock required")
    change_state(lambda current: current.update(last_scanner_check_at=now.isoformat()), root)
    state = load_state(root)
    if not state.get("activated_at"):
        def initialize(state):
            if state.get("activated_at"):
                return
            state.update(version=VERSION, activated_at=now.isoformat(), enabled=state.get("enabled", True),
                portfolio={"cash": INITIAL_CAPITAL, "holdings": {}, "closed_trades": [], "processed_weeks": [], "reviews": []},
                status={"state": "waiting", "message": "Waiting for completed weekly history"})
        change_state(initialize, root)
    state = load_state(root)
    if not state.get("enabled", True):
        return state
    cutoff = latest_completed_friday(now)
    cache = source_root / f"market-history-{cutoff.isoformat()}.json"
    if state.get("report", {}).get("date") != cutoff.isoformat() or not state.get("report", {}).get("breadth", {}).get("ranking_ready"):
        if not cache.exists():
            change_state(lambda current: current.update(status={"state": "waiting", "message": "Waiting for completed weekly history cache"}), root)
        else:
            try:
                source = load_state(source_root)
                symbols = source.get("auto_config", {}).get("symbols", [])
                payload = json.loads(cache.read_text())
                if payload.get("universe") != sorted(symbols):
                    raise ValueError("Universe differs from weekly history cache")
                market = payload["snapshot"]
                histories = {symbol: row.get("daily_closes", []) for symbol, row in market["rows"].items()}
                report = build_report(symbols, histories, cutoff, market["session_date"])
                def publish(current):
                    if not current.get("enabled", True):
                        return
                    current["report"] = report
                    current["portfolio"] = review_portfolio(current["portfolio"], report, now=now)
                    current["status"] = {"state": "ready" if report["breadth"]["ranking_ready"] else "data_unavailable",
                        "updated_at": now.isoformat(), "message": "Completed weekly review saved"}
                change_state(publish, root)
            except Exception as exc:
                change_state(lambda current: current.update(status={"state": "error", "message": f"Weekly data unavailable ({type(exc).__name__}); holdings preserved"}), root)
    state = load_state(root)
    report = state.get("report") or {}
    if report.get("date") == cutoff.isoformat() and report["date"] not in state.get("portfolio", {}).get("processed_weeks", []):
        def apply_review(current):
            if current.get("enabled", True):
                current["portfolio"] = review_portfolio(current["portfolio"], current["report"], now=now)
                applied = report["date"] in current["portfolio"].get("processed_weeks", [])
                current["status"] = {"state": "ready" if applied else "waiting", "updated_at": now.isoformat(),
                                     "message": "Weekly review applied" if applied else "Waiting for actionable completed-week data"}
        state = change_state(apply_review, root)
    from app.services.market_hours import is_market_hours
    if not is_market_hours(now):
        return state
    previous = timestamp(state.get("prices_checked_at"))
    if previous and now-previous < timedelta(minutes=5):
        return state
    symbols = sorted(state.get("portfolio", {}).get("holdings", {}))
    if symbols:
        try:
            quotes = (quote_fetcher or fetch_quotes)(symbols, now=now)
            if quote_fetcher is None:now=datetime.now(IST)
            def update(current):
                if not current.get("enabled", True):
                    return
                health = mark_prices_v2(current["portfolio"], quotes, now=now)
                current.update(prices_checked_at=now.isoformat(),
                    price_error=None if health["fresh_quote_count"] else "No usable fresh cash-session quotes; prior marks preserved")
            return change_state(update, root)
        except Exception:
            return change_state(lambda current: current.update(prices_checked_at=now.isoformat(), price_error="Quote request unavailable; prior marks preserved"), root)
    return state
