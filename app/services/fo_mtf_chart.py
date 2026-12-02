"""Rich 4h MTF chart rendering for Telegram alerts (price + channels + RSI)."""
from __future__ import annotations

import io
import logging
from typing import Any, Optional

from app.services.fo_scanner import RSI_LENGTH
from app.services.fo_scanner_channel_combo import (
    _detect_rsi_trendline_bd_from_series,
    _detect_rsi_trendline_bo_from_series,
    _indexed_rsi_pivots,
    _trendline_value_at,
)
from app.services.fo_scanner_mtf import (
    LINREG_LENGTH,
    LINREG_LOWER_MULT,
    LINREG_UPPER_MULT,
    _build_rsi_series,
    _calc_linreg_deviation,
    _calc_linreg_slope,
    _detect_rsi_swing_high_bo,
    _detect_rsi_swing_low_bd,
    _find_local_pivots,
    _safe_float,
)
from app.services.fo_scanner_parallel import PARALLEL_LOOKBACK, _swing_parallel_channel

logger = logging.getLogger(__name__)

CHART_TAIL_BARS = 60
CHART_MIN_BARS = 130


def _fetch_4h_candles(symbol: str) -> list[dict[str, Any]]:
    try:
        from app.services.aggregated_candle_cache import load_aggregated_candles
        from app.services.fetcher import get_instrument_key

        instrument_key = get_instrument_key(symbol)
        candles = load_aggregated_candles(instrument_key, 240)
        if len(candles) > CHART_MIN_BARS:
            return candles[-CHART_MIN_BARS:]
        return candles
    except Exception as exc:
        logger.debug("MTF chart candle load failed for %s: %s", symbol, exc)
        return []


def _linreg_channel_series(
    candles: list[dict[str, Any]],
    *,
    length: int,
    tail: int = CHART_TAIL_BARS,
) -> tuple[list[Any], list[float], list[float], list[float]]:
    """TradingView-style LinReg channel: parallel upper/lower rails over the regression window."""
    if len(candles) < length:
        return [], [], [], []

    reg_window = candles[-length:]
    closes = [_safe_float(c.get("close")) or 0.0 for c in reg_window]
    highs = [_safe_float(c.get("high")) or 0.0 for c in reg_window]
    lows = [_safe_float(c.get("low")) or 0.0 for c in reg_window]

    slope, average, intercept = _calc_linreg_slope(closes, length)
    if slope is None or average is None or intercept is None:
        return [], [], [], []

    std_dev, _, _, _ = _calc_linreg_deviation(closes, highs, lows, length, slope, average, intercept)

    reg_start = len(candles) - length
    plot_start = max(reg_start, len(candles) - tail)
    times: list[Any] = []
    mids: list[float] = []
    uppers: list[float] = []
    lowers: list[float] = []

    for abs_i in range(plot_start, len(candles)):
        pos = abs_i - reg_start
        bars_from_current = (length - 1) - pos
        mid = float(intercept) + float(slope) * bars_from_current
        upper = mid + LINREG_UPPER_MULT * std_dev
        lower = mid - LINREG_LOWER_MULT * std_dev
        times.append(candles[abs_i].get("ts"))
        mids.append(mid)
        uppers.append(upper)
        lowers.append(lower)

    return times, mids, uppers, lowers


def _parallel_band_series(
    candles: list[dict[str, Any]],
    *,
    lookback: int,
    tail: int = CHART_TAIL_BARS,
) -> tuple[list[Any], list[float], list[float]]:
    if len(candles) < 20:
        return [], [], []
    effective = min(len(candles), lookback)
    window_start = len(candles) - effective
    par = _swing_parallel_channel(candles, lookback)
    h1_idx = par.get("anchor_high_1_idx")
    h2_idx = par.get("anchor_high_2_idx")
    low_idx = par.get("anchor_low_idx")
    h1_px = _safe_float(par.get("anchor_high_1_px"))
    h2_px = _safe_float(par.get("anchor_high_2_px"))
    low_px = _safe_float(par.get("anchor_low_px"))
    slope = _safe_float(par.get("slope"))
    if (
        h1_idx is None
        or h2_idx is None
        or low_idx is None
        or h1_px is None
        or h2_px is None
        or low_px is None
        or slope is None
    ):
        return [], [], []

    h1_abs = window_start + int(h1_idx)
    h2_abs = window_start + int(h2_idx)
    low_abs = window_start + int(low_idx)
    start = max(window_start, len(candles) - tail)
    times: list[Any] = []
    uppers: list[float] = []
    lowers: list[float] = []
    for abs_i in range(start, len(candles)):
        # Upper rail through both swing highs; lower rail parallel through swing low anchor.
        upper = float(h1_px) + float(slope) * (abs_i - h1_abs)
        lower = float(low_px) + float(slope) * (abs_i - low_abs)
        times.append(candles[abs_i].get("ts"))
        uppers.append(upper)
        lowers.append(lower)
    return times, uppers, lowers


def _plot_candlesticks(ax, candles: list[dict[str, Any]], *, zorder: int = 4) -> None:
    import matplotlib.dates as mdates
    from matplotlib.patches import Rectangle

    if not candles:
        return

    times = [c.get("ts") for c in candles]
    if len(times) >= 2:
        step = mdates.date2num(times[1]) - mdates.date2num(times[0])
        width = max(step * 0.55, 0.08)
    else:
        width = 0.15

    for candle in candles:
        ts = candle.get("ts")
        if ts is None:
            continue
        o = _safe_float(candle.get("open"))
        h = _safe_float(candle.get("high"))
        l = _safe_float(candle.get("low"))
        c = _safe_float(candle.get("close"))
        if None in (o, h, l, c):
            continue
        x = mdates.date2num(ts)
        bullish = c >= o
        color = "#22c55e" if bullish else "#ef4444"
        ax.plot([x, x], [l, h], color=color, linewidth=0.9, zorder=zorder)
        body_bottom = min(o, c)
        body_height = max(abs(c - o), (h - l) * 0.02 if h != l else 0.01)
        ax.add_patch(
            Rectangle(
                (x - width / 2.0, body_bottom),
                width,
                body_height,
                facecolor=color,
                edgecolor=color,
                linewidth=0.6,
                alpha=0.92,
                zorder=zorder + 1,
            )
        )


def _price_pivot_points(closes: list[float], kind: str) -> list[tuple[int, float]]:
    return [(idx, px) for idx, px in _find_local_pivots(closes, kind)]


def _rsi_pivot_markers(
    candles: list[dict[str, Any]],
    closes: list[float],
    rsi_series: list[Optional[float]],
) -> dict[str, Any]:
    """Collect RSI / price pivot pairs for divergence and trendline overlays."""
    price_lows = [
        (idx, px, float(rsi_series[idx]))
        for idx, px in _price_pivot_points(closes, "low")
        if idx < len(rsi_series) and rsi_series[idx] is not None
    ]
    price_highs = [
        (idx, px, float(rsi_series[idx]))
        for idx, px in _price_pivot_points(closes, "high")
        if idx < len(rsi_series) and rsi_series[idx] is not None
    ]
    rsi_lows = _indexed_rsi_pivots(rsi_series, "low")
    rsi_highs = _indexed_rsi_pivots(rsi_series, "high")

    swing_bd = _detect_rsi_swing_low_bd(closes)
    swing_bo = _detect_rsi_swing_high_bo(closes)
    tbo, _ = _detect_rsi_trendline_bo_from_series(rsi_series)
    tbd, _ = _detect_rsi_trendline_bd_from_series(rsi_series)

    def _times(idxs: list[int]) -> list[Any]:
        return [candles[i].get("ts") for i in idxs if 0 <= i < len(candles)]

    div_low_pair = price_lows[-2:] if len(price_lows) >= 2 else []
    div_high_pair = price_highs[-2:] if len(price_highs) >= 2 else []
    tbo_pair = rsi_lows[-2:] if len(rsi_lows) >= 2 else []
    tbd_pair = rsi_highs[-2:] if len(rsi_highs) >= 2 else []

    return {
        "swing_bd": swing_bd,
        "swing_bo": swing_bo,
        "tbo": tbo,
        "tbd": tbd,
        "div_low_pair": div_low_pair,
        "div_high_pair": div_high_pair,
        "tbo_pair": tbo_pair,
        "tbd_pair": tbd_pair,
        "rsi_lows": rsi_lows,
        "rsi_highs": rsi_highs,
    }


def render_mtf_setup_chart_png(row: dict[str, Any], candles: Optional[list[dict[str, Any]]] = None) -> Optional[bytes]:
    """Render price + LinReg/Parallel channels + RSI panel with trigger markers."""
    symbol = str(row.get("symbol") or "").upper()
    if not symbol:
        return None

    if candles is None:
        candles = _fetch_4h_candles(symbol)
    if len(candles) < 20:
        return None

    try:
        import matplotlib

        matplotlib.use("Agg")
        import matplotlib.dates as mdates
        import matplotlib.pyplot as plt
        from matplotlib.gridspec import GridSpec
    except ImportError:
        return None

    tf_label = str(row.get("timeframe") or "4h")
    linreg_len = LINREG_LENGTH.get(tf_label, 100)
    par_lookback = PARALLEL_LOOKBACK.get(tf_label, 120)

    display = candles[-CHART_TAIL_BARS:] if len(candles) > CHART_TAIL_BARS else candles
    offset = len(candles) - len(display)
    times = [c.get("ts") for c in display]
    closes = [_safe_float(c.get("close")) or 0.0 for c in display]
    full_closes = [_safe_float(c.get("close")) or 0.0 for c in candles]
    rsi_full = _build_rsi_series(full_closes, RSI_LENGTH)
    rsi_display = rsi_full[offset:]

    lr_t, lr_mid, lr_up, lr_lo = _linreg_channel_series(candles, length=linreg_len, tail=CHART_TAIL_BARS)
    par_t, par_up, par_lo = _parallel_band_series(candles, lookback=par_lookback, tail=CHART_TAIL_BARS)
    markers = _rsi_pivot_markers(candles, full_closes, rsi_full)

    channel_trigger = str(row.get("channel_trigger") or "")
    rsi_trigger = str(row.get("rsi_trigger") or "")
    signal = str(row.get("signal") or "").upper()

    fig = plt.figure(figsize=(11, 7.5), facecolor="#0e1117")
    gs = GridSpec(2, 1, figure=fig, height_ratios=[2.3, 1.0], hspace=0.08)
    ax_price = fig.add_subplot(gs[0])
    ax_rsi = fig.add_subplot(gs[1], sharex=ax_price)

    for ax in (ax_price, ax_rsi):
        ax.set_facecolor("#0e1117")
        ax.tick_params(colors="#94a3b8", labelsize=8)
        for spine in ax.spines.values():
            spine.set_color("#334155")
        ax.grid(True, alpha=0.12, color="#64748b")

    if lr_t and lr_up and lr_lo:
        ax_price.fill_between(lr_t, lr_lo, lr_up, color="#6366f1", alpha=0.08, zorder=1)
        ax_price.plot(lr_t, lr_up, color="#60a5fa", linestyle="-", linewidth=1.3, alpha=0.95, label="LinReg upper", zorder=2)
        ax_price.plot(lr_t, lr_lo, color="#f87171", linestyle="-", linewidth=1.3, alpha=0.95, label="LinReg lower", zorder=2)
        ax_price.plot(lr_t, lr_mid, color="#a78bfa", linestyle="--", linewidth=0.9, alpha=0.7, label="LinReg mid", zorder=2)
    if par_t:
        ax_price.plot(par_t, par_up, color="#fb923c", linestyle="--", linewidth=1.1, alpha=0.85, label="Parallel upper", zorder=3)
        ax_price.plot(par_t, par_lo, color="#4ade80", linestyle="--", linewidth=1.1, alpha=0.85, label="Parallel lower", zorder=3)

    _plot_candlesticks(ax_price, display, zorder=5)

    # Price pivots for active divergence
    show_bull_div = bool(row.get("rsi_bullish_bd")) or "bull div" in rsi_trigger.lower()
    show_bear_div = bool(row.get("rsi_bearish_bo")) or "bear div" in rsi_trigger.lower()
    if show_bull_div and markers["div_low_pair"]:
        t_mark = [candles[p[0]].get("ts") for p in markers["div_low_pair"]]
        px = [p[1] for p in markers["div_low_pair"]]
        ax_price.scatter(t_mark, px, color="#22c55e", s=55, zorder=6, marker="o", label="Price lows (bull div)")
        ax_price.plot(t_mark, px, color="#38bdf8", linewidth=1.4, zorder=6, label="Price bull div line")
        for i, (idx, p, _r) in enumerate(markers["div_low_pair"]):
            ax_price.annotate(
                f"L{i+1} {p:.1f}",
                (candles[idx].get("ts"), p),
                textcoords="offset points",
                xytext=(0, 8 if i == 0 else -12),
                ha="center",
                color="#86efac",
                fontsize=7,
            )
    if show_bear_div and markers["div_high_pair"]:
        t_mark = [candles[p[0]].get("ts") for p in markers["div_high_pair"]]
        px = [p[1] for p in markers["div_high_pair"]]
        ax_price.scatter(t_mark, px, color="#ef4444", s=55, zorder=6, marker="o", label="Price highs (bear div)")
        ax_price.plot(t_mark, px, color="#38bdf8", linewidth=1.4, zorder=6, label="Price bear div line")
        for i, (idx, p, _r) in enumerate(markers["div_high_pair"]):
            ax_price.annotate(
                f"H{i+1} {p:.1f}",
                (candles[idx].get("ts"), p),
                textcoords="offset points",
                xytext=(0, 10 if i == 0 else -12),
                ha="center",
                color="#fca5a5",
                fontsize=7,
            )

    if "BO" in channel_trigger.upper() or row.get("parallel_bo") or row.get("linreg_bo"):
        ax_price.scatter([times[-1]], [closes[-1]], color="#facc15", s=70, marker="*", zorder=7, label="Channel BO")

    ax_price.set_title(
        f"{symbol} · {tf_label} · {row.get('strategy')} · {signal}",
        color="white",
        fontsize=11,
        pad=8,
    )
    ax_price.legend(
        facecolor="#1e293b",
        edgecolor="#334155",
        labelcolor="white",
        fontsize=7,
        loc="upper left",
        ncol=2,
    )

    rsi_times = times
    rsi_vals = [float(v) if v is not None else float("nan") for v in rsi_display]
    ax_rsi.plot(rsi_times, rsi_vals, color="#f472b6", linewidth=1.5, label="RSI 14")
    ax_rsi.axhline(70, color="#64748b", linestyle=":", linewidth=0.8, alpha=0.7)
    ax_rsi.axhline(30, color="#64748b", linestyle=":", linewidth=0.8, alpha=0.7)
    ax_rsi.set_ylim(0, 100)

    # RSI swing markers
    for idx, val in markers["rsi_lows"][-4:]:
        if offset <= idx < len(candles):
            ax_rsi.scatter([candles[idx].get("ts")], [val], color="#22c55e", s=28, zorder=5)
    for idx, val in markers["rsi_highs"][-4:]:
        if offset <= idx < len(candles):
            ax_rsi.scatter([candles[idx].get("ts")], [val], color="#ef4444", s=28, zorder=5)

    show_tbo = bool(row.get("rsi_trendline_bo")) or "T-BO" in rsi_trigger.upper()
    show_tbd = bool(row.get("rsi_trendline_bd")) or "T-BD" in rsi_trigger.upper()

    if show_tbo and len(markers["tbo_pair"]) == 2:
        (i1, r1), (i2, r2) = markers["tbo_pair"]
        t1, t2 = candles[i1].get("ts"), candles[i2].get("ts")
        ax_rsi.plot([t1, t2], [r1, r2], color="#22c55e", linewidth=1.4, label="RSI T-BO line")
        cur_i = len(rsi_full) - 1
        line_cur = _trendline_value_at(i1, r1, i2, r2, cur_i)
        if line_cur is not None and cur_i >= i2:
            ax_rsi.plot([t2, times[-1]], [r2, line_cur], color="#22c55e", linestyle=":", linewidth=1.0, alpha=0.8)

    if show_tbd and len(markers["tbd_pair"]) == 2:
        (i1, r1), (i2, r2) = markers["tbd_pair"]
        t1, t2 = candles[i1].get("ts"), candles[i2].get("ts")
        ax_rsi.plot([t1, t2], [r1, r2], color="#ef4444", linewidth=1.4, label="RSI T-BD line")
        cur_i = len(rsi_full) - 1
        line_cur = _trendline_value_at(i1, r1, i2, r2, cur_i)
        if line_cur is not None and cur_i >= i2:
            ax_rsi.plot([t2, times[-1]], [r2, line_cur], color="#ef4444", linestyle=":", linewidth=1.0, alpha=0.8)

    if show_bull_div and len(markers["div_low_pair"]) == 2:
        (i1, _p1, r1), (i2, _p2, r2) = markers["div_low_pair"]
        ax_rsi.plot([candles[i1].get("ts"), candles[i2].get("ts")], [r1, r2], color="#86efac", linewidth=1.6, label="RSI bull div")
        ax_rsi.annotate("BD", (candles[i2].get("ts"), r2), color="#86efac", fontsize=8, xytext=(4, 4), textcoords="offset points")

    if show_bear_div and len(markers["div_high_pair"]) == 2:
        (i1, _p1, r1), (i2, _p2, r2) = markers["div_high_pair"]
        ax_rsi.plot([candles[i1].get("ts"), candles[i2].get("ts")], [r1, r2], color="#fca5a5", linewidth=1.6, label="RSI bear div")
        ax_rsi.annotate("BO", (candles[i2].get("ts"), r2), color="#fca5a5", fontsize=8, xytext=(4, -8), textcoords="offset points")

    ax_rsi.legend(facecolor="#1e293b", edgecolor="#334155", labelcolor="white", fontsize=7, loc="upper left")
    ax_rsi.xaxis.set_major_formatter(mdates.DateFormatter("%d-%b"))
    fig.autofmt_xdate(rotation=0)

    trigger_line = f"Channel: {channel_trigger or '—'}  |  RSI: {rsi_trigger or '—'}"
    caption_lines = [
        f"Setup: {row.get('rule') or '—'}",
        trigger_line,
        f"LTP: {row.get('ltp')} | Chg: {row.get('change_pct')}% | RSI: {row.get('rsi_14')} | EMA: {row.get('ema_stack')}",
    ]
    if row.get("ema_conflict"):
        caption_lines.append(f"⚠ EMA {row.get('ema_stack')} vs {signal}")
    fig.text(0.02, 0.01, "\n".join(caption_lines), color="#cbd5e1", fontsize=8, va="bottom")

    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=120, bbox_inches="tight", facecolor=fig.get_facecolor())
    plt.close(fig)
    buf.seek(0)
    return buf.read()
