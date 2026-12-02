"""F&O RSI(11) divergence watchlist — four-hour, daily and weekly."""
from __future__ import annotations

from bisect import bisect_left, bisect_right
from datetime import datetime, timedelta
from math import isfinite
from typing import Any, Literal, Optional
from zoneinfo import ZoneInfo

from app.services.fetcher import _aggregate_candles
from app.services.fo_scanner import FO_SCANNER_EXCLUDE, filter_fo_stock_results
from app.services.fo_scanner_mtf import MTF_MIN_BARS, SWING_PIVOT_BARS, _find_local_pivots, _safe_float
from app.services.rsi import compute_wilder_rsi_series

DIVERGENCE_TYPE_REGULAR = "regular"
DIVERGENCE_TYPE_HIDDEN = "hidden"

DIVERGENCE_LABEL_REGULAR_BULLISH = "regular bullish rsi divergence"
DIVERGENCE_LABEL_HIDDEN_BULLISH = "hidden bullish rsi divergence"
DIVERGENCE_LABEL_REGULAR_BEARISH = "regular bearish rsi divergence"
DIVERGENCE_LABEL_HIDDEN_BEARISH = "hidden bearish rsi divergence"
DIVERGENCE_LABEL_NEUTRAL = "neutral"

# Backward-compatible aliases (regular divergence).
DIVERGENCE_LABEL_BULLISH = DIVERGENCE_LABEL_REGULAR_BULLISH
DIVERGENCE_LABEL_BEARISH = DIVERGENCE_LABEL_REGULAR_BEARISH

DIVERGENCE_MEANINGS: dict[str, str] = {
    DIVERGENCE_LABEL_REGULAR_BULLISH: (
        "Regular bullish — price lower low + RSI higher low at swing lows (oversold); potential reversal upward."
    ),
    DIVERGENCE_LABEL_HIDDEN_BULLISH: (
        "Hidden bullish — price higher low + RSI lower low at swing lows; uptrend continuation."
    ),
    DIVERGENCE_LABEL_REGULAR_BEARISH: (
        "Regular bearish — price higher high + RSI lower high at swing highs (overbought); potential downside reversal."
    ),
    DIVERGENCE_LABEL_HIDDEN_BEARISH: (
        "Hidden bearish — price lower high + RSI higher high at swing highs; downtrend continuation."
    ),
}

DIVERGENCE_PATTERN_SHORTHAND: dict[str, str] = {
    DIVERGENCE_LABEL_REGULAR_BULLISH: "LL + HL @ lows",
    DIVERGENCE_LABEL_HIDDEN_BULLISH: "HL + LL @ lows",
    DIVERGENCE_LABEL_REGULAR_BEARISH: "HH + LH @ highs",
    DIVERGENCE_LABEL_HIDDEN_BEARISH: "LH + HH @ highs",
}

_LEGACY_BULLISH_LABELS = {"bullish rsi divergence", DIVERGENCE_LABEL_BULLISH}
_LEGACY_BEARISH_LABELS = {"bearish rsi divergence", DIVERGENCE_LABEL_BEARISH}


def _infer_divergence_kind(row: dict[str, Any]) -> Optional[str]:
    label = str(row.get("divergence_label") or "").strip().lower()
    signal = str(row.get("signal") or "neutral").lower()
    if "bullish" in label or signal == "long":
        return "bullish"
    if "bearish" in label or signal == "short":
        return "bearish"
    return None


def _infer_divergence_type(row: dict[str, Any]) -> Optional[str]:
    explicit = str(row.get("divergence_type") or "").strip().lower()
    if explicit in {DIVERGENCE_TYPE_REGULAR, DIVERGENCE_TYPE_HIDDEN}:
        return explicit
    label = str(row.get("divergence_label") or "").strip().lower()
    if "hidden" in label:
        return DIVERGENCE_TYPE_HIDDEN
    if "regular" in label:
        return DIVERGENCE_TYPE_REGULAR
    if label in _LEGACY_BULLISH_LABELS or label in _LEGACY_BEARISH_LABELS:
        return DIVERGENCE_TYPE_REGULAR
    kind = _infer_divergence_kind(row)
    if kind:
        return DIVERGENCE_TYPE_REGULAR
    return None


def canonical_divergence_label(row: dict[str, Any]) -> str:
    """Map legacy/new row fields to a canonical divergence label key."""
    label = str(row.get("divergence_label") or "").strip().lower()
    if label in DIVERGENCE_MEANINGS:
        return label

    div_type = _infer_divergence_type(row) or DIVERGENCE_TYPE_REGULAR
    kind = _infer_divergence_kind(row)
    if kind == "bullish":
        return DIVERGENCE_LABEL_HIDDEN_BULLISH if div_type == DIVERGENCE_TYPE_HIDDEN else DIVERGENCE_LABEL_REGULAR_BULLISH
    if kind == "bearish":
        return DIVERGENCE_LABEL_HIDDEN_BEARISH if div_type == DIVERGENCE_TYPE_HIDDEN else DIVERGENCE_LABEL_REGULAR_BEARISH
    return label or DIVERGENCE_LABEL_NEUTRAL


def format_divergence_pattern_display(row: dict[str, Any]) -> str:
    """Human-readable pattern including Regular/Hidden and price/RSI structure."""
    div_type = str(row.get("divergence_type") or _infer_divergence_type(row) or "regular").title()
    kind = str(row.get("divergence_kind") or _infer_divergence_kind(row) or "").title()
    label = str(row.get("divergence_label") or canonical_divergence_label(row))
    shorthand = DIVERGENCE_PATTERN_SHORTHAND.get(label, "")
    if kind and div_type:
        return f"{div_type} {kind} ({shorthand})" if shorthand else f"{div_type} {kind}"
    return label.replace(" rsi divergence", "").title() or "RSI divergence"


def enrich_divergence_row(row: dict[str, Any]) -> dict[str, Any]:
    """Fill divergence type/kind/meaning/pattern for display (incl. cached legacy snapshots)."""
    enriched = dict(row)
    if not enriched.get("divergence_kind"):
        kind = _infer_divergence_kind(enriched)
        if kind:
            enriched["divergence_kind"] = kind

    if not enriched.get("divergence_type"):
        div_type = _infer_divergence_type(enriched)
        if div_type:
            enriched["divergence_type"] = div_type

    label = canonical_divergence_label(enriched)
    if label and label != DIVERGENCE_LABEL_NEUTRAL:
        enriched["divergence_label"] = label

    if not enriched.get("divergence_meaning"):
        enriched["divergence_meaning"] = DIVERGENCE_MEANINGS.get(str(enriched.get("divergence_label") or ""), "")

    enriched["divergence_pattern"] = format_divergence_pattern_display(enriched)
    # Keep the wire alias for older clients, but never present it as a win probability.
    enriched["divergence_strength"] = enriched.get("divergence_strength", enriched.get("conviction"))
    return enriched

# This desk intentionally uses RSI(11), matching its original Streamlit
# configuration. The UI exposes it as RSI-11; the legacy rsi_14 alias remains
# in payloads for older chart and Telegram consumers.
DIVERGENCE_RSI_LENGTH = 11

DIVERGENCE_MIN_BARS = 40
DIVERGENCE_MIN_BARS_DAILY = 40
DIVERGENCE_MIN_BARS_WEEKLY = 40
DIVERGENCE_MIN_PRICE_MOVE_PCT = 0.05
DIVERGENCE_MIN_RSI_MOVE = 0.5
DIVERGENCE_RSI_OVERBOUGHT = 70.0
DIVERGENCE_RSI_OVERSOLD = 30.0
DIVERGENCE_CHART_TAIL_BARS = 120

# Divergence is deliberately anchored to the latest two confirmed pivots of the
# same kind. Pairing an old pivot with the latest one can keep a stale signal
# alive for weeks and makes the chart look like a trendline rather than a
# current divergence setup.
DIVERGENCE_PAIR_LOOKBACK_BARS = 60
DIVERGENCE_PAIR_LOOKBACK_BY_TIMEFRAME = {
    "1h": 60,
    "4h": 60,
    "daily": 60,
    "weekly": 40,
}

DIVERGENCE_ENGINE_VERSION = "rsi11-swings-v2"
DIVERGENCE_REVIEW_BARS = 120
DIVERGENCE_INVALIDATED_REVIEW_BARS = 10
DIVERGENCE_SCAN_TIMEFRAMES = ("4h", "daily", "weekly")
# One-hour data is available to explicit research callers, never live alerts.
_DIVERGENCE_SUPPORTED_TIMEFRAMES = ("1h", "4h", "daily", "weekly")
DIVERGENCE_TG_TIMEFRAMES = ("4h", "daily", "weekly")
COMMODITY_DIVERGENCE_SYMBOLS = frozenset({"CRUDE", "NATURALGAS", "COPPER"})
INDEX_DIVERGENCE_SYMBOLS = frozenset({"NIFTY", "BANKNIFTY"})
# Keep the live index divergence desk aligned with the stock desk: only the
# 4-hour and daily signals are actionable.  One-hour data remains available to
# explicit research callers through ``normalize_divergence_timeframes``.
INDEX_DIVERGENCE_TIMEFRAMES = ("4h", "daily")
DIVERGENCE_SCANNER_KEYS = {
    "1h": "fo_scanner_divergence_1h",
    "4h": "fo_scanner_divergence_4h",
    "daily": "fo_scanner_divergence_daily",
    "weekly": "fo_scanner_divergence_weekly",
}


def normalize_divergence_timeframes(timeframes: Optional[tuple[str, ...]] = None) -> tuple[str, ...]:
    """Return an ordered timeframe subset; live defaults include weekly."""
    if timeframes is None:
        return DIVERGENCE_SCAN_TIMEFRAMES
    selected: list[str] = []
    for tf in timeframes:
        norm = str(tf or "").strip().lower()
        if norm in _DIVERGENCE_SUPPORTED_TIMEFRAMES and norm not in selected:
            selected.append(norm)
    return tuple(selected)


def _build_rsi_series(closes: list[float], period: int = DIVERGENCE_RSI_LENGTH) -> list[Optional[float]]:
    return compute_wilder_rsi_series(closes, period)


def _aggregate_weekly_candles(daily_candles: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Roll daily OHLC into ISO-week bars (Monday anchor)."""
    if not daily_candles:
        return []

    buckets: dict[tuple[int, int], dict[str, Any]] = {}
    for candle in daily_candles:
        ts = candle.get("ts")
        if isinstance(ts, str):
            try:
                ts = datetime.fromisoformat(ts.replace("Z", "+00:00"))
            except ValueError:
                continue
        if not isinstance(ts, datetime):
            continue
        ist = ZoneInfo("Asia/Kolkata")
        ts = ts.replace(tzinfo=ist) if ts.tzinfo is None else ts.astimezone(ist)
        close = _safe_float(candle.get("close"))
        if close is None:
            continue
        open_px = _safe_float(candle.get("open")) or close
        high = _safe_float(candle.get("high")) or close
        low = _safe_float(candle.get("low")) or close
        iso_year, iso_week, iso_weekday = ts.isocalendar()
        week_key = (iso_year, iso_week)
        week_ts = (ts - timedelta(days=iso_weekday - 1)).replace(hour=0, minute=0, second=0, microsecond=0)
        existing = buckets.get(week_key)
        if existing is None:
            buckets[week_key] = {
                "ts": week_ts,
                "open": open_px,
                "high": high,
                "low": low,
                "close": close,
                "volume": int(candle.get("volume") or 0),
                "oi": int(candle.get("oi") or 0),
            }
            continue
        existing["high"] = max(existing["high"], high)
        existing["low"] = min(existing["low"], low)
        existing["close"] = close
        existing["volume"] += int(candle.get("volume") or 0)
        existing["oi"] = int(candle.get("oi") or 0)

    return [buckets[key] for key in sorted(buckets.keys())]


def _deserialize_chart_candle(candle: dict[str, Any]) -> dict[str, Any]:
    row = dict(candle)
    ts = row.get("ts")
    if isinstance(ts, str):
        try:
            row["ts"] = datetime.fromisoformat(ts.replace("Z", "+00:00"))
        except ValueError:
            pass
    return row


def _serialize_chart_candles(
    candles: list[dict[str, Any]],
    pivot_pair: Any,
    *,
    start_index: Optional[int] = None,
) -> tuple[list[dict[str, Any]], Optional[list[list[Any]]]]:
    """Store chart tail + pivot indices re-based to the tail slice."""
    tail = DIVERGENCE_CHART_TAIL_BARS
    start = max(0, len(candles) - tail)
    if pivot_pair:
        start = min(start, min(int(point[0]) for point in pivot_pair))
    if start_index is not None:
        start = min(start, start_index)
    slice_bars = candles[start:]
    offset = len(candles) - len(slice_bars)
    serialized: list[dict[str, Any]] = []
    for candle in slice_bars:
        row = dict(candle)
        ts = row.get("ts")
        if isinstance(ts, datetime):
            row["ts"] = ts.isoformat()
        serialized.append(row)

    chart_pivot: Optional[list[list[Any]]] = None
    if pivot_pair and len(pivot_pair) >= 2:
        chart_pivot = []
        for pivot in pivot_pair:
            idx = int(pivot[0]) - offset
            if 0 <= idx < len(slice_bars):
                chart_pivot.append([idx, pivot[1], pivot[2]])
    return serialized, chart_pivot


def _snapshot_divergence_points(snapshot: dict[str, Any]) -> list[dict[str, Any]]:
    """Expose the two price/RSI pivots with timestamps for the React chart.

    The scanner stores pivot indices relative to its chart tail. Converting them
    to timestamped points keeps the chart overlay small and avoids shipping the
    full candle payload in every watchlist row.
    """
    candles = snapshot.get("chart_candles") or []
    pair = snapshot.get("pivot_pair_chart") or []
    points: list[dict[str, Any]] = []
    for pivot in pair:
        if not isinstance(pivot, (list, tuple)) or len(pivot) < 3:
            continue
        try:
            idx = int(pivot[0])
            candle = candles[idx]
        except (TypeError, ValueError, IndexError):
            continue
        timestamp = candle.get("ts") or candle.get("time") or candle.get("timestamp")
        if timestamp is None:
            continue
        points.append({
            "time": timestamp.isoformat() if isinstance(timestamp, datetime) else str(timestamp),
            "price": _safe_float(pivot[1]),
            "rsi": _safe_float(pivot[2]),
        })
    if len(points) >= 2:
        return points
    existing = snapshot.get("divergence_points")
    if isinstance(existing, list) and existing:
        return [dict(point) for point in existing if isinstance(point, dict)]
    return points


def _price_rsi_swing_points(
    ohlc: list[float],
    rsi_series: list[Optional[float]],
    kind: str,
    pivot_bars: int = SWING_PIVOT_BARS,
) -> list[tuple[int, float, float]]:
    """Swing pivots on price highs/lows with RSI reading at the same bar."""
    points: list[tuple[int, float, float]] = []
    for idx, px in _find_local_pivots(ohlc, kind, pivot_bars):
        rsi_val = rsi_series[idx]
        if rsi_val is None:
            continue
        points.append((idx, float(px), float(rsi_val)))
    return points


def _divergence_result(
    *,
    label: str,
    divergence_type: str,
    pivot_kind: Literal["low", "high"],
    pivot_idx: int,
    price_prev: float,
    price_now: float,
    rsi_prev: float,
    rsi_now: float,
    pivot_pair: list[tuple[int, float, float]],
) -> dict[str, Any]:
    price_delta_pct = ((price_now - price_prev) / price_prev * 100) if price_prev else 0.0
    kind = "bullish" if "bullish" in label else "bearish"
    return {
        "label": label,
        "divergence_type": divergence_type,
        "divergence_kind": kind,
        "divergence_meaning": DIVERGENCE_MEANINGS.get(label, ""),
        "pivot_kind": pivot_kind,
        "pivot_idx": pivot_idx,
        "price_prev": round(price_prev, 2),
        "price_now": round(price_now, 2),
        "rsi_prev": round(rsi_prev, 1),
        "rsi_now": round(rsi_now, 1),
        "price_delta_pct": round(price_delta_pct, 2),
        "rsi_delta": round(rsi_now - rsi_prev, 2),
        "pivot_pair": pivot_pair,
    }


def _pair_lookback_for_timeframe(timeframe_label: str) -> int:
    return DIVERGENCE_PAIR_LOOKBACK_BY_TIMEFRAME.get(
        str(timeframe_label or "").lower(),
        DIVERGENCE_PAIR_LOOKBACK_BARS,
    )


def _divergence_pair_candidates(
    points: list[tuple[int, float, float]],
    lookback_bars: int,
) -> list[tuple[tuple[int, float, float], tuple[int, float, float]]]:
    """Pair only the latest confirmed swing with its immediate predecessor.

    This is the conventional two-swing divergence test. The lookback remains a
    safety limit for sparse data, but an older pivot is never substituted when a
    newer confirmed pivot exists.
    """
    if len(points) < 2:
        return []
    confirming = points[-1]
    prior = points[-2]
    return [(prior, confirming)] if confirming[0] - prior[0] <= lookback_bars else []


def _is_rsi_swing(series: list[Optional[float]], index: int, kind: str, *,
                  right_bars: int = SWING_PIVOT_BARS, pivot_bars: int = SWING_PIVOT_BARS) -> bool:
    """A distinct RSI extremum at the price anchor, with only available bars."""
    if index < pivot_bars or index + right_bars >= len(series):
        return False
    value = series[index]
    neighbours = series[index-pivot_bars:index] + series[index+1:index+right_bars+1]
    if value is None or not isfinite(value) or any(item is None or not isfinite(item) for item in neighbours):
        return False
    return all(value > item if kind == "high" else value < item for item in neighbours)


def _valid_rsi_structure(match: Optional[dict[str, Any]], series: list[Optional[float]], *,
                         right_bars: int = SWING_PIVOT_BARS, pivot_bars: int = SWING_PIVOT_BARS) -> bool:
    """Require genuine RSI swings and an unobstructed, timestamp-aligned line.

    Do not search backwards for a more convenient pair when the immediate
    preceding price swing fails. A forming second anchor uses left bars only.
    """
    if not match:
        return False
    prior, current = match["pivot_pair"]
    first, last = int(prior[0]), int(current[0])
    kind = match["pivot_kind"]
    if last-first <= pivot_bars or not _is_rsi_swing(series, first, kind, pivot_bars=pivot_bars):
        return False
    if not _is_rsi_swing(series, last, kind, right_bars=right_bars, pivot_bars=pivot_bars):
        return False
    for index in range(first+1, last):
        value = series[index]
        if value is None or not isfinite(value):
            return False
        boundary = prior[2] + (current[2]-prior[2]) * (index-first)/(last-first)
        if (kind == "high" and value > boundary+1e-9) or (kind == "low" and value < boundary-1e-9):
            return False
    return True


def _strongest_divergence(matches: list[Optional[dict[str, Any]]]) -> Optional[dict[str, Any]]:
    found = [match for match in matches if match]
    if not found:
        return None
    # There is normally one match per direction after the immediate-pair rule.
    # Keep recency first if a caller supplies more than one candidate.
    return max(
        found,
        key=lambda match: (
            int(match.get("pivot_idx") or 0),
            int((match.get("pivot_pair") or [[0]])[0][0]),
            abs(float(match.get("rsi_delta") or 0.0)),
        ),
    )


def _detect_regular_bullish_divergence(
    price_low_points: list[tuple[int, float, float]],
    *,
    min_price_move_pct: float = DIVERGENCE_MIN_PRICE_MOVE_PCT,
    min_rsi_move: float = DIVERGENCE_MIN_RSI_MOVE,
    lookback_bars: int = DIVERGENCE_PAIR_LOOKBACK_BARS,
) -> Optional[dict[str, Any]]:
    """Regular bullish: price LL + RSI HL at swing lows (oversold reversal)."""
    matches: list[Optional[dict[str, Any]]] = []
    for prior, confirming in _divergence_pair_candidates(price_low_points, lookback_bars):
        _, l_prev_price, l_prev_rsi = prior
        l_now_idx, l_now_price, l_now_rsi = confirming
        price_ll = l_now_price < l_prev_price * (1 - min_price_move_pct / 100)
        rsi_hl = l_now_rsi > (l_prev_rsi + min_rsi_move)
        if not (price_ll and rsi_hl):
            continue
        matches.append(
            _divergence_result(
                label=DIVERGENCE_LABEL_REGULAR_BULLISH,
                divergence_type=DIVERGENCE_TYPE_REGULAR,
                pivot_kind="low",
                pivot_idx=l_now_idx,
                price_prev=l_prev_price,
                price_now=l_now_price,
                rsi_prev=l_prev_rsi,
                rsi_now=l_now_rsi,
                pivot_pair=[prior, confirming],
            )
        )
    return _strongest_divergence(matches)


def _detect_hidden_bullish_divergence(
    price_low_points: list[tuple[int, float, float]],
    *,
    min_price_move_pct: float = DIVERGENCE_MIN_PRICE_MOVE_PCT,
    min_rsi_move: float = DIVERGENCE_MIN_RSI_MOVE,
    lookback_bars: int = DIVERGENCE_PAIR_LOOKBACK_BARS,
) -> Optional[dict[str, Any]]:
    """Hidden bullish: price HL + RSI LL at swing lows (uptrend continuation)."""
    matches: list[Optional[dict[str, Any]]] = []
    for prior, confirming in _divergence_pair_candidates(price_low_points, lookback_bars):
        _, l_prev_price, l_prev_rsi = prior
        l_now_idx, l_now_price, l_now_rsi = confirming
        price_hl = l_now_price > l_prev_price * (1 + min_price_move_pct / 100)
        rsi_ll = l_now_rsi < (l_prev_rsi - min_rsi_move)
        if not (price_hl and rsi_ll):
            continue
        matches.append(
            _divergence_result(
                label=DIVERGENCE_LABEL_HIDDEN_BULLISH,
                divergence_type=DIVERGENCE_TYPE_HIDDEN,
                pivot_kind="low",
                pivot_idx=l_now_idx,
                price_prev=l_prev_price,
                price_now=l_now_price,
                rsi_prev=l_prev_rsi,
                rsi_now=l_now_rsi,
                pivot_pair=[prior, confirming],
            )
        )
    return _strongest_divergence(matches)


def _detect_regular_bearish_divergence(
    price_high_points: list[tuple[int, float, float]],
    *,
    min_price_move_pct: float = DIVERGENCE_MIN_PRICE_MOVE_PCT,
    min_rsi_move: float = DIVERGENCE_MIN_RSI_MOVE,
    lookback_bars: int = DIVERGENCE_PAIR_LOOKBACK_BARS,
) -> Optional[dict[str, Any]]:
    """Regular bearish: price HH + RSI LH at swing highs (overbought reversal)."""
    matches: list[Optional[dict[str, Any]]] = []
    for prior, confirming in _divergence_pair_candidates(price_high_points, lookback_bars):
        _, h_prev_price, h_prev_rsi = prior
        h_now_idx, h_now_price, h_now_rsi = confirming
        price_hh = h_now_price > h_prev_price * (1 + min_price_move_pct / 100)
        rsi_lh = h_now_rsi < (h_prev_rsi - min_rsi_move)
        if not (price_hh and rsi_lh):
            continue
        matches.append(
            _divergence_result(
                label=DIVERGENCE_LABEL_REGULAR_BEARISH,
                divergence_type=DIVERGENCE_TYPE_REGULAR,
                pivot_kind="high",
                pivot_idx=h_now_idx,
                price_prev=h_prev_price,
                price_now=h_now_price,
                rsi_prev=h_prev_rsi,
                rsi_now=h_now_rsi,
                pivot_pair=[prior, confirming],
            )
        )
    return _strongest_divergence(matches)


def _detect_hidden_bearish_divergence(
    price_high_points: list[tuple[int, float, float]],
    *,
    min_price_move_pct: float = DIVERGENCE_MIN_PRICE_MOVE_PCT,
    min_rsi_move: float = DIVERGENCE_MIN_RSI_MOVE,
    lookback_bars: int = DIVERGENCE_PAIR_LOOKBACK_BARS,
) -> Optional[dict[str, Any]]:
    """Hidden bearish: price LH + RSI HH at swing highs (downtrend continuation)."""
    matches: list[Optional[dict[str, Any]]] = []
    for prior, confirming in _divergence_pair_candidates(price_high_points, lookback_bars):
        _, h_prev_price, h_prev_rsi = prior
        h_now_idx, h_now_price, h_now_rsi = confirming
        price_lh = h_now_price < h_prev_price * (1 - min_price_move_pct / 100)
        rsi_hh = h_now_rsi > (h_prev_rsi + min_rsi_move)
        if not (price_lh and rsi_hh):
            continue
        matches.append(
            _divergence_result(
                label=DIVERGENCE_LABEL_HIDDEN_BEARISH,
                divergence_type=DIVERGENCE_TYPE_HIDDEN,
                pivot_kind="high",
                pivot_idx=h_now_idx,
                price_prev=h_prev_price,
                price_now=h_now_price,
                rsi_prev=h_prev_rsi,
                rsi_now=h_now_rsi,
                pivot_pair=[prior, confirming],
            )
        )
    return _strongest_divergence(matches)


def _provisional_swing_points(
    ohlc: list[float],
    rsi_series: list[Optional[float]],
    *,
    kind: Literal["low", "high"],
    candidate_idx: int,
    left_bars: int = SWING_PIVOT_BARS,
) -> list[tuple[int, float, float]]:
    """Return confirmed pivots followed by an unconfirmed candidate bar.

    The candidate only needs ``left_bars`` of structure. It deliberately does
    not wait for bars on its right, allowing Telegram to fire at candle close
    before the reversal move has already happened. Earlier confirmed pivots are
    retained; the candidate is compared only with the immediately prior pivot.
    """
    if candidate_idx < left_bars or candidate_idx >= len(ohlc):
        return []
    candidate_rsi = rsi_series[candidate_idx]
    if candidate_rsi is None:
        return []
    candidate_price = float(ohlc[candidate_idx])
    left_window = ohlc[candidate_idx - left_bars : candidate_idx + 1]
    if kind == "high" and candidate_price < max(left_window):
        return []
    if kind == "low" and candidate_price > min(left_window):
        return []

    # Excluding the candidate ensures the baseline is a fully confirmed pivot.
    previous = _price_rsi_swing_points(
        ohlc[:candidate_idx],
        rsi_series[:candidate_idx],
        kind,
        left_bars,
    )
    if not previous:
        return []
    return [*previous, (candidate_idx, candidate_price, float(candidate_rsi))]


def detect_provisional_rsi_candlestick_divergence(
    candles: list[dict[str, Any]],
    *,
    candidate_idx: Optional[int] = None,
    period: int = DIVERGENCE_RSI_LENGTH,
    lookback_bars: int = DIVERGENCE_PAIR_LOOKBACK_BARS,
    strict_rsi_structure: bool = True,
) -> dict[str, Any]:
    """Detect divergence on the latest completed candidate without right-side confirmation."""
    empty: dict[str, Any] = {
        "divergence_label": DIVERGENCE_LABEL_NEUTRAL,
        "divergence_type": None,
        "divergence_kind": None,
        "divergence_meaning": None,
        "pivot_kind": None,
        "rsi_bullish_divergence": False,
        "rsi_bearish_divergence": False,
        "price_prev": None,
        "price_now": None,
        "rsi_prev": None,
        "rsi_now": None,
        "price_delta_pct": None,
        "rsi_delta": None,
        "pivot_idx": None,
        "conviction": None,
        "divergence_stage": "provisional",
        "is_provisional": True,
    }
    if len(candles) < DIVERGENCE_MIN_BARS:
        return {**empty, "status": "insufficient_data", "bars_available": len(candles)}

    closes: list[float] = []
    highs: list[float] = []
    lows: list[float] = []
    for bar in candles:
        close = _safe_float(bar.get("close"))
        if close is None:
            continue
        closes.append(close)
        highs.append(_safe_float(bar.get("high")) or close)
        lows.append(_safe_float(bar.get("low")) or close)
    if len(closes) < period + 12:
        return {**empty, "status": "insufficient_data", "bars_available": len(closes)}

    idx = len(closes) - 1 if candidate_idx is None else int(candidate_idx)
    if idx < 0:
        idx += len(closes)
    if idx < 0 or idx >= len(closes):
        return {**empty, "status": "ok", "bars_available": len(closes)}

    closes, highs, lows = closes[:idx + 1], highs[:idx + 1], lows[:idx + 1]
    rsi_series = _build_rsi_series(closes, period)
    high_points = _provisional_swing_points(
        highs,
        rsi_series,
        kind="high",
        candidate_idx=idx,
    )
    low_points = _provisional_swing_points(
        lows,
        rsi_series,
        kind="low",
        candidate_idx=idx,
    )
    # The live divergence desk is intentionally regular-only. Hidden
    # divergence was too noisy for the alert/review workflow and is no longer
    # emitted by either provisional or confirmed scans.
    candidates = [
        _detect_regular_bullish_divergence(low_points, lookback_bars=lookback_bars),
        _detect_regular_bearish_divergence(high_points, lookback_bars=lookback_bars),
    ]
    candidates = [candidate for candidate in candidates if candidate and (not strict_rsi_structure or _valid_rsi_structure(candidate, rsi_series, right_bars=0))]
    chosen = max(candidates, key=lambda item: abs(float(item.get("rsi_delta") or 0.0))) if candidates else None

    rsi_now = rsi_series[-1]
    ltp = closes[-1]
    prev_close = closes[-2] if len(closes) >= 2 else ltp
    change_pct = ((ltp - prev_close) / prev_close * 100) if prev_close else 0.0
    if not chosen:
        return {
            **empty,
            "status": "ok",
            "ltp": round(ltp, 2),
            "change_pct": round(change_pct, 2),
            "rsi_11": round(float(rsi_now), 1) if rsi_now is not None else None,
            "rsi_14": round(float(rsi_now), 1) if rsi_now is not None else None,
            "bars_available": len(closes),
        }

    conviction = min(
        100,
        int(abs(chosen.get("rsi_delta") or 0) * 12 + abs(chosen.get("price_delta_pct") or 0) * 3),
    )
    label = str(chosen["label"])
    return {
        "status": "ok",
        "divergence_label": label,
        "divergence_type": chosen.get("divergence_type"),
        "divergence_kind": chosen.get("divergence_kind"),
        "divergence_meaning": chosen.get("divergence_meaning"),
        "pivot_kind": chosen.get("pivot_kind"),
        "rsi_bullish_divergence": "bullish" in label,
        "rsi_bearish_divergence": "bearish" in label,
        "price_prev": chosen.get("price_prev"),
        "price_now": chosen.get("price_now"),
        "rsi_prev": chosen.get("rsi_prev"),
        "rsi_now": chosen.get("rsi_now"),
        "price_delta_pct": chosen.get("price_delta_pct"),
        "rsi_delta": chosen.get("rsi_delta"),
        "pivot_idx": chosen.get("pivot_idx"),
        "pivot_pair": chosen.get("pivot_pair"),
        "conviction": conviction,
        "ltp": round(ltp, 2),
        "change_pct": round(change_pct, 2),
        "rsi_11": round(float(rsi_now), 1) if rsi_now is not None else None,
        "rsi_14": round(float(rsi_now), 1) if rsi_now is not None else None,
        "bars_available": len(closes),
        "divergence_stage": "provisional",
        "is_provisional": True,
    }


def detect_rsi_candlestick_divergence(
    candles: list[dict[str, Any]],
    *,
    period: int = DIVERGENCE_RSI_LENGTH,
    pivot_bars: int = SWING_PIVOT_BARS,
    lookback_bars: int = DIVERGENCE_PAIR_LOOKBACK_BARS,
) -> dict[str, Any]:
    """Detect regular RSI divergence at swing lows (bullish) and highs (bearish)."""
    empty: dict[str, Any] = {
        "divergence_label": DIVERGENCE_LABEL_NEUTRAL,
        "divergence_type": None,
        "divergence_kind": None,
        "divergence_meaning": None,
        "pivot_kind": None,
        "rsi_bullish_divergence": False,
        "rsi_bearish_divergence": False,
        "price_prev": None,
        "price_now": None,
        "rsi_prev": None,
        "rsi_now": None,
        "price_delta_pct": None,
        "rsi_delta": None,
        "pivot_idx": None,
        "conviction": None,
    }
    if len(candles) < DIVERGENCE_MIN_BARS:
        return {**empty, "status": "insufficient_data", "bars_available": len(candles)}

    closes: list[float] = []
    highs: list[float] = []
    lows: list[float] = []
    for bar in candles:
        close = _safe_float(bar.get("close"))
        if close is None:
            continue
        high = _safe_float(bar.get("high")) or close
        low = _safe_float(bar.get("low")) or close
        closes.append(close)
        highs.append(high)
        lows.append(low)

    if len(closes) < period + 12:
        return {**empty, "status": "insufficient_data", "bars_available": len(closes)}

    rsi_series = _build_rsi_series(closes, period)
    price_high_points = _price_rsi_swing_points(highs, rsi_series, "high", pivot_bars)
    price_low_points = _price_rsi_swing_points(lows, rsi_series, "low", pivot_bars)

    if len(price_high_points) < 2 and len(price_low_points) < 2:
        return {**empty, "status": "insufficient_data", "bars_available": len(closes)}

    candidates = [
        _detect_regular_bullish_divergence(price_low_points, lookback_bars=lookback_bars),
        _detect_regular_bearish_divergence(price_high_points, lookback_bars=lookback_bars),
    ]
    candidates = [c for c in candidates if _valid_rsi_structure(c, rsi_series, pivot_bars=pivot_bars)]
    chosen = (
        max(
            candidates,
            key=lambda c: (int(c.get("pivot_idx") or 0), abs(float(c.get("rsi_delta") or 0.0))),
        )
        if candidates
        else None
    )

    rsi_now = rsi_series[-1]
    ltp = closes[-1]
    prev_close = closes[-2] if len(closes) >= 2 else ltp
    change_pct = ((ltp - prev_close) / prev_close * 100) if prev_close else 0.0

    if not chosen:
        return {
            **empty,
            "status": "ok",
            "ltp": round(ltp, 2),
            "change_pct": round(change_pct, 2),
            "rsi_11": round(float(rsi_now), 1) if rsi_now is not None else None,
            "rsi_14": round(float(rsi_now), 1) if rsi_now is not None else None,
            "bars_available": len(closes),
        }

    conviction = min(
        100,
        int(abs(chosen.get("rsi_delta") or 0) * 12 + abs(chosen.get("price_delta_pct") or 0) * 3),
    )
    label = str(chosen["label"])
    return {
        "status": "ok",
        "divergence_label": label,
        "divergence_type": chosen.get("divergence_type"),
        "divergence_kind": chosen.get("divergence_kind"),
        "divergence_meaning": chosen.get("divergence_meaning"),
        "pivot_kind": chosen.get("pivot_kind"),
        "rsi_bullish_divergence": "bullish" in label,
        "rsi_bearish_divergence": "bearish" in label,
        "price_prev": chosen.get("price_prev"),
        "price_now": chosen.get("price_now"),
        "rsi_prev": chosen.get("rsi_prev"),
        "rsi_now": chosen.get("rsi_now"),
        "price_delta_pct": chosen.get("price_delta_pct"),
        "rsi_delta": chosen.get("rsi_delta"),
        "pivot_idx": chosen.get("pivot_idx"),
        "pivot_pair": chosen.get("pivot_pair"),
        "conviction": conviction,
        "ltp": round(ltp, 2),
        "change_pct": round(change_pct, 2),
        "rsi_11": round(float(rsi_now), 1) if rsi_now is not None else None,
        "rsi_14": round(float(rsi_now), 1) if rsi_now is not None else None,
        "bars_available": len(closes),
    }


def detect_retained_rsi_divergences(
    candles: list[dict[str, Any]],
    *,
    lookback_bars: int = DIVERGENCE_PAIR_LOOKBACK_BARS,
) -> list[dict[str, Any]]:
    """Replay completed candles to retain the latest pair in each direction.

    A candidate uses only the confirmed pivot available *at that candle*, not a
    pivot learned later. Two following candles establish swing confirmation;
    that is not a confirmation that a market reversal will occur. Terminal
    states are reconstructed from OHLC, so refresh/restart cannot revive them.
    Review is bounded to the latest 120 bars; invalidations stay for ten bars.
    """
    if len(candles) < DIVERGENCE_MIN_BARS:
        return []
    closes = [float(bar["close"]) for bar in candles]
    highs = [_safe_float(bar.get("high")) or close for bar, close in zip(candles, closes)]
    lows = [_safe_float(bar.get("low")) or close for bar, close in zip(candles, closes)]
    rsi = _build_rsi_series(closes)
    last = len(candles) - 1
    latest: dict[str, dict[str, Any]] = {}
    for kind, prices, detector, signal in (
        ("high", highs, _detect_regular_bearish_divergence, "short"),
        ("low", lows, _detect_regular_bullish_divergence, "long"),
    ):
        pivots = _price_rsi_swing_points(prices, rsi, kind)
        indices = [point[0] for point in pivots]
        for idx in range(max(DIVERGENCE_MIN_BARS - 1, last - DIVERGENCE_REVIEW_BARS + 1), last + 1):
            if rsi[idx] is None:
                continue
            window = prices[idx - SWING_PIVOT_BARS:idx + 1]
            if prices[idx] != (max(window) if kind == "high" else min(window)):
                continue
            # The prior pivot needs two right bars BEFORE the candidate exists.
            prior_pos = bisect_left(indices, idx - SWING_PIVOT_BARS) - 1
            if prior_pos < 0:
                continue
            match = detector(
                [pivots[prior_pos], (idx, prices[idx], float(rsi[idx]))],
                lookback_bars=lookback_bars,
            )
            if not _valid_rsi_structure(match, rsi, right_bars=0):
                continue
            terminal: list[tuple[int, str]] = []
            for after in range(idx + 1, last + 1):
                if (signal == "short" and closes[after] > prices[idx]) or (signal == "long" and closes[after] < prices[idx]):
                    terminal.append((after, "Completed close beyond the second price pivot."))
                    break
            for after in range(idx + 1, min(last, idx + SWING_PIVOT_BARS) + 1):
                if (kind == "high" and prices[after] > prices[idx]) or (kind == "low" and prices[after] < prices[idx]):
                    terminal.append((after, "Candidate swing was exceeded before its two-bar confirmation."))
                    break
                if rsi[after] is None or not isfinite(rsi[after]) or (kind == "high" and rsi[after] >= rsi[idx]) or (kind == "low" and rsi[after] <= rsi[idx]):
                    terminal.append((after, "RSI did not establish a distinct second swing within two completed candles."))
                    break
            for after in range(idx + 1, last + 1):
                if rsi[after] is not None and ((kind == "high" and rsi[after] > match["pivot_pair"][0][2]) or (kind == "low" and rsi[after] < match["pivot_pair"][0][2])):
                    terminal.append((after, "RSI moved beyond the first swing and invalidated the divergence."))
                    break
            newer_pos = bisect_right(indices, idx)
            if newer_pos < len(indices):
                terminal.append((indices[newer_pos] + SWING_PIVOT_BARS, "A newer confirmed same-type swing replaced this pair."))
            invalidated_idx, reason = min(terminal, key=lambda item: item[0]) if terminal else (None, None)
            confirmation_idx = idx + SWING_PIVOT_BARS
            confirmed = confirmation_idx <= last and (invalidated_idx is None or invalidated_idx > confirmation_idx)
            first_idx = int(match["pivot_pair"][0][0])
            between = range(first_idx+1, idx)
            price_level = min(lows[j] for j in between) if signal == "short" else max(highs[j] for j in between)
            rsi_level = min(rsi[j] for j in between) if signal == "short" else max(rsi[j] for j in between)
            reversal_idx = next((j for j in range(confirmation_idx, last+1)
                if (invalidated_idx is None or j < invalidated_idx) and rsi[j] is not None
                and ((closes[j] < price_level and rsi[j] < rsi_level) if signal == "short"
                     else (closes[j] > price_level and rsi[j] > rsi_level))), None) if confirmed else None
            if reversal_idx is not None:
                stage = "reversal_confirmed"
                confirmation_reason = "Reversal confirmed: a completed candle broke both the intervening price and RSI levels. This is not a guaranteed future move."
            elif confirmed:
                stage = "swing_confirmed"
                confirmation_reason = "Price and RSI swings confirmed by two completed candles; awaiting a completed break of both intervening price and RSI levels."
            else:
                stage = "forming"
                confirmation_reason = "RSI structure passed the available-bar checks; awaiting two completed candles to confirm both second swings."
            if invalidated_idx is not None:
                stage = "invalidated"
            strength = min(100, int(abs(match["rsi_delta"]) * 12 + abs(match["price_delta_pct"]) * 3))
            latest[kind] = {
                **match,
                "divergence_label": match["label"],
                "signal": signal,
                "rsi_bullish_divergence": signal == "long",
                "rsi_bearish_divergence": signal == "short",
                "divergence_stage": stage,
                "is_provisional": stage == "forming",
                "is_active": stage != "invalidated",
                "has_divergence": stage != "invalidated",
                "state_reason": reason or confirmation_reason,
                "confirmation_bar_time": candles[confirmation_idx].get("ts") if confirmed else None,
                "swing_confirmation_time": candles[confirmation_idx].get("ts") if confirmed else None,
                "reversal_confirmation_time": candles[reversal_idx].get("ts") if reversal_idx is not None else None,
                "reversal_price_level": price_level,
                "reversal_rsi_level": rsi_level,
                "rsi_structure_validated": True,
                "engine_version": DIVERGENCE_ENGINE_VERSION,
                "invalidated_at": candles[invalidated_idx].get("ts") if invalidated_idx is not None else None,
                "invalidated_age_bars": last - invalidated_idx if invalidated_idx is not None else None,
                "pivot_age_bars": last - idx,
                "divergence_strength": strength,
                "conviction": strength,
                "ltp": round(closes[-1], 2),
                "change_pct": round((closes[-1] / closes[-2] - 1) * 100, 2) if closes[-2] else 0,
                "rsi_11": round(float(rsi[-1]), 1) if rsi[-1] is not None else None,
                "rsi_14": round(float(rsi[-1]), 1) if rsi[-1] is not None else None,
                "bars_available": len(candles),
                "status": "ok",
            }
    return [row for row in latest.values() if row["is_active"] or row["invalidated_age_bars"] <= DIVERGENCE_INVALIDATED_REVIEW_BARS]


def _min_bars_for_timeframe(timeframe_label: str) -> int:
    if timeframe_label == "daily":
        return DIVERGENCE_MIN_BARS_DAILY
    if timeframe_label == "weekly":
        return DIVERGENCE_MIN_BARS_WEEKLY
    return MTF_MIN_BARS.get(timeframe_label, DIVERGENCE_MIN_BARS)


def _latest_completed_candidate_idx(
    candles: list[dict[str, Any]],
    timeframe_label: str,
) -> int:
    """Return the newest completed bar, excluding a just-opened intraday bucket."""
    if not candles:
        return -1
    duration = {"1h": timedelta(hours=1), "4h": timedelta(hours=4)}.get(timeframe_label)
    ts = candles[-1].get("ts")
    if not isinstance(ts, datetime):
        return len(candles) - 1
    # Broker bars can be UTC or IST. Exchange completion always uses IST.
    ist = ZoneInfo("Asia/Kolkata")
    ts = ts.replace(tzinfo=ist) if ts.tzinfo is None else ts.astimezone(ist)
    now = datetime.now(ist)
    session_close = ts.replace(hour=15, minute=30, second=0, microsecond=0)
    if timeframe_label == "weekly":
        expected_close = session_close + timedelta(days=4 - ts.weekday())
    elif timeframe_label == "daily":
        expected_close = session_close
    elif duration is not None:
        expected_close = min(ts + duration, session_close)
    else:
        return len(candles) - 1
    if now < expected_close:
        return len(candles) - 2
    return len(candles) - 1


def score_fo_divergence_scanner(
    candles: list[dict[str, Any]],
    symbol: str,
    *,
    timeframe_label: str,
    provisional: bool = False,
    retain_recent: bool = True,
) -> dict[str, Any]:
    """Evaluate RSI divergence on 1h, 4h, daily, or weekly candles for one symbol."""
    candles = [dict(candle) for candle in candles]
    for candle in candles:
        if isinstance(candle.get("ts"), str):
            candle["ts"] = datetime.fromisoformat(candle["ts"].replace("Z", "+00:00"))
    candles = [candle for candle in candles if _safe_float(candle.get("close")) is not None]
    completed_idx = _latest_completed_candidate_idx(candles, timeframe_label)
    candles = candles[:completed_idx + 1]
    min_bars = _min_bars_for_timeframe(timeframe_label)
    if len(candles) < min_bars:
        return {
            "status": "insufficient_data",
            "symbol": symbol.upper(),
            "timeframe": timeframe_label,
            "min_bars": min_bars,
            "bars_available": len(candles),
            "engine_version": DIVERGENCE_ENGINE_VERSION,
        }

    lookback_bars = _pair_lookback_for_timeframe(timeframe_label)
    retained = detect_retained_rsi_divergences(candles, lookback_bars=lookback_bars) if provisional and retain_recent else []
    div = (
        detect_provisional_rsi_candlestick_divergence(
            candles,
            candidate_idx=_latest_completed_candidate_idx(candles, timeframe_label),
            lookback_bars=lookback_bars,
            strict_rsi_structure=retain_recent,
        )
        if provisional
        else detect_rsi_candlestick_divergence(candles, lookback_bars=lookback_bars)
    )
    if retained:
        div = max(retained, key=lambda row: (row["is_active"], row["pivot_idx"]))
    scan_ts = candles[-1].get("ts") if candles else None
    scan_time = scan_ts.isoformat() if isinstance(scan_ts, datetime) else None
    pivot_idx = div.get("pivot_idx")
    signal_ts = None
    try:
        if pivot_idx is not None and 0 <= int(pivot_idx) < len(candles):
            signal_ts = candles[int(pivot_idx)].get("ts")
    except (TypeError, ValueError):
        signal_ts = None
    signal_time = signal_ts.isoformat() if isinstance(signal_ts, datetime) else signal_ts
    has_div = div.get("divergence_label") not in (None, DIVERGENCE_LABEL_NEUTRAL, "") and div.get("is_active", True)

    # Seed RSI from the full history, then ship the exact same readings with
    # the chart tail. Recalculating RSI from a shortened tail can shift the line.
    if provisional:
        for candle, value in zip(candles, _build_rsi_series([float(bar["close"]) for bar in candles])):
            candle["divergence_rsi_11"] = value
    chart_start = min((int(row["pivot_pair"][0][0]) for row in retained), default=len(candles))
    chart_candles, pivot_pair_chart = _serialize_chart_candles(candles, div.get("pivot_pair"), start_index=chart_start)
    # The runtime chain snapshot intentionally strips OHLC tails to keep
    # the normal scanner response small. Rehydrate the exact scanner
    # candle tail and pivot pair from the side cache for chart consumers.
    if not chart_candles or not pivot_pair_chart:
        try:
            from app.services.fo_divergence_chart_cache import get_divergence_chart_payload

            cached_chart = get_divergence_chart_payload(symbol, timeframe_label)
            chart_candles = chart_candles or cached_chart.get("chart_candles") or []
            pivot_pair_chart = pivot_pair_chart or cached_chart.get("pivot_pair_chart")
        except Exception:
            pass
    # Keep the compact, timestamped pair on the scanner row itself. This lets
    # the UI draw the exact price and RSI pivots even when the row comes from a
    # cached snapshot that does not expose the raw chart tail.
    divergence_points = _snapshot_divergence_points({
        "chart_candles": chart_candles,
        "pivot_pair_chart": pivot_pair_chart,
    })

    setups = []
    for setup in retained:
        setup_chart, setup_pair = _serialize_chart_candles(candles, setup.get("pivot_pair"), start_index=chart_start)
        points = _snapshot_divergence_points({"chart_candles": setup_chart, "pivot_pair_chart": setup_pair})
        stamp = candles[setup["pivot_idx"]].get("ts")
        signal_stamp = stamp.isoformat() if isinstance(stamp, datetime) else str(stamp)
        prior_stamp = points[0]["time"] if points else ""
        setups.append({
            **setup,
            "symbol": symbol.upper(),
            "timeframe": timeframe_label,
            "setup_id": f"{symbol.upper()}|{timeframe_label}|{setup['signal']}|{prior_stamp}|{signal_stamp}",
            "signal_time": signal_stamp,
            "scan_time": scan_time,
            "divergence_points": points,
            "pivot_pair_chart": setup_pair,
            "confirmation_bar_time": str(setup["confirmation_bar_time"]) if setup.get("confirmation_bar_time") else None,
            "swing_confirmation_time": str(setup["swing_confirmation_time"]) if setup.get("swing_confirmation_time") else None,
            "reversal_confirmation_time": str(setup["reversal_confirmation_time"]) if setup.get("reversal_confirmation_time") else None,
            "invalidated_at": str(setup["invalidated_at"]) if setup.get("invalidated_at") else None,
        })

    return {
        "status": div.get("status") or "ok",
        "symbol": symbol.upper(),
        "timeframe": timeframe_label,
        "scan_time": scan_time,
        "signal_time": signal_time,
        "pivot_age_bars": (len(candles) - 1 - int(pivot_idx)) if pivot_idx is not None else None,
        "has_divergence": has_div,
        "signal": "long" if div.get("rsi_bullish_divergence") else "short" if div.get("rsi_bearish_divergence") else "neutral",
        "chart_candles": chart_candles,
        "pivot_pair_chart": pivot_pair_chart,
        "divergence_points": divergence_points,
        **div,
        "divergence_strength": div.get("divergence_strength", div.get("conviction")),
        "divergence_setups": setups,
        "confirmation_bar_time": str(div["confirmation_bar_time"]) if div.get("confirmation_bar_time") else None,
        "swing_confirmation_time": str(div["swing_confirmation_time"]) if div.get("swing_confirmation_time") else None,
        "reversal_confirmation_time": str(div["reversal_confirmation_time"]) if div.get("reversal_confirmation_time") else None,
        "invalidated_at": str(div["invalidated_at"]) if div.get("invalidated_at") else None,
        "engine_version": DIVERGENCE_ENGINE_VERSION,
    }


def build_fo_scanner_divergence_snapshots(
    symbol: str,
    intraday_candles: list[dict[str, Any]],
    *,
    candles_4h: Optional[list[dict[str, Any]]] = None,
    daily_candles: Optional[list[dict[str, Any]]] = None,
) -> dict[str, dict[str, Any]]:
    sym = str(symbol).upper()
    if sym in FO_SCANNER_EXCLUDE and sym not in COMMODITY_DIVERGENCE_SYMBOLS:
        return {}
    candles_1h = _aggregate_candles(intraday_candles, 60)
    daily = daily_candles or []
    weekly = _aggregate_weekly_candles(daily) if daily else []
    return {
        "1h": score_fo_divergence_scanner(
            candles_1h,
            symbol,
            timeframe_label="1h",
            provisional=True,
        ),
        "4h": score_fo_divergence_scanner(
            candles_4h or _aggregate_candles(intraday_candles, 240),
            symbol,
            timeframe_label="4h",
            provisional=True,
        ),
        "daily": score_fo_divergence_scanner(
            daily,
            symbol,
            timeframe_label="daily",
            provisional=True,
        ) if daily else {
            "status": "insufficient_data",
            "symbol": symbol.upper(),
            "timeframe": "daily",
            "bars_available": 0,
        },
        "weekly": score_fo_divergence_scanner(
            weekly,
            symbol,
            timeframe_label="weekly",
            provisional=True,
        ) if weekly else {
            "status": "insufficient_data",
            "symbol": symbol.upper(),
            "timeframe": "weekly",
            "bars_available": 0,
        },
    }


def build_index_divergence_snapshots(
    symbol: str,
    intraday_candles: list[dict[str, Any]],
    *,
    candles_4h: Optional[list[dict[str, Any]]] = None,
    daily_candles: Optional[list[dict[str, Any]]] = None,
) -> dict[str, dict[str, Any]]:
    """Build the provisional 4h/daily overlay for supported indices only."""
    sym = str(symbol or "").upper()
    if sym not in INDEX_DIVERGENCE_SYMBOLS:
        return {}

    recent_4h = _aggregate_candles(intraday_candles, 240)
    merged_4h: dict[str, dict[str, Any]] = {}
    for candle in list(candles_4h or []) + recent_4h:
        timestamp = candle.get("ts")
        if timestamp is not None:
            merged_4h[str(timestamp)] = candle
    candles_by_timeframe = {
        "1h": _aggregate_candles(intraday_candles, 60),
        "4h": [merged_4h[key] for key in sorted(merged_4h)],
        "daily": daily_candles or [],
    }
    snapshots: dict[str, dict[str, Any]] = {}
    for timeframe in INDEX_DIVERGENCE_TIMEFRAMES:
        candles = candles_by_timeframe[timeframe]
        if not candles:
            snapshots[timeframe] = {
                "status": "insufficient_data",
                "symbol": sym,
                "timeframe": timeframe,
                "bars_available": 0,
                "is_provisional": True,
            }
            continue
        snapshots[timeframe] = score_fo_divergence_scanner(
            candles,
            sym,
            timeframe_label=timeframe,
            provisional=True,
            retain_recent=False,  # Index strategy entry overlays keep their existing trigger semantics.
        )
    return snapshots


def build_commodity_divergence_snapshots(
    symbol: str,
    intraday_candles: list[dict[str, Any]],
    *,
    candles_4h: Optional[list[dict[str, Any]]] = None,
    daily_candles: Optional[list[dict[str, Any]]] = None,
    futures_instrument_key: Optional[str] = None,
) -> dict[str, dict[str, Any]]:
    """Build RSI divergence snapshots from MCX front-month futures OHLC."""
    snaps = build_fo_scanner_divergence_snapshots(
        symbol,
        intraday_candles,
        candles_4h=candles_4h,
        daily_candles=daily_candles,
    )
    for snap in snaps.values():
        if not isinstance(snap, dict):
            continue
        snap["price_source"] = "futures"
        if futures_instrument_key:
            snap["futures_instrument_key"] = futures_instrument_key
    return snaps


def is_regular_divergence_setup(row: dict[str, Any]) -> bool:
    """True for regular (non-hidden) RSI divergence setups."""
    enriched = enrich_divergence_row(row)
    return str(enriched.get("divergence_type") or "").lower() == DIVERGENCE_TYPE_REGULAR


def is_hidden_divergence_setup(row: dict[str, Any]) -> bool:
    """True for hidden RSI divergence setups."""
    enriched = enrich_divergence_row(row)
    return str(enriched.get("divergence_type") or "").lower() == DIVERGENCE_TYPE_HIDDEN


def is_divergence_ob_os_setup(row: dict[str, Any]) -> bool:
    """Qualified regular setup: either pivot in oversold/overbought territory.

    The extreme is usually at the first pivot, since a regular divergence's
    confirming pivot has RSI moving back toward the middle.
    """
    enriched = enrich_divergence_row(row)
    div_type = str(enriched.get("divergence_type") or "").lower()
    if div_type != DIVERGENCE_TYPE_REGULAR:
        return False

    # Use full precision stored on the pair when available, not rounded UI RSI.
    points = enriched.get("divergence_points") or []
    pivots = [_safe_float(point.get("rsi")) for point in points if isinstance(point, dict)]
    pivots = [value for value in pivots if value is not None]
    if not pivots:
        pivots = [v for v in (_safe_float(enriched.get("rsi_prev")), _safe_float(enriched.get("rsi_now"))) if v is not None]
    if not pivots:
        return False
    signal = str(enriched.get("signal") or "neutral")
    if signal == "long":
        return min(pivots) < DIVERGENCE_RSI_OVERSOLD
    if signal == "short":
        return max(pivots) > DIVERGENCE_RSI_OVERBOUGHT
    return False


def is_divergence_telegram_eligible(row: dict[str, Any]) -> bool:
    """Telegram: provisional 4h/daily regular divergence with 30/70 RSI gate."""
    if not bool(row.get("is_provisional")):
        return False
    if not is_regular_divergence_setup(row):
        return False
    timeframe = str(row.get("timeframe") or "")
    if timeframe not in DIVERGENCE_TG_TIMEFRAMES:
        return False
    return is_divergence_ob_os_setup(row)


def is_commodity_divergence_telegram_eligible(row: dict[str, Any]) -> bool:
    """Commodity Telegram: provisional 4h/daily regular divergence; no OB/OS gate."""
    if not bool(row.get("is_provisional")):
        return False
    if not is_regular_divergence_setup(row):
        return False
    timeframe = str(row.get("timeframe") or "")
    return timeframe in DIVERGENCE_TG_TIMEFRAMES


def _format_breakout_divergence_tf_label(timeframe: str) -> str:
    tf = str(timeframe or "").strip().lower()
    if tf == "4h":
        return "4 hr"
    if tf == "daily":
        return "daily"
    if tf == "weekly":
        return "weekly"
    return tf


def lookup_fo_divergence_for_breakout(
    chain_overview: Optional[dict[str, Any]],
    *,
    side: Literal["long", "short"],
) -> list[dict[str, Any]]:
    """Return same-side regular divergences currently forming on higher timeframes.

    Breakout context is decision support, so it intentionally does not apply
    the stricter 30/70 RSI gate used to dispatch standalone divergence alerts.
    """
    overview = chain_overview or {}
    signal = side
    matches: list[dict[str, Any]] = []

    for timeframe in DIVERGENCE_TG_TIMEFRAMES:
        snap = overview.get(DIVERGENCE_SCANNER_KEYS[timeframe]) or {}
        if snap.get("status") != "ok" or not snap.get("has_divergence"):
            continue
        if str(snap.get("signal") or "neutral") != signal:
            continue

        row = enrich_divergence_row(
            {
                "symbol": snap.get("symbol") or overview.get("symbol"),
                "timeframe": timeframe,
                "signal": snap.get("signal"),
                "divergence_label": snap.get("divergence_label"),
                "divergence_type": snap.get("divergence_type"),
                "divergence_kind": snap.get("divergence_kind"),
                "divergence_meaning": snap.get("divergence_meaning"),
                "pivot_kind": snap.get("pivot_kind"),
                "rsi_now": snap.get("rsi_now"),
                "rsi_11": snap.get("rsi_11", snap.get("rsi_14")),
                "rsi_14": snap.get("rsi_14"),
                "divergence_points": _snapshot_divergence_points(snap),
                "divergence_stage": snap.get("divergence_stage"),
                "is_provisional": bool(snap.get("is_provisional")),
            }
        )
        if not bool(row.get("is_provisional")) or not is_regular_divergence_setup(row):
            continue
        matches.append(row)

    return matches


def format_breakout_fo_divergence_note(matches: list[dict[str, Any]]) -> Optional[str]:
    """Build an Extras line for same-side divergences being formed."""
    if not matches:
        return None

    tf_order = {"4h": 0, "daily": 1, "weekly": 2}
    ordered = sorted(matches, key=lambda row: tf_order.get(str(row.get("timeframe") or ""), 99))
    pattern = str(ordered[0].get("divergence_pattern") or "RSI divergence")
    tf_labels = [
        _format_breakout_divergence_tf_label(str(row.get("timeframe") or ""))
        for row in ordered
    ]
    tf_text = ", ".join(dict.fromkeys(tf_labels))
    return f"Divergence forming: {pattern} divergence on {tf_text}."


def filter_commodity_chain_results(chain_results: list[dict]) -> list[dict]:
    """Return MCX commodity chain rows eligible for divergence scanning."""
    results: list[dict] = []
    for result in chain_results or []:
        overview = result.get("chain_overview") or {}
        sym = str(result.get("symbol") or overview.get("symbol") or "").upper()
        if sym in COMMODITY_DIVERGENCE_SYMBOLS:
            results.append(result)
    return results


def scan_commodity_divergence_setups(
    chain_results: list[dict],
    **kwargs: Any,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Return MCX commodities with RSI divergence from cached futures snapshots."""
    kwargs.setdefault("ob_os_only", False)
    return scan_fo_divergence_setups(chain_results, universe="commodity", **kwargs)


def lookup_divergence_candles(
    chain_results: list[dict],
    symbol: str,
    timeframe: str,
) -> list[dict[str, Any]]:
    """Resolve OHLC candles for divergence chart rendering."""
    target = str(symbol or "").upper()
    tf = str(timeframe or "").lower()

    for result in (*filter_fo_stock_results(chain_results or []), *filter_commodity_chain_results(chain_results or [])):
        if str(result.get("symbol") or "").upper() != target:
            continue
        overview = result.get("chain_overview") or {}
        snap = overview.get(DIVERGENCE_SCANNER_KEYS.get(tf, "")) or {}
        stored = snap.get("chart_candles") or []
        if stored:
            candles = [_deserialize_chart_candle(c) for c in stored]
            if len(candles) >= 20:
                return candles

    from app.services.fo_divergence_chart_cache import get_divergence_chart_payload

    cached = get_divergence_chart_payload(target, tf)
    cached_candles = cached.get("chart_candles") or []
    if cached_candles:
        candles = [_deserialize_chart_candle(c) for c in cached_candles]
        if len(candles) >= 20:
            return candles

    if tf in ("daily", "weekly"):
        from app.services.pnf_scanner import lookup_pnf_daily_candles

        daily = lookup_pnf_daily_candles(chain_results, target)
        if daily:
            deserialized = [_deserialize_chart_candle(c) for c in daily]
            if tf == "daily":
                return deserialized[-DIVERGENCE_CHART_TAIL_BARS :]
            weekly = _aggregate_weekly_candles(deserialized)
            if len(weekly) >= 20:
                return weekly[-DIVERGENCE_CHART_TAIL_BARS :]

    try:
        from datetime import date, timedelta

        from app.services.aggregated_candle_cache import load_aggregated_candles
        from app.services.candle_cache import get_historical_candles_cached
        from app.services.fetcher import _aggregate_candles, _extract_candles, get_instrument_key
        from app.services.upstox_client import UpstoxClient

        instrument_key = get_instrument_key(target)
        minutes = {"4h": 240, "1h": 60}.get(tf)
        if minutes is None:
            return []

        if tf == "4h":
            cached = load_aggregated_candles(instrument_key, minutes) or []
            if len(cached) >= 20:
                return cached[-DIVERGENCE_CHART_TAIL_BARS * 2 :]

        client = UpstoxClient()
        to_date = date.today().isoformat()
        from_date = (date.today() - timedelta(days=14 if tf == "4h" else 7)).isoformat()
        payload = get_historical_candles_cached(client, instrument_key, "5minute", from_date, to_date)
        raw_5m = _extract_candles(payload)
        if raw_5m:
            agg = _aggregate_candles(raw_5m, minutes)
            if len(agg) >= 20:
                return agg[-DIVERGENCE_CHART_TAIL_BARS * 2 :] if len(agg) > DIVERGENCE_CHART_TAIL_BARS * 2 else agg
    except Exception:
        return []

    return []


def scan_fo_divergence_setups(
    chain_results: list[dict],
    *,
    direction_filter: Literal["all", "long", "short"] = "all",
    timeframes: Optional[tuple[str, ...]] = None,
    ob_os_only: bool = True,
    telegram_only: bool = False,
    divergence_type_filter: Literal["all", "regular"] = "regular",
    universe: Literal["fo", "commodity"] = "fo",
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Return F&O or MCX commodity symbols with RSI divergence from cached snapshots.

    F&O includes forming, confirmed and recently invalidated regular setups;
    either pivot must have RSI <30 long / >70 short.
    Commodity universe skips the OB/OS gate and uses MCX futures price snapshots.
    Hidden divergence is excluded from the scanner output.
    """
    scan_timeframes = normalize_divergence_timeframes(timeframes)
    if telegram_only:
        scan_timeframes = tuple(tf for tf in scan_timeframes if tf in DIVERGENCE_TG_TIMEFRAMES) or DIVERGENCE_TG_TIMEFRAMES

    rows: list[dict[str, Any]] = []
    stats = {
        "universe": 0,
        "matches_1h": 0,
        "matches_4h": 0,
        "matches_daily": 0,
        "matches_weekly": 0,
        "bullish": 0,
        "bearish": 0,
        "awaiting_revalidation": 0,
    }
    if divergence_type_filter not in {"all", "regular"}:
        return [], stats

    if universe == "commodity":
        universe_results = filter_commodity_chain_results(chain_results)
    else:
        universe_results = filter_fo_stock_results(chain_results)

    for result in universe_results:
        stats["universe"] += 1
        overview = result.get("chain_overview") or {}
        sym = str(result.get("symbol") or overview.get("symbol") or "").upper()

        for timeframe in scan_timeframes:
            snapshot = overview.get(DIVERGENCE_SCANNER_KEYS[timeframe]) or {}
            if snapshot.get("status") == "insufficient_data":
                continue
            # Old endpoint-only signals must not keep appearing as confirmed
            # after deployment. The normal collector refresh rebuilds them.
            if snapshot and snapshot.get("engine_version") != DIVERGENCE_ENGINE_VERSION:
                stats["awaiting_revalidation"] += 1
                continue
            setups = snapshot.get("divergence_setups")
            for snap in setups if isinstance(setups, list) else [snapshot]:
                if snap.get("status") == "insufficient_data":
                    continue
                if snap.get("status") != "ok" or not (snap.get("has_divergence") or snap.get("divergence_stage") == "invalidated"):
                    continue

                signal = str(snap.get("signal") or "neutral")
                if direction_filter == "long" and signal != "long":
                    continue
                if direction_filter == "short" and signal != "short":
                    continue

                chart_candles = snap.get("chart_candles") or snapshot.get("chart_candles") or []
                pivot_pair_chart = snap.get("pivot_pair_chart")
                if not chart_candles or (not pivot_pair_chart and not snap.get('divergence_points')):
                    try:
                        from app.services.fo_divergence_chart_cache import get_divergence_chart_payload

                        cached_chart = get_divergence_chart_payload(sym, timeframe)
                        chart_candles = chart_candles or cached_chart.get("chart_candles") or []
                        if not snap.get("divergence_points"):
                            pivot_pair_chart = pivot_pair_chart or cached_chart.get("pivot_pair_chart")
                    except Exception:
                        pass

                row = enrich_divergence_row(
                    {
                        "symbol": snap.get("symbol") or sym,
                        "timeframe": timeframe,
                        "signal": signal,
                        "divergence_label": snap.get("divergence_label"),
                        "divergence_type": snap.get("divergence_type"),
                        "divergence_kind": snap.get("divergence_kind"),
                        "divergence_meaning": snap.get("divergence_meaning"),
                        "pivot_kind": snap.get("pivot_kind"),
                        "ltp": snap.get("ltp"),
                        "change_pct": snap.get("change_pct"),
                        "rsi_11": snap.get("rsi_11", snap.get("rsi_14")),
                        "rsi_14": snap.get("rsi_14"),
                        "divergence_points": snap.get("divergence_points") or _snapshot_divergence_points({
                            **snap,
                            "chart_candles": chart_candles,
                            "pivot_pair_chart": pivot_pair_chart,
                        }),
                        "divergence_chart_candles": chart_candles,
                        "rsi_prev": snap.get("rsi_prev"),
                        "rsi_now": snap.get("rsi_now"),
                        "price_prev": snap.get("price_prev"),
                        "price_now": snap.get("price_now"),
                        "price_delta_pct": snap.get("price_delta_pct"),
                        "rsi_delta": snap.get("rsi_delta"),
                        "conviction": snap.get("conviction"),
                        "divergence_strength": snap.get("divergence_strength", snap.get("conviction")),
                        "setup_id": snap.get("setup_id"),
                        "state_reason": snap.get("state_reason"),
                        "pivot_age_bars": snap.get("pivot_age_bars"),
                        "confirmation_bar_time": snap.get("confirmation_bar_time"),
                        "swing_confirmation_time": snap.get("swing_confirmation_time"),
                        "reversal_confirmation_time": snap.get("reversal_confirmation_time"),
                        "reversal_price_level": snap.get("reversal_price_level"),
                        "reversal_rsi_level": snap.get("reversal_rsi_level"),
                        "rsi_structure_validated": snap.get("rsi_structure_validated"),
                        "engine_version": snapshot.get("engine_version"),
                        "invalidated_at": snap.get("invalidated_at"),
                        "is_active": snap.get("is_active", True),
                        "pivot_idx": snap.get("pivot_idx"),
                        "signal_time": snap.get("signal_time"),
                        "scan_time": snap.get("scan_time"),
                        "divergence_stage": snap.get("divergence_stage"),
                        "is_provisional": bool(snap.get("is_provisional")),
                    }
                )

                # The scanner is regular-only. Keep the legacy filter argument for
                # callers that still pass it, but never emit hidden setups.
                if not is_regular_divergence_setup(row):
                    continue
                if ob_os_only and universe != "commodity" and not is_divergence_ob_os_setup(row):
                    continue
                if telegram_only:
                    eligible = (
                        is_commodity_divergence_telegram_eligible(row)
                        if universe == "commodity"
                        else is_divergence_telegram_eligible(row)
                    )
                    if not eligible:
                        continue
                if divergence_type_filter == "regular" and not is_regular_divergence_setup(row):
                    continue

                if timeframe == "1h":
                    stats["matches_1h"] += 1
                elif timeframe == "4h":
                    stats["matches_4h"] += 1
                elif timeframe == "weekly":
                    stats["matches_weekly"] += 1
                elif timeframe == "daily":
                    stats["matches_daily"] += 1
                if snap.get("rsi_bullish_divergence"):
                    stats["bullish"] += 1
                if snap.get("rsi_bearish_divergence"):
                    stats["bearish"] += 1

                rows.append(row)
    rows.sort(
        key=lambda r: (
            str(r.get("timeframe") or ""),
            not r.get("is_active", True),
            -(r.get("divergence_strength") or 0),
            str(r.get("symbol") or ""),
        )
    )
    return rows, stats
