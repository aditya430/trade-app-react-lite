from __future__ import annotations

import math


import threading


import time


from dataclasses import dataclass, field


from typing import Any, Optional


from app.services.fo_scanner import filter_fo_stock_results


PNF_TREND_LOOKBACK_COLUMNS = 6


PNF_CHOPPY_LOOKBACK_COLUMNS = PNF_TREND_LOOKBACK_COLUMNS


PNF_CHOPPY_MAX_COLUMN_BOXES = 4


PNF_POLE_MIN_BOXES_AFTER_DTB = 5


PNF_MAX_PULLBACK_BOXES = 5


STRONG_SCORE_MIN = 78


WATCH_SCORE_MIN = 62


SHORT_STRONG_SCORE_MIN = 72


PNF_DTB_BOX_PCT = 0.25


PNF_VERTICAL_COUNT_MIN_ANCHOR_BOXES = 16


PNF_VERTICAL_COUNT_MIN_CONSOLIDATION_COLUMNS = 3


PNF_VERTICAL_COUNT_LOOKBACK_COLUMNS = 8


PNF_MARKET_GATE_ENABLED = True


PNF_SECTOR_GATE_ENABLED = True


PNF_SETTINGS_KEY = "pnf_scanner_settings"


PNF_LEADER_SETUP_WAS_LONG = "Was Long"


PNF_LEADER_SETUP_REVERSAL_ENTRY = "Reversal Entry"


PNF_LEADER_SETUP_SL_HIT = "SL Hit"


PNF_LEADER_SETUP_TSL_HIT = "TSL Hit"


PNF_SETTINGS_CACHE_SECONDS = 5.0


_PNF_SETTINGS_CACHE_LOCK = threading.Lock()


_PNF_SETTINGS_CACHE: tuple[int, float, dict[str, Any]] | None = None


def _get_pnf_settings() -> dict[str, Any]:
    global _PNF_SETTINGS_CACHE
    from app.services.runtime_state import get_runtime_state

    now = time.monotonic()
    source_id = id(get_runtime_state)
    with _PNF_SETTINGS_CACHE_LOCK:
        cached = _PNF_SETTINGS_CACHE
        if cached is not None and cached[0] == source_id and now < cached[1]:
            merged = dict(cached[2])
        else:
            settings = get_runtime_state(PNF_SETTINGS_KEY)
            merged = dict(settings) if isinstance(settings, dict) else {}
            _PNF_SETTINGS_CACHE = (
                source_id,
                now + PNF_SETTINGS_CACHE_SECONDS,
                dict(merged),
            )
    return merged


def is_pnf_market_gate_enabled() -> bool:
    """Return whether the Nifty 500 bullish gate is enforced."""
    settings = _get_pnf_settings()
    if "market_gate_enabled" in settings:
        return bool(settings["market_gate_enabled"])
    return PNF_MARKET_GATE_ENABLED


def is_pnf_sector_gate_enabled() -> bool:
    """Return whether sector RS strength gates long/short eligibility."""
    settings = _get_pnf_settings()
    if "sector_gate_enabled" in settings:
        return bool(settings["sector_gate_enabled"])
    return PNF_SECTOR_GATE_ENABLED


def _pnf_chart_candles_payload(daily_candles: list[dict[str, Any]], *, limit: int = 120) -> list[dict[str, Any]]:
    """Trim OHLCV daily bars for in-app candlestick charts."""
    payload: list[dict[str, Any]] = []
    for bar in daily_candles[-limit:]:
        close = _safe_float(bar.get("close"))
        if close is None:
            continue
        open_ = _safe_float(bar.get("open")) or close
        high = _safe_float(bar.get("high")) or max(open_, close)
        low = _safe_float(bar.get("low")) or min(open_, close)
        payload.append(
            {
                "ts": bar.get("ts"),
                "open": round(open_, 4),
                "high": round(high, 4),
                "low": round(low, 4),
                "close": round(close, 4),
                "volume": _safe_float(bar.get("volume")) or 0.0,
            }
        )
    return payload


PNF_RSI_OVERBOUGHT = 70.0


PNF_RSI_OVERSOLD = 30.0


def lookup_pnf_daily_candles(chain_results: list[dict], symbol: str) -> list[dict[str, Any]]:
    """Resolve cached daily OHLCV for a PnF scanner symbol."""
    target = str(symbol or "").upper()
    for result in filter_fo_stock_results(chain_results or []):
        if str(result.get("symbol") or "").upper() != target:
            continue
        overview = result.get("chain_overview") or {}
        snap = overview.get("pnf_scanner") or {}
        from app.services.pnf_history_cache import hydrate_pnf_snapshot

        snap = hydrate_pnf_snapshot(target, snap)
        candles = snap.get("pnf_daily_candles")
        if candles:
            return candles
        closes = snap.get("pnf_daily_closes") or []
        if closes:
            return _pnf_chart_candles_payload(_daily_candles_from_closes(closes))
        overview_candles = overview.get("pnf_daily_candles")
        if overview_candles:
            return overview_candles
    return []


def _daily_candles_from_closes(
    closes: list[float],
    *,
    volumes: Optional[list[float]] = None,
    timestamps: Optional[list[Any]] = None,
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for idx, close in enumerate(closes):
        volume = 0.0
        if volumes is not None and idx < len(volumes):
            volume = _safe_float(volumes[idx]) or 0.0
        ts = None
        if timestamps is not None and idx < len(timestamps):
            ts = timestamps[idx] or None
        rows.append(
            {
                "ts": ts,
                "open": close,
                "high": close,
                "low": close,
                "close": close,
                "volume": volume,
            }
        )
    return rows


def _safe_float(value: Any) -> Optional[float]:
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _box_size(price: float, box_pct: float) -> float:
    return max(abs(price) * box_pct / 100.0, 1e-9)


def _column_height_boxes(col: dict[str, Any], *, box_pct: float) -> int:
    """PnF column height in box count (minimum 1 for a completed/active column)."""
    top = _safe_float(col.get("top"))
    bottom = _safe_float(col.get("bottom"))
    if top is None or bottom is None:
        return 0
    mid = (top + bottom) / 2.0
    box = _box_size(mid, box_pct)
    if top == bottom:
        return 1
    return max(1, round(abs(top - bottom) / box))


def _pnf_vertical_count_projection(
    chart: "PnfChart",
    columns: list[dict[str, Any]],
    anchor_idx: int,
    *,
    side: str,
    basis: str,
) -> Optional[dict[str, Any]]:
    """Classical vertical count projected geometrically in box space.

    The thrust ("pole") is measured from the *base* — the prior opposite
    column's extreme, which the % box builder truncates out of the anchor's own
    recorded height — up to the anchor's breakout extreme. Its whole-box count
    is then projected beyond the breakout: T1 adds the same number of boxes, T2
    adds twice as many. Because each 0.25% box compounds off a higher price, this
    log/box doubling (T2 = T1² / breakout) is what matches the classical desk
    count; a fixed rupee ``× box × reversal`` move undershoots T2. No reversal
    multiplier is applied.
    """
    anchor = columns[anchor_idx] if 0 <= anchor_idx < len(columns) else {}
    top = _safe_float(anchor.get("top"))
    bottom = _safe_float(anchor.get("bottom"))
    if top is None or bottom is None:
        return None
    growth = 1.0 + chart.box_pct / 100.0
    if growth <= 1.0:
        return None
    log_growth = math.log(growth)
    prior = columns[anchor_idx - 1] if anchor_idx >= 1 else None
    if side == "short":
        breakout_price = bottom
        base = _safe_float(prior.get("top")) if prior else None
        if base is None or base <= breakout_price:
            base = top
        boxes = int(math.log(base / breakout_price) / log_growth)
        if boxes < PNF_VERTICAL_COUNT_MIN_ANCHOR_BOXES:
            return None
        t1 = breakout_price / growth**boxes
        t2 = breakout_price / growth ** (2 * boxes)
    else:
        breakout_price = top
        base = _safe_float(prior.get("bottom")) if prior else None
        if base is None or base >= breakout_price:
            base = bottom
        boxes = int(math.log(breakout_price / base) / log_growth)
        if boxes < PNF_VERTICAL_COUNT_MIN_ANCHOR_BOXES:
            return None
        t1 = breakout_price * growth**boxes
        t2 = breakout_price * growth ** (2 * boxes)
    if min(t1, t2) <= 0:
        return None
    return {
        "vertical_count_t1": round(t1, 4),
        "vertical_count_t2": round(t2, 4),
        "vertical_count_boxes": boxes,
        "vertical_count_basis": basis,
        "vertical_count_anchor_top": round(top, 4),
        "vertical_count_anchor_bottom": round(bottom, 4),
    }


def _pnf_signal_column_indices(columns: list[dict[str, Any]], *, column_type: str) -> list[int]:
    return [idx for idx, col in enumerate(columns) if col.get("type") == column_type]


def _pnf_vertical_count_start(chart: "PnfChart") -> int:
    """First column index eligible to *anchor* a live count.

    Anchors must be recent (within the lookback), but the base that measures a
    pole's height can sit one column earlier, so detectors scan the full column
    history and only gate the anchor's own position against this start index.
    """
    return max(0, len(chart.columns) - PNF_VERTICAL_COUNT_LOOKBACK_COLUMNS)


def _pnf_dbs_dtb_anchor_count(chart: "PnfChart", *, side: str) -> Optional[dict[str, Any]]:
    """Count after DBS/DTB -> >15-box anchor -> retrace -> anchor breakout."""
    columns = chart.columns
    start = _pnf_vertical_count_start(chart)
    signal_type = "X" if side == "short" else "O"
    anchor_type = "O" if side == "short" else "X"
    signal_indices = _pnf_signal_column_indices(columns, column_type=signal_type)
    candidates: list[tuple[int, int]] = []

    for prior_idx, signal_idx in zip(signal_indices, signal_indices[1:]):
        prior = columns[prior_idx]
        signal = columns[signal_idx]
        prior_level = _safe_float(prior.get("top" if side == "short" else "bottom"))
        signal_level = _safe_float(signal.get("top" if side == "short" else "bottom"))
        if prior_level is None or signal_level is None:
            continue
        signal_printed = signal_level >= prior_level if side == "short" else signal_level <= prior_level
        anchor_idx = signal_idx + 1
        retrace_idx = anchor_idx + 1
        breakout_idx = retrace_idx + 1
        if not signal_printed or breakout_idx >= len(columns):
            continue
        if anchor_idx < start:
            continue
        anchor = columns[anchor_idx]
        if anchor.get("type") != anchor_type:
            continue
        if _column_height_boxes(anchor, box_pct=chart.box_pct) < PNF_VERTICAL_COUNT_MIN_ANCHOR_BOXES:
            continue
        anchor_extreme = _safe_float(anchor.get("bottom" if side == "short" else "top"))
        if anchor_extreme is None:
            continue
        for idx in range(breakout_idx, len(columns), 2):
            breakout = columns[idx]
            if breakout.get("type") != anchor_type:
                continue
            breakout_extreme = _safe_float(breakout.get("bottom" if side == "short" else "top"))
            if breakout_extreme is None:
                continue
            cleared = breakout_extreme < anchor_extreme if side == "short" else breakout_extreme > anchor_extreme
            if cleared:
                candidates.append((idx, anchor_idx))
                break

    if not candidates:
        return None
    _breakout_idx, anchor_idx = max(candidates, key=lambda item: item[0])
    return _pnf_vertical_count_projection(
        chart, columns, anchor_idx, side=side, basis="DBS/DTB anchor breakout"
    )


def _pnf_abc_trendline_count(chart: "PnfChart", *, side: str) -> Optional[dict[str, Any]]:
    """Count a >15-box anchor once consolidation breaks its 45° line."""
    columns = chart.columns
    start = _pnf_vertical_count_start(chart)
    trend_type = "O" if side == "short" else "X"
    candidates: list[tuple[int, int]] = []

    for anchor_idx, anchor in enumerate(columns):
        if anchor_idx < start:
            continue
        if anchor.get("type") != trend_type:
            continue
        if _column_height_boxes(anchor, box_pct=chart.box_pct) < PNF_VERTICAL_COUNT_MIN_ANCHOR_BOXES:
            continue
        first_breakout_idx = anchor_idx + PNF_VERTICAL_COUNT_MIN_CONSOLIDATION_COLUMNS + 1
        if first_breakout_idx >= len(columns):
            continue
        top = _safe_float(anchor.get("top"))
        bottom = _safe_float(anchor.get("bottom"))
        if top is None or bottom is None:
            continue
        box = _box_size((top + bottom) / 2.0, chart.box_pct)
        for idx in range(first_breakout_idx, len(columns)):
            breakout = columns[idx]
            if breakout.get("type") != trend_type:
                continue
            consolidation = columns[anchor_idx + 1 : idx]
            if len(consolidation) < PNF_VERTICAL_COUNT_MIN_CONSOLIDATION_COLUMNS:
                continue
            if any(
                (_safe_float(col.get("top")) or top) > top + box
                or (_safe_float(col.get("bottom")) or bottom) < bottom - box
                for col in consolidation
            ):
                continue
            distance = idx - anchor_idx
            extreme = _safe_float(breakout.get("bottom" if side == "short" else "top"))
            if extreme is None:
                continue
            # Classical lines start one box beyond the anchor: bearish
            # resistance falls one box per column; bullish support rises one.
            line = (
                bottom - box + distance * box
                if side == "short"
                else top + box - distance * box
            )
            cleared = extreme < line if side == "short" else extreme > line
            if cleared:
                candidates.append((idx, anchor_idx))
                break

    if not candidates:
        return None
    # Latest breakout wins; its most recent qualifying anchor supplies the count.
    _idx, anchor_idx = max(candidates, key=lambda item: (item[0], item[1]))
    return _pnf_vertical_count_projection(
        chart, columns, anchor_idx, side=side, basis="ABC 45° trend-line breakout"
    )


def _pnf_pole_breakout_count(chart: "PnfChart", *, side: str) -> Optional[dict[str, Any]]:
    """Looser fallback: a >=15-box pole whose extreme a later column clears.

    The strict DBS/DTB and ABC detectors require a specific column choreography
    (a consecutive signal pair, or flat consolidation) and miss the plain
    classical case: a tall thrust column that price simply breaks out of a few
    columns later. This catches that — any qualifying anchor in the window whose
    breakout extreme (top for long, bottom for short) is later exceeded projects
    the count.

    The *tallest* qualifying pole wins (ties break toward the earliest column),
    matching the classical read where the count is taken from the dominant thrust
    that launched the advance rather than from every subsequent higher pole.
    """
    columns = chart.columns
    start = _pnf_vertical_count_start(chart)
    anchor_type = "O" if side == "short" else "X"
    best_key: Optional[tuple[int, int]] = None
    best_result: Optional[dict[str, Any]] = None

    for anchor_idx, anchor in enumerate(columns):
        if anchor_idx < start:
            continue
        if anchor.get("type") != anchor_type:
            continue
        if _column_height_boxes(anchor, box_pct=chart.box_pct) < PNF_VERTICAL_COUNT_MIN_ANCHOR_BOXES:
            continue
        anchor_extreme = _safe_float(
            anchor.get("bottom" if side == "short" else "top")
        )
        if anchor_extreme is None:
            continue
        cleared = False
        for idx in range(anchor_idx + 1, len(columns)):
            breakout = columns[idx]
            if breakout.get("type") != anchor_type:
                continue
            breakout_extreme = _safe_float(
                breakout.get("bottom" if side == "short" else "top")
            )
            if breakout_extreme is None:
                continue
            if (
                breakout_extreme < anchor_extreme
                if side == "short"
                else breakout_extreme > anchor_extreme
            ):
                cleared = True
                break
        if not cleared:
            continue
        projection = _pnf_vertical_count_projection(
            chart, columns, anchor_idx, side=side, basis="Pole breakout"
        )
        if projection is None:
            continue
        # Tallest pole wins; ties break toward the earliest column (-anchor_idx).
        key = (int(projection.get("vertical_count_boxes") or 0), -anchor_idx)
        if best_key is None or key > best_key:
            best_key = key
            best_result = projection

    return best_result


def compute_pnf_vertical_count_targets(chart: "PnfChart", *, side: str = "long") -> dict[str, Any]:
    """Return gated leader/breakout targets on a PnF chart.

    Only the last ``PNF_VERTICAL_COUNT_LOOKBACK_COLUMNS`` columns are scanned and
    the latest qualifying breakout supplies the count. DBS/DTB anchor breakouts
    take precedence, then an ABC-style anchor count released after consolidation
    and a 45° trend-line break, and finally a looser pole-breakout fallback for
    the plain case where a tall thrust column is simply cleared by later action.
    """
    normalized_side = "short" if side == "short" else "long"
    result = _pnf_dbs_dtb_anchor_count(chart, side=normalized_side)
    if result is None:
        result = _pnf_abc_trendline_count(chart, side=normalized_side)
    if result is None:
        result = _pnf_pole_breakout_count(chart, side=normalized_side)
    empty = {
        "vertical_count_t1": None,
        "vertical_count_t2": None,
        "vertical_count_boxes": None,
        "vertical_count_basis": None,
        "vertical_count_anchor_top": None,
        "vertical_count_anchor_bottom": None,
    }
    if result is None:
        return empty

    # Keep a count live while its *final* objective (T2) is still ahead of price,
    # even after T1 has been achieved — price sitting between T1 and T2 is a
    # working count, not a stale one. Only drop it once T2 itself is behind price.
    current_col = chart.columns[-1] if chart.columns else {}
    current = _safe_float(
        current_col.get("bottom" if normalized_side == "short" else "top")
    )
    t2 = _safe_float(result.get("vertical_count_t2"))
    if current is None or t2 is None:
        return empty
    if normalized_side == "short" and t2 >= current:
        return empty
    if normalized_side == "long" and t2 <= current:
        return empty
    return result


def _boxes_above_level(col: dict[str, Any], level: Optional[float], *, box_pct: float) -> int:
    """Box count in an X column from *level* up to the column top."""
    top = _safe_float(col.get("top"))
    bottom = _safe_float(col.get("bottom"))
    if top is None or bottom is None or level is None:
        return 0
    if top <= level:
        return 0
    if bottom >= level:
        return _column_height_boxes(col, box_pct=box_pct)
    mid = (top + level) / 2.0
    box = _box_size(mid, box_pct)
    if box <= 0:
        return 0
    return max(0, round((top - level) / box))


def _boxes_below_level(col: dict[str, Any], level: Optional[float], *, box_pct: float) -> int:
    """Box count in an O column from the column bottom down to *level*."""
    top = _safe_float(col.get("top"))
    bottom = _safe_float(col.get("bottom"))
    if top is None or bottom is None or level is None:
        return 0
    if bottom >= level:
        return 0
    if top <= level:
        return _column_height_boxes(col, box_pct=box_pct)
    mid = (bottom + level) / 2.0
    box = _box_size(mid, box_pct)
    if box <= 0:
        return 0
    return max(0, round((level - bottom) / box))


@dataclass
class PnfChart:
    box_pct: float
    reversal_boxes: int
    columns: list[dict[str, Any]] = field(default_factory=list)
    column_type: Optional[str] = None
    column_top: Optional[float] = None
    column_bottom: Optional[float] = None
    plot_closes: list[float] = field(default_factory=list)

    @property
    def last_plot(self) -> Optional[float]:
        return self.plot_closes[-1] if self.plot_closes else None

    @property
    def active_column_boxes(self) -> int:
        """Box count in the current (active) PnF column."""
        if self.columns and self.columns[-1].get("active"):
            return _column_height_boxes(self.columns[-1], box_pct=self.box_pct)
        if self.column_type and self.column_top is not None and self.column_bottom is not None:
            return _column_height_boxes(
                {
                    "type": self.column_type,
                    "top": self.column_top,
                    "bottom": self.column_bottom,
                },
                box_pct=self.box_pct,
            )
        return 0

    @property
    def consecutive_x_columns(self) -> int:
        """Active X column box count (legacy name kept for callers)."""
        if self.column_type != "X":
            return 0
        return self.active_column_boxes

    @property
    def consecutive_o_columns(self) -> int:
        """Active O column box count (legacy name kept for callers)."""
        if self.column_type != "O":
            return 0
        return self.active_column_boxes

    def _lookback_columns(self, lookback: int | None = None) -> list[dict[str, Any]]:
        columns = lookback if lookback is not None else PNF_CHOPPY_LOOKBACK_COLUMNS
        return self.columns[-columns:] if len(self.columns) >= columns else self.columns

    def column_heights_in_lookback(self, lookback: int | None = None) -> list[int]:
        return [_column_height_boxes(col, box_pct=self.box_pct) for col in self._lookback_columns(lookback)]

    def small_column_count_in_lookback(self, lookback: int | None = None) -> int:
        """Count columns in lookback with height <= PNF_CHOPPY_MAX_COLUMN_BOXES."""
        return sum(1 for height in self.column_heights_in_lookback(lookback) if height <= PNF_CHOPPY_MAX_COLUMN_BOXES)

    def has_trend_structure(self, side: str, lookback: int | None = None) -> bool:
        """Trending when each reversal column in lookback is <= 1/3 of the prior trend column."""
        columns = lookback if lookback is not None else PNF_TREND_LOOKBACK_COLUMNS
        recent = self._lookback_columns(columns)
        if len(recent) < columns:
            return False

        trend_type = "X" if side == "long" else "O"
        reversal_type = "O" if side == "long" else "X"
        last_trend_boxes = 0

        for col in recent:
            height = _column_height_boxes(col, box_pct=self.box_pct)
            ctype = col.get("type")
            if ctype == trend_type:
                last_trend_boxes = height
            elif ctype == reversal_type:
                if last_trend_boxes <= 0:
                    continue
                if height * 3 > last_trend_boxes:
                    return False
        return True

    def max_countertrend_pullback_boxes(self, side: str, lookback: int | None = None) -> int:
        """Largest counter-trend column in lookback: O cols for long, X cols for short."""
        counter_type = "O" if side == "long" else "X"
        heights = [
            _column_height_boxes(col, box_pct=self.box_pct)
            for col in self._lookback_columns(lookback)
            if col.get("type") == counter_type
        ]
        return max(heights) if heights else 0

    def has_deep_countertrend_pullback(self, side: str, lookback: int | None = None) -> bool:
        return self.max_countertrend_pullback_boxes(side, lookback) > PNF_MAX_PULLBACK_BOXES

    def reversal_count_in_lookback(self, lookback: int | None = None) -> int:
        """Legacy alias — stores small-column count for audit compatibility."""
        return self.small_column_count_in_lookback(lookback)

    def detect_high_pole(self) -> bool:
        """High pole on 0.25% chart: O reversal crosses half of prior X, with ≥5 X boxes above DTB."""
        if self.column_type != "O":
            return False

        completed_x = [c for c in self.columns if c.get("type") == "X" and not c.get("active")]
        if not completed_x:
            return False

        pole_x = completed_x[-1]
        x_boxes = _column_height_boxes(pole_x, box_pct=self.box_pct)
        o_boxes = self.active_column_boxes
        if x_boxes <= 0 or o_boxes <= 0:
            return False
        if o_boxes * 2 <= x_boxes:
            return False

        ref_dtb = _safe_float(completed_x[-2].get("top")) if len(completed_x) >= 2 else None
        if ref_dtb is None:
            return False
        boxes_after_dtb = _boxes_above_level(pole_x, ref_dtb, box_pct=self.box_pct)
        return boxes_after_dtb >= PNF_POLE_MIN_BOXES_AFTER_DTB

    def detect_low_pole(self) -> bool:
        """Low pole on 0.25% chart: X reversal crosses half of prior O, with ≥5 O boxes below DBS."""
        if self.column_type != "X":
            return False

        completed_o = [c for c in self.columns if c.get("type") == "O" and not c.get("active")]
        if not completed_o:
            return False

        pole_o = completed_o[-1]
        o_boxes = _column_height_boxes(pole_o, box_pct=self.box_pct)
        x_boxes = self.active_column_boxes
        if o_boxes <= 0 or x_boxes <= 0:
            return False
        if x_boxes * 2 <= o_boxes:
            return False

        ref_dbs = _safe_float(completed_o[-2].get("bottom")) if len(completed_o) >= 2 else None
        if ref_dbs is None:
            return False
        boxes_after_dbs = _boxes_below_level(pole_o, ref_dbs, box_pct=self.box_pct)
        return boxes_after_dbs >= PNF_POLE_MIN_BOXES_AFTER_DTB

    def detect_bullish_reversal_entry(self) -> dict[str, Any]:
        """0.25% bullish reversal: active X column after completed O; SL = O column low."""
        result: dict[str, Any] = {
            "reversal_entry": False,
            "reversal_sl": None,
            "reversal_o_boxes": 0,
            "reversal_x_boxes": 0,
        }
        if self.column_type != "X":
            return result

        completed_o = [c for c in self.columns if c.get("type") == "O" and not c.get("active")]
        if not completed_o:
            return result

        last_o = completed_o[-1]
        sl = _safe_float(last_o.get("bottom"))
        x_boxes = self.active_column_boxes
        if sl is None or x_boxes < 1:
            return result

        result.update(
            {
                "reversal_entry": True,
                "reversal_sl": round(sl, 4),
                "reversal_o_boxes": _column_height_boxes(last_o, box_pct=self.box_pct),
                "reversal_x_boxes": x_boxes,
            }
        )
        return result

    def detect_pnf_anchor_support(self) -> bool:
        """45° PnF anchor: last O low aligns with a prior O column bottom (double-bottom anchor)."""
        completed_o = [c for c in self.columns if c.get("type") == "O" and not c.get("active")]
        if len(completed_o) < 2:
            return False
        last_bottom = _safe_float(completed_o[-1].get("bottom"))
        if last_bottom is None or last_bottom <= 0:
            return False
        tol_pct = max(PNF_DTB_BOX_PCT, 0.25)
        for col in completed_o[:-1]:
            prior = _safe_float(col.get("bottom"))
            if prior is None:
                continue
            if abs(prior - last_bottom) / last_bottom * 100.0 <= tol_pct:
                return True
        return False

    @property
    def reversal_count_last_8(self) -> int:
        """Alias for choppy lookback; name kept for callers/tests."""
        return self.small_column_count_in_lookback()


def build_pnf_from_closes(closes: list[float], *, box_pct: float, reversal_boxes: int) -> PnfChart:
    """Build a close-driven P&F chart (% box, N-box reversal)."""
    chart = PnfChart(box_pct=box_pct, reversal_boxes=reversal_boxes)
    if len(closes) < 5:
        return chart

    for close in closes:
        box = _box_size(close, box_pct)
        reversal_move = reversal_boxes * box

        if chart.column_type is None:
            chart.column_type = "X"
            chart.column_bottom = close
            chart.column_top = close
            chart.plot_closes.append(close)
            continue

        if chart.column_type == "X":
            if close >= (chart.column_top or close) + box:
                while close >= (chart.column_top or close) + box:
                    chart.column_top = (chart.column_top or close) + box
                chart.plot_closes.append(chart.column_top)
            elif close <= (chart.column_top or close) - reversal_move:
                chart.columns.append(
                    {
                        "type": "X",
                        "top": chart.column_top,
                        "bottom": chart.column_bottom,
                    }
                )
                chart.column_type = "O"
                chart.column_top = close
                chart.column_bottom = close
                chart.plot_closes.append(close)
        else:
            if close <= (chart.column_bottom or close) - box:
                while close <= (chart.column_bottom or close) - box:
                    chart.column_bottom = (chart.column_bottom or close) - box
                chart.plot_closes.append(chart.column_bottom)
            elif close >= (chart.column_bottom or close) + reversal_move:
                chart.columns.append(
                    {
                        "type": "O",
                        "top": chart.column_top,
                        "bottom": chart.column_bottom,
                    }
                )
                chart.column_type = "X"
                chart.column_bottom = close
                chart.column_top = close
                chart.plot_closes.append(close)

    if chart.column_type == "X" and chart.column_top is not None:
        chart.columns.append(
            {
                "type": "X",
                "top": chart.column_top,
                "bottom": chart.column_bottom,
                "active": True,
            }
        )
    elif chart.column_type == "O" and chart.column_bottom is not None:
        chart.columns.append(
            {
                "type": "O",
                "top": chart.column_top,
                "bottom": chart.column_bottom,
                "active": True,
            }
        )
    return chart


def compute_dtb_level(chart: PnfChart) -> Optional[float]:
    """Double-top buy reference on the 0.25% PnF chart: top of last completed X column."""
    x_cols = [c for c in chart.columns if c.get("type") == "X" and not c.get("active")]
    if len(x_cols) < 1:
        return None
    return _safe_float(x_cols[-1].get("top"))


def compute_dbs_level(chart: PnfChart) -> Optional[float]:
    """Double-bottom sell reference: bottom of prior completed O column."""
    o_cols = [c for c in chart.columns if c.get("type") == "O" and not c.get("active")]
    if len(o_cols) < 1:
        return None
    return _safe_float(o_cols[-1].get("bottom"))


def _core_ok_counts(checks: list[bool]) -> tuple[int, int, bool]:
    passed = sum(1 for check in checks if check)
    total = len(checks)
    return passed, total, passed == total


def _long_core_ok_checks(row: dict[str, Any]) -> list[bool]:
    rs_ratio = row.get("rs_ratio")
    return [
        bool(row.get("ema_stack_ok")),
        bool(row.get("pnf_x") or row.get("pnf_column") == "X"),
        bool(row.get("above_month_high")),
        bool(row.get("above_quarter_high")),
        bool(row.get("above_dtb")),
        rs_ratio is not None and float(rs_ratio) > 1.0,
        bool(row.get("momentum_ok")),
        not bool(row.get("choppy")),
    ]


def _short_watch_core_ok_checks(short: dict[str, Any], *, rs_ratio: Any = None) -> list[bool]:
    """Minimum bearish structure for Watch shorts — DBS proximity and choppy are Strong-only."""
    rs = rs_ratio if rs_ratio is not None else short.get("rs_ratio")
    return [
        bool(short.get("pnf_o")),
        bool(short.get("quarter_red")),
        rs is not None and float(rs) < 1.0,
        bool(short.get("momentum_bear")),
    ]


def _short_watch_core_ok(short: dict[str, Any], *, rs_ratio: Any = None) -> bool:
    if short.get("watch_core_ok") is not None:
        return bool(short.get("watch_core_ok"))
    if short.get("core_ok"):
        return True
    _, _, ok = _core_ok_counts(_short_watch_core_ok_checks(short, rs_ratio=rs_ratio))
    return ok


def _short_full_core_ok(short: dict[str, Any], *, rs_ratio: Any = None) -> bool:
    if short.get("core_ok") is not None:
        return bool(short.get("core_ok"))
    _, _, ok = _core_ok_counts(_short_core_ok_checks(short, rs_ratio=rs_ratio))
    return ok


def _short_core_ok_checks(short: dict[str, Any], *, rs_ratio: Any = None) -> list[bool]:
    rs = rs_ratio if rs_ratio is not None else short.get("rs_ratio")
    return [
        bool(short.get("pnf_o")),
        bool(short.get("quarter_red")),
        bool(short.get("near_dbs") or short.get("approaching_dbs")),
        rs is not None and float(rs) < 1.0,
        bool(short.get("momentum_bear")),
        not bool(short.get("choppy")),
    ]


def _pnf_1pct_breakdown(row: dict[str, Any]) -> bool:
    """1% × 3-box chart breakdown: active column flipped to O."""
    return not bool(row.get("pnf_x"))


def _leader_core_ok_sticky(row: dict[str, Any]) -> bool:
    """Relaxed core for leaders already on the list — near DTB not required."""
    return all(
        [
            row.get("ema_stack_ok"),
            row.get("pnf_x"),
            row.get("above_month_high"),
            row.get("above_quarter_high"),
            row.get("rs_ratio") is not None and float(row.get("rs_ratio") or 0) > 1.0,
        ]
    )


def _leader_hard_fail(row: dict[str, Any]) -> bool:
    """Deprecated alias — use _leader_exit_signal instead."""
    return _leader_exit_signal(row, side="long")


def _leader_structure_changed(row: dict[str, Any], *, side: str) -> bool:
    """True once the trend that qualified the leader has actually flipped.

    Long: the 1% x 3-box column turns to O. Short: price clears the DTB on the 0.25%
    chart, or a low pole prints. Quality/core decay, stop hits and missing polls are
    not structure changes and never evict a leader.
    """
    if side == "long":
        return _pnf_1pct_breakdown(row)
    return row.get("dtb_status") == "extended" or bool(row.get("low_pole"))


def _leader_exit_signal(
    row: dict[str, Any],
    *,
    side: str,
    meta: Optional[dict[str, Any]] = None,
) -> bool:
    """Once on the table a leader is held until its structure flips.

    A stop hit only relabels the setup column (see _apply_leader_stop_hit_label), so it
    is deliberately not an exit here.
    """
    _ = meta
    return _leader_structure_changed(row, side=side)


def build_leader_alerts(
    row: dict[str, Any],
    *,
    market_ok: bool = True,
    sector_ok: bool = True,
    was_long: bool = False,
) -> list[str]:
    """Human-readable status messages for retained leaders."""
    alerts: list[str] = []
    if was_long:
        alerts.append("Was Long — structure weakened")
        alerts.append("Removed only on 1% PnF breakdown (BD)")

    short = row.get("short") or {}
    if short.get("dbs_status") == "extended":
        alerts.append("DBS break — reversal watch (0.25%)")
    if row.get("high_pole"):
        alerts.append("High pole — reversal watch (0.25%)")
    if row.get("reversal_entry"):
        msg = "Reversal Entry — SL at O column low (0.25%)"
        if row.get("reversal_at_support"):
            msg = f"★ {msg} at anchor S/R"
        alerts.append(msg)
    elif row.get("leader_sticky") and (short.get("dbs_status") == "extended" or row.get("high_pole")):
        alerts.append("Awaiting 0.25% O→X reversal entry")

    dtb_status = row.get("dtb_status")
    if dtb_status == "extended":
        alerts.append("Broken out above DTB")
    elif dtb_status == "below":
        alerts.append("Pullback from DTB")

    rsi = row.get("rsi_14")
    if rsi is not None and float(rsi) >= PNF_RSI_OVERBOUGHT:
        alerts.append("RSI overbought")
    if row.get("rsi_bearish_divergence"):
        alerts.append("Bearish RSI divergence")

    if not row.get("momentum_ok"):
        alerts.append("Momentum fading")

    if row.get("choppy"):
        alerts.append("Choppy — trend at risk")
    elif not row.get("trend_ok"):
        alerts.append("Trend breaking")

    if not row.get("near_dtb") and dtb_status not in {"extended", "below"}:
        alerts.append("Away from DTB")

    if is_pnf_market_gate_enabled() and not market_ok:
        alerts.append("Market gate off-side")

    if is_pnf_sector_gate_enabled() and not sector_ok:
        strength = row.get("sector_strength") or "weak"
        alerts.append(f"Sector gate off-side ({strength} sector)")

    return alerts
