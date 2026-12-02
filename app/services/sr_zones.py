"""
Support/Resistance Zone Detection using Multi-Timeframe Pivot Analysis.
Ported from Pine Script: "Support Resistance Channels/Zones Multi Time Frame"

Algorithm:
1. Find pivot points (local highs/lows) in historical candles
2. Cluster pivots into S/R zones based on channel width tolerance
3. Calculate zone strength by counting price touches in lookback period
4. Sort zones by strength (most reliable first)
5. Detect breakouts when price exits a zone
"""

from dataclasses import dataclass
from typing import Optional


@dataclass
class SRZone:
    """Support/Resistance Zone with top, bottom, and strength."""
    zone_type: str  # "support" or "resistance"
    top: float  # Highest level in zone
    bottom: float  # Lowest level in zone
    strength: float  # Touch count (higher = more reliable)
    is_support: bool  # True if support, False if resistance


@dataclass
class SRZoneAnalysis:
    """Complete S/R zone analysis for a symbol/timeframe."""
    symbol: str
    timeframe: str
    zones: list[SRZone]  # Sorted by strength (highest first)
    breakout_detected: bool  # True if price just broke a zone
    breakout_type: Optional[str]  # "support_broken" or "resistance_broken"


def find_pivot_points(
    candles: list[dict],
    pivot_period: int = 5,
) -> list[float]:
    """
    Find pivot points (local highs and lows) in candle data.

    Args:
        candles: List of candle dicts with 'high' and 'low' keys (oldest first)
        pivot_period: Lookback window for local extrema detection

    Returns:
        List of pivot point prices (both local highs and lows)
    """
    if len(candles) < pivot_period * 2:
        return []

    pivots = []

    # Scan from pivot_period to len-pivot_period-1
    for i in range(pivot_period, len(candles) - pivot_period):
        # Check if this is a local high (pivot high)
        is_high = candles[i]["high"] >= max(
            c["high"] for c in candles[i - pivot_period : i + pivot_period + 1]
        )

        # Check if this is a local low (pivot low)
        is_low = candles[i]["low"] <= min(
            c["low"] for c in candles[i - pivot_period : i + pivot_period + 1]
        )

        if is_high:
            pivots.append(candles[i]["high"])
        if is_low:
            pivots.append(candles[i]["low"])

    return pivots


def calculate_sr_zones(
    candles: list[dict],
    current_price: float,
    pivot_period: int = 5,
    loopback_period: int = 250,
    channel_width_pct: float = 6.0,
    min_strength: float = 2.0,
    max_zones: int = 6,
) -> list[SRZone]:
    """
    Calculate Support/Resistance zones using pivot point clustering.

    Args:
        candles: List of candle dicts with 'high', 'low', 'open', 'close'
        current_price: Current price for zone classification
        pivot_period: Lookback window for pivot detection (default: 5)
        loopback_period: Bars to analyze for strength calculation (default: 250)
        channel_width_pct: Max channel width as % of range (default: 6%)
        min_strength: Minimum touch count for valid zone (default: 2)
        max_zones: Max zones to return (default: 6)

    Returns:
        List of SRZone objects sorted by strength (descending)
    """
    # Step 1: Find all pivot points
    pivots = find_pivot_points(candles, pivot_period)
    if not pivots:
        return []

    # Step 2: Calculate channel width threshold
    pivot_max = max(pivots)
    pivot_min = min(pivots)
    channel_width = (pivot_max - pivot_min) * (channel_width_pct / 100.0)

    # Step 3: Cluster pivots into zones and calculate base strength
    zones_raw = []  # List of [high, low, strength]

    for pivot in pivots:
        zone_high = pivot
        zone_low = pivot
        strength = 0

        # Expand zone to include nearby pivots
        for other_pivot in pivots:
            width = zone_high - other_pivot if other_pivot <= zone_high else other_pivot - zone_low

            if width <= channel_width:
                if other_pivot <= zone_high:
                    zone_low = min(zone_low, other_pivot)
                else:
                    zone_high = max(zone_high, other_pivot)
                strength += 20  # Each pivot point = 20 strength units

        zones_raw.append([zone_high, zone_low, strength])

    # Step 4: Add touch count from recent price action
    lookback_candles = candles[-min(loopback_period, len(candles)) :]

    for zone_row in zones_raw:
        zone_high, zone_low, touch_strength = zone_row
        touch_count = 0

        for candle in lookback_candles:
            # Check if any OHLC is within zone
            if (
                (zone_low <= candle["high"] <= zone_high)
                or (zone_low <= candle["low"] <= zone_high)
                or (zone_low <= candle["open"] <= zone_high)
                or (zone_low <= candle["close"] <= zone_high)
            ):
                touch_count += 1

        zone_row[2] += touch_count  # Add touches to existing pivot strength

    # Step 5: Remove duplicate/overlapping zones and filter by min strength
    unique_zones = {}

    for zone_high, zone_low, strength in zones_raw:
        if strength < min_strength * 20:  # Min strength threshold
            continue

        # Use zone_low as key to group overlapping zones
        key = round(zone_low, 2)

        if key not in unique_zones or unique_zones[key][2] < strength:
            unique_zones[key] = [zone_high, zone_low, strength]

    # Step 6: Sort by strength (descending) and limit to max_zones
    sorted_zones = sorted(
        unique_zones.values(),
        key=lambda x: x[2],
        reverse=True,
    )[:max_zones]

    # Step 7: Classify as support or resistance based on current price
    sr_zones = []

    for zone_high, zone_low, strength in sorted_zones:
        is_support = zone_low < current_price
        zone_type = "support" if is_support else "resistance"

        sr_zones.append(
            SRZone(
                zone_type=zone_type,
                top=zone_high,
                bottom=zone_low,
                strength=strength,
                is_support=is_support,
            )
        )

    return sr_zones


def detect_breakouts(
    zones: list[SRZone],
    current_price: float,
    previous_price: Optional[float] = None,
) -> tuple[bool, Optional[str]]:
    """
    Detect if price has just broken a support or resistance zone.

    Args:
        zones: List of SRZone objects
        current_price: Current price
        previous_price: Previous close/candle price (for breakout detection)

    Returns:
        (breakout_detected, breakout_type) where type is "support_broken" or "resistance_broken"
    """
    if previous_price is None:
        return False, None

    for zone in zones:
        # Check for resistance breakout (price crosses above)
        if (
            previous_price <= zone.top
            and current_price > zone.top
            and not zone.is_support
        ):
            return True, "resistance_broken"

        # Check for support breakout (price crosses below)
        if (
            previous_price >= zone.bottom
            and current_price < zone.bottom
            and zone.is_support
        ):
            return True, "support_broken"

    return False, None


def analyze_sr_zones(
    symbol: str,
    timeframe: str,
    candles: list[dict],
    current_price: float,
    previous_price: Optional[float] = None,
    pivot_period: int = 5,
    loopback_period: int = 250,
    channel_width_pct: float = 6.0,
    min_strength: float = 2.0,
    max_zones: int = 6,
) -> SRZoneAnalysis:
    """
    Complete S/R zone analysis for a symbol and timeframe.

    Args:
        symbol: Trading symbol (e.g., "NIFTY")
        timeframe: Timeframe label (e.g., "15m", "1h", "daily")
        candles: List of candle dicts with OHLC data
        current_price: Current price
        previous_price: Previous candle close (for breakout detection)
        pivot_period: Loopback for pivot detection
        loopback_period: Bars for touch counting
        channel_width_pct: Max zone width %
        min_strength: Min touches for valid zone
        max_zones: Max zones to return

    Returns:
        SRZoneAnalysis object with zones and breakout detection
    """
    zones = calculate_sr_zones(
        candles=candles,
        current_price=current_price,
        pivot_period=pivot_period,
        loopback_period=loopback_period,
        channel_width_pct=channel_width_pct,
        min_strength=min_strength,
        max_zones=max_zones,
    )

    breakout_detected, breakout_type = detect_breakouts(zones, current_price, previous_price)

    return SRZoneAnalysis(
        symbol=symbol,
        timeframe=timeframe,
        zones=zones,
        breakout_detected=breakout_detected,
        breakout_type=breakout_type,
    )
