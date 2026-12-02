"""
Indicator computation service.
Contains pure functions that take OHLCV data (as pandas DataFrames) and
return computed indicator values. Results are persisted to the indicators table.

Design principles:
- Functions are stateless and take explicit inputs so they are easy to unit test.
- No UI or Streamlit imports here; this module is framework-agnostic.
- All prices are handled as float; store as Decimal in DB via SQLAlchemy.
"""
from datetime import datetime

import pandas as pd

from app.db import SessionLocal
from app.models import Indicator

# ---------------------------------------------------------------------------
# Pure calculation helpers
# ---------------------------------------------------------------------------

def compute_ema(series: pd.Series, period: int) -> pd.Series:
    """
    Compute Exponential Moving Average for a given period.
    adjust=False matches TradingView / standard charting library behaviour.
    """
    return series.ewm(span=period, adjust=False).mean()


def compute_ema_values(values: list[float], period: int) -> list[float]:
    """Compute an EMA for a plain list while preserving input alignment."""
    if not values:
        return []
    if period < 1:
        raise ValueError("EMA period must be at least 1")
    multiplier = 2 / (period + 1)
    result = [float(values[0])]
    for value in values[1:]:
        result.append((float(value) - result[-1]) * multiplier + result[-1])
    return result


def compute_atr(candles: list[dict], period: int = 14) -> list[float]:
    """Compute Wilder ATR aligned to an OHLC candle list."""
    if period < 1:
        raise ValueError("ATR period must be at least 1")
    if len(candles) < 2:
        return []

    true_ranges: list[float] = []
    for index in range(1, len(candles)):
        high = float(candles[index]["high"])
        low = float(candles[index]["low"])
        previous_close = float(candles[index - 1]["close"])
        true_ranges.append(
            max(high - low, abs(high - previous_close), abs(low - previous_close))
        )

    if len(true_ranges) < period:
        average = sum(true_ranges) / len(true_ranges)
        return [average for _ in candles]

    first = sum(true_ranges[:period]) / period
    atr_values = [first]
    for true_range in true_ranges[period:]:
        atr_values.append(
            ((atr_values[-1] * (period - 1)) + true_range) / period
        )

    padding = len(candles) - len(atr_values)
    return ([atr_values[0]] * padding) + atr_values


def compute_dmi(candles: list[dict], period: int = 14) -> list[dict]:
    """Compute Wilder +DI/-DI rows aligned to an OHLC candle list."""
    if period < 1:
        raise ValueError("DMI period must be at least 1")
    if len(candles) <= period:
        return []

    true_ranges = [0.0]
    plus_dm = [0.0]
    minus_dm = [0.0]
    for index in range(1, len(candles)):
        high = float(candles[index]["high"])
        low = float(candles[index]["low"])
        previous_high = float(candles[index - 1]["high"])
        previous_low = float(candles[index - 1]["low"])
        previous_close = float(candles[index - 1]["close"])
        up_move = high - previous_high
        down_move = previous_low - low
        plus_dm.append(up_move if up_move > down_move and up_move > 0 else 0.0)
        minus_dm.append(down_move if down_move > up_move and down_move > 0 else 0.0)
        true_ranges.append(
            max(high - low, abs(high - previous_close), abs(low - previous_close))
        )

    smoothed_tr = sum(true_ranges[1 : period + 1])
    smoothed_plus = sum(plus_dm[1 : period + 1])
    smoothed_minus = sum(minus_dm[1 : period + 1])
    rows: list[dict] = [
        {
            "ts": candle.get("ts", index),
            "plus_di": None,
            "minus_di": None,
        }
        for index, candle in enumerate(candles)
    ]
    for index in range(period, len(candles)):
        if index > period:
            smoothed_tr = smoothed_tr - (smoothed_tr / period) + true_ranges[index]
            smoothed_plus = smoothed_plus - (smoothed_plus / period) + plus_dm[index]
            smoothed_minus = smoothed_minus - (smoothed_minus / period) + minus_dm[index]
        if smoothed_tr <= 0:
            continue
        rows[index]["plus_di"] = round(smoothed_plus / smoothed_tr * 100.0, 2)
        rows[index]["minus_di"] = round(smoothed_minus / smoothed_tr * 100.0, 2)
    return rows


def compute_supertrend(
    candles: list[dict],
    period: int = 15,
    multiplier: float = 3.0,
) -> list[dict]:
    """Compute Supertrend rows aligned to the supplied OHLC candles."""
    if period < 1:
        raise ValueError("Supertrend period must be at least 1")
    if multiplier <= 0:
        raise ValueError("Supertrend multiplier must be positive")
    if len(candles) < period + 2:
        return []

    atr_values = compute_atr(candles, period=period)
    rows: list[dict] = []
    final_upper: float | None = None
    final_lower: float | None = None
    supertrend: float | None = None
    direction = "green"

    for index, candle in enumerate(candles):
        high = float(candle["high"])
        low = float(candle["low"])
        midpoint = (high + low) / 2.0
        atr_value = atr_values[index] if index < len(atr_values) else atr_values[-1]
        basic_upper = midpoint + (multiplier * atr_value)
        basic_lower = midpoint - (multiplier * atr_value)

        if index == 0:
            final_upper = basic_upper
            final_lower = basic_lower
            supertrend = basic_lower
        else:
            previous_close = float(candles[index - 1]["close"])
            final_upper = (
                basic_upper
                if final_upper is None
                or basic_upper < final_upper
                or previous_close > final_upper
                else final_upper
            )
            final_lower = (
                basic_lower
                if final_lower is None
                or basic_lower > final_lower
                or previous_close < final_lower
                else final_lower
            )

            close = float(candle["close"])
            if supertrend == final_upper and close > final_upper:
                direction = "green"
            elif supertrend == final_lower and close < final_lower:
                direction = "red"
            supertrend = final_lower if direction == "green" else final_upper

        rows.append(
            {
                "ts": candle.get("ts", index),
                "supertrend": round(float(supertrend), 4),
                "direction": direction,
            }
        )

    return rows


def compute_vwap(df: pd.DataFrame) -> pd.Series:
    """
    Compute intraday VWAP from an OHLCV DataFrame.
    Expects columns: open, high, low, close, volume.
    VWAP resets at the start of each day (uses cumulative sum per session).
    """
    typical_price = (df["high"] + df["low"] + df["close"]) / 3
    cumulative_tp_vol = (typical_price * df["volume"]).cumsum()
    cumulative_vol = df["volume"].cumsum()
    return cumulative_tp_vol / cumulative_vol


def compute_pivot_levels(prev_high: float, prev_low: float, prev_close: float) -> dict:
    """
    Classic floor-trader pivot point calculation.
    Returns pivot, three support levels (S1, S2, S3) and three resistance
    levels (R1, R2, R3) based on the previous session's high, low, close.
    """
    pivot = (prev_high + prev_low + prev_close) / 3
    r1 = (2 * pivot) - prev_low
    s1 = (2 * pivot) - prev_high
    r2 = pivot + (prev_high - prev_low)
    s2 = pivot - (prev_high - prev_low)
    r3 = prev_high + 2 * (pivot - prev_low)
    s3 = prev_low - 2 * (prev_high - pivot)
    return {
        "pivot": round(pivot, 2),
        "resistance_1": round(r1, 2),
        "resistance_2": round(r2, 2),
        "resistance_3": round(r3, 2),
        "support_1": round(s1, 2),
        "support_2": round(s2, 2),
        "support_3": round(s3, 2),
    }


def rank_sr_confluence(
    price: float,
    levels: list[float],
    vwap: float,
    ema_21: float,
    ema_50: float,
    ema_63: float,
    tolerance_pct: float = 0.002,
) -> float:
    """
    Score how many key levels are clustered near `price` within tolerance_pct.
    Each confluence adds 1 point. VWAP and EMAs each count as one level.
    Returns a score from 0 upward; higher = stronger S/R zone.

    tolerance_pct: default 0.2% (typical for index intraday analysis).
    """
    score = 0.0
    band = price * tolerance_pct
    all_levels = levels + [vwap, ema_21, ema_50, ema_63]
    for level in all_levels:
        if level and abs(level - price) <= band:
            score += 1.0
    return round(score, 2)


def compute_trend_score(
    close: float,
    ema_21: float,
    ema_50: float,
    ema_63: float,
    vwap: float,
) -> float:
    """
    Simple trend score: count how many moving averages price is above.
    Each level above counts +25; each below counts -25.
    Range: -100 (all MAs above price, bearish) to +100 (all below, bullish).
    """
    score = 0.0
    for ma in [ema_21, ema_50, ema_63, vwap]:
        if ma:
            score += 25.0 if close > ma else -25.0
    return round(score, 2)


# ---------------------------------------------------------------------------
# Persistence helper
# ---------------------------------------------------------------------------

def save_indicator(symbol_id: int, ts: datetime, timeframe: str, values: dict):
    """
    Persist a computed indicator row to the database.
    `values` is a dict of column_name -> value matching Indicator fields.
    Skips insert if a row for (symbol_id, ts, timeframe) already exists.
    """
    db = SessionLocal()
    try:
        exists = (
            db.query(Indicator)
            .filter_by(symbol_id=symbol_id, ts=ts, timeframe=timeframe)
            .first()
        )
        if exists:
            return  # idempotent: do not duplicate indicators for same bar

        row = Indicator(
            symbol_id=symbol_id,
            ts=ts,
            timeframe=timeframe,
            **values,
        )
        db.add(row)
        db.commit()
    finally:
        db.close()
