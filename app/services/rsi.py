"""Linear-time Wilder RSI helpers shared by the scanner pipelines."""
from __future__ import annotations

from typing import Optional


def compute_wilder_rsi_series(
    closes: list[float],
    period: int = 14,
) -> list[Optional[float]]:
    """Return Wilder RSI aligned to ``closes`` in O(n) time.

    The previous scanners rebuilt RSI from every prefix of the close series,
    which produced the right values but required O(n²) work.  Keeping Wilder's
    running averages produces the exact same rounded values in a single pass.
    """
    values = [float(value) for value in closes]
    result: list[Optional[float]] = [None] * len(values)
    if period <= 0 or len(values) <= period:
        return result

    gains: list[float] = []
    losses: list[float] = []
    for index in range(1, period + 1):
        delta = values[index] - values[index - 1]
        gains.append(max(delta, 0.0))
        losses.append(max(-delta, 0.0))

    average_gain = sum(gains) / period
    average_loss = sum(losses) / period

    def _value() -> float:
        if average_loss == 0:
            return 100.0
        relative_strength = average_gain / average_loss
        return round(100 - (100 / (1 + relative_strength)), 2)

    result[period] = _value()
    for index in range(period + 1, len(values)):
        delta = values[index] - values[index - 1]
        gain = max(delta, 0.0)
        loss = max(-delta, 0.0)
        average_gain = ((average_gain * (period - 1)) + gain) / period
        average_loss = ((average_loss * (period - 1)) + loss) / period
        result[index] = _value()

    return result


def compute_wilder_rsi(closes: list[float], period: int = 14) -> Optional[float]:
    """Return the latest Wilder RSI value, or ``None`` during warm-up."""
    series = compute_wilder_rsi_series(closes, period)
    return series[-1] if series else None
