"""Five-minute NIFTY 9/21 EMA option-buying research model.

All decisions use completed index candles. Option prices are separate inputs:
index points must never be treated as option P&L. This module sends no orders.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime, time
from typing import Any, Mapping, Sequence
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")
VERSION = "nifty_ema_otm_v3"


@dataclass(frozen=True)
class Settings:
    ema21_close_exit: bool = True
    ema21_trail_after_1r: bool = True   # after 1R: no 3-bar trail; exit on a close beyond EMA 21 with a reversal candle
    rejection_wick_fraction: float = 0.50
    opening_range_bars: int = 3       # 09:15, 09:20, 09:25
    breakout_lookback: int = 12
    strong_body_fraction: float = 0.50
    close_location_fraction: float = 0.70
    max_index_stop_pct: float = 0.45
    max_entry_drift_pct: float = 0.15
    # A pullback candle within this % of EMA 9 counts as touching it (0.02% ≈ 5 NIFTY points).
    ema_touch_tolerance_pct: float = 0.02
    max_quote_age_seconds: int = 90
    max_signal_age_seconds: int = 90
    max_option_spread_pct: float = 0.08
    option_hard_stop_fraction: float = 0.35
    max_trades_per_day: int = 2
    max_open_positions: int = 1
    min_expiry_days: int = 2
    cost_per_lot_roundtrip: float = 150.0
    entry_start: time = time(9, 30)
    entry_end: time = time(14, 45)
    flat_time: time = time(15, 20)


def _finite(value: Any) -> float | None:
    try:
        number = float(value)
        return number if math.isfinite(number) else None
    except (TypeError, ValueError):
        return None


def _stamp(value: Any) -> datetime:
    stamp = value if isinstance(value, datetime) else datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    return stamp.replace(tzinfo=IST) if stamp.tzinfo is None else stamp.astimezone(IST)


def completed_candles(rows: Sequence[Mapping[str, Any]], now: datetime) -> list[dict[str, Any]]:
    """Reject future and still-forming bars; normalize Upstox/chart candles."""
    current = _stamp(now)
    from datetime import timedelta
    result = []
    for row in rows:
        try:
            stamp = _stamp(row.get("time") or row.get("timestamp"))
            prices = {key: _finite(row.get(key)) for key in ("open", "high", "low", "close")}
            if any(value is None or value <= 0 for value in prices.values()):
                continue
            if prices["low"] > min(prices["open"], prices["close"]) or prices["high"] < max(prices["open"], prices["close"]):
                continue
            if (stamp.weekday() >= 5 or not time(9, 15) <= stamp.time() < time(15, 30)
                    or stamp.minute % 5 or stamp.second or stamp.microsecond):
                continue
            if stamp + timedelta(minutes=5) > current:
                continue
            result.append({"time": stamp.isoformat(), **prices, "volume": _finite(row.get("volume")) or 0.0})
        except (ValueError, TypeError):
            continue
    return sorted({row["time"]: row for row in result}.values(), key=lambda row: row["time"])


def ema(values: Sequence[float], period: int) -> list[float | None]:
    if period < 1:
        raise ValueError("EMA period must be positive")
    result: list[float | None] = [None] * len(values)
    if len(values) < period:
        return result
    current = sum(values[:period]) / period
    result[period - 1] = current
    alpha = 2.0 / (period + 1)
    for index in range(period, len(values)):
        current = alpha * values[index] + (1 - alpha) * current
        result[index] = current
    return result


def _strong(bar: Mapping[str, float], side: str, settings: Settings) -> bool:
    spread = bar["high"] - bar["low"]
    if spread <= 0:
        return False
    body = (bar["close"] - bar["open"]) * (1 if side == "CE" else -1)
    location = (bar["close"] - bar["low"]) / spread if side == "CE" else (bar["high"] - bar["close"]) / spread
    return body / spread >= settings.strong_body_fraction and location >= settings.close_location_fraction


def evaluate_signal(rows: Sequence[Mapping[str, Any]], now: datetime, settings: Settings = Settings()) -> dict[str, Any]:
    """Return a transparent candidate or exact reasons why no entry qualifies."""
    bars = completed_candles(rows, now)
    current_time = _stamp(now)
    result: dict[str, Any] = {"version": VERSION, "status": "blocked", "reasons": [], "bar_time": bars[-1]["time"] if bars else None}
    if not settings.entry_start <= current_time.time() < settings.entry_end:
        result["reasons"].append("Outside entry window 09:30–14:45 IST")
    if len(bars) < 35:
        result["reasons"].append("Need at least 35 completed five-minute NIFTY candles")
        return result
    bar = bars[-1]
    prior = bars[-2]
    stamp = _stamp(bar["time"])
    from datetime import timedelta
    signal_age = (current_time - (stamp + timedelta(minutes=5))).total_seconds()
    if stamp.date() != current_time.date() or signal_age > settings.max_signal_age_seconds:
        result["reasons"].append("Latest completed index candle is stale")
        return result
    if (stamp - _stamp(prior["time"])).total_seconds() != 300:
        result["reasons"].append("Previous five-minute candle is missing; breakout confirmation unavailable")
        return result
    today = [row for row in bars if _stamp(row["time"]).date() == stamp.date()]
    opening = [row for row in today if time(9, 15) <= _stamp(row["time"]).time() < time(9, 30)]
    if len(opening) != settings.opening_range_bars:
        result["reasons"].append("Opening range is incomplete")
        return result
    closes = [row["close"] for row in bars]
    fast, slow = ema(closes, 9), ema(closes, 21)
    e9, e21 = fast[-1], slow[-1]
    result.update(index_close=bar["close"], ema9=e9, ema21=e21,
                  alignment="bullish" if e9 > e21 else "bearish" if e9 < e21 else "neutral",
                  source="NSE_INDEX|Nifty 50", timeframe="5m", price_source="close",
                  ema_initialization="SMA seed followed by alpha=2/(period+1)",
                  checks={},
                  opening_high=max(row["high"] for row in opening), opening_low=min(row["low"] for row in opening))
    if result["reasons"]:
        return result
    matches: list[tuple[str, str, float]] = []
    for side in ("CE", "PE"):
        direction = 1 if side == "CE" else -1
        aligned = direction * (e9 - e21) > 0
        price_pass = direction * (bar["close"] - e9) > 0
        result["checks"][side] = {"alignment_passed": aligned, "price_passed": price_pass,
            "reason": (f"{side} blocked: EMA 9 {'below' if side == 'CE' else 'above'} or equal to EMA 21" if not aligned
                       else f"{side} blocked: close on wrong side of EMA 9" if not price_pass else "EMA alignment and price passed")}
        if not (aligned and price_pass):
            continue
        if not _strong(bar, side, settings):
            continue
        boundary = result["opening_high"] if side == "CE" else result["opening_low"]
        if direction * (bar["close"] - boundary) > 0 and direction * (prior["close"] - boundary) <= 0:
            matches.append((side, "opening_range", boundary))
        recent = bars[-settings.breakout_lookback - 1:-1]
        swing = max(row["high"] for row in recent) if side == "CE" else min(row["low"] for row in recent)
        if direction * (bar["close"] - swing) > 0 and direction * (prior["close"] - swing) <= 0:
            matches.append((side, "recent_range", swing))
        prior_aligned = direction * (fast[-2] - slow[-2]) > 0
        tolerance = fast[-2] * settings.ema_touch_tolerance_pct / 100
        touched = prior["low"] - tolerance <= fast[-2] <= prior["high"] + tolerance
        rejected = direction * (prior["close"] - fast[-2]) > 0 and direction * (prior["close"] - prior["open"]) > 0
        rejection_level = prior["high"] if side == "CE" else prior["low"]
        confirmed = direction * (bar["close"] - rejection_level) > 0
        result["checks"][side]["pullback"] = {"rejection_time": prior["time"], "ema9": fast[-2],
            "high": prior["high"], "low": prior["low"], "close": prior["close"],
            "touch_tolerance_points": round(tolerance, 2),
            "alignment_passed": prior_aligned, "touch_passed": touched,
            "rejection_passed": rejected, "next_candle_confirmation_passed": confirmed}
        if prior_aligned and touched and rejected and confirmed:
            matches.append((side, "ema_pullback", rejection_level))
    if not matches:
        result["reasons"].extend(check["reason"] for check in result["checks"].values() if not check["alignment_passed"] or not check["price_passed"])
        result["reasons"].append("No strong 9/21 EMA opening-range, range-break, or next-candle pullback trigger")
        return result
    priority = {"opening_range": 0, "recent_range": 1, "ema_pullback": 2}
    side, setup, boundary = min(matches, key=lambda item: priority[item[1]])
    stop = min(row["low"] for row in bars[-6:]) if side == "CE" else max(row["high"] for row in bars[-6:])
    distance = abs(bar["close"] - stop)
    if distance <= 0 or distance / bar["close"] * 100 > settings.max_index_stop_pct:
        result["reasons"].append("Structural index stop is absent or exceeds 0.45%")
        return result
    result.update(status="candidate", side=side, setup=setup, trigger=boundary,
                  index_stop=stop, index_risk_points=round(distance, 2),
                  matches=[{"side": s, "setup": p, "level": level} for s, p, level in matches],
                  reasons=[])
    return result


def select_otm_contract(chain: Sequence[Mapping[str, Any]], side: str, spot: float,
                        today: datetime, settings: Settings = Settings()) -> dict[str, Any] | None:
    """Use the first listed OTM strike, current lot size, and real bid/ask."""
    from datetime import date, timedelta
    spot = _finite(spot)
    if side not in {"CE", "PE"} or spot is None or spot <= 0:
        return None
    day = _stamp(today).date()
    eligible = []
    for row in chain:
        option_type = str(row.get("option_type") or row.get("instrument_type") or "").upper()
        if option_type and option_type != side:
            continue
        strike = _finite(row.get("strike_price") or row.get("strike"))
        try:
            expiry = date.fromisoformat(str(row.get("expiry"))[:10])
        except (ValueError, TypeError):
            continue
        if strike is None or expiry < day + timedelta(days=settings.min_expiry_days):
            continue
        if (side == "CE" and strike <= spot) or (side == "PE" and strike >= spot):
            continue
        prefix = "call" if side == "CE" else "put"
        key = row.get(f"{prefix}_instrument_key") or row.get("instrument_key")
        if not key:
            continue
        eligible.append((expiry, abs(strike - spot), strike, row, key))
    if not eligible:
        return None
    expiry, _, strike, row, key = min(eligible, key=lambda item: item[:3])
    return {"instrument_key": key, "side": side, "strike": strike, "expiry": expiry.isoformat(),
            "lot_size": row.get("lot_size"), "spot": spot}


def validate_option_quote(quote: Mapping[str, Any], now: datetime,
                          settings: Settings = Settings()) -> tuple[float | None, str | None]:
    """Only a fresh ask is a paper-buy fill; LTP is not an executable price."""
    try:
        age = (_stamp(now) - _stamp(quote.get("quoted_at"))).total_seconds()
    except (ValueError, TypeError):
        return None, "Option quote timestamp missing"
    if age < 0 or age > min(15, settings.max_quote_age_seconds):
        return None, "Option quote is stale"
    bid, ask = _finite(quote.get("bid")), _finite(quote.get("ask"))
    if bid is None or ask is None or bid <= 0 or ask < bid:
        return None, "Valid option bid/ask unavailable"
    if (ask - bid) / ((ask + bid) / 2) > settings.max_option_spread_pct:
        return None, "Option bid/ask spread exceeds 8%"
    return ask, None


def advisory_probability(trades: Sequence[Mapping[str, Any]], setup: str, side: str) -> dict[str, Any]:
    """Shrunk Bayesian hit rate and net-R expectancy; never controls entries.

    Only closed, real paper trades with decision-time features are admissible.
    At least 200 globally and 30 in this cohort are required before showing a
    cohort estimate. This does not claim a validated predictive edge.
    """
    # Normalize numeric database values and discard malformed or duplicated
    # outcomes. An exit timestamp is required to know when a label existed.
    completed = []
    seen = set()
    for trade in trades:
        pnl, risk = _finite(trade.get("net_pnl")), _finite(trade.get("risk_rupees"))
        try:
            entered, exited = _stamp(trade.get("entry_time")), _stamp(trade.get("exit_time"))
        except (TypeError, ValueError):
            continue
        identity = trade.get("id") or (entered.isoformat(), exited.isoformat(), trade.get("setup"), trade.get("side"))
        if (trade.get("status") != "closed" or pnl is None or risk is None or risk <= 0
                or exited < entered or identity in seen):
            continue
        seen.add(identity)
        completed.append({**trade, "net_pnl": pnl, "risk_rupees": risk,
                          "_entry": entered, "_exit": exited})
    completed.sort(key=lambda trade: trade["_entry"])
    group = [t for t in completed if t.get("setup") == setup and t.get("side") == side]
    if len(completed) < 200 or len(group) < 30:
        return {"state": "collecting", "probability": None, "samples": len(group), "total_samples": len(completed)}
    split = int(len(completed) * 0.7)
    holdout = completed[split:]
    # Purge outcomes not yet known at the start of validation, including
    # overlapping trades. Their later exit cannot inform an earlier forecast.
    train = [trade for trade in completed[:split] if trade["_exit"] < holdout[0]["_entry"]]
    train_group = [t for t in train if t.get("setup") == setup and t.get("side") == side]
    test_group = [t for t in holdout if t.get("setup") == setup and t.get("side") == side]
    if len(train_group) < 20 or len(test_group) < 10:
        return {"state": "collecting", "probability": None, "samples": len(group), "total_samples": len(completed)}
    global_rate = sum(t["net_pnl"] > 0 for t in train) / len(train)
    train_rate = (sum(t["net_pnl"] > 0 for t in train_group) + 20 * global_rate) / (len(train_group) + 20)
    brier = sum((train_rate - int(t["net_pnl"] > 0)) ** 2 for t in test_group) / len(test_group)
    baseline_brier = sum((global_rate - int(t["net_pnl"] > 0)) ** 2 for t in test_group) / len(test_group)
    net_r = [float(t["net_pnl"]) / float(t["risk_rupees"]) for t in group]
    mean_r = sum(net_r) / len(net_r)
    holdout_mean_r = sum(t["net_pnl"] / t["risk_rupees"] for t in test_group) / len(test_group)
    if brier >= baseline_brier or holdout_mean_r <= 0:
        return {"state": "unvalidated", "probability": None, "samples": len(group),
                "total_samples": len(completed), "mean_net_r": round(mean_r, 4),
                "holdout_mean_net_r": round(holdout_mean_r, 4)}
    # Only after a chronological holdout passes do all completed trades inform
    # the next advisory score. It still cannot modify the deterministic gate.
    all_rate = sum(t["net_pnl"] > 0 for t in completed) / len(completed)
    probability = (sum(t["net_pnl"] > 0 for t in group) + 20 * all_rate) / (len(group) + 20)
    return {"state": "advisory", "probability": round(probability, 4),
            "mean_net_r": round(mean_r, 4), "samples": len(group), "total_samples": len(completed),
            "holdout_mean_net_r": round(holdout_mean_r, 4), "holdout_brier": round(brier, 4), "baseline_brier": round(baseline_brier, 4)}
