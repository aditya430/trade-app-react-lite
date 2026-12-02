from __future__ import annotations

import logging


import threading


import time


from datetime import date, datetime, timedelta, timezone


from datetime import time as dt_time


from typing import Any, Callable, Optional


from zoneinfo import ZoneInfo


from app.services.instrument_master import STOCK_SYMBOL_ALIASES, get_equity_fo_underlyings, get_master_rows


from app.services.market_hours import is_market_hours


IST = ZoneInfo("Asia/Kolkata")


SYMBOL_TO_INSTRUMENT_KEY = {
    "NIFTY": "NSE_INDEX|Nifty 50",
    "BANKNIFTY": "NSE_INDEX|Nifty Bank",
    "SENSEX": "BSE_INDEX|SENSEX",
    "FINNIFTY": "NSE_INDEX|Nifty Fin Service",
    "MIDCPNIFTY": "NSE_INDEX|NIFTY MID SELECT",
    "NIFTY500": "NSE_INDEX|Nifty 500",
    "BANKEX": "BSE_INDEX|BANKEX",
    # Commodities (MCX Futures)
    "CRUDE": "MCX_FO|231|CRUDEOIL",
    "NATURALGAS": "MCX_FO|232|NATURALGAS",
    "COPPER": "MCX_FO|233|COPPER",
}


MARKET_OPEN_TIME = dt_time(hour=9, minute=15)


TIMEFRAME_BUCKETS = {
    "15m": 15,
    "30m": 30,
    "1h": 60,
    "2h": 120,
}


PRIMARY_SIGNAL_TIMEFRAME = "30m"


_AGGREGATION_CACHE_LOCAL = threading.local()


_STOCK_INSTRUMENT_KEY_CACHE: Optional[dict[str, str]] = None


_COMMODITY_FUTURES_INSTRUMENT_KEY_CACHE: Optional[dict[str, str]] = None


COMMODITY_SYMBOLS = frozenset({"CRUDE", "NATURALGAS", "COPPER"})


COMMODITY_UNDERLYING_ALIASES: dict[str, set[str]] = {
    "CRUDE": {"CRUDEOIL", "CRUDE OIL", "CRUDE"},
    "NATURALGAS": {"NATURALGAS", "NAT GAS", "NATURAL GAS"},
    "COPPER": {"COPPER"},
}


_STOCK_FUTURES_INSTRUMENT_KEY_CACHE: Optional[dict[str, str]] = None


_MASTER_CACHE_RETRY_SECONDS = 60


_MASTER_CACHE_FAILED_AT: dict[str, float] = {}


def _load_master_cache(name: str, current: Optional[dict], build: Callable[[], dict]) -> dict:
    """Return ``current`` if populated, else (re)build it; never keep a failed build."""
    if current:
        return current
    failed_at = _MASTER_CACHE_FAILED_AT.get(name)
    if failed_at is not None and time.monotonic() - failed_at < _MASTER_CACHE_RETRY_SECONDS:
        return {}
    try:
        built = build()
    except Exception:
        logging.getLogger(__name__).warning("Could not load %s from the instrument master", name, exc_info=True)
        built = {}
    if built:
        _MASTER_CACHE_FAILED_AT.pop(name, None)
        return built
    _MASTER_CACHE_FAILED_AT[name] = time.monotonic()
    return {}


def get_instrument_key(symbol_name: str) -> str:
    """
    Map a spot symbol name (e.g., 'NIFTY') to its Upstox option-chain
    instrument key (e.g., 'NSE_FO|10001|NIFTY').

    Raises ValueError if symbol is not supported.
    """
    normalized = (symbol_name or "").strip()
    if "|" in normalized:
        # Allow directly stored instrument keys in DB symbols table.
        return normalized

    key = SYMBOL_TO_INSTRUMENT_KEY.get(normalized.upper())
    if normalized.upper() in COMMODITY_SYMBOLS:
        resolved = _resolve_commodity_futures_instrument_key(normalized)
        if resolved:
            return resolved
    if key:
        return key

    # Stocks use NSE_EQ underlying keys resolved from Upstox instrument master.
    if is_fo_stock(normalized):
        stock_key = _resolve_stock_instrument_key(normalized)
        if stock_key:
            return stock_key
        raise ValueError(
            f"Unsupported/unknown stock symbol for instrument key resolution: {symbol_name}. "
            "Check symbol naming or alias mapping."
        )

    raise ValueError(
        f"Unsupported symbol: {symbol_name}. "
        f"Supported: {', '.join(SYMBOL_TO_INSTRUMENT_KEY.keys())}"
    )


def _build_stock_instrument_key_cache() -> dict[str, str]:
    """Build a symbol->instrument_key map for NSE_EQ from Upstox master."""
    cache: dict[str, str] = {}
    for row in get_master_rows():
        if str(row.get("segment") or "").upper() != "NSE_EQ":
            continue

        instrument_key = str(row.get("instrument_key") or "").strip()
        if not instrument_key:
            continue

        for candidate in [row.get("trading_symbol"), row.get("symbol"), row.get("name")]:
            if candidate:
                cache[str(candidate).strip().upper()] = instrument_key

    return cache


def _resolve_stock_instrument_key(symbol_name: str) -> Optional[str]:
    """Resolve active stock symbols to valid NSE_EQ keys."""
    global _STOCK_INSTRUMENT_KEY_CACHE
    from app.services.instrument_master import display_mode
    if display_mode():
        from app.services.pnf_cash_breadth import resolve_instruments
        alias=STOCK_SYMBOL_ALIASES.get(str(symbol_name).upper(),str(symbol_name).upper())
        return resolve_instruments([alias],get_master_rows()).get(alias)

    _STOCK_INSTRUMENT_KEY_CACHE = _load_master_cache("_STOCK_INSTRUMENT_KEY_CACHE", _STOCK_INSTRUMENT_KEY_CACHE, _build_stock_instrument_key_cache)

    symbol_upper = (symbol_name or "").strip().upper()
    alias = STOCK_SYMBOL_ALIASES.get(symbol_upper, symbol_upper)

    return (
        _STOCK_INSTRUMENT_KEY_CACHE.get(symbol_upper)
        or _STOCK_INSTRUMENT_KEY_CACHE.get(alias)
    )


def _normalize_symbol_variants(symbol_name: str) -> list[str]:
    """Return a small set of normalized symbol variants for master-data matching."""
    raw = (symbol_name or "").strip().upper()
    variants = [raw]
    for candidate in [raw.replace("-", " "), raw.replace("-", ""), raw.replace("&", "AND")]:
        candidate = candidate.strip().upper()
        if candidate and candidate not in variants:
            variants.append(candidate)

    alias = STOCK_SYMBOL_ALIASES.get(raw)
    if alias:
        alias_variants = [alias.strip().upper(), alias.replace("-", " ").strip().upper(), alias.replace("-", "").strip().upper()]
        for candidate in alias_variants:
            if candidate and candidate not in variants:
                variants.append(candidate)

    return variants


def _parse_master_expiry(value: Any) -> Optional[date]:
    """Parse a master-data expiry field into a date when possible."""
    if not value:
        return None
    if isinstance(value, date):
        return value

    if isinstance(value, (int, float)):
        try:
            timestamp = float(value)
            if timestamp > 10_000_000_000:
                timestamp /= 1000.0
            return datetime.fromtimestamp(timestamp, tz=timezone.utc).date()
        except (OSError, OverflowError, TypeError, ValueError):
            return None

    text = str(value).strip()
    if not text:
        return None

    try:
        numeric_timestamp = float(text)
    except ValueError:
        numeric_timestamp = None
    if numeric_timestamp is not None:
        try:
            if numeric_timestamp > 10_000_000_000:
                numeric_timestamp /= 1000.0
            return datetime.fromtimestamp(numeric_timestamp, tz=timezone.utc).date()
        except (OSError, OverflowError, ValueError):
            return None

    for fmt in ("%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y"):
        try:
            return datetime.strptime(text[:10], fmt).date()
        except ValueError:
            continue

    try:
        return datetime.fromisoformat(text[:10]).date()
    except Exception:
        return None


def _build_stock_futures_instrument_key_cache() -> dict[str, str]:
    """Build a symbol->instrument_key map for the nearest stock futures contracts."""
    today = date.today()
    candidates_by_symbol: dict[str, list[tuple[Optional[date], str]]] = {}

    for row in get_master_rows():
        segment = str(row.get("segment") or "").upper()
        if segment not in {"NSE_FO", "BSE_FO"}:
            continue

        instrument_key = str(row.get("instrument_key") or "").strip()
        if not instrument_key:
            continue

        instrument_type = str(row.get("instrument_type") or row.get("instrumentType") or "").upper()
        if instrument_type and not instrument_type.startswith("FUT"):
            continue

        expiry = _parse_master_expiry(row.get("expiry") or row.get("expiry_date") or row.get("expiryDate"))
        symbols_to_match = [
            row.get("underlying_symbol"),
            row.get("asset_symbol"),
            row.get("name"),
            row.get("symbol"),
            row.get("trading_symbol"),
        ]

        normalized_candidates: set[str] = set()
        for candidate in symbols_to_match:
            if not candidate:
                continue
            for variant in _normalize_symbol_variants(str(candidate)):
                normalized_candidates.add(variant)

        if not normalized_candidates:
            continue

        for candidate in normalized_candidates:
            candidates_by_symbol.setdefault(candidate, []).append((expiry, instrument_key))

    resolved: dict[str, str] = {}
    for symbol_name, instrument_rows in candidates_by_symbol.items():
        future_rows = [item for item in instrument_rows if item[0] is not None and item[0] >= today]
        if future_rows:
            chosen_key = min(future_rows, key=lambda item: item[0])[1]
        else:
            chosen_key = max(instrument_rows, key=lambda item: item[0] or date.min)[1]
        resolved[symbol_name] = chosen_key

    return resolved


def _commodity_row_matches(row: dict[str, Any], aliases: set[str]) -> bool:
    instrument_type = str(row.get("instrument_type") or "").upper()
    option_type = str(row.get("option_type") or "").upper()
    if option_type in {"CE", "PE"} or instrument_type in {"CE", "PE", "OPT", "OPTFUT"}:
        return False

    for field in (
        row.get("underlying_symbol"),
        row.get("asset_symbol"),
        row.get("name"),
        row.get("trading_symbol"),
        row.get("symbol"),
    ):
        if not field:
            continue
        field_upper = str(field).strip().upper()
        if field_upper in aliases:
            return True
        if any(alias in field_upper for alias in aliases):
            return True
    return False


def _build_commodity_futures_instrument_key_cache() -> dict[str, str]:
    """Build a symbol->instrument_key map for nearest MCX futures contracts."""
    today = date.today()
    candidates_by_symbol: dict[str, list[tuple[Optional[date], str]]] = {}

    for row in get_master_rows():
        segment = str(row.get("segment") or "").upper()
        if segment != "MCX_FO":
            continue

        instrument_key = str(row.get("instrument_key") or "").strip()
        if not instrument_key:
            continue

        expiry = _parse_master_expiry(row.get("expiry"))
        for commodity_sym, aliases in COMMODITY_UNDERLYING_ALIASES.items():
            if _commodity_row_matches(row, aliases):
                candidates_by_symbol.setdefault(commodity_sym, []).append((expiry, instrument_key))

    resolved: dict[str, str] = {}
    for symbol_name, instrument_rows in candidates_by_symbol.items():
        future_rows = [item for item in instrument_rows if item[0] is None or item[0] >= today]
        if future_rows:
            chosen_key = min(future_rows, key=lambda item: item[0] or date.max)[1]
        else:
            chosen_key = max(instrument_rows, key=lambda item: item[0] or date.min)[1]
        resolved[symbol_name] = chosen_key

    return resolved


def _resolve_commodity_futures_instrument_key(symbol_name: str) -> Optional[str]:
    """Resolve a commodity symbol to its nearest MCX futures contract instrument key."""
    global _COMMODITY_FUTURES_INSTRUMENT_KEY_CACHE

    symbol_upper = (symbol_name or "").strip().upper()
    if symbol_upper not in COMMODITY_SYMBOLS:
        return None

    _COMMODITY_FUTURES_INSTRUMENT_KEY_CACHE = _load_master_cache("_COMMODITY_FUTURES_INSTRUMENT_KEY_CACHE", _COMMODITY_FUTURES_INSTRUMENT_KEY_CACHE, _build_commodity_futures_instrument_key_cache)

    return _COMMODITY_FUTURES_INSTRUMENT_KEY_CACHE.get(symbol_upper)


def _resolve_stock_futures_instrument_key(symbol_name: str) -> Optional[str]:
    """Resolve a stock symbol to its nearest futures contract instrument key."""
    global _STOCK_FUTURES_INSTRUMENT_KEY_CACHE

    _STOCK_FUTURES_INSTRUMENT_KEY_CACHE = _load_master_cache("_STOCK_FUTURES_INSTRUMENT_KEY_CACHE", _STOCK_FUTURES_INSTRUMENT_KEY_CACHE, _build_stock_futures_instrument_key_cache)

    for variant in _normalize_symbol_variants(symbol_name):
        instrument_key = _STOCK_FUTURES_INSTRUMENT_KEY_CACHE.get(variant)
        if instrument_key:
            return instrument_key
    return None


def is_fo_stock(symbol_name: str) -> bool:
    """Check if a symbol is an F&O individual stock (1h EW only, no options)."""
    indices_commodities = ["NIFTY", "BANKNIFTY", "SENSEX", "FINNIFTY", "MIDCPNIFTY", "BANKEX", "CRUDE", "NATURALGAS", "COPPER"]
    return (symbol_name or "").upper() not in indices_commodities


def _safe_float(value: Any) -> Optional[float]:
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _safe_int(value: Any) -> Optional[int]:
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _clamp(value: float, lower: float, upper: float) -> float:
    return max(lower, min(value, upper))


def _extract_option_chain_rows(payload: dict[str, Any]) -> list[dict[str, Any]]:
    """
    Return a list of raw option rows from the Upstox response.
    The API shape can vary, so we search common locations.
    """
    if not payload:
        return []

    if isinstance(payload, list):
        return payload

    if isinstance(payload, dict):
        direct_data = payload.get("data")
        if isinstance(direct_data, list):
            return direct_data
        if isinstance(direct_data, dict):
            for key in ("option_chain", "optionChain", "records", "items", "chain", "data"):
                rows = direct_data.get(key)
                if isinstance(rows, list):
                    return rows

        for key in ("option_chain", "optionChain"):
            rows = payload.get(key)
            if isinstance(rows, list):
                return rows
    return []


def _normalize_chain_entry(entry: dict[str, Any]) -> dict[str, Any]:
    """Map one strike-level option-chain entry into a flat analytics row."""
    from app.services.commodity_options import extract_market_data_ohlc

    call_options = entry.get("call_options") or {}
    put_options = entry.get("put_options") or {}
    call_md = call_options.get("market_data") or {}
    put_md = put_options.get("market_data") or {}
    call_greeks = call_options.get("option_greeks") or {}
    put_greeks = put_options.get("option_greeks") or {}
    call_open, call_high, call_low = extract_market_data_ohlc(call_md)
    put_open, put_high, put_low = extract_market_data_ohlc(put_md)

    strike = _safe_float(entry.get("strike_price") or entry.get("strikePrice"))
    call_oi = _safe_int(call_md.get("oi")) or 0
    put_oi = _safe_int(put_md.get("oi")) or 0
    call_prev_oi = _safe_int(call_md.get("prev_oi"))
    put_prev_oi = _safe_int(put_md.get("prev_oi"))

    return {
        "expiry": entry.get("expiry"),
        "underlying_key": entry.get("underlying_key") or entry.get("underlyingKey"),
        "underlying_spot_price": _safe_float(entry.get("underlying_spot_price") or entry.get("underlyingSpotPrice")),
        "strike_price": strike,
        "call_ltp": _safe_float(call_md.get("ltp")),
        "put_ltp": _safe_float(put_md.get("ltp")),
        "call_instrument_key": call_options.get("instrument_key"),
        "put_instrument_key": put_options.get("instrument_key"),
        "call_last_trade_time": call_md.get("ltt") or call_md.get("last_trade_time"),
        "put_last_trade_time": put_md.get("ltt") or put_md.get("last_trade_time"),
        "call_open": call_open,
        "call_high": call_high,
        "call_low": call_low,
        "put_open": put_open,
        "put_high": put_high,
        "put_low": put_low,
        "call_oi": call_oi,
        "put_oi": put_oi,
        "call_prev_oi": call_prev_oi,
        "put_prev_oi": put_prev_oi,
        "call_oi_change": call_oi - call_prev_oi if call_prev_oi is not None else None,
        "put_oi_change": put_oi - put_prev_oi if put_prev_oi is not None else None,
        "call_volume": _safe_int(call_md.get("volume")) or 0,
        "put_volume": _safe_int(put_md.get("volume")) or 0,
        "call_bid": _safe_float(call_md.get("bid_price")),
        "call_ask": _safe_float(call_md.get("ask_price")),
        "put_bid": _safe_float(put_md.get("bid_price")),
        "put_ask": _safe_float(put_md.get("ask_price")),
        "call_bid_qty": _safe_int(call_md.get("bid_qty")) or 0,
        "call_ask_qty": _safe_int(call_md.get("ask_qty")) or 0,
        "put_bid_qty": _safe_int(put_md.get("bid_qty")) or 0,
        "put_ask_qty": _safe_int(put_md.get("ask_qty")) or 0,
        "call_iv": _safe_float(call_greeks.get("iv")),
        "put_iv": _safe_float(put_greeks.get("iv")),
        "call_delta": _safe_float(call_greeks.get("delta")),
        "put_delta": _safe_float(put_greeks.get("delta")),
        "call_gamma": _safe_float(call_greeks.get("gamma")),
        "put_gamma": _safe_float(put_greeks.get("gamma")),
    }


def _compute_level_score(
    row: dict[str, Any],
    *,
    side: str,
    spot: Optional[float],
    max_oi: int,
    max_buildup: int,
    max_volume: int,
    max_distance: float,
) -> dict[str, Any]:
    """
    Score support and resistance using more than raw OI.

    The model gives most weight to absolute OI, then fresh OI buildup,
    then traded volume, and finally proximity to the current spot.
    This keeps the ranking practical: strong walls matter most, but nearby
    active strikes get promoted over stale or very distant levels.
    """
    is_support = side == "support"
    side_prefix = "put" if is_support else "call"

    oi_value = int(row.get(f"{side_prefix}_oi") or 0)
    oi_change = int(row.get(f"{side_prefix}_oi_change") or 0)
    volume = int(row.get(f"{side_prefix}_volume") or 0)
    strike_price = _safe_float(row.get("strike_price"))

    oi_strength = oi_value / max(max_oi, 1)
    buildup_strength = max(oi_change, 0) / max(max_buildup, 1)
    volume_strength = volume / max(max_volume, 1)

    if spot is None or strike_price is None:
        proximity_strength = 0.5
        distance_from_spot = None
    else:
        distance_from_spot = round(strike_price - spot, 2)
        proximity_strength = 1 - min(abs(distance_from_spot) / max(max_distance, 1.0), 1)

    weighted_score = (
        0.45 * oi_strength
        + 0.25 * buildup_strength
        + 0.20 * volume_strength
        + 0.10 * proximity_strength
    )
    score = round(weighted_score * 100, 2)

    enriched = dict(row)
    enriched.update(
        {
            "distance_from_spot": distance_from_spot,
            f"{side}_score": score,
            f"{side}_components": {
                "oi_strength": round(oi_strength * 100, 2),
                "oi_buildup_strength": round(buildup_strength * 100, 2),
                "volume_strength": round(volume_strength * 100, 2),
                "proximity_strength": round(proximity_strength * 100, 2),
            },
        }
    )
    return enriched


def _rank_levels(candidates: list[dict[str, Any]], side: str, spot: Optional[float]) -> list[dict[str, Any]]:
    if not candidates:
        return []

    is_support = side == "support"
    side_prefix = "put" if is_support else "call"

    max_oi = max(int(row.get(f"{side_prefix}_oi") or 0) for row in candidates)
    max_buildup = max(max(int(row.get(f"{side_prefix}_oi_change") or 0), 0) for row in candidates)
    max_volume = max(int(row.get(f"{side_prefix}_volume") or 0) for row in candidates)

    if spot is None:
        max_distance = 1.0
    else:
        distances = [
            abs((_safe_float(row.get("strike_price")) or spot) - spot)
            for row in candidates
        ]
        max_distance = max(distances) if distances else 1.0

    scored = [
        _compute_level_score(
            row,
            side=side,
            spot=spot,
            max_oi=max_oi,
            max_buildup=max_buildup,
            max_volume=max_volume,
            max_distance=max_distance,
        )
        for row in candidates
    ]

    return sorted(
        scored,
        key=lambda row: (
            -(row.get(f"{side}_score") or 0),
            abs(row.get("distance_from_spot") or 0),
        ),
    )[:3]


def _nearest_level(levels: list[dict[str, Any]], spot: Optional[float]) -> Optional[dict[str, Any]]:
    if not levels or spot is None:
        return levels[0] if levels else None
    return min(
        levels,
        key=lambda row: abs((_safe_float(row.get("strike_price")) or spot) - spot),
    )


def _estimate_futures_price(flat_rows: list[dict[str, Any]], spot: Optional[float]) -> dict[str, Any]:
    """
    Estimate synthetic futures from ATM strike using put-call parity:
    F ~= K + CE - PE
    """
    if not flat_rows or spot is None:
        return {}

    atm_row = min(
        (row for row in flat_rows if row.get("strike_price") is not None),
        key=lambda row: abs(float(row["strike_price"]) - float(spot)),
        default=None,
    )
    if not atm_row:
        return {}

    strike = _safe_float(atm_row.get("strike_price"))
    call_ltp = _safe_float(atm_row.get("call_ltp"))
    put_ltp = _safe_float(atm_row.get("put_ltp"))
    if strike is None or call_ltp is None or put_ltp is None:
        return {}

    futures_price = strike + call_ltp - put_ltp
    premium = futures_price - float(spot)
    if premium > 0.05:
        premium_status = "premium"
    elif premium < -0.05:
        premium_status = "discount"
    else:
        premium_status = "at_par"

    return {
        "atm_strike": round(strike, 2),
        "futures_price": round(futures_price, 2),
        "futures_premium": round(premium, 2),
        "futures_premium_status": premium_status,
    }


def _candle_ist_date(ts: datetime) -> date:
    """Calendar date of a candle in IST (NSE session timezone)."""
    if ts.tzinfo is None:
        localized = ts.replace(tzinfo=IST)
    else:
        localized = ts.astimezone(IST)
    return localized.date()


def ist_trading_date() -> date:
    return datetime.now(IST).date()


def _extract_candles(payload: dict[str, Any]) -> list[dict[str, Any]]:
    candles = ((payload or {}).get("data") or {}).get("candles") or []
    normalized: list[dict[str, Any]] = []
    for candle in candles:
        if not isinstance(candle, list) or len(candle) < 5:
            continue
        try:
            candle_ts = datetime.fromisoformat(str(candle[0]))
        except ValueError:
            continue
        if candle_ts.tzinfo is None:
            candle_ts = candle_ts.replace(tzinfo=IST)
        normalized.append(
            {
                "ts": candle_ts,
                "open": _safe_float(candle[1]) or 0.0,
                "high": _safe_float(candle[2]) or 0.0,
                "low": _safe_float(candle[3]) or 0.0,
                "close": _safe_float(candle[4]) or 0.0,
                "volume": _safe_int(candle[5]) or 0,
                "oi": _safe_int(candle[6]) or 0 if len(candle) > 6 else 0,
            }
        )
    return sorted(normalized, key=lambda row: row["ts"])


def merge_session_daily_bar(
    daily_candles: list[dict[str, Any]],
    intraday_candles: list[dict[str, Any]],
    *,
    now: datetime | None = None,
) -> list[dict[str, Any]]:
    """Append or replace today's developing daily bar from intraday 1m candles."""
    if not intraday_candles:
        return list(daily_candles or [])

    session_day = ist_trading_date()
    day_bars = [c for c in intraday_candles if c.get("ts") and _candle_ist_date(c["ts"]) == session_day]
    if not day_bars:
        return list(daily_candles or [])

    has_official_today = any(
        c.get("ts") and _candle_ist_date(c["ts"]) == session_day for c in (daily_candles or [])
    )
    if has_official_today and not is_market_hours(now):
        return list(daily_candles or [])

    day_bars.sort(key=lambda row: row["ts"])
    tzinfo = day_bars[0]["ts"].tzinfo
    session_ts = datetime.combine(session_day, dt_time(0, 0), tzinfo=tzinfo)
    session_daily = {
        "ts": session_ts,
        "open": float(day_bars[0]["open"]),
        "high": max(float(c["high"]) for c in day_bars),
        "low": min(float(c["low"]) for c in day_bars),
        "close": float(day_bars[-1]["close"]),
        "volume": sum(int(c.get("volume") or 0) for c in day_bars),
        "oi": int(day_bars[-1].get("oi") or 0),
    }

    merged = [c for c in (daily_candles or []) if not (c.get("ts") and _candle_ist_date(c["ts"]) == session_day)]
    merged.append(session_daily)
    return sorted(merged, key=lambda row: row["ts"])


def _bucket_start(ts: datetime, minutes: int) -> datetime:
    session_anchor = ts.replace(
        hour=MARKET_OPEN_TIME.hour,
        minute=MARKET_OPEN_TIME.minute,
        second=0,
        microsecond=0,
    )
    minute_offset = max(int((ts - session_anchor).total_seconds() // 60), 0)
    bucket_offset = (minute_offset // minutes) * minutes
    return session_anchor + timedelta(minutes=bucket_offset)


def _reset_aggregation_cache() -> None:
    """Start a fresh per-worker cache for one symbol's timeframe aggregations."""
    _AGGREGATION_CACHE_LOCAL.cache = {}


def _aggregate_candles(candles: list[dict[str, Any]], minutes: int) -> list[dict[str, Any]]:
    cache = getattr(_AGGREGATION_CACHE_LOCAL, "cache", None)
    cache_key = (id(candles), int(minutes))
    if cache is not None and cache_key in cache:
        return cache[cache_key]

    if not candles:
        aggregated: list[dict[str, Any]] = []
        if cache is not None:
            cache[cache_key] = aggregated
        return aggregated

    buckets: dict[datetime, dict[str, Any]] = {}
    for candle in candles:
        bucket = _bucket_start(candle["ts"], minutes)
        existing = buckets.get(bucket)
        if existing is None:
            buckets[bucket] = {
                "ts": bucket,
                "open": candle["open"],
                "high": candle["high"],
                "low": candle["low"],
                "close": candle["close"],
                "volume": candle["volume"],
                "oi": candle["oi"],
            }
            continue

        existing["high"] = max(existing["high"], candle["high"])
        existing["low"] = min(existing["low"], candle["low"])
        existing["close"] = candle["close"]
        existing["volume"] += candle["volume"]
        existing["oi"] = candle["oi"]

    aggregated = [buckets[key] for key in sorted(buckets.keys())]
    if cache is not None:
        cache[cache_key] = aggregated
    return aggregated


def _ema(values: list[float], period: int) -> list[float]:
    if not values:
        return []
    multiplier = 2 / (period + 1)
    result = [values[0]]
    for value in values[1:]:
        result.append((value - result[-1]) * multiplier + result[-1])
    return result


def _compute_rsi(closes: list[float], period: int = 14) -> Optional[float]:
    if len(closes) <= period:
        return None

    gains: list[float] = []
    losses: list[float] = []
    for index in range(1, len(closes)):
        delta = closes[index] - closes[index - 1]
        gains.append(max(delta, 0.0))
        losses.append(max(-delta, 0.0))

    avg_gain = sum(gains[:period]) / period
    avg_loss = sum(losses[:period]) / period

    for index in range(period, len(gains)):
        avg_gain = ((avg_gain * (period - 1)) + gains[index]) / period
        avg_loss = ((avg_loss * (period - 1)) + losses[index]) / period

    if avg_loss == 0:
        return 100.0
    rs = avg_gain / avg_loss
    return round(100 - (100 / (1 + rs)), 2)


def _compute_adx(candles: list[dict[str, Any]], period: int = 14) -> Optional[float]:
    if len(candles) <= period + 1:
        return None

    highs = [float(candle["high"]) for candle in candles]
    lows = [float(candle["low"]) for candle in candles]
    closes = [float(candle["close"]) for candle in candles]

    tr_list: list[float] = []
    plus_dm: list[float] = []
    minus_dm: list[float] = []

    for index in range(1, len(candles)):
        high_diff = highs[index] - highs[index - 1]
        low_diff = lows[index - 1] - lows[index]

        plus_dm.append(high_diff if high_diff > low_diff and high_diff > 0 else 0.0)
        minus_dm.append(low_diff if low_diff > high_diff and low_diff > 0 else 0.0)

        true_range = max(
            highs[index] - lows[index],
            abs(highs[index] - closes[index - 1]),
            abs(lows[index] - closes[index - 1]),
        )
        tr_list.append(true_range)

    if len(tr_list) < period:
        return None

    tr14 = sum(tr_list[:period])
    plus14 = sum(plus_dm[:period])
    minus14 = sum(minus_dm[:period])
    dx_values: list[float] = []

    for index in range(period, len(tr_list)):
        tr14 = tr14 - (tr14 / period) + tr_list[index]
        plus14 = plus14 - (plus14 / period) + plus_dm[index]
        minus14 = minus14 - (minus14 / period) + minus_dm[index]

        if tr14 == 0:
            continue
        plus_di = (plus14 / tr14) * 100
        minus_di = (minus14 / tr14) * 100
        di_sum = plus_di + minus_di
        if di_sum == 0:
            continue
        dx_values.append(abs(plus_di - minus_di) / di_sum * 100)

    if not dx_values:
        return None
    adx = sum(dx_values[-period:]) / min(len(dx_values), period)
    return round(adx, 2)


def _compute_session_vwap(intraday_candles: list[dict[str, Any]]) -> Optional[float]:
    if not intraday_candles:
        return None

    latest_date = intraday_candles[-1]["ts"].date()
    day_candles = [candle for candle in intraday_candles if candle["ts"].date() == latest_date]
    if not day_candles:
        return None

    cumulative_tp_vol = 0.0
    cumulative_vol = 0.0
    for candle in day_candles:
        close_price = float(candle["close"])
        typical_price = (float(candle["high"]) + float(candle["low"]) + close_price) / 3
        volume = float(candle.get("volume") or 0)
        cumulative_tp_vol += typical_price * volume
        cumulative_vol += volume

    if cumulative_vol <= 0:
        return day_candles[-1]["close"]
    return round(cumulative_tp_vol / cumulative_vol, 2)


def _build_technical_summary(chain_overview: dict[str, Any], intraday_candles: list[dict[str, Any]], daily_candles: Optional[list[dict[str, Any]]] = None) -> dict[str, Any]:
    primary_candles = _aggregate_candles(
        intraday_candles,
        TIMEFRAME_BUCKETS[PRIMARY_SIGNAL_TIMEFRAME],
    )
    closes = [float(candle["close"]) for candle in primary_candles if candle.get("close")]

    if len(closes) < 25:
        return {
            "status": "insufficient_data",
            "timeframe": PRIMARY_SIGNAL_TIMEFRAME,
        }

    current_price = closes[-1]
    previous_close = closes[-2] if len(closes) > 1 else closes[-1]

    # Calculate multiple EMAs
    # Compute full EMA series so we can detect crossovers on the last two bars.
    ema_9_series  = _ema(closes, 9)  if len(closes) >= 9  else [closes[-1]]
    ema_21_series = _ema(closes, 21) if len(closes) >= 21 else [closes[-1]]
    ema_50_series = _ema(closes, 50) if len(closes) >= 50 else ema_21_series
    ema_9  = ema_9_series[-1]
    ema_21 = ema_21_series[-1]
    ema_50 = ema_50_series[-1]

    # Previous-bar EMA values (index -2) for crossover detection.
    ema_9_prev  = ema_9_series[-2]  if len(ema_9_series)  >= 2 else ema_9
    ema_21_prev = ema_21_series[-2] if len(ema_21_series) >= 2 else ema_21
    ema_50_prev = ema_50_series[-2] if len(ema_50_series) >= 2 else ema_50

    # EMA 100 and 200 use daily candles for meaningful macro structure reference.
    # Intraday 30m bars don't go back far enough to compute these reliably.
    daily_closes = [float(c['close']) for c in (daily_candles or []) if c.get('close')]
    ema_100 = (
        _ema(daily_closes, 100)[-1] if len(daily_closes) >= 100
        else (_ema(closes, 100)[-1] if len(closes) >= 100 else ema_50)
    )
    ema_200 = (
        _ema(daily_closes, 200)[-1] if len(daily_closes) >= 200
        else (_ema(daily_closes, 100)[-1] if len(daily_closes) >= 100 else ema_100)
    )

    vwap = _compute_session_vwap(intraday_candles)
    rsi = _compute_rsi(closes, 14)
    adx = _compute_adx(primary_candles, 14)

    # --- EMA crossovers on 30m bars ---
    # A crossover/crossunder is when the relationship between two EMAs flips
    # between the previous bar and the current bar.
    ema_crossovers: list[str] = []
    # EMA 9 × EMA 21
    if ema_9_prev <= ema_21_prev and ema_9 > ema_21:
        ema_crossovers.append("EMA9 crossed above EMA21 (bullish)")
    elif ema_9_prev >= ema_21_prev and ema_9 < ema_21:
        ema_crossovers.append("EMA9 crossed below EMA21 (bearish)")
    # EMA 21 × EMA 50
    if ema_21_prev <= ema_50_prev and ema_21 > ema_50:
        ema_crossovers.append("EMA21 crossed above EMA50 (bullish)")
    elif ema_21_prev >= ema_50_prev and ema_21 < ema_50:
        ema_crossovers.append("EMA21 crossed below EMA50 (bearish)")

    # --- RSI crossovers on 30m bars ---
    # Build a short RSI series (last 3 values) to detect recent threshold crosses.
    rsi_series: list[Optional[float]] = []
    if len(closes) >= 16:
        for lookback in (2, 1, 0):
            sample = closes[: len(closes) - lookback] if lookback else closes
            rsi_series.append(_compute_rsi(sample, 14))
    rsi_crossovers: list[str] = []
    if len(rsi_series) >= 2:
        rsi_cur  = rsi_series[-1]
        rsi_prev = rsi_series[-2]
        if rsi_cur is not None and rsi_prev is not None:
            # RSI crossing 50 (trend flip signal)
            if rsi_prev <= 50 and rsi_cur > 50:
                rsi_crossovers.append("RSI crossed above 50 (bullish momentum)")
            elif rsi_prev >= 50 and rsi_cur < 50:
                rsi_crossovers.append("RSI crossed below 50 (bearish momentum)")
            # RSI crossing 30 (oversold / potential reversal up)
            if rsi_prev <= 30 and rsi_cur > 30:
                rsi_crossovers.append("RSI exited oversold zone >30 (recovery signal)")
            elif rsi_prev >= 30 and rsi_cur < 30:
                rsi_crossovers.append("RSI entered oversold zone <30 (watch for reversal)")
            # RSI crossing 70 (overbought / potential reversal down)
            if rsi_prev >= 70 and rsi_cur < 70:
                rsi_crossovers.append("RSI exited overbought zone <70 (pullback signal)")
            elif rsi_prev <= 70 and rsi_cur > 70:
                rsi_crossovers.append("RSI entered overbought zone >70 (watch for reversal)")

    momentum_pct = ((current_price - previous_close) / previous_close * 100) if previous_close else 0.0
    trend_score = 0.0
    if vwap is not None:
        trend_score += 35 if current_price > vwap else -35
    trend_score += 35 if current_price > ema_21 else -35
    trend_score += 30 if current_price > ema_50 else -30
    trend_score = round(_clamp(trend_score, -100, 100), 2)

    rsi_breakout = "bullish" if rsi is not None and rsi >= 60 else "bearish" if rsi is not None and rsi <= 40 else "neutral"
    adx_breakout = "active" if adx is not None and adx >= 25 else "weak"
    momentum_label = "bullish" if momentum_pct >= 0.2 else "bearish" if momentum_pct <= -0.2 else "neutral"

    reasons: list[str] = []
    if vwap is not None:
        reasons.append("Above VWAP" if current_price > vwap else "Below VWAP")
    reasons.append("Above EMA21" if current_price > ema_21 else "Below EMA21")
    reasons.append("Above EMA50" if current_price > ema_50 else "Below EMA50")
    if rsi is not None:
        if rsi_breakout == "bullish":
            reasons.append(f"RSI breakout positive ({rsi:.1f})")
        elif rsi_breakout == "bearish":
            reasons.append(f"RSI breakdown negative ({rsi:.1f})")
        else:
            reasons.append(f"RSI neutral ({rsi:.1f})")
    if adx is not None:
        reasons.append(f"ADX breakout strength ({adx:.1f})" if adx_breakout == "active" else f"ADX weak trend ({adx:.1f})")
    reasons.append(f"Momentum {momentum_label} ({momentum_pct:+.2f}%)")

    direction = "long" if trend_score >= 0 else "short"

    return {
        "status": "ok",
        "timeframe": PRIMARY_SIGNAL_TIMEFRAME,
        "current_price": round(current_price, 2),
        "vwap": round(vwap, 2) if vwap is not None else None,
        "ema_9":  round(ema_9, 2),
        "ema_21": round(ema_21, 2),
        "ema_50": round(ema_50, 2),
        "ema_100": round(ema_100, 2),
        "ema_200": round(ema_200, 2),
        "ema_crossovers": ema_crossovers,
        "rsi_14": rsi,
        "rsi_crossovers": rsi_crossovers,
        "adx_14": adx,
        "rsi_breakout": rsi_breakout,
        "adx_breakout": adx_breakout,
        "trend_score": trend_score,
        "trend_label": _trend_label(trend_score, threshold=15),
        "momentum_pct": round(momentum_pct, 3),
        "momentum_label": momentum_label,
        "direction_hint": direction,
        "reasons": reasons,
    }


def _trend_label(score: float, threshold: float = 20) -> str:
    if score >= threshold:
        return "bullish"
    if score <= -threshold:
        return "bearish"
    return "neutral"


def _build_price_trend_summary(timeframe: str, candles: list[dict[str, Any]]) -> dict[str, Any]:
    if len(candles) < 6:
        return {
            "timeframe": timeframe,
            "status": "insufficient_data",
            "candle_count": len(candles),
        }

    sample = candles[-20:]
    closes = [float(candle["close"]) for candle in sample if candle.get("close")]
    if len(closes) < 6:
        return {
            "timeframe": timeframe,
            "status": "insufficient_data",
            "candle_count": len(closes),
        }

    first_close = closes[0]
    last_close = closes[-1]
    pct_change = ((last_close - first_close) / first_close) * 100 if first_close else 0.0
    avg_range_pct = sum(
        ((candle["high"] - candle["low"]) / candle["close"]) * 100
        for candle in sample
        if candle.get("close")
    ) / max(len(sample), 1)

    fast_ema = _ema(closes, 5)[-1]
    slow_ema = _ema(closes, 13)[-1]
    ema_spread_pct = ((fast_ema - slow_ema) / last_close) * 100 if last_close else 0.0

    threshold = max(avg_range_pct * 1.25, 0.12 if timeframe != "daily" else 0.35)
    price_impulse = pct_change / threshold if threshold else 0.0
    ema_impulse = ema_spread_pct / max(threshold / 2, 0.05)
    trend_score = round(_clamp(price_impulse * 65 + ema_impulse * 35, -100, 100), 2)
    trend = _trend_label(trend_score)

    return {
        "timeframe": timeframe,
        "status": "ok",
        "candle_count": len(sample),
        "start_ts": sample[0]["ts"].isoformat(),
        "end_ts": sample[-1]["ts"].isoformat(),
        "start_close": round(first_close, 2),
        "end_close": round(last_close, 2),
        "price_change_pct": round(pct_change, 3),
        "avg_range_pct": round(avg_range_pct, 3),
        "ema_spread_pct": round(ema_spread_pct, 3),
        "trend_score": trend_score,
        "price_trend": trend,
    }


def _chain_bias_score(chain_overview: dict[str, Any]) -> float:
    pressure_score = float(chain_overview.get("pressure_score") or 0.0)
    pcr = chain_overview.get("pcr")
    pcr_score = 0.0
    if pcr is not None:
        pcr_score = _clamp((float(pcr) - 1.0) * 120, -100, 100)
    return round(_clamp((pressure_score * 0.7) + (pcr_score * 0.3), -100, 100), 2)


def _build_divergence_report(
    chain_overview: dict[str, Any],
    intraday_candles: list[dict[str, Any]],
    daily_candles: list[dict[str, Any]],
    *,
    timeframes: set[str] | None = None,
    previous_report: dict[str, Any] | None = None,
) -> dict[str, Any]:
    chain_score = _chain_bias_score(chain_overview)
    chain_bias = _trend_label(chain_score, threshold=12)
    ordered_timeframes = [*TIMEFRAME_BUCKETS, "daily"]
    requested = set(timeframes or ordered_timeframes)
    previous_by_timeframe = {
        str(entry.get("timeframe")): dict(entry)
        for entry in ((previous_report or {}).get("entries") or [])
        if entry.get("timeframe")
    }
    computed: dict[str, dict[str, Any]] = {}
    for timeframe in ordered_timeframes:
        if timeframe not in requested:
            continue
        candles = (
            daily_candles
            if timeframe == "daily"
            else _aggregate_candles(intraday_candles, TIMEFRAME_BUCKETS[timeframe])
        )
        trend_summary = _build_price_trend_summary(timeframe, candles)
        if trend_summary.get("status") != "ok":
            computed[timeframe] = {
                "timeframe": timeframe,
                "status": trend_summary.get("status"),
            }
            continue
        computed[timeframe] = trend_summary

    entries: list[dict[str, Any]] = []
    for timeframe in ordered_timeframes:
        entry = dict(computed.get(timeframe) or previous_by_timeframe.get(timeframe) or {})
        if not entry:
            continue
        entry["timeframe"] = timeframe
        entry["chain_bias"] = chain_bias
        entry["chain_bias_score"] = chain_score
        if entry.get("status") != "ok":
            entries.append(entry)
            continue
        price_trend = str(entry.get("price_trend") or "neutral")
        trend_score = float(entry.get("trend_score") or 0)

        if chain_bias == "bullish" and price_trend == "bearish":
            divergence_label = "bullish divergence"
        elif chain_bias == "bearish" and price_trend == "bullish":
            divergence_label = "bearish divergence"
        elif chain_bias == price_trend and chain_bias != "neutral":
            divergence_label = f"aligned {chain_bias}"
        else:
            divergence_label = "neutral"

        conviction = round(min((abs(chain_score) + abs(trend_score)) / 2, 100), 2)
        entry["divergence_label"] = divergence_label
        entry["conviction"] = conviction
        entries.append(entry)

    ranked_entries = [entry for entry in entries if entry.get("status") == "ok"]
    strongest_entry = next(
        (
            entry
            for entry in sorted(ranked_entries, key=lambda item: item.get("conviction", 0), reverse=True)
            if entry.get("divergence_label") != "neutral"
        ),
        None,
    )
    if strongest_entry is None:
        strongest_entry = max(
            ranked_entries,
            key=lambda entry: entry.get("conviction", 0),
            default=None,
        )

    if strongest_entry:
        summary = (
            f"{strongest_entry['timeframe']} shows {strongest_entry['divergence_label']} "
            f"with price trend {strongest_entry['price_trend']} against chain bias {chain_bias}"
        )
    else:
        summary = "No reliable divergence view yet"

    return {
        "chain_bias": chain_bias,
        "chain_bias_score": chain_score,
        "entries": entries,
        "summary": summary,
    }


def _build_rsi_divergence_report(
    intraday_candles: list[dict[str, Any]],
    daily_candles: list[dict[str, Any]],
    *,
    timeframes: set[str] | None = None,
    previous_report: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build RSI-vs-price divergence summary for Market Alerts.

    Regular divergence:
    - bullish: price Lower High + RSI Higher High (swing highs, oversold filter on desk)
    - bearish: price Higher Low + RSI Lower Low (swing lows, overbought filter on desk)
    """
    from app.services.fo_scanner_divergence import (
        DIVERGENCE_LABEL_NEUTRAL,
        detect_rsi_candlestick_divergence,
    )

    tf_map = {
        "15m": 15,
        "30m": 30,
        "1h": 60,
        "2h": 120,
        "4h": 240,
    }
    ordered_timeframes = [*tf_map, "daily"]
    requested = set(timeframes or ordered_timeframes)
    previous_by_timeframe = {
        str(entry.get("timeframe")): dict(entry)
        for entry in ((previous_report or {}).get("entries") or [])
        if entry.get("timeframe")
    }

    computed: dict[str, dict[str, Any]] = {}
    for timeframe in ordered_timeframes:
        if timeframe not in requested:
            continue
        candles = (
            daily_candles
            if timeframe == "daily"
            else _aggregate_candles(intraday_candles, tf_map[timeframe])
        )
        div = detect_rsi_candlestick_divergence(candles)
        if div.get("status") == "insufficient_data":
            computed[timeframe] = {"timeframe": timeframe, "status": "insufficient_data"}
            continue

        label = str(div.get("divergence_label") or DIVERGENCE_LABEL_NEUTRAL)
        has_div = label not in (DIVERGENCE_LABEL_NEUTRAL, "")
        price_delta_pct = float(div.get("price_delta_pct") or 0.0)
        rsi_prev = float(div.get("rsi_prev") or div.get("rsi_14") or 0.0)
        rsi_now = float(div.get("rsi_now") or div.get("rsi_14") or 0.0)
        rsi_delta = float(div.get("rsi_delta") or (rsi_now - rsi_prev))
        price_prev = float(div.get("price_prev") or 0.0)
        price_now = float(div.get("price_now") or div.get("ltp") or 0.0)
        conviction = float(div.get("conviction") or 0.0)
        if has_div and conviction == 0.0:
            conviction = round(min(abs(price_delta_pct) * 10 + abs(rsi_delta) * 4, 100), 2)

        computed[timeframe] = {
            "timeframe": timeframe,
            "status": "ok",
            "divergence_label": label,
            "price_delta_pct": round(price_delta_pct, 3),
            "price_prev": round(price_prev, 2),
            "price_now": round(price_now, 2),
            "rsi_now": round(rsi_now, 2),
            "rsi_11": round(rsi_now, 2),
            "rsi_prev": round(rsi_prev, 2),
            "rsi_delta": round(rsi_delta, 2),
            "conviction": conviction,
        }

    entries = [
        dict(computed.get(timeframe) or previous_by_timeframe.get(timeframe) or {})
        for timeframe in ordered_timeframes
        if computed.get(timeframe) or previous_by_timeframe.get(timeframe)
    ]

    strongest = next(
        (
            row
            for row in sorted(
                [r for r in entries if r.get("status") == "ok"],
                key=lambda item: item.get("conviction", 0),
                reverse=True,
            )
            if row.get("divergence_label") != DIVERGENCE_LABEL_NEUTRAL
        ),
        None,
    )
    if strongest:
        summary = (
            f"{strongest.get('timeframe', 'N/A')} shows {strongest.get('divergence_label')} "
            f"(pivot RSI Δ {strongest.get('rsi_delta', 0):+.2f}, pivot price Δ {strongest.get('price_delta_pct', 0):+.2f}%)"
        )
    else:
        summary = "No RSI divergence signal"

    return {
        "entries": entries,
        "summary": summary,
    }


def _build_oi_narrative(
    *,
    total_call_oi: int,
    total_put_oi: int,
    pcr: Optional[float],
    pressure_score: float,
    market_bias: str,
    pcr_bias: str,
    support_levels: list[dict[str, Any]],
    resistance_levels: list[dict[str, Any]],
    top_put_strike: Optional[dict[str, Any]],
    top_call_strike: Optional[dict[str, Any]],
    spot: Optional[float],
) -> str:
    """
    Generate a concise smart-agent narrative that interprets OI data and
    tells the trader what is actually happening in the market, not just numbers.

    Logic:
    - PCR + pressure_score → overall directional lean
    - Top put/call strike OI → where the big money has written/bought
    - OI buildup at support vs resistance → fresh vs stale walls
    - Convergence between OI-derived bias and PCR bias → conviction level
    """
    lines: list[str] = []

    # --- Overall market posture ---
    if pcr is not None:
        if pcr > 1.3:
            lines.append(
                f"PCR of {pcr:.2f} is significantly above 1, meaning put writers are dominant — "
                f"market makers are positioned for upside or hedging aggressively, which typically acts as a floor."
            )
        elif pcr > 1.05:
            lines.append(
                f"PCR of {pcr:.2f} is moderately bullish — more puts are written than calls, "
                f"suggesting mild support below current price."
            )
        elif pcr < 0.7:
            lines.append(
                f"PCR of {pcr:.2f} is notably below 1 — call writers dominate, indicating bearish pressure "
                f"or strong resistance overhead."
            )
        elif pcr < 0.95:
            lines.append(
                f"PCR of {pcr:.2f} is slightly below 1 — mild bearish lean with more calls written, "
                f"suggesting limited upside enthusiasm."
            )
        else:
            lines.append(
                f"PCR of {pcr:.2f} is near neutral (close to 1) — market is balanced; "
                f"no strong directional conviction from option writers."
            )

    # --- Pressure score interpretation ---
    if pressure_score > 15:
        lines.append(
            f"Put OI significantly exceeds Call OI (pressure score {pressure_score:+.1f}), "
            f"indicating bullish hedging activity — put writers are defending the downside."
        )
    elif pressure_score < -15:
        lines.append(
            f"Call OI significantly exceeds Put OI (pressure score {pressure_score:+.1f}), "
            f"indicating bearish sentiment — call writers are capping upside."
        )

    # --- Top OI strike walls ---
    if top_call_strike and top_call_strike.get("strike_price") is not None:
        call_wall = top_call_strike["strike_price"]
        call_oi = top_call_strike.get("call_oi", 0)
        oi_chg = top_call_strike.get("call_oi_change")
        chg_str = f", OI change {oi_chg:+,}" if oi_chg is not None else ""
        buildup_note = " Fresh call writing — active resistance being built." if (oi_chg or 0) > 0 else ""
        lines.append(
            f"Strongest call wall at {call_wall} (Call OI {call_oi:,}{chg_str}).{buildup_note}"
        )

    if top_put_strike and top_put_strike.get("strike_price") is not None:
        put_wall = top_put_strike["strike_price"]
        put_oi = top_put_strike.get("put_oi", 0)
        oi_chg = top_put_strike.get("put_oi_change")
        chg_str = f", OI change {oi_chg:+,}" if oi_chg is not None else ""
        buildup_note = " Fresh put writing — active support being built." if (oi_chg or 0) > 0 else ""
        lines.append(
            f"Strongest put support at {put_wall} (Put OI {put_oi:,}{chg_str}).{buildup_note}"
        )

    # --- OI buildup at ranked support/resistance levels ---
    for lvl in support_levels[:2]:
        chg = lvl.get("put_oi_change")
        if chg is not None and chg > 0:
            lines.append(
                f"Fresh put buildup at {lvl.get('strike_price')} (+{chg:,} OI) — "
                f"support zone is being actively reinforced."
            )
        elif chg is not None and chg < 0:
            lines.append(
                f"Put OI unwinding at {lvl.get('strike_price')} ({chg:,} OI) — "
                f"support may be weakening, watch for breakdown."
            )

    for lvl in resistance_levels[:2]:
        chg = lvl.get("call_oi_change")
        if chg is not None and chg > 0:
            lines.append(
                f"Fresh call writing at {lvl.get('strike_price')} (+{chg:,} OI) — "
                f"resistance zone is being actively reinforced."
            )
        elif chg is not None and chg < 0:
            lines.append(
                f"Call OI unwinding at {lvl.get('strike_price')} ({chg:,} OI) — "
                f"resistance may be weakening, possible breakout zone."
            )

    # --- Bias convergence ---
    if market_bias == pcr_bias and market_bias != "neutral":
        lines.append(
            f"Both OI pressure ({market_bias}) and PCR ({pcr_bias}) agree — "
            f"high-conviction {market_bias} signal from the options market."
        )
    elif market_bias != pcr_bias and "neutral" not in (market_bias, pcr_bias):
        lines.append(
            f"OI pressure ({market_bias}) and PCR ({pcr_bias}) diverge — "
            f"mixed signal; wait for price confirmation before taking a directional trade."
        )

    return " ".join(lines) if lines else "Insufficient OI data to generate narrative."


def build_chain_overview(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Build a chain-wide overview from strike-level Upstox option chain rows."""
    flat_rows = [_normalize_chain_entry(row) for row in rows]
    if not flat_rows:
        return {}

    spot = next((row["underlying_spot_price"] for row in flat_rows if row["underlying_spot_price"] is not None), None)
    expiry = next((row["expiry"] for row in flat_rows if row.get("expiry")), None)
    underlying_key = next((row["underlying_key"] for row in flat_rows if row.get("underlying_key")), None)

    total_call_oi = sum(row["call_oi"] for row in flat_rows)
    total_put_oi = sum(row["put_oi"] for row in flat_rows)
    # Sum the per-strike OI changes (prev_oi is populated per row from the API).
    # A positive value means OI built up; negative means OI unwound.
    total_call_oi_change = sum(
        row["call_oi_change"] for row in flat_rows if row.get("call_oi_change") is not None
    ) or None
    total_put_oi_change = sum(
        row["put_oi_change"] for row in flat_rows if row.get("put_oi_change") is not None
    ) or None
    pcr = round(total_put_oi / total_call_oi, 4) if total_call_oi > 0 else None

    call_candidates = [row for row in flat_rows if row["strike_price"] is not None and (spot is None or row["strike_price"] >= spot)]
    put_candidates = [row for row in flat_rows if row["strike_price"] is not None and (spot is None or row["strike_price"] <= spot)]

    support_levels = _rank_levels(put_candidates, "support", spot)
    resistance_levels = _rank_levels(call_candidates, "resistance", spot)
    nearest_support = _nearest_level(support_levels, spot)
    nearest_resistance = _nearest_level(resistance_levels, spot)
    futures_snapshot = _estimate_futures_price(flat_rows, spot)

    bullish_pressure = total_put_oi > total_call_oi
    pcr_bias = "bullish" if pcr is not None and pcr > 1.05 else "bearish" if pcr is not None and pcr < 0.95 else "neutral"
    market_bias = "bullish" if bullish_pressure else "bearish" if total_call_oi > total_put_oi else "neutral"

    top_put_strike = max(flat_rows, key=lambda row: row["put_oi"]) if flat_rows else None
    top_call_strike = max(flat_rows, key=lambda row: row["call_oi"]) if flat_rows else None

    support_strength = support_levels[0]["put_oi"] if support_levels else 0
    resistance_strength = resistance_levels[0]["call_oi"] if resistance_levels else 0
    pressure_score = round(
        ((total_put_oi - total_call_oi) / max(total_put_oi + total_call_oi, 1)) * 100,
        2,
    )

    overview_rows = sorted(
        flat_rows,
        key=lambda row: row["strike_price"] or 0,
    )

    oi_narrative = _build_oi_narrative(
        total_call_oi=total_call_oi,
        total_put_oi=total_put_oi,
        pcr=pcr,
        pressure_score=pressure_score,
        market_bias=market_bias,
        pcr_bias=pcr_bias,
        support_levels=support_levels,
        resistance_levels=resistance_levels,
        top_put_strike=top_put_strike,
        top_call_strike=top_call_strike,
        spot=spot,
    )

    return {
        "underlying_key": underlying_key,
        "expiry": expiry,
        "spot_price": spot,
        "total_call_oi": total_call_oi,
        "total_put_oi": total_put_oi,
        "total_call_oi_change": total_call_oi_change,
        "total_put_oi_change": total_put_oi_change,
        "pcr": pcr,
        "market_bias": market_bias,
        "pcr_bias": pcr_bias,
        "pressure_score": pressure_score,
        "support_levels": support_levels,
        "resistance_levels": resistance_levels,
        "nearest_support": nearest_support,
        "nearest_resistance": nearest_resistance,
        "futures_snapshot": futures_snapshot,
        "top_put_strike": top_put_strike,
        "top_call_strike": top_call_strike,
        "support_strength": support_strength,
        "resistance_strength": resistance_strength,
        "overview_rows": overview_rows,
        "oi_narrative": oi_narrative,
        "summary": (
            f"{market_bias.capitalize()} bias with PCR {pcr:.2f} and pressure score {pressure_score:+.1f}"
            if pcr is not None
            else f"{market_bias.capitalize()} bias with no reliable PCR"
        ),
    }
