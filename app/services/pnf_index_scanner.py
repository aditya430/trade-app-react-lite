from __future__ import annotations

from dataclasses import asdict, dataclass


from datetime import datetime, time


from typing import Any, Mapping, Optional


from app.services.indicators import compute_ema_values, compute_supertrend


from app.services.pnf_scanner import (
    PnfChart,
    _safe_float,
    build_pnf_from_closes,
    compute_dbs_level,
    compute_dtb_level,
    compute_pnf_vertical_count_targets,
)


from app.services.runtime_state import get_runtime_state, set_runtime_state


PNF_INDEX_SETTINGS_KEY = "pnf_index_scanner_settings_v1"


PNF_INDEX_SNAPSHOT_KEY = "pnf_index_scanner"


@dataclass(frozen=True)
class PnfIndexSettings:
    """Writable strategy settings; values here are safe defaults, not live constants."""

    entry_box_pct: float = 0.03
    entry_reversal_boxes: int = 3
    htf_box_pct: float = 0.25
    htf_reversal_boxes: int = 3
    ema_period: int = 10
    supertrend_period: int = 10
    supertrend_multiplier: float = 3.0
    aligned_lots: int = 2
    unaligned_lots: int = 1
    nifty_lot_size: int = 65
    banknifty_lot_size: int = 30
    fallback_target_1_pct: float = 1.0
    fallback_target_2_pct: float = 2.0
    session_start: str = "09:20"
    session_end: str = "15:15"
    eod_flatten_time: str = "15:20"
    htf_close_time: str = "15:30"
    one_entry_per_column: bool = True
    cooldown_minutes: int = 5
    paper_trading: bool = True
    # No longer enforced in analyze_pnf_index() -- aligned entries always size
    # at aligned_lots. Kept only so previously saved settings dicts still load.
    require_backtest_for_two_lots: bool = False
    backtest_tick_size: float = 0.05
    backtest_slippage_ticks: int = 1
    estimated_cost_per_lot_inr: float = 40.0


def _bounded_float(
    value: Any,
    default: float,
    *,
    minimum: float,
    maximum: float,
) -> float:
    parsed = _safe_float(value)
    if parsed is None:
        return default
    return min(max(float(parsed), minimum), maximum)


def _bounded_int(
    value: Any,
    default: int,
    *,
    minimum: int,
    maximum: int,
) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return default
    return min(max(parsed, minimum), maximum)


def _clock_text(value: Any, default: str) -> str:
    text = str(value or "").strip()
    try:
        datetime.strptime(text, "%H:%M")
    except ValueError:
        return default
    return text


def _as_bool(value: Any, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in {"true", "1", "yes", "on"}:
            return True
        if normalized in {"false", "0", "no", "off"}:
            return False
    if value is None:
        return default
    return bool(value)


def normalize_pnf_index_settings(
    value: Mapping[str, Any] | PnfIndexSettings | None,
) -> PnfIndexSettings:
    """Validate persisted/UI values and return a complete settings object."""
    if isinstance(value, PnfIndexSettings):
        raw: Mapping[str, Any] = asdict(value)
    elif isinstance(value, Mapping):
        raw = value
    else:
        raw = {}
    defaults = PnfIndexSettings()
    return PnfIndexSettings(
        entry_box_pct=_bounded_float(
            raw.get("entry_box_pct"), defaults.entry_box_pct, minimum=0.005, maximum=5.0
        ),
        entry_reversal_boxes=_bounded_int(
            raw.get("entry_reversal_boxes"), defaults.entry_reversal_boxes, minimum=1, maximum=10
        ),
        htf_box_pct=_bounded_float(
            raw.get("htf_box_pct"), defaults.htf_box_pct, minimum=0.01, maximum=10.0
        ),
        htf_reversal_boxes=_bounded_int(
            raw.get("htf_reversal_boxes"), defaults.htf_reversal_boxes, minimum=1, maximum=10
        ),
        ema_period=_bounded_int(raw.get("ema_period"), defaults.ema_period, minimum=2, maximum=200),
        supertrend_period=_bounded_int(
            raw.get("supertrend_period"), defaults.supertrend_period, minimum=2, maximum=200
        ),
        supertrend_multiplier=_bounded_float(
            raw.get("supertrend_multiplier"),
            defaults.supertrend_multiplier,
            minimum=0.1,
            maximum=20.0,
        ),
        aligned_lots=_bounded_int(raw.get("aligned_lots"), defaults.aligned_lots, minimum=1, maximum=20),
        unaligned_lots=_bounded_int(
            raw.get("unaligned_lots"), defaults.unaligned_lots, minimum=1, maximum=20
        ),
        nifty_lot_size=_bounded_int(
            raw.get("nifty_lot_size"), defaults.nifty_lot_size, minimum=1, maximum=1000
        ),
        banknifty_lot_size=_bounded_int(
            raw.get("banknifty_lot_size"), defaults.banknifty_lot_size, minimum=1, maximum=1000
        ),
        fallback_target_1_pct=_bounded_float(
            raw.get("fallback_target_1_pct"), defaults.fallback_target_1_pct, minimum=0.1, maximum=20.0
        ),
        fallback_target_2_pct=_bounded_float(
            raw.get("fallback_target_2_pct"), defaults.fallback_target_2_pct, minimum=0.1, maximum=40.0
        ),
        session_start=_clock_text(raw.get("session_start"), defaults.session_start),
        session_end=_clock_text(raw.get("session_end"), defaults.session_end),
        eod_flatten_time=_clock_text(
            raw.get("eod_flatten_time"), defaults.eod_flatten_time
        ),
        htf_close_time=_clock_text(raw.get("htf_close_time"), defaults.htf_close_time),
        one_entry_per_column=_as_bool(
            raw.get("one_entry_per_column"), defaults.one_entry_per_column
        ),
        cooldown_minutes=_bounded_int(
            raw.get("cooldown_minutes"), defaults.cooldown_minutes, minimum=0, maximum=240
        ),
        paper_trading=_as_bool(raw.get("paper_trading"), defaults.paper_trading),
        require_backtest_for_two_lots=_as_bool(
            raw.get("require_backtest_for_two_lots"),
            defaults.require_backtest_for_two_lots,
        ),
        backtest_tick_size=_bounded_float(
            raw.get("backtest_tick_size"),
            defaults.backtest_tick_size,
            minimum=0.01,
            maximum=10.0,
        ),
        backtest_slippage_ticks=_bounded_int(
            raw.get("backtest_slippage_ticks"),
            defaults.backtest_slippage_ticks,
            minimum=0,
            maximum=20,
        ),
        estimated_cost_per_lot_inr=_bounded_float(
            raw.get("estimated_cost_per_lot_inr"),
            defaults.estimated_cost_per_lot_inr,
            minimum=0.0,
            maximum=1000.0,
        ),
    )


def get_pnf_index_settings() -> PnfIndexSettings:
    payload = get_runtime_state(PNF_INDEX_SETTINGS_KEY, default={})
    return normalize_pnf_index_settings(payload if isinstance(payload, Mapping) else {})


def build_pnf_index_entry_chart(
    closes: list[float],
    settings: PnfIndexSettings | None = None,
) -> PnfChart:
    resolved = settings or get_pnf_index_settings()
    return build_pnf_from_closes(
        closes,
        box_pct=resolved.entry_box_pct,
        reversal_boxes=resolved.entry_reversal_boxes,
    )


def build_pnf_index_htf_chart(
    closes: list[float],
    settings: PnfIndexSettings | None = None,
) -> PnfChart:
    resolved = settings or get_pnf_index_settings()
    return build_pnf_from_closes(
        closes,
        box_pct=resolved.htf_box_pct,
        reversal_boxes=resolved.htf_reversal_boxes,
    )


def pnf_plot_candles(chart: PnfChart) -> list[dict[str, Any]]:
    """Convert PnF plot points into synthetic OHLC rows for PnF indicators."""
    rows: list[dict[str, Any]] = []
    for index, value in enumerate(chart.plot_closes):
        close = float(value)
        open_ = float(chart.plot_closes[index - 1]) if index else close
        rows.append(
            {
                "ts": index,
                "open": open_,
                "high": max(open_, close),
                "low": min(open_, close),
                "close": close,
            }
        )
    return rows


def compute_pnf_index_indicators(
    chart: PnfChart,
    settings: PnfIndexSettings | None = None,
    max_plot_points: int | None = None,
) -> dict[str, Any]:
    """EMA and Supertrend computed only from the configured entry PnF chart."""
    resolved = settings or get_pnf_index_settings()
    plot_chart = chart
    if max_plot_points and len(chart.plot_closes) > max_plot_points:
        plot_chart = PnfChart(
            box_pct=chart.box_pct,
            reversal_boxes=chart.reversal_boxes,
            columns=chart.columns,
            column_type=chart.column_type,
            column_top=chart.column_top,
            column_bottom=chart.column_bottom,
            plot_closes=chart.plot_closes[-max_plot_points:],
        )
    pnf_candles = pnf_plot_candles(plot_chart)
    closes = [float(row["close"]) for row in pnf_candles]
    ema_values = compute_ema_values(closes, resolved.ema_period)
    supertrend_rows = compute_supertrend(
        pnf_candles,
        period=resolved.supertrend_period,
        multiplier=resolved.supertrend_multiplier,
    )
    latest_st = supertrend_rows[-1] if supertrend_rows else {}
    return {
        "pnf_indicator_points": len(pnf_candles),
        "pnf_ema": round(ema_values[-1], 4) if ema_values else None,
        "pnf_supertrend": _safe_float(latest_st.get("supertrend")),
        "pnf_supertrend_direction": latest_st.get("direction"),
    }


def collect_pnf_index_rows(chain_results: list[dict[str, Any]]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    by_symbol = {
        str(result.get("symbol") or "").upper(): result
        for result in chain_results or []
    }
    for symbol in ("NIFTY", "BANKNIFTY"):
        result = by_symbol.get(symbol) or {}
        overview = result.get("chain_overview") or {}
        snapshot = overview.get(PNF_INDEX_SNAPSHOT_KEY)
        if isinstance(snapshot, dict):
            rows.append(dict(snapshot))
        else:
            rows.append({"status": "no_data", "symbol": symbol})
    return rows
