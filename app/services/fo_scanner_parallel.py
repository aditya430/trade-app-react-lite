"""F&O swing-based parallel channel scanner — 1h / 4h BD/BO + RSI swing setups."""
from __future__ import annotations

from datetime import datetime
from typing import Any, Literal, Optional

from app.services.fetcher import _aggregate_candles, _compute_adx, _ema
from app.services.fo_scanner import FO_SCANNER_EXCLUDE, filter_fo_stock_results
from app.services.fo_scanner_mtf import (
    MTF_MIN_BARS,
    SWING_PIVOT_BARS,
    _channel_bd_flags,
    _channel_bo_flags,
    _detect_rsi_swing_high_bo,
    _detect_rsi_swing_low_bd,
    _distance_pct,
    _find_local_pivots,
    _safe_float,
    CHANNEL_MIDLINE_INNER,
    CHANNEL_PROXIMITY_PCT,
    normalize_mtf_timeframes,
)

PARALLEL_LOOKBACK = {"1h": 200, "4h": 120}
PARALLEL_MIN_ANCHOR_SPAN = 5
PARALLEL_MAX_OUTSIDE_PCT = 5.0
PARALLEL_SCANNER_KEYS = {"1h": "fo_scanner_parallel_1h", "4h": "fo_scanner_parallel_4h"}
CHANNEL_LABEL = "Parallel"


def _empty_channel() -> dict[str, Optional[float]]:
    return {
        "upper": None,
        "lower": None,
        "mid": None,
        "slope": None,
        "upper_pivot_count": None,
        "lower_pivot_count": None,
        "anchor_high_1_idx": None,
        "anchor_high_2_idx": None,
        "anchor_high_1_px": None,
        "anchor_high_2_px": None,
        "anchor_low_idx": None,
        "anchor_low_px": None,
        "channel_selection": None,
    }


def _pick_parallel_lower_anchor(
    pivot_lows: list[tuple[int, float]],
    h1_idx: int,
    h2_idx: int,
    current_idx: int,
) -> tuple[int, float]:
    """Parallel lower rail: deepest swing low between upper anchors (TV-style width)."""
    lows_between = [p for p in pivot_lows if h1_idx <= p[0] <= h2_idx]
    if lows_between:
        return min(lows_between, key=lambda item: item[1])
    lows_after_h1 = [p for p in pivot_lows if h1_idx <= p[0] <= current_idx]
    if lows_after_h1:
        return min(lows_after_h1, key=lambda item: item[1])
    return min(pivot_lows, key=lambda item: item[1])


def _build_parallel_channel_from_high_pair(
    *,
    h1_idx: int,
    h1_px: float,
    h2_idx: int,
    h2_px: float,
    pivot_lows: list[tuple[int, float]],
    current_idx: int,
    current_price: float,
) -> Optional[dict[str, Optional[float]]]:
    if h2_idx <= h1_idx or not pivot_lows:
        return None

    slope = (h2_px - h1_px) / (h2_idx - h1_idx)
    upper = h2_px + slope * (current_idx - h2_idx)

    low_idx, low_px = _pick_parallel_lower_anchor(pivot_lows, h1_idx, h2_idx, current_idx)
    lower = low_px + slope * (current_idx - low_idx)

    if lower >= upper:
        low_idx, low_px = pivot_lows[-1]
        lower = low_px + slope * (current_idx - low_idx)
    if lower >= upper:
        return None

    return {
        "upper": upper,
        "lower": lower,
        "mid": (upper + lower) / 2.0,
        "slope": slope,
        "anchor_high_1_idx": h1_idx,
        "anchor_high_2_idx": h2_idx,
        "anchor_high_1_px": h1_px,
        "anchor_high_2_px": h2_px,
        "anchor_low_idx": low_idx,
        "anchor_low_px": low_px,
        "channel_selection": "dominant",
    }


def _select_dominant_high_pair(
    pivot_highs: list[tuple[int, float]],
) -> Optional[tuple[int, float, int, float]]:
    """Pick the two most significant swing highs (by price), ordered in time."""
    if len(pivot_highs) < 2:
        return None

    ranked = sorted(pivot_highs, key=lambda item: (-item[1], item[0]))
    top: list[tuple[int, float]] = []
    for idx, px in ranked:
        if top and abs(top[-1][1] - px) < 1e-9:
            continue
        top.append((idx, px))
        if len(top) >= 2:
            break

    if len(top) >= 2:
        (h1_idx, h1_px), (h2_idx, h2_px) = sorted(top, key=lambda item: item[0])
        if h2_idx - h1_idx >= PARALLEL_MIN_ANCHOR_SPAN:
            return h1_idx, h1_px, h2_idx, h2_px

    best_pair: Optional[tuple[int, float, int, float]] = None
    best_score = float("-inf")
    for i, (h1_idx, h1_px) in enumerate(pivot_highs[:-1]):
        for h2_idx, h2_px in pivot_highs[i + 1 :]:
            if h2_idx - h1_idx < PARALLEL_MIN_ANCHOR_SPAN:
                continue
            score = float(h2_idx - h1_idx) + (h1_px + h2_px) * 0.02
            if score > best_score:
                best_score = score
                best_pair = (h1_idx, h1_px, h2_idx, h2_px)
    return best_pair


def _score_parallel_channel_fit(price: float, channel: dict[str, Optional[float]]) -> float:
    """Prefer structural channels where price sits near an upper/lower rail (not midline)."""
    upper = channel.get("upper")
    lower = channel.get("lower")
    h1_idx = channel.get("anchor_high_1_idx")
    h2_idx = channel.get("anchor_high_2_idx")
    if upper is None or lower is None or upper <= lower or h1_idx is None or h2_idx is None:
        return float("-inf")

    span_bars = float(int(h2_idx) - int(h1_idx))
    width = float(upper - lower)

    if lower <= price <= upper:
        pos = (price - lower) / width
        band_proximity = min(pos, 1.0 - pos)
        if band_proximity <= 0.15:
            band_bonus = 50_000.0
        elif band_proximity <= CHANNEL_MIDLINE_INNER:
            band_bonus = 10_000.0
        elif band_proximity <= 0.5:
            band_bonus = -band_proximity * 5_000.0
        else:
            band_bonus = -10_000.0
        return 1_000_000.0 + band_bonus + span_bars * 25.0 + width * 0.01

    if price < lower:
        outside = -_distance_pct(price, lower)
        if outside > PARALLEL_MAX_OUTSIDE_PCT:
            return float("-inf")
        return span_bars * 10.0 - outside

    outside = _distance_pct(price, upper)
    if outside > PARALLEL_MAX_OUTSIDE_PCT:
        return float("-inf")
    if outside <= CHANNEL_PROXIMITY_PCT:
        return 500_000.0 + span_bars * 25.0 - outside
    return span_bars * 10.0 - outside


def _iter_parallel_channel_candidates(
    pivot_highs: list[tuple[int, float]],
    pivot_lows: list[tuple[int, float]],
    *,
    current_idx: int,
    current_price: float,
) -> list[dict[str, Optional[float]]]:
    candidates: list[dict[str, Optional[float]]] = []
    for i, (h1_idx, h1_px) in enumerate(pivot_highs[:-1]):
        for h2_idx, h2_px in pivot_highs[i + 1 :]:
            if h2_idx - h1_idx < PARALLEL_MIN_ANCHOR_SPAN:
                continue
            channel = _build_parallel_channel_from_high_pair(
                h1_idx=h1_idx,
                h1_px=h1_px,
                h2_idx=h2_idx,
                h2_px=h2_px,
                pivot_lows=pivot_lows,
                current_idx=current_idx,
                current_price=current_price,
            )
            if channel is not None:
                candidates.append(channel)
    return candidates


def _pick_best_parallel_channel(
    candidates: list[dict[str, Optional[float]]],
    price: float,
) -> Optional[dict[str, Optional[float]]]:
    if not candidates:
        return None
    best = max(candidates, key=lambda ch: _score_parallel_channel_fit(price, ch))
    if _score_parallel_channel_fit(price, best) == float("-inf"):
        return None
    return best


def _swing_parallel_channel(
    candles: list[dict[str, Any]],
    lookback: int,
) -> dict[str, Optional[float]]:
    """Dominant parallel channel: significant swing-high pair, not just the last two."""
    if len(candles) < max(PARALLEL_MIN_ANCHOR_SPAN * 4, 40):
        return _empty_channel()

    effective_lookback = min(len(candles), lookback)
    window = candles[-effective_lookback:]
    highs = [_safe_float(c.get("high")) or 0.0 for c in window]
    lows = [_safe_float(c.get("low")) or 0.0 for c in window]
    current_price = _safe_float(window[-1].get("close")) or highs[-1]
    current_idx = len(window) - 1

    pivot_highs = _find_local_pivots(highs, "high", SWING_PIVOT_BARS)
    pivot_lows = _find_local_pivots(lows, "low", SWING_PIVOT_BARS)
    if len(pivot_highs) < 2 or not pivot_lows:
        return {
            **_empty_channel(),
            "upper_pivot_count": len(pivot_highs),
            "lower_pivot_count": len(pivot_lows),
        }

    selected = _select_dominant_high_pair(pivot_highs)
    candidates = _iter_parallel_channel_candidates(
        pivot_highs,
        pivot_lows,
        current_idx=current_idx,
        current_price=current_price,
    )
    best_channel = _pick_best_parallel_channel(candidates, current_price)

    if best_channel is not None and selected is not None:
        h1_idx, _, h2_idx, _ = selected
        if (
            best_channel.get("anchor_high_1_idx") == h1_idx
            and best_channel.get("anchor_high_2_idx") == h2_idx
        ):
            best_channel["channel_selection"] = "dominant"
        else:
            best_channel["channel_selection"] = "price_fit"

    if best_channel is None and selected is not None:
        h1_idx, h1_px, h2_idx, h2_px = selected
        best_channel = _build_parallel_channel_from_high_pair(
            h1_idx=h1_idx,
            h1_px=h1_px,
            h2_idx=h2_idx,
            h2_px=h2_px,
            pivot_lows=pivot_lows,
            current_idx=current_idx,
            current_price=current_price,
        )
        if best_channel is not None:
            best_channel["channel_selection"] = "dominant"

    if best_channel is None:
        h1_idx, h1_px = pivot_highs[-2]
        h2_idx, h2_px = pivot_highs[-1]
        best_channel = _build_parallel_channel_from_high_pair(
            h1_idx=h1_idx,
            h1_px=h1_px,
            h2_idx=h2_idx,
            h2_px=h2_px,
            pivot_lows=pivot_lows,
            current_idx=current_idx,
            current_price=current_price,
        )
        if best_channel is not None:
            best_channel["channel_selection"] = "recent_fallback"

    if best_channel is None:
        return {
            **_empty_channel(),
            "upper_pivot_count": len(pivot_highs),
            "lower_pivot_count": len(pivot_lows),
        }

    return {
        **best_channel,
        "upper_pivot_count": len(pivot_highs),
        "lower_pivot_count": len(pivot_lows),
    }


def score_parallel_channel_scanner(
    intraday_candles: list[dict[str, Any]],
    symbol: str,
    *,
    timeframe_minutes: int,
    timeframe_label: str,
    chain_overview: Optional[dict[str, Any]] = None,
    preaggregated_candles: Optional[list[dict[str, Any]]] = None,
) -> dict[str, Any]:
    """Evaluate parallel-channel BD (long) and BO (short) on 1h or 4h candles."""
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
            "channel_type": "parallel",
            "min_bars": min_bars,
            "bars_available": len(candles),
        }

    closes = [_safe_float(c.get("close")) or 0.0 for c in candles]
    current_price = closes[-1]
    prev_close = closes[-2] if len(closes) >= 2 else current_price
    change_pct = ((current_price - prev_close) / prev_close * 100) if prev_close else 0.0

    lookback = PARALLEL_LOOKBACK.get(timeframe_label, 100)
    channel = _swing_parallel_channel(candles, lookback)
    if channel.get("upper") is None or channel.get("lower") is None:
        return {
            "status": "insufficient_data",
            "symbol": symbol.upper(),
            "timeframe": timeframe_label,
            "channel_type": "parallel",
            "min_bars": min_bars,
            "bars_available": len(candles),
            "detail": "Need 2+ swing highs and 1+ swing low for parallel channel",
        }

    adx = _compute_adx(candles, 14)
    ema_20 = _ema(closes, 20)[-1] if len(closes) >= 20 else current_price
    ema_50 = _ema(closes, 50)[-1] if len(closes) >= 50 else ema_20

    channel_bd = _channel_bd_flags(current_price, channel, candles, channel_label=CHANNEL_LABEL)
    channel_bo = _channel_bo_flags(current_price, channel, candles, channel_label=CHANNEL_LABEL)
    rsi_low_bd = _detect_rsi_swing_low_bd(closes)
    rsi_high_bo = _detect_rsi_swing_high_bo(closes)

    anchor_detail = "Dominant parallel channel"
    if channel.get("anchor_high_1_px") is not None and channel.get("anchor_high_2_px") is not None:
        anchor_detail = (
            f"Highs {channel['anchor_high_1_px']:.2f}→{channel['anchor_high_2_px']:.2f} "
            f"(bars {channel.get('anchor_high_1_idx')}→{channel.get('anchor_high_2_idx')}), "
            f"low {channel.get('anchor_low_px') or '—'}, "
            f"{channel.get('channel_selection') or 'dominant'}"
        )

    long_bd_pass = bool(channel_bd.get("at_band")) and bool(rsi_low_bd.get("detected"))
    short_bo_pass = bool(channel_bo.get("breakout")) and bool(rsi_high_bo.get("detected"))

    scan_ts = candles[-1].get("ts")
    scan_time = scan_ts.isoformat() if isinstance(scan_ts, datetime) else None

    return {
        "status": "ok",
        "symbol": symbol.upper(),
        "timeframe": timeframe_label,
        "channel_type": "parallel",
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
        "channel_slope": channel.get("slope"),
        "parallel_lookback": lookback,
        "channel_anchor_detail": anchor_detail,
        "channel_bd_status": channel_bd.get("channel_status"),
        "channel_bo_status": channel_bo.get("channel_status"),
        "rsi_14": rsi_low_bd.get("rsi_now") or rsi_high_bo.get("rsi_now"),
        "adx_14": adx,
        "ema_20": round(ema_20, 2),
        "ema_50": round(ema_50, 2),
        "ema_stack": "Above" if ema_20 > ema_50 else "Below",
    }


def build_fo_scanner_parallel_snapshots(
    symbol: str,
    chain_overview: dict[str, Any],
    intraday_candles: list[dict[str, Any]],
    *,
    candles_4h: Optional[list[dict[str, Any]]] = None,
) -> dict[str, dict[str, Any]]:
    """Build 1h and 4h swing parallel-channel snapshots for one F&O symbol."""
    if str(symbol).upper() in FO_SCANNER_EXCLUDE:
        return {}
    return {
        "1h": score_parallel_channel_scanner(
            intraday_candles,
            symbol,
            timeframe_minutes=60,
            timeframe_label="1h",
            chain_overview=chain_overview,
        ),
        "4h": score_parallel_channel_scanner(
            intraday_candles,
            symbol,
            timeframe_minutes=240,
            timeframe_label="4h",
            chain_overview=chain_overview,
            preaggregated_candles=candles_4h,
        ),
    }


def scan_parallel_fo_setups(
    chain_results: list[dict],
    *,
    setup_kind: Literal["bd", "bo"],
    only_both_pass: bool = True,
    timeframes: Optional[tuple[str, ...]] = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Scan full F&O universe on 1h and 4h for parallel-channel BD or BO + RSI swing setups."""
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
            snap = overview.get(PARALLEL_SCANNER_KEYS[timeframe]) or {}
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
                    "parallel_bd_ok" if setup_kind == "bd" else "parallel_bo_ok": (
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
                    "channel_slope": snap.get("channel_slope"),
                    "channel_anchor_detail": snap.get("channel_anchor_detail"),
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
