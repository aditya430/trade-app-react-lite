"""Disk-backed pre-aggregated intraday bars (4h) for MTF scanners."""
from __future__ import annotations

import hashlib
import json
import logging
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from app.services.candle_cache import CACHE_DIR, _fetch_historical_candles
from app.services.upstox_client import UpstoxClient

logger = logging.getLogger(__name__)

AGG_CACHE_DIR = CACHE_DIR / "aggregated"
TIMEFRAME_4H_MINUTES = 240
MTF_4H_MIN_BARS = 100
MTF_4H_MAX_BARS = 130
MTF_4H_BACKFILL_DAYS = 100
MTF_4H_INCREMENTAL_1M_DAYS = 3


def _cache_path(instrument_key: str, timeframe_minutes: int) -> Path:
    key = f"{instrument_key}|agg_{timeframe_minutes}"
    digest = hashlib.sha256(key.encode("utf-8")).hexdigest()
    return AGG_CACHE_DIR / f"{digest}.json"


def _serialize_candle(candle: dict[str, Any]) -> dict[str, Any]:
    row = dict(candle)
    ts = row.get("ts")
    if isinstance(ts, datetime):
        row["ts"] = ts.isoformat()
    return row


def _deserialize_candle(candle: dict[str, Any]) -> dict[str, Any]:
    row = dict(candle)
    ts = row.get("ts")
    if isinstance(ts, str):
        try:
            row["ts"] = datetime.fromisoformat(ts.replace("Z", "+00:00"))
        except ValueError:
            pass
    return row


def load_aggregated_candles(instrument_key: str, timeframe_minutes: int) -> list[dict[str, Any]]:
    """Load cached aggregated bars for an instrument/timeframe."""
    path = _cache_path(instrument_key, timeframe_minutes)
    if not path.exists():
        return []
    try:
        envelope = json.loads(path.read_text())
    except Exception:
        return []
    raw = envelope.get("candles") if isinstance(envelope, dict) else None
    if not isinstance(raw, list):
        return []
    candles = [_deserialize_candle(row) for row in raw if isinstance(row, dict)]
    return sorted(
        [c for c in candles if isinstance(c.get("ts"), datetime)],
        key=lambda row: row["ts"],
    )


def save_aggregated_candles(
    instrument_key: str,
    timeframe_minutes: int,
    candles: list[dict[str, Any]],
) -> None:
    """Persist aggregated bars (newest retained up to MTF_4H_MAX_BARS)."""
    trimmed = _trim_bars(candles, MTF_4H_MAX_BARS)
    try:
        AGG_CACHE_DIR.mkdir(parents=True, exist_ok=True)
        _cache_path(instrument_key, timeframe_minutes).write_text(
            json.dumps(
                {
                    "instrument_key": instrument_key,
                    "timeframe_minutes": timeframe_minutes,
                    "candles": [_serialize_candle(c) for c in trimmed],
                }
            )
        )
    except Exception as exc:
        logger.debug("Failed to save aggregated cache for %s: %s", instrument_key, exc)


def _trim_bars(candles: list[dict[str, Any]], max_bars: int) -> list[dict[str, Any]]:
    ordered = sorted(
        [c for c in candles if c.get("ts") is not None],
        key=lambda row: row["ts"],
    )
    if len(ordered) <= max_bars:
        return ordered
    return ordered[-max_bars:]


def merge_aggregated_candles(
    existing: list[dict[str, Any]],
    incoming: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Merge two aggregated series by bucket timestamp (incoming wins on overlap)."""
    merged: dict[str, dict[str, Any]] = {}
    for candle in existing + incoming:
        ts = candle.get("ts")
        if ts is None:
            continue
        merged[ts.isoformat()] = candle
    return [merged[key] for key in sorted(merged.keys())]


def _backfill_4h_from_api(client: UpstoxClient, instrument_key: str) -> list[dict[str, Any]]:
    """Fetch long 5m history once (1m history is not retained) and aggregate to 4h."""
    from app.services.fetcher import _aggregate_candles, _extract_candles

    today = date.today()
    start = today - timedelta(days=MTF_4H_BACKFILL_DAYS)
    payload = _fetch_historical_candles(
        client,
        instrument_key,
        "5minute",
        start.isoformat(),
        today.isoformat(),
    )
    raw_1m = _extract_candles(payload)
    if not raw_1m:
        return []
    return _aggregate_candles(raw_1m, TIMEFRAME_4H_MINUTES)


def _incremental_4h_from_1m(recent_1m: list[dict[str, Any]]) -> list[dict[str, Any]]:
    from app.services.fetcher import _aggregate_candles

    if not recent_1m:
        return []
    cutoff = date.today() - timedelta(days=MTF_4H_INCREMENTAL_1M_DAYS)

    tail: list[dict[str, Any]] = []
    for candle in recent_1m:
        ts = candle.get("ts")
        if not isinstance(ts, datetime):
            continue
        if ts.date() >= cutoff:
            tail.append(candle)
    if not tail:
        return []
    return _aggregate_candles(tail, TIMEFRAME_4H_MINUTES)


def ensure_4h_candles_for_symbol(
    client: UpstoxClient,
    instrument_key: str,
    recent_1m: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Return a 4h series for MTF scanners — cached, incrementally updated from live 1m."""
    cached = load_aggregated_candles(instrument_key, TIMEFRAME_4H_MINUTES)

    if len(cached) < MTF_4H_MIN_BARS:
        try:
            backfill = _backfill_4h_from_api(client, instrument_key)
            if backfill:
                cached = merge_aggregated_candles(cached, backfill)
                cached = _trim_bars(cached, MTF_4H_MAX_BARS)
                save_aggregated_candles(instrument_key, TIMEFRAME_4H_MINUTES, cached)
        except Exception as exc:
            logger.warning("4h backfill failed for %s: %s", instrument_key, exc)

    incremental = _incremental_4h_from_1m(recent_1m)
    if incremental:
        cached = merge_aggregated_candles(cached, incremental)
        cached = _trim_bars(cached, MTF_4H_MAX_BARS)
        save_aggregated_candles(instrument_key, TIMEFRAME_4H_MINUTES, cached)

    return cached


def get_cached_4h_closes(instrument_key: str) -> list[tuple[Any, float]]:
    """Return (timestamp, close) pairs from the 4h cache for chart rendering."""
    series: list[tuple[Any, float]] = []
    for candle in load_aggregated_candles(instrument_key, TIMEFRAME_4H_MINUTES):
        ts = candle.get("ts")
        close = candle.get("close")
        if ts is not None and close is not None:
            series.append((ts, float(close)))
    return series
