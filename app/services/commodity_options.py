"""MCX commodity option chain scan — open=high / open=low strike signals."""
from __future__ import annotations

from typing import Any, Optional

COMMODITY_OPTION_CHAIN_SYMBOLS = frozenset({"CRUDE", "NATURALGAS"})

COMMODITY_OPTION_UNDERLYING_KEYS = {
    "CRUDE": "MCX_FO|231|CRUDEOIL",
    "NATURALGAS": "MCX_FO|232|NATURALGAS",
}


def _safe_float(value: Any) -> Optional[float]:
    if value is None:
        return None
    try:
        num = float(value)
    except (TypeError, ValueError):
        return None
    if num != num:
        return None
    return num


def extract_market_data_ohlc(market_data: dict[str, Any]) -> tuple[Optional[float], Optional[float], Optional[float]]:
    """Read open/high/low from Upstox option market_data (flat or nested ohlc)."""
    if not isinstance(market_data, dict):
        return None, None, None
    nested = market_data.get("ohlc") if isinstance(market_data.get("ohlc"), dict) else {}
    open_px = _safe_float(market_data.get("open") or market_data.get("open_price") or nested.get("open"))
    high_px = _safe_float(market_data.get("high") or market_data.get("high_price") or nested.get("high"))
    low_px = _safe_float(market_data.get("low") or market_data.get("low_price") or nested.get("low"))
    return open_px, high_px, low_px


def classify_open_high_low(
    open_px: Optional[float],
    high_px: Optional[float],
    low_px: Optional[float],
    *,
    tolerance_pct: float = 0.0015,
    min_tolerance: float = 0.05,
) -> Optional[str]:
    """Return Open=High or Open=Low when session open matches the extreme."""
    if open_px is None or high_px is None or low_px is None or open_px <= 0:
        return None
    tol = max(abs(open_px) * tolerance_pct, min_tolerance)
    if abs(open_px - high_px) <= tol and abs(high_px - low_px) > tol:
        return "Open=High"
    if abs(open_px - low_px) <= tol and abs(high_px - low_px) > tol:
        return "Open=Low"
    return None


def scan_mcx_option_open_hl_rows(
    overview_rows: list[dict[str, Any]],
    *,
    symbol: str,
    spot: Optional[float] = None,
    min_oi: int = 1,
) -> list[dict[str, Any]]:
    """List MCX option strikes where CE/PE opened at high or low."""
    sym = str(symbol or "").upper()
    hits: list[dict[str, Any]] = []
    for row in overview_rows or []:
        strike = _safe_float(row.get("strike_price"))
        if strike is None:
            continue
        for opt_type, prefix in (("CE", "call"), ("PE", "put")):
            open_px = _safe_float(row.get(f"{prefix}_open"))
            high_px = _safe_float(row.get(f"{prefix}_high"))
            low_px = _safe_float(row.get(f"{prefix}_low"))
            oi = int(row.get(f"{prefix}_oi") or 0)
            ltp = _safe_float(row.get(f"{prefix}_ltp"))
            signal = classify_open_high_low(open_px, high_px, low_px)
            if not signal:
                continue
            if oi < min_oi and (ltp is None or ltp <= 0):
                continue
            dist = None
            if spot is not None and spot > 0:
                dist = round((strike - spot) / spot * 100.0, 2)
            hits.append(
                {
                    "symbol": sym,
                    "strike": strike,
                    "type": opt_type,
                    "signal": signal,
                    "open": open_px,
                    "high": high_px,
                    "low": low_px,
                    "ltp": ltp,
                    "oi": oi,
                    "dist_pct": dist,
                    "label": f"{sym} {int(strike) if strike == int(strike) else strike} {opt_type}",
                }
            )
    hits.sort(
        key=lambda r: (
            0 if r.get("signal") == "Open=High" else 1,
            abs(float(r.get("dist_pct") or 999)),
            -int(r.get("oi") or 0),
        )
    )
    return hits


def build_commodity_option_scan(
    overview_rows: list[dict[str, Any]],
    *,
    symbol: str,
    spot: Optional[float] = None,
    expiry: Optional[str] = None,
) -> dict[str, Any]:
    """Summary payload stored on commodity chain_overview."""
    rows = scan_mcx_option_open_hl_rows(overview_rows, symbol=symbol, spot=spot)
    open_high = [r for r in rows if r.get("signal") == "Open=High"]
    open_low = [r for r in rows if r.get("signal") == "Open=Low"]
    return {
        "symbol": str(symbol or "").upper(),
        "expiry": expiry,
        "spot": spot,
        "open_high_count": len(open_high),
        "open_low_count": len(open_low),
        "strikes": rows,
        "open_high": open_high,
        "open_low": open_low,
    }
