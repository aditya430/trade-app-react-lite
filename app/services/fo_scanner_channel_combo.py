"""Combined LinReg OR parallel channel signals with RSI trendline / divergence / failure rules."""
from __future__ import annotations

from datetime import datetime
from typing import Any, Literal, Optional

from app.services.fetcher import _aggregate_candles, _ema
from app.services.fo_scanner import (
    FO_SCANNER_EXCLUDE,
    RSI_LENGTH,
    filter_fo_stock_results,
)
from app.services.fo_scanner_mtf import (
    LINREG_LENGTH,
    MTF_MIN_BARS,
    SWING_PIVOT_BARS,
    _build_rsi_series,
    _channel_bd_flags,
    _channel_bo_flags,
    _detect_rsi_swing_high_bo,
    _detect_rsi_swing_low_bd,
    _linear_regression_channel,
    _safe_float,
    normalize_mtf_timeframes,
)
from app.services.fo_scanner_parallel import (
    CHANNEL_LABEL as PARALLEL_LABEL,
    PARALLEL_LOOKBACK,
    _swing_parallel_channel,
)

COMBO_SCANNER_KEYS = {"1h": "fo_scanner_channel_combo_1h", "4h": "fo_scanner_channel_combo_4h"}
RSI_FLAT_MAX_DELTA = 2.5
RSI_TRENDLINE_BREAK_BUFFER = 0.05
LINREG_LABEL = "LinReg"


def _trendline_value_at(x1: int, y1: float, x2: int, y2: float, x: int) -> Optional[float]:
    if x2 == x1:
        return None
    slope = (y2 - y1) / (x2 - x1)
    return y1 + slope * (x - x1)


def _indexed_rsi_pivots(rsi_series: list[Optional[float]], kind: str) -> list[tuple[int, float]]:
    """Swing highs/lows on the RSI line at original bar indices."""
    lr = SWING_PIVOT_BARS
    if len(rsi_series) < lr * 2 + 1:
        return []
    pivots: list[tuple[int, float]] = []
    for idx in range(lr, len(rsi_series) - lr):
        val = rsi_series[idx]
        if val is None:
            continue
        window: list[float] = []
        valid = True
        for j in range(idx - lr, idx + lr + 1):
            neighbor = rsi_series[j]
            if neighbor is None:
                valid = False
                break
            window.append(float(neighbor))
        if not valid:
            continue
        rsi_val = float(val)
        if kind == "high" and rsi_val >= max(window):
            pivots.append((idx, rsi_val))
        elif kind == "low" and rsi_val <= min(window):
            pivots.append((idx, rsi_val))
    return pivots


def _detect_rsi_trendline_bo_from_series(rsi_series: list[Optional[float]]) -> tuple[bool, str]:
    """RSI breaks above trendline connecting the last two RSI swing lows."""
    lows = _indexed_rsi_pivots(rsi_series, "low")
    if len(lows) < 2:
        return False, "Need 2+ RSI swing lows for trendline BO"
    i1, r1 = lows[-2]
    i2, r2 = lows[-1]
    cur_i = len(rsi_series) - 1
    prev_i = cur_i - 1
    if prev_i < 0:
        return False, ""
    cur = rsi_series[cur_i]
    prev = rsi_series[prev_i]
    if cur is None or prev is None:
        return False, ""
    line_cur = _trendline_value_at(i1, r1, i2, r2, cur_i)
    line_prev = _trendline_value_at(i1, r1, i2, r2, prev_i)
    if line_cur is None or line_prev is None:
        return False, ""
    buf = RSI_TRENDLINE_BREAK_BUFFER
    if prev <= line_prev + buf and cur > line_cur + buf:
        return (
            True,
            f"RSI trendline BO: broke above lows line ({r1:.1f}@{i1}→{r2:.1f}@{i2}), "
            f"RSI {prev:.1f}→{cur:.1f} vs line {line_cur:.1f}",
        )
    return False, f"RSI {cur:.1f} vs lows trendline {line_cur:.1f}"


def _detect_rsi_trendline_bd_from_series(rsi_series: list[Optional[float]]) -> tuple[bool, str]:
    """RSI breaks below trendline connecting the last two RSI swing highs."""
    highs = _indexed_rsi_pivots(rsi_series, "high")
    if len(highs) < 2:
        return False, "Need 2+ RSI swing highs for trendline BD"
    i1, r1 = highs[-2]
    i2, r2 = highs[-1]
    cur_i = len(rsi_series) - 1
    prev_i = cur_i - 1
    if prev_i < 0:
        return False, ""
    cur = rsi_series[cur_i]
    prev = rsi_series[prev_i]
    if cur is None or prev is None:
        return False, ""
    line_cur = _trendline_value_at(i1, r1, i2, r2, cur_i)
    line_prev = _trendline_value_at(i1, r1, i2, r2, prev_i)
    if line_cur is None or line_prev is None:
        return False, ""
    buf = RSI_TRENDLINE_BREAK_BUFFER
    if prev >= line_prev - buf and cur < line_cur - buf:
        return (
            True,
            f"RSI trendline BD: broke below highs line ({r1:.1f}@{i1}→{r2:.1f}@{i2}), "
            f"RSI {prev:.1f}→{cur:.1f} vs line {line_cur:.1f}",
        )
    return False, f"RSI {cur:.1f} vs highs trendline {line_cur:.1f}"


def _detect_rsi_trendline_bo(closes: list[float]) -> tuple[bool, str]:
    return _detect_rsi_trendline_bo_from_series(_build_rsi_series(closes, RSI_LENGTH))


def _detect_rsi_trendline_bd(closes: list[float]) -> tuple[bool, str]:
    return _detect_rsi_trendline_bd_from_series(_build_rsi_series(closes, RSI_LENGTH))


def _detect_upper_breakout_failure(
    candles: list[dict[str, Any]],
    upper: Optional[float],
) -> tuple[bool, str]:
    """Price exceeded upper, red candle formed, close back inside channel."""
    if upper is None or upper <= 0 or len(candles) < 2:
        return False, ""
    saw_above = False
    for bar in candles[-6:]:
        o = _safe_float(bar.get("open"))
        c = _safe_float(bar.get("close"))
        h = _safe_float(bar.get("high"))
        if o is None or c is None or h is None:
            continue
        if h > upper:
            saw_above = True
        if saw_above and c < o and c <= upper:
            return True, f"Upper BO fail: red close {c:.2f} re-entered below {upper:.2f}"
    return False, ""


def _detect_lower_breakdown_failure(
    candles: list[dict[str, Any]],
    lower: Optional[float],
) -> tuple[bool, str]:
    """Price broke below lower, green candle formed, close back inside channel."""
    if lower is None or lower <= 0 or len(candles) < 2:
        return False, ""
    saw_below = False
    for bar in candles[-6:]:
        o = _safe_float(bar.get("open"))
        c = _safe_float(bar.get("close"))
        l = _safe_float(bar.get("low"))
        if o is None or c is None or l is None:
            continue
        if l < lower:
            saw_below = True
        if saw_below and c > o and c >= lower:
            return True, f"Lower BD fail: green close {c:.2f} re-entered above {lower:.2f}"
    return False, ""


def _detect_rsi_flat(closes: list[float]) -> tuple[bool, str]:
    rsi_series = _build_rsi_series(closes, RSI_LENGTH)
    vals = [v for v in rsi_series[-4:] if v is not None]
    if len(vals) < 2:
        return False, ""
    delta = abs(vals[-1] - vals[0])
    if delta <= RSI_FLAT_MAX_DELTA:
        return True, f"RSI flat Δ{delta:.1f} over {len(vals)} bars"
    return False, ""


def _channel_pair_state(
    candles: list[dict[str, Any]],
    *,
    linreg_length: int,
    parallel_lookback: int,
    price: float,
) -> dict[str, Any]:
    linreg = _linear_regression_channel(candles, linreg_length)
    parallel = _swing_parallel_channel(candles, parallel_lookback)

    linreg_bd = _channel_bd_flags(price, linreg, candles, channel_label=LINREG_LABEL)
    linreg_bo = _channel_bo_flags(price, linreg, candles, channel_label=LINREG_LABEL)
    par_bd = _channel_bd_flags(price, parallel, candles, channel_label=PARALLEL_LABEL)
    par_bo = _channel_bo_flags(price, parallel, candles, channel_label=PARALLEL_LABEL)

    linreg_upper = _safe_float(linreg.get("upper"))
    linreg_lower = _safe_float(linreg.get("lower"))
    par_upper = _safe_float(parallel.get("upper"))
    par_lower = _safe_float(parallel.get("lower"))

    linreg_bo_fail, linreg_bo_fail_detail = _detect_upper_breakout_failure(candles, linreg_upper)
    par_bo_fail, par_bo_fail_detail = _detect_upper_breakout_failure(candles, par_upper)
    linreg_bd_fail, linreg_bd_fail_detail = _detect_lower_breakdown_failure(candles, linreg_lower)
    par_bd_fail, par_bd_fail_detail = _detect_lower_breakdown_failure(candles, par_lower)

    breakdown = (
        (linreg_lower is not None and price < linreg_lower)
        or (par_lower is not None and price < par_lower)
    )

    return {
        "linreg_upper": linreg_upper,
        "linreg_lower": linreg_lower,
        "parallel_upper": par_upper,
        "parallel_lower": par_lower,
        "bo_active": bool(linreg_bo.get("breakout")) or bool(par_bo.get("breakout")),
        "bd_active": bool(linreg_bd.get("at_band")) or bool(par_bd.get("at_band")) or breakdown,
        "bo_fail": linreg_bo_fail or par_bo_fail,
        "bd_fail": linreg_bd_fail or par_bd_fail,
        "linreg_bo": bool(linreg_bo.get("breakout")),
        "parallel_bo": bool(par_bo.get("breakout")),
        "linreg_bd": bool(linreg_bd.get("at_band")),
        "parallel_bd": bool(par_bd.get("at_band")),
        "breakdown": breakdown,
        "bo_fail_detail": linreg_bo_fail_detail or par_bo_fail_detail or "",
        "bd_fail_detail": linreg_bd_fail_detail or par_bd_fail_detail or "",
    }


def _join_trigger_flags(flags: list[str]) -> str:
    return ", ".join(flags) if flags else "—"


def _bo_active_flags(channel: dict[str, Any]) -> list[str]:
    flags: list[str] = []
    if channel.get("linreg_bo"):
        flags.append("LinReg BO")
    if channel.get("parallel_bo"):
        flags.append("Par BO")
    return flags


def _bd_active_flags(channel: dict[str, Any]) -> list[str]:
    flags: list[str] = []
    if channel.get("linreg_bd"):
        flags.append("LinReg BD")
    if channel.get("parallel_bd"):
        flags.append("Par BD")
    if channel.get("breakdown"):
        flags.append("Breakdown")
    return flags


def _evaluate_combo_signals(
    *,
    channel: dict[str, Any],
    rsi_trendline_bo: bool,
    rsi_trendline_bd: bool,
    rsi_flat: bool,
    rsi_bullish_bd: bool,
    rsi_bearish_bo: bool,
    rsi_detail: dict[str, str],
) -> dict[str, Any]:
    """Apply either-or LinReg/parallel rules; return primary signal + all hits."""
    hits: list[dict[str, str]] = []

    if channel["bo_active"] and (rsi_trendline_bo or rsi_bullish_bd):
        if rsi_trendline_bo:
            rule = "Channel BO + RSI trendline BO"
            rsi_trigger = "RSI T-BO"
        else:
            rule = "Channel BO + RSI bullish divergence"
            rsi_trigger = "RSI bull div"
        hits.append(
            {
                "signal": "long",
                "strength": "final",
                "rule": rule,
                "channel_trigger": _join_trigger_flags(_bo_active_flags(channel)),
                "rsi_trigger": rsi_trigger,
            }
        )
    if channel["bo_fail"] and (rsi_bullish_bd or rsi_bearish_bo):
        rsi_parts: list[str] = []
        if rsi_bullish_bd:
            rsi_parts.append("RSI bull div")
        if rsi_bearish_bo:
            rsi_parts.append("RSI bear div")
        hits.append(
            {
                "signal": "short",
                "strength": "final",
                "rule": "Channel BO fail + RSI BD/divergence",
                "channel_trigger": "BO fail",
                "rsi_trigger": _join_trigger_flags(rsi_parts),
            }
        )
    if channel["bd_active"] and (rsi_trendline_bd or rsi_bearish_bo):
        if rsi_trendline_bd:
            rule = "Channel BD/breakdown + RSI trendline BD"
            rsi_trigger = "RSI T-BD"
        else:
            rule = "Channel BD/breakdown + RSI bearish divergence"
            rsi_trigger = "RSI bear div"
        hits.append(
            {
                "signal": "short",
                "strength": "final",
                "rule": rule,
                "channel_trigger": _join_trigger_flags(_bd_active_flags(channel)),
                "rsi_trigger": rsi_trigger,
            }
        )
    if channel["bd_fail"] and (rsi_bearish_bo or rsi_bullish_bd):
        rsi_parts = []
        if rsi_bearish_bo:
            rsi_parts.append("RSI bear div")
        if rsi_bullish_bd:
            rsi_parts.append("RSI bull div")
        hits.append(
            {
                "signal": "long",
                "strength": "final",
                "rule": "Channel BD fail + RSI BO/divergence",
                "channel_trigger": "BD fail",
                "rsi_trigger": _join_trigger_flags(rsi_parts),
            }
        )
    if channel["bo_active"] and (rsi_flat or rsi_bullish_bd or rsi_bearish_bo):
        rsi_parts = []
        if rsi_flat:
            rsi_parts.append("RSI flat")
        if rsi_bullish_bd:
            rsi_parts.append("RSI bull div")
        if rsi_bearish_bo:
            rsi_parts.append("RSI bear div")
        hits.append(
            {
                "signal": "short",
                "strength": "watch",
                "rule": "Channel BO + RSI flat/BD/BO (watch short)",
                "channel_trigger": _join_trigger_flags(_bo_active_flags(channel)),
                "rsi_trigger": _join_trigger_flags(rsi_parts),
            }
        )
    if channel["bd_active"] and (rsi_flat or rsi_bearish_bo or rsi_bullish_bd):
        rsi_parts = []
        if rsi_flat:
            rsi_parts.append("RSI flat")
        if rsi_bearish_bo:
            rsi_parts.append("RSI bear div")
        if rsi_bullish_bd:
            rsi_parts.append("RSI bull div")
        hits.append(
            {
                "signal": "long",
                "strength": "watch",
                "rule": "Channel BD + RSI flat/BO/BD (watch long)",
                "channel_trigger": _join_trigger_flags(_bd_active_flags(channel)),
                "rsi_trigger": _join_trigger_flags(rsi_parts),
            }
        )

    primary = None
    for strength in ("final", "watch"):
        for hit in hits:
            if hit["strength"] == strength:
                primary = hit
                break
        if primary:
            break

    return {
        "hits": hits,
        "signal": primary["signal"] if primary else "neutral",
        "strength": primary["strength"] if primary else None,
        "rule": primary["rule"] if primary else "",
        "channel_trigger": primary.get("channel_trigger", "") if primary else "",
        "rsi_trigger": primary.get("rsi_trigger", "") if primary else "",
        "rsi_trendline_bo": rsi_trendline_bo,
        "rsi_trendline_bd": rsi_trendline_bd,
        "rsi_flat": rsi_flat,
        "rsi_bullish_bd": rsi_bullish_bd,
        "rsi_bearish_bo": rsi_bearish_bo,
        "rsi_trendline_bo_detail": rsi_detail.get("trendline_bo", ""),
        "rsi_trendline_bd_detail": rsi_detail.get("trendline_bd", ""),
        "rsi_flat_detail": rsi_detail.get("flat", ""),
        "rsi_bullish_bd_detail": rsi_detail.get("bullish_bd", ""),
        "rsi_bearish_bo_detail": rsi_detail.get("bearish_bo", ""),
    }


def _channel_from_combo_snapshot(row: dict[str, Any]) -> dict[str, Any]:
    """Rebuild channel flags from a cached combo snapshot (legacy rows omit triggers)."""
    linreg_bo = bool(row.get("linreg_bo"))
    parallel_bo = bool(row.get("parallel_bo"))
    linreg_bd = bool(row.get("linreg_bd"))
    parallel_bd = bool(row.get("parallel_bd"))
    return {
        "linreg_bo": linreg_bo,
        "parallel_bo": parallel_bo,
        "linreg_bd": linreg_bd,
        "parallel_bd": parallel_bd,
        "bo_active": linreg_bo or parallel_bo,
        "bd_active": linreg_bd or parallel_bd,
        "bo_fail": bool(row.get("bo_fail") or row.get("channel_bo_fail")),
        "bd_fail": bool(row.get("bd_fail") or row.get("channel_bd_fail")),
        "breakdown": False,
    }


def resolve_combo_display_fields(row: dict[str, Any]) -> dict[str, Any]:
    """Fill channel_trigger, rsi_trigger, and ema_conflict for display (incl. stale cache)."""
    channel_trigger = str(row.get("channel_trigger") or "").strip()
    rsi_trigger = str(row.get("rsi_trigger") or "").strip()
    ema_conflict = row.get("ema_conflict")

    if not channel_trigger or not rsi_trigger:
        combo = _evaluate_combo_signals(
            channel=_channel_from_combo_snapshot(row),
            rsi_trendline_bo=bool(row.get("rsi_trendline_bo")),
            rsi_trendline_bd=bool(row.get("rsi_trendline_bd")),
            rsi_flat=bool(row.get("rsi_flat")),
            rsi_bullish_bd=bool(row.get("rsi_bullish_bd")),
            rsi_bearish_bo=bool(row.get("rsi_bearish_bo")),
            rsi_detail={},
        )
        rule = str(row.get("rule") or "")
        matched = next((hit for hit in combo.get("hits", []) if hit.get("rule") == rule), None)
        source = matched or combo
        channel_trigger = channel_trigger or str(source.get("channel_trigger") or "").strip()
        rsi_trigger = rsi_trigger or str(source.get("rsi_trigger") or "").strip()

    if ema_conflict is None:
        signal = str(row.get("signal") or "neutral")
        ema_stack = str(row.get("ema_stack") or "")
        ema_conflict = row.get("strength") == "final" and (
            (signal == "long" and ema_stack == "Below") or (signal == "short" and ema_stack == "Above")
        )

    return {
        "channel_trigger": channel_trigger or "—",
        "rsi_trigger": rsi_trigger or "—",
        "ema_conflict": bool(ema_conflict),
    }


def score_channel_combo_scanner(
    intraday_candles: list[dict[str, Any]],
    symbol: str,
    *,
    timeframe_minutes: int,
    timeframe_label: str,
    preaggregated_candles: Optional[list[dict[str, Any]]] = None,
) -> dict[str, Any]:
    """LinReg OR parallel channel combined with RSI rules on 1h/4h."""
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
    price = closes[-1]
    prev_close = closes[-2] if len(closes) >= 2 else price
    change_pct = ((price - prev_close) / prev_close * 100) if prev_close else 0.0

    channel = _channel_pair_state(
        candles,
        linreg_length=LINREG_LENGTH.get(timeframe_label, 100),
        parallel_lookback=PARALLEL_LOOKBACK.get(timeframe_label, 100),
        price=price,
    )

    rsi_tbo, tbo_detail = _detect_rsi_trendline_bo(closes)
    rsi_tbd, tbd_detail = _detect_rsi_trendline_bd(closes)
    rsi_flat, flat_detail = _detect_rsi_flat(closes)
    swing_bd = _detect_rsi_swing_low_bd(closes)
    swing_bo = _detect_rsi_swing_high_bo(closes)
    rsi_bullish_bd = bool(swing_bd.get("detected"))
    rsi_bearish_bo = bool(swing_bo.get("detected"))

    combo = _evaluate_combo_signals(
        channel=channel,
        rsi_trendline_bo=rsi_tbo,
        rsi_trendline_bd=rsi_tbd,
        rsi_flat=rsi_flat,
        rsi_bullish_bd=rsi_bullish_bd,
        rsi_bearish_bo=rsi_bearish_bo,
        rsi_detail={
            "trendline_bo": tbo_detail,
            "trendline_bd": tbd_detail,
            "flat": flat_detail,
            "bullish_bd": str(swing_bd.get("detail") or ""),
            "bearish_bo": str(swing_bo.get("detail") or ""),
        },
    )

    ema_20 = _ema(closes, 20)[-1] if len(closes) >= 20 else price
    ema_50 = _ema(closes, 50)[-1] if len(closes) >= 50 else ema_20
    ema_stack = "Above" if ema_20 > ema_50 else "Below"
    signal = str(combo.get("signal") or "neutral")
    ema_conflict = (
        combo.get("strength") == "final"
        and ((signal == "long" and ema_stack == "Below") or (signal == "short" and ema_stack == "Above"))
    )
    scan_ts = candles[-1].get("ts")
    scan_time = scan_ts.isoformat() if isinstance(scan_ts, datetime) else None
    rsi_now = swing_bd.get("rsi_now") or swing_bo.get("rsi_now")

    return {
        "status": "ok",
        "symbol": symbol.upper(),
        "timeframe": timeframe_label,
        "scan_time": scan_time,
        "ltp": round(price, 2),
        "change_pct": round(change_pct, 2),
        "signal": combo["signal"],
        "strength": combo["strength"],
        "rule": combo["rule"],
        "channel_trigger": combo.get("channel_trigger") or "",
        "rsi_trigger": combo.get("rsi_trigger") or "",
        "hits": combo["hits"],
        "channel_bo_active": channel["bo_active"],
        "channel_bd_active": channel["bd_active"],
        "channel_bo_fail": channel["bo_fail"],
        "channel_bd_fail": channel["bd_fail"],
        "linreg_bo": channel["linreg_bo"],
        "parallel_bo": channel["parallel_bo"],
        "linreg_bd": channel["linreg_bd"],
        "parallel_bd": channel["parallel_bd"],
        "bo_fail_detail": channel["bo_fail_detail"],
        "bd_fail_detail": channel["bd_fail_detail"],
        "linreg_lower": channel["linreg_lower"],
        "linreg_upper": channel["linreg_upper"],
        "parallel_lower": channel["parallel_lower"],
        "parallel_upper": channel["parallel_upper"],
        "rsi_14": rsi_now,
        "rsi_trendline_bo": combo["rsi_trendline_bo"],
        "rsi_trendline_bd": combo["rsi_trendline_bd"],
        "rsi_flat": combo["rsi_flat"],
        "rsi_bullish_bd": combo["rsi_bullish_bd"],
        "rsi_bearish_bo": combo["rsi_bearish_bo"],
        "ema_stack": ema_stack,
        "ema_conflict": ema_conflict,
    }


def build_fo_scanner_channel_combo_snapshots(
    symbol: str,
    intraday_candles: list[dict[str, Any]],
    *,
    candles_4h: Optional[list[dict[str, Any]]] = None,
) -> dict[str, dict[str, Any]]:
    if str(symbol).upper() in FO_SCANNER_EXCLUDE:
        return {}
    return {
        "1h": score_channel_combo_scanner(
            intraday_candles,
            symbol,
            timeframe_minutes=60,
            timeframe_label="1h",
        ),
        "4h": score_channel_combo_scanner(
            intraday_candles,
            symbol,
            timeframe_minutes=240,
            timeframe_label="4h",
            preaggregated_candles=candles_4h,
        ),
    }


def scan_channel_combo_setups(
    chain_results: list[dict],
    *,
    strength_filter: Literal["all", "final", "watch"] = "all",
    direction_filter: Literal["all", "long", "short"] = "all",
    timeframes: Optional[tuple[str, ...]] = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Return combo signals across F&O universe (1h and 4h)."""
    scan_timeframes = normalize_mtf_timeframes(timeframes)
    rows: list[dict[str, Any]] = []
    stats = {"universe": 0, "final_long": 0, "final_short": 0, "watch_long": 0, "watch_short": 0}

    for result in filter_fo_stock_results(chain_results):
        stats["universe"] += 1
        overview = result.get("chain_overview") or {}
        sym = str(result.get("symbol") or "").upper()

        for timeframe in scan_timeframes:
            snap = overview.get(COMBO_SCANNER_KEYS[timeframe]) or {}
            if snap.get("status") != "ok":
                continue
            signal = str(snap.get("signal") or "neutral")
            strength = snap.get("strength")
            if signal == "neutral":
                continue
            if strength_filter != "all" and strength != strength_filter:
                continue
            if direction_filter == "long" and signal != "long":
                continue
            if direction_filter == "short" and signal != "short":
                continue

            key = f"{strength}_{signal}"
            if key in stats:
                stats[key] += 1

            row = {
                "symbol": snap.get("symbol") or sym,
                "timeframe": timeframe,
                "signal": signal,
                "strength": strength,
                "rule": snap.get("rule"),
                "channel_trigger": snap.get("channel_trigger"),
                "rsi_trigger": snap.get("rsi_trigger"),
                "ltp": snap.get("ltp"),
                "change_pct": snap.get("change_pct"),
                "scan_time": snap.get("scan_time"),
                "linreg_bo": snap.get("linreg_bo"),
                "parallel_bo": snap.get("parallel_bo"),
                "linreg_bd": snap.get("linreg_bd"),
                "parallel_bd": snap.get("parallel_bd"),
                "bo_fail": snap.get("channel_bo_fail"),
                "bd_fail": snap.get("channel_bd_fail"),
                "bo_fail_detail": snap.get("bo_fail_detail"),
                "bd_fail_detail": snap.get("bd_fail_detail"),
                "rsi_trendline_bo": snap.get("rsi_trendline_bo"),
                "rsi_trendline_bd": snap.get("rsi_trendline_bd"),
                "rsi_flat": snap.get("rsi_flat"),
                "rsi_bullish_bd": snap.get("rsi_bullish_bd"),
                "rsi_bearish_bo": snap.get("rsi_bearish_bo"),
                "rsi_14": snap.get("rsi_14"),
                "ema_stack": snap.get("ema_stack"),
                "ema_conflict": snap.get("ema_conflict"),
            }
            display = resolve_combo_display_fields(row)
            row["channel_trigger"] = display["channel_trigger"]
            row["rsi_trigger"] = display["rsi_trigger"]
            row["ema_conflict"] = display["ema_conflict"]
            rows.append(row)

    rows.sort(
        key=lambda r: (
            0 if r.get("strength") == "final" else 1,
            0 if r.get("signal") == "long" else 1,
            str(r.get("timeframe") or ""),
            str(r.get("symbol") or ""),
        )
    )
    return rows, stats
