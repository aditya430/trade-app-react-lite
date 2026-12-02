"""F&O LinReg channel scanner — 1h / 4h boundary (long) and breakout (short) setups."""
from __future__ import annotations

import math
from datetime import datetime
from typing import Any, Literal, Optional

from app.services.fetcher import _aggregate_candles, _compute_adx, _ema
from app.services.fo_scanner import FO_SCANNER_EXCLUDE, RSI_LENGTH, filter_fo_stock_results
from app.services.rsi import compute_wilder_rsi_series

LINREG_LENGTH = {"1h": 100, "4h": 100}
LINREG_UPPER_MULT = 2.0
LINREG_LOWER_MULT = 2.0
CHANNEL_PROXIMITY_PCT = 0.1
CHANNEL_BREAK_BUFFER_PCT = 0.35
CHANNEL_MIDLINE_INNER = 0.35
CHANNEL_MIDLINE_OUTER = 0.65
MTF_ALERT_MAX_BARS_SINCE_TRIGGER = 2
SWING_PIVOT_BARS = 2
MTF_MIN_BARS = {"1h": 100, "4h": 100}
LINREG_SCANNER_KEYS = {"1h": "fo_scanner_1h", "4h": "fo_scanner_4h"}
MTF_SCAN_TIMEFRAMES = ("1h", "4h")


def normalize_mtf_timeframes(timeframes: Optional[tuple[str, ...]] = None) -> tuple[str, ...]:
    """Return ordered 1h/4h subset; empty tuple when nothing valid is selected."""
    if timeframes is None:
        return MTF_SCAN_TIMEFRAMES
    selected: list[str] = []
    for tf in timeframes:
        norm = str(tf or "").strip().lower()
        if norm in MTF_SCAN_TIMEFRAMES and norm not in selected:
            selected.append(norm)
    return tuple(selected)


def is_1h_mtf_aligned_with_direction(
    chain_overview: dict[str, Any],
    direction: str,
) -> bool:
    """15m entry must align with 1h EMA stack (bullish for long, bearish for short)."""
    snap = chain_overview.get(LINREG_SCANNER_KEYS["1h"]) or {}
    if snap.get("status") != "ok":
        return False
    ema_stack = str(snap.get("ema_stack") or "")
    if direction == "long":
        return ema_stack == "Above"
    if direction == "short":
        return ema_stack == "Below"
    return False


def _safe_float(value: Any) -> Optional[float]:
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _find_local_pivots(values: list[float], kind: str, left_right: int = SWING_PIVOT_BARS) -> list[tuple[int, float]]:
    if len(values) < (left_right * 2 + 1):
        return []
    pivots: list[tuple[int, float]] = []
    for idx in range(left_right, len(values) - left_right):
        window = values[idx - left_right : idx + left_right + 1]
        val = values[idx]
        if kind == "high" and val >= max(window):
            pivots.append((idx, val))
        elif kind == "low" and val <= min(window):
            pivots.append((idx, val))
    return pivots


def _build_rsi_series(closes: list[float], period: int = RSI_LENGTH) -> list[Optional[float]]:
    return compute_wilder_rsi_series(closes, period)


def _calc_linreg_slope(source: list[float], length: int) -> tuple[Optional[float], Optional[float], Optional[float]]:
    """Pine LinReg calcSlope: source[0] is the current bar."""
    if length <= 1 or len(source) < length:
        return None, None, None

    sum_x = 0.0
    sum_y = 0.0
    sum_x_sqr = 0.0
    sum_xy = 0.0
    for i in range(length):
        val = source[-(i + 1)]
        per = float(i + 1)
        sum_x += per
        sum_y += val
        sum_x_sqr += per * per
        sum_xy += val * per

    denom = length * sum_x_sqr - sum_x * sum_x
    if denom == 0:
        return None, None, None

    slope = (length * sum_xy - sum_x * sum_y) / denom
    average = sum_y / length
    intercept = average - slope * sum_x / length + slope
    return slope, average, intercept


def _calc_linreg_deviation(
    closes: list[float],
    highs: list[float],
    lows: list[float],
    length: int,
    slope: float,
    average: float,
    intercept: float,
) -> tuple[float, float, float, float]:
    """Pine LinReg calcDev using close/high/low arrays with [0] = current bar."""
    periods = length - 1
    da_y = intercept + slope * periods / 2.0
    val = intercept
    std_dev_acc = 0.0
    dsxx = 0.0
    dsyy = 0.0
    dsxy = 0.0
    up_dev = 0.0
    dn_dev = 0.0

    for j in range(periods + 1):
        close_j = closes[-(j + 1)]
        high_j = highs[-(j + 1)]
        low_j = lows[-(j + 1)]

        price = high_j - val
        if price > up_dev:
            up_dev = price
        price = val - low_j
        if price > dn_dev:
            dn_dev = price

        price = close_j
        dxt = price - average
        dyt = val - da_y
        price -= val
        std_dev_acc += price * price
        dsxx += dxt * dxt
        dsyy += dyt * dyt
        dsxy += dxt * dyt
        val += slope

    std_dev = math.sqrt(std_dev_acc / (periods if periods else 1))
    if dsxx == 0 or dsyy == 0:
        pearson_r = 0.0
    else:
        pearson_r = dsxy / math.sqrt(dsxx * dsyy)
    return std_dev, pearson_r, up_dev, dn_dev


def _linear_regression_channel(
    candles: list[dict[str, Any]],
    length: int,
    *,
    upper_mult: float = LINREG_UPPER_MULT,
    lower_mult: float = LINREG_LOWER_MULT,
) -> dict[str, Optional[float]]:
    """TradingView Linear Regression Channel bounds at the current bar."""
    if len(candles) < length:
        return {"upper": None, "lower": None, "mid": None, "pearson_r": None, "std_dev": None, "slope": None}

    window = candles[-length:]
    closes = [_safe_float(c.get("close")) or 0.0 for c in window]
    highs = [_safe_float(c.get("high")) or 0.0 for c in window]
    lows = [_safe_float(c.get("low")) or 0.0 for c in window]

    slope, average, intercept = _calc_linreg_slope(closes, length)
    if slope is None or average is None or intercept is None:
        return {"upper": None, "lower": None, "mid": None, "pearson_r": None, "std_dev": None, "slope": None}

    std_dev, pearson_r, _up_dev, _dn_dev = _calc_linreg_deviation(
        closes,
        highs,
        lows,
        length,
        slope,
        average,
        intercept,
    )
    end_price = intercept
    upper = end_price + upper_mult * std_dev
    lower = end_price - lower_mult * std_dev
    return {
        "upper": upper,
        "lower": lower,
        "mid": end_price,
        "pearson_r": pearson_r,
        "std_dev": std_dev,
        "slope": slope,
    }


def _distance_pct(price: float, level: float) -> float:
    if not level:
        return 0.0
    return (price - level) / level * 100.0


def _near_level(price: float, level: Optional[float], tolerance_pct: float = CHANNEL_PROXIMITY_PCT) -> bool:
    if level is None or level <= 0:
        return False
    return abs(_distance_pct(price, level)) <= tolerance_pct


def _channel_position_pct(price: float, lower: Optional[float], upper: Optional[float]) -> Optional[float]:
    if lower is None or upper is None or upper <= lower:
        return None
    return (price - lower) / (upper - lower)


def _is_channel_midline_zone(
    price: float,
    lower: Optional[float],
    upper: Optional[float],
) -> bool:
    """True when price sits in the channel mid zone (not near either rail)."""
    pos = _channel_position_pct(price, lower, upper)
    if pos is None:
        return False
    if _near_level(price, lower) or _near_level(price, upper):
        return False
    return CHANNEL_MIDLINE_INNER <= pos <= CHANNEL_MIDLINE_OUTER


def _detect_rsi_swing_low_bd(closes: list[float]) -> dict[str, Any]:
    rsi_series = _build_rsi_series(closes)
    pivot_points = [
        (idx, px, float(rsi_series[idx]))
        for idx, px in _find_local_pivots(closes, "low")
        if rsi_series[idx] is not None
    ]
    if len(pivot_points) < 2:
        return {"detected": False, "detail": "Need 2+ RSI swing lows", "rsi_now": None}
    _prev_idx, prev_price, prev_rsi = pivot_points[-2]
    _now_idx, now_price, now_rsi = pivot_points[-1]
    if now_price < prev_price * 0.9995 and now_rsi > prev_rsi + 0.5:
        return {
            "detected": True,
            "detail": f"RSI swing low BD: price {prev_price:.2f}→{now_price:.2f}, RSI {prev_rsi:.1f}→{now_rsi:.1f}",
            "rsi_now": round(now_rsi, 1),
        }
    return {
        "detected": False,
        "detail": f"Latest swing low RSI {now_rsi:.1f} @ {now_price:.2f} — no bullish BD",
        "rsi_now": round(now_rsi, 1),
    }


def _detect_rsi_swing_high_bo(closes: list[float]) -> dict[str, Any]:
    rsi_series = _build_rsi_series(closes)
    pivot_points = [
        (idx, px, float(rsi_series[idx]))
        for idx, px in _find_local_pivots(closes, "high")
        if rsi_series[idx] is not None
    ]
    if len(pivot_points) < 2:
        return {"detected": False, "detail": "Need 2+ RSI swing highs", "rsi_now": None}
    _prev_idx, prev_price, prev_rsi = pivot_points[-2]
    _now_idx, now_price, now_rsi = pivot_points[-1]
    if now_price > prev_price * 1.0005 and now_rsi < prev_rsi - 0.5:
        return {
            "detected": True,
            "detail": f"RSI swing high BO: price {prev_price:.2f}→{now_price:.2f}, RSI {prev_rsi:.1f}→{now_rsi:.1f}",
            "rsi_now": round(now_rsi, 1),
        }
    return {
        "detected": False,
        "detail": f"Latest swing high RSI {now_rsi:.1f} @ {now_price:.2f} — no bearish BO",
        "rsi_now": round(now_rsi, 1),
    }


def _channel_bd_flags(
    price: float,
    channel: dict[str, Optional[float]],
    candles: list[dict[str, Any]],
    *,
    channel_label: str = "LinReg",
) -> dict[str, Any]:
    """Long setup: price at channel lower boundary."""
    upper = channel.get("upper")
    lower = channel.get("lower")
    if lower is None or upper is None:
        return {"at_band": False, "detail": "Channel n/a", "channel_status": "unknown"}

    prev_close = _safe_float(candles[-2].get("close")) if len(candles) >= 2 else price
    dist_lower = _distance_pct(price, lower)
    at_lower = _near_level(price, lower)
    reclaimed = (
        prev_close is not None
        and prev_close < lower * (1 - CHANNEL_BREAK_BUFFER_PCT / 100)
        and price >= lower
    )
    if reclaimed:
        return {
            "at_band": True,
            "detail": f"{channel_label} BD reclaim @ lower {lower:.2f}",
            "channel_status": "reclaim",
            "channel_lower": round(lower, 2),
            "channel_upper": round(upper, 2),
            "dist_lower_pct": round(dist_lower, 2),
        }
    if at_lower and not _is_channel_midline_zone(price, lower, upper):
        return {
            "at_band": True,
            "detail": f"{channel_label} BD @ lower {lower:.2f} ({dist_lower:+.2f}%)",
            "channel_status": "near_lower",
            "channel_lower": round(lower, 2),
            "channel_upper": round(upper, 2),
            "dist_lower_pct": round(dist_lower, 2),
        }
    if _is_channel_midline_zone(price, lower, upper):
        return {
            "at_band": False,
            "detail": f"{channel_label} mid-channel — no band touch",
            "channel_status": "midline",
            "channel_lower": round(lower, 2),
            "channel_upper": round(upper, 2),
            "dist_lower_pct": round(dist_lower, 2),
        }
    return {
        "at_band": False,
        "detail": f"Away from {channel_label} lower ({dist_lower:+.2f}% from {lower:.2f})",
        "channel_status": "away",
        "channel_lower": round(lower, 2),
        "channel_upper": round(upper, 2),
        "dist_lower_pct": round(dist_lower, 2),
    }


def _channel_bo_flags(
    price: float,
    channel: dict[str, Optional[float]],
    candles: list[dict[str, Any]],
    *,
    channel_label: str = "LinReg",
) -> dict[str, Any]:
    """Short setup: price breaks out above channel upper band."""
    upper = channel.get("upper")
    lower = channel.get("lower")
    if upper is None or lower is None:
        return {"breakout": False, "detail": "Channel n/a", "channel_status": "unknown"}

    prev_close = _safe_float(candles[-2].get("close")) if len(candles) >= 2 else price
    dist_upper = _distance_pct(price, upper)
    fresh_breakout = prev_close is not None and prev_close <= upper and price > upper
    holding_above = price > upper * (1 + CHANNEL_BREAK_BUFFER_PCT / 100)
    at_upper = _near_level(price, upper) and price <= upper * (1 + CHANNEL_BREAK_BUFFER_PCT / 100)

    if _is_channel_midline_zone(price, lower, upper):
        return {
            "breakout": False,
            "detail": f"{channel_label} mid-channel — no band touch",
            "channel_status": "midline",
            "channel_lower": round(lower, 2),
            "channel_upper": round(upper, 2),
            "dist_upper_pct": round(dist_upper, 2),
        }
    if fresh_breakout:
        return {
            "breakout": True,
            "detail": f"{channel_label} BO breakout above {upper:.2f}",
            "channel_status": "breakout",
            "channel_lower": round(lower, 2),
            "channel_upper": round(upper, 2),
            "dist_upper_pct": round(dist_upper, 2),
        }
    if holding_above or price > upper:
        return {
            "breakout": True,
            "detail": f"{channel_label} BO above upper {upper:.2f} ({dist_upper:+.2f}%)",
            "channel_status": "above_upper",
            "channel_lower": round(lower, 2),
            "channel_upper": round(upper, 2),
            "dist_upper_pct": round(dist_upper, 2),
        }
    if at_upper:
        return {
            "breakout": True,
            "detail": f"{channel_label} BO @ upper {upper:.2f} ({dist_upper:+.2f}%)",
            "channel_status": "near_upper",
            "channel_lower": round(lower, 2),
            "channel_upper": round(upper, 2),
            "dist_upper_pct": round(dist_upper, 2),
        }
    return {
        "breakout": False,
        "detail": f"Below {channel_label} upper ({dist_upper:+.2f}% from {upper:.2f})",
        "channel_status": "below_upper",
        "channel_lower": round(lower, 2),
        "channel_upper": round(upper, 2),
        "dist_upper_pct": round(dist_upper, 2),
    }


def score_linreg_channel_scanner(
    intraday_candles: list[dict[str, Any]],
    symbol: str,
    *,
    timeframe_minutes: int,
    timeframe_label: str,
    chain_overview: Optional[dict[str, Any]] = None,
    preaggregated_candles: Optional[list[dict[str, Any]]] = None,
) -> dict[str, Any]:
    """Evaluate LinReg BD (long) and LinReg BO (short) independently on 1h or 4h candles."""
    _ = chain_overview
    if preaggregated_candles is not None:
        candles = preaggregated_candles
    else:
        candles = _aggregate_candles(intraday_candles, timeframe_minutes)
    min_bars = MTF_MIN_BARS.get(timeframe_label, max(12, 600 // max(timeframe_minutes, 1)))
    if len(candles) < min_bars:
        return {
            "status": "insufficient_data",
            "symbol": symbol.upper(),
            "timeframe": timeframe_label,
            "min_bars": min_bars,
            "bars_available": len(candles),
        }

    closes = [_safe_float(c.get("close")) or 0.0 for c in candles]
    current_price = closes[-1]
    prev_close = closes[-2] if len(closes) >= 2 else current_price
    change_pct = ((current_price - prev_close) / prev_close * 100) if prev_close else 0.0

    linreg_length = LINREG_LENGTH.get(timeframe_label, 100)
    channel = _linear_regression_channel(candles, linreg_length)
    adx = _compute_adx(candles, 14)
    ema_20 = _ema(closes, 20)[-1] if len(closes) >= 20 else current_price
    ema_50 = _ema(closes, 50)[-1] if len(closes) >= 50 else ema_20

    channel_bd = _channel_bd_flags(current_price, channel, candles)
    channel_bo = _channel_bo_flags(current_price, channel, candles)
    rsi_low_bd = _detect_rsi_swing_low_bd(closes)
    rsi_high_bo = _detect_rsi_swing_high_bo(closes)

    long_bd_pass = bool(channel_bd.get("at_band")) and bool(rsi_low_bd.get("detected"))
    short_bo_pass = bool(channel_bo.get("breakout")) and bool(rsi_high_bo.get("detected"))

    scan_ts = candles[-1].get("ts")
    scan_time = scan_ts.isoformat() if isinstance(scan_ts, datetime) else None

    return {
        "status": "ok",
        "symbol": symbol.upper(),
        "timeframe": timeframe_label,
        "scan_time": scan_time,
        "ltp": round(current_price, 2),
        "change_pct": round(change_pct, 2),
        "long_bd_pass": long_bd_pass,
        "short_bo_pass": short_bo_pass,
        "channel_bd_ok": bool(channel_bd.get("at_band")),
        "channel_bo_ok": bool(channel_bo.get("breakout")),
        "rsi_swing_low_bd_ok": bool(rsi_low_bd.get("detected")),
        "rsi_swing_high_bo_ok": bool(rsi_high_bo.get("detected")),
        "channel_bd_detail": channel_bd.get("detail"),
        "channel_bo_detail": channel_bo.get("detail"),
        "rsi_swing_low_bd_detail": rsi_low_bd.get("detail"),
        "rsi_swing_high_bo_detail": rsi_high_bo.get("detail"),
        "channel_lower": channel_bd.get("channel_lower") or channel_bo.get("channel_lower"),
        "channel_upper": channel_bd.get("channel_upper") or channel_bo.get("channel_upper"),
        "channel_mid": channel.get("mid"),
        "channel_pearson_r": channel.get("pearson_r"),
        "linreg_length": linreg_length,
        "channel_bd_status": channel_bd.get("channel_status"),
        "channel_bo_status": channel_bo.get("channel_status"),
        "rsi_14": rsi_low_bd.get("rsi_now") or rsi_high_bo.get("rsi_now"),
        "adx_14": adx,
        "ema_20": round(ema_20, 2),
        "ema_50": round(ema_50, 2),
        "ema_stack": "Above" if ema_20 > ema_50 else "Below",
    }


def build_fo_scanner_mtf_snapshots(
    symbol: str,
    chain_overview: dict[str, Any],
    intraday_candles: list[dict[str, Any]],
    *,
    candles_4h: Optional[list[dict[str, Any]]] = None,
) -> dict[str, dict[str, Any]]:
    """Build 1h and 4h LinReg snapshots for one F&O symbol."""
    if str(symbol).upper() in FO_SCANNER_EXCLUDE:
        return {}
    return {
        "1h": score_linreg_channel_scanner(
            intraday_candles,
            symbol,
            timeframe_minutes=60,
            timeframe_label="1h",
            chain_overview=chain_overview,
        ),
        "4h": score_linreg_channel_scanner(
            intraday_candles,
            symbol,
            timeframe_minutes=240,
            timeframe_label="4h",
            chain_overview=chain_overview,
            preaggregated_candles=candles_4h,
        ),
    }


def scan_linreg_fo_setups(
    chain_results: list[dict],
    *,
    setup_kind: Literal["bd", "bo"],
    only_both_pass: bool = True,
    timeframes: Optional[tuple[str, ...]] = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Scan full F&O universe on 1h and 4h for LinReg BD or BO + RSI swing setups."""
    scan_timeframes = normalize_mtf_timeframes(timeframes)
    rows: list[dict[str, Any]] = []
    stats = {
        "universe": 0,
        "scanned_ok": 0,
        "insufficient_data": 0,
        "matches_1h": 0,
        "matches_4h": 0,
    }

    for result in filter_fo_stock_results(chain_results):
        stats["universe"] += 1
        overview = result.get("chain_overview") or {}
        sym = str(result.get("symbol") or overview.get("symbol") or "").upper()

        for timeframe in scan_timeframes:
            snap = overview.get(LINREG_SCANNER_KEYS[timeframe]) or {}
            if snap.get("status") == "insufficient_data":
                stats["insufficient_data"] += 1
                continue
            if snap.get("status") != "ok":
                continue

            stats["scanned_ok"] += 1
            passed = bool(snap.get("long_bd_pass")) if setup_kind == "bd" else bool(snap.get("short_bo_pass"))
            if only_both_pass and not passed:
                continue

            if passed:
                if timeframe == "1h":
                    stats["matches_1h"] += 1
                else:
                    stats["matches_4h"] += 1

            scan_time = snap.get("scan_time") or "—"
            rows.append(
                {
                    "symbol": snap.get("symbol") or sym,
                    "timeframe": timeframe,
                    "side": "BUY" if setup_kind == "bd" else "SELL",
                    "passed": passed,
                    "ltp": snap.get("ltp"),
                    "change_pct": snap.get("change_pct"),
                    "scan_time": scan_time,
                    "channel_lower": snap.get("channel_lower"),
                    "channel_upper": snap.get("channel_upper"),
                    "channel_mid": snap.get("channel_mid"),
                    "linreg_bd_ok" if setup_kind == "bd" else "linreg_bo_ok": (
                        snap.get("channel_bd_ok") if setup_kind == "bd" else snap.get("channel_bo_ok")
                    ),
                    "rsi_swing_low_bd_ok" if setup_kind == "bd" else "rsi_swing_high_bo_ok": (
                        snap.get("rsi_swing_low_bd_ok") if setup_kind == "bd" else snap.get("rsi_swing_high_bo_ok")
                    ),
                    "channel_detail": snap.get("channel_bd_detail") if setup_kind == "bd" else snap.get("channel_bo_detail"),
                    "rsi_detail": snap.get("rsi_swing_low_bd_detail") if setup_kind == "bd" else snap.get("rsi_swing_high_bo_detail"),
                    "rsi_14": snap.get("rsi_14"),
                    "adx_14": snap.get("adx_14"),
                    "ema_stack": snap.get("ema_stack"),
                    "pearson_r": snap.get("channel_pearson_r"),
                }
            )

    rows.sort(
        key=lambda r: (
            0 if r.get("passed") else 1,
            str(r.get("timeframe") or ""),
            str(r.get("symbol") or ""),
        )
    )
    return rows, stats


# Backward-compatible alias used in tests
score_channel_rsi_scanner = score_linreg_channel_scanner
