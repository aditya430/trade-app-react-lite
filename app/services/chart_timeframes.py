"""Timeframe resampling, pivot levels and swing/trendline geometry for dashboard charts.

Candles are dicts with ``time`` (ISO string), ``open``, ``high``, ``low``,
``close`` and ``volume``. Everything here is pure so it can be unit tested
without Upstox.
"""
from __future__ import annotations

from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

_IST = ZoneInfo("Asia/Kolkata")

# tf -> (Upstox interval, days of history, resample bucket minutes or None)
TIMEFRAMES: dict[str, tuple[str, int, int | None]] = {
    # Intraday charts use 5-minute history (1-minute history is not retained).
    "5m": ("5minute", 12, None),
    "15m": ("5minute", 12, 15),
    "30m": ("30minute", 60, None),
    "1h": ("30minute", 60, 60),
    # Four-hour candles are built from the broker's 30-minute history so the
    # divergence scanner and chart use the same timeframe as its snapshots.
    "4h": ("30minute", 180, 240),
    "1D": ("day", 540, None),
    "1W": ("week", 3650, None),
    "1M": ("month", 3650, None),
}
# Pivots use the previous completed higher period.
PIVOT_PERIOD = {"5m": "day", "15m": "day", "30m": "day", "1h": "day", "4h": "day", "1D": "week", "1W": "month", "1M": "year"}
SESSION_START_MINUTES = 9 * 60 + 15


def candles_from_payload(rows: list) -> list[dict[str, Any]]:
    """Upstox rows -> sorted candle dicts; responses may arrive newest-first."""
    candles = []
    for row in rows or []:
        if not isinstance(row, (list, tuple)) or len(row) < 5:
            continue
        stamp = row[0]
        if isinstance(stamp, (int, float)) or str(stamp).isdigit():
            # Live minute timestamps may be seconds or milliseconds. Convert
            # once at the chart boundary; stored bars and rules stay unchanged.
            value = float(stamp)
            stamp = datetime.fromtimestamp(value / 1000 if value > 1e11 else value, _IST).isoformat()
        candles.append({"time": str(stamp), "open": float(row[1]), "high": float(row[2]), "low": float(row[3]),
                        "close": float(row[4]), "volume": float(row[5]) if len(row) > 5 and row[5] is not None else 0.0})
    return sorted({c["time"]: c for c in candles}.values(), key=lambda c: c["time"])


def resample(candles: list[dict[str, Any]], minutes: int) -> list[dict[str, Any]]:
    """Group intraday candles into ``minutes`` buckets anchored at the 09:15 session open."""
    buckets: dict[tuple, dict[str, Any]] = {}
    for candle in candles:
        stamp = datetime.fromisoformat(candle["time"])
        offset = stamp.hour * 60 + stamp.minute - SESSION_START_MINUTES
        slot = offset // minutes
        key = (stamp.date(), slot)
        start_minutes = SESSION_START_MINUTES + slot * minutes
        bucket = buckets.get(key)
        if bucket is None:
            start = stamp.replace(hour=start_minutes // 60, minute=start_minutes % 60, second=0, microsecond=0)
            buckets[key] = {**candle, "time": start.isoformat()}
        else:
            bucket.update(high=max(bucket["high"], candle["high"]), low=min(bucket["low"], candle["low"]),
                          close=candle["close"], volume=bucket["volume"] + candle["volume"])
    return [buckets[key] for key in sorted(buckets)]


def merge_session_bar(candles: list[dict[str, Any]], intraday: list[dict[str, Any]], tf: str) -> list[dict[str, Any]]:
    """Fold today's intraday bars into a 1D/1W/1M series before Upstox publishes the day candle.

    ``intraday`` holds only the current session. 1D gains a new bar. For 1W/1M
    the forming period's high/low/close are extended; that is idempotent if the
    broker's period bar already includes today, so volume is left untouched.
    """
    if not intraday:
        return candles
    first = datetime.fromisoformat(intraday[0]["time"])
    session = {"time": first.replace(hour=0, minute=0, second=0, microsecond=0).isoformat(),
               "open": intraday[0]["open"], "high": max(c["high"] for c in intraday),
               "low": min(c["low"] for c in intraday), "close": intraday[-1]["close"],
               "volume": sum(c["volume"] for c in intraday)}
    last = candles[-1] if candles else None
    last_time = datetime.fromisoformat(last["time"]) if last else None
    if tf == "1D":
        return candles if last_time and last_time.date() >= first.date() else candles + [session]
    period = {"1W": "week", "1M": "month"}[tf]
    if last_time and _period_key(last_time, period) == _period_key(first, period):
        merged = {**last, "high": max(last["high"], session["high"]), "low": min(last["low"], session["low"]),
                  "close": session["close"]}
        return candles[:-1] + [merged]
    return candles + [session]


def _period_key(stamp: datetime, period: str) -> tuple:
    if period == "day":
        return (stamp.date(),)
    if period == "week":
        iso = stamp.isocalendar()
        return (iso[0], iso[1])
    if period == "month":
        return (stamp.year, stamp.month)
    return (stamp.year,)


def previous_period(candles: list[dict[str, Any]], period: str) -> dict[str, float] | None:
    """High/low/close of the last completed period before the latest candle's period."""
    if not candles:
        return None
    current = _period_key(datetime.fromisoformat(candles[-1]["time"]), period)
    grouped: dict[tuple, list[dict[str, Any]]] = {}
    for candle in candles:
        key = _period_key(datetime.fromisoformat(candle["time"]), period)
        if key != current:
            grouped.setdefault(key, []).append(candle)
    if not grouped:
        return None
    rows = grouped[max(grouped)]
    return {"high": max(c["high"] for c in rows), "low": min(c["low"] for c in rows), "close": rows[-1]["close"]}


def floor_pivots(prev: dict[str, float]) -> dict[str, float]:
    h, l, c = prev["high"], prev["low"], prev["close"]
    p = (h + l + c) / 3
    return {"R3": h + 2 * (p - l), "R2": p + (h - l), "R1": 2 * p - l, "P": p,
            "S1": 2 * p - h, "S2": p - (h - l), "S3": l - 2 * (h - p)}


def camarilla_pivots(prev: dict[str, float]) -> dict[str, float]:
    h, l, c = prev["high"], prev["low"], prev["close"]
    r = h - l
    return {"R4": c + r * 1.1 / 2, "R3": c + r * 1.1 / 4, "R2": c + r * 1.1 / 6, "R1": c + r * 1.1 / 12,
            "S1": c - r * 1.1 / 12, "S2": c - r * 1.1 / 6, "S3": c - r * 1.1 / 4, "S4": c - r * 1.1 / 2}


def fibonacci_pivots(prev: dict[str, float]) -> dict[str, float]:
    h, l, c = prev["high"], prev["low"], prev["close"]
    p, r = (h + l + c) / 3, h - l
    return {"R3": p + r, "R2": p + .618 * r, "R1": p + .382 * r, "P": p,
            "S1": p - .382 * r, "S2": p - .618 * r, "S3": p - r}


def swing_points(candles: list[dict[str, Any]], left: int = 5, right: int = 5) -> list[dict[str, Any]]:
    """Bars whose high (low) is the strict extreme of ``left`` bars before and ``right`` after."""
    swings = []
    for i in range(left, len(candles) - right):
        window = candles[i - left:i + right + 1]
        high, low = candles[i]["high"], candles[i]["low"]
        others = window[:left] + window[left + 1:]
        if all(high > c["high"] for c in others):
            swings.append({"index": i, "time": candles[i]["time"], "price": high, "kind": "high"})
        if all(low < c["low"] for c in others):
            swings.append({"index": i, "time": candles[i]["time"], "price": low, "kind": "low"})
    return swings


def _trendline(a: dict[str, Any], b: dict[str, Any], candles: list[dict[str, Any]], kind: str, label: str,
               touches: int = 2, violations: int = 0, primary: bool = False) -> dict[str, Any]:
    """Build the frontend-neutral representation of a pivot trendline."""
    distance = max(b["index"] - a["index"], 1)
    slope = (b["price"] - a["price"]) / distance
    last = len(candles) - 1
    return {
        "kind": kind,
        "label": label,
        "slope_per_bar": slope,
        "touches": touches,
        "violations": violations,
        "primary": primary,
        "start": {"time": a["time"], "price": a["price"]},
        "end": {"time": candles[last]["time"], "price": b["price"] + slope * (last - b["index"])},
    }


def auto_trendlines(candles: list[dict[str, Any]], swings: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return a small set of useful support/resistance rays from confirmed pivots.

    The old implementation only joined the last two pivots.  That made a single
    late wick replace the broader trend and also meant there was very little to
    inspect when the chart was panned.  We now rank pairs from the recent pivot
    history by pivot touches and distance, retain up to three distinct rays per
    side, and always append the last-two-pivot line as the primary/current ray.
    A line is allowed to have a few candle violations (markets do not respect a
    mathematically exact line), but severe violations are not promoted.
    """
    if not candles:
        return []
    last = len(candles) - 1
    result: list[dict[str, Any]] = []
    for kind, label in (("high", "Resistance"), ("low", "Support")):
        points = [s for s in swings if s.get("kind") == kind]
        if len(points) < 2:
            continue
        points = sorted(points, key=lambda point: point["index"])
        recent = points[-8:]
        prices = [float(point["price"]) for point in recent if point.get("price") is not None]
        if not prices:
            continue
        # A percentage floor keeps the tolerance useful for both low-priced and
        # high-priced instruments without letting one tick create a new line.
        tolerance = max(sum(prices) / len(prices) * 0.0025, 0.01)
        candidates: list[tuple[float, dict[str, Any]]] = []
        for first_index, a in enumerate(recent[:-1]):
            for b in recent[first_index + 1:]:
                distance = b["index"] - a["index"]
                if distance < max(3, len(candles) // 40):
                    continue
                slope = (b["price"] - a["price"]) / distance
                project = lambda index: a["price"] + slope * (index - a["index"])
                pivot_touches = sum(abs(point["price"] - project(point["index"])) <= tolerance for point in points)
                # Count only violations between the anchors.  A ray can be
                # crossed after the last anchor and still be useful context.
                violations = 0
                for index in range(a["index"], b["index"] + 1):
                    candle = candles[index]
                    level = project(index)
                    if kind == "low" and candle["low"] < level - tolerance:
                        violations += 1
                    if kind == "high" and candle["high"] > level + tolerance:
                        violations += 1
                if violations > max(2, distance // 5):
                    continue
                score = pivot_touches * 5 + min(distance / max(len(candles), 1), 1) * 3 - violations * 0.75
                candidates.append((score, _trendline(a, b, candles, kind, label, pivot_touches, violations)))

        # Do not draw three nearly-identical rays.  Prefer the better touched,
        # longer line and keep the actual last-two-pivot ray visible as the
        # primary line at the end of this kind's group.
        candidates.sort(key=lambda item: (item[0], item[1]["touches"], item[1]["end"]["price"]), reverse=True)
        chosen: list[dict[str, Any]] = []
        for _, line in candidates:
            if any(abs(line["slope_per_bar"] - other["slope_per_bar"]) <= max(tolerance / max(len(candles), 1), 0.00001)
                   and abs(line["end"]["price"] - other["end"]["price"]) <= tolerance for other in chosen):
                continue
            chosen.append(line)
            if len(chosen) >= 2:
                break

        primary_a, primary_b = points[-2:]
        primary = _trendline(primary_a, primary_b, candles, kind, label, primary=True)
        chosen = [line for line in chosen if not (
            line["start"]["time"] == primary["start"]["time"] and line["end"]["price"] == primary["end"]["price"]
        )]
        # The current line is last for backwards compatibility with consumers
        # that collapse the response to one line per kind.
        result.extend(chosen)
        result.append(primary)
    return result


def chart_overlays(candles: list[dict[str, Any]], tf: str, basis: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """``basis`` optionally supplies native higher-period bars (e.g. months for 1W), whose
    boundaries are exact; weekly bars can straddle a month end."""
    prev = previous_period(basis or candles, PIVOT_PERIOD.get(tf, "week"))
    round_levels = lambda levels: {k: round(v, 2) for k, v in levels.items()}
    pivots = ({"floor": round_levels(floor_pivots(prev)), "camarilla": round_levels(camarilla_pivots(prev)),
               "fibonacci": round_levels(fibonacci_pivots(prev)), "basis": {**prev, "period": PIVOT_PERIOD.get(tf)}}
              if prev else {})
    # A 3-bar confirmation on either side gives the chart more usable pivots
    # while still avoiding unconfirmed/current-bar turning points.
    swings = swing_points(candles, left=3, right=3)
    return {"pivots": pivots, "swings": swings, "auto_trendlines": auto_trendlines(candles, swings)}
