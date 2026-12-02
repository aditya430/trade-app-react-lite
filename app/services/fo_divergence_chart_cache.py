"""Side cache for divergence chart payloads — kept out of chain_results / session state."""
from __future__ import annotations

import threading
import time
from typing import Any

from app.services.fo_scanner_divergence import DIVERGENCE_SCAN_TIMEFRAMES

DIVERGENCE_CHART_CACHE_KEY = "fo_divergence_chart_cache"

_HEAVY_SNAP_KEYS = ("chart_candles", "pivot_pair_chart", "pivot_pair")
_MEMORY_CACHE: dict[str, Any] = {}
_MEMORY_CACHE_LOADED = False
_MEMORY_CACHE_DIRTY = False
_MEMORY_CACHE_VERSION: Any = None
_NEXT_VERSION_CHECK = 0.0
_VERSION_CHECK_SECONDS = 5.0
_CACHE_LOCK = threading.RLock()


def slim_divergence_snap(snap: dict[str, Any]) -> dict[str, Any]:
    """Drop OHLC tails from snapshots stored in chain_results (Streamlit session)."""
    if not isinstance(snap, dict):
        return {}
    slim = dict(snap)
    for key in _HEAVY_SNAP_KEYS:
        slim.pop(key, None)
    if isinstance(slim.get("divergence_setups"), list):
        slim["divergence_setups"] = [slim_divergence_snap(setup) for setup in slim["divergence_setups"]]
    return slim


def slim_divergence_snapshots(snaps: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    # Only timeframes actually computed this pass: an hourly-only pass must not
    # blank the 4h/daily snapshots carried over from their own close.
    return {tf: slim_divergence_snap(snaps[tf]) for tf in DIVERGENCE_SCAN_TIMEFRAMES if tf in snaps}


def _load_chart_cache() -> dict[str, Any]:
    global _MEMORY_CACHE_LOADED, _MEMORY_CACHE_VERSION, _NEXT_VERSION_CHECK
    with _CACHE_LOCK:
        # The API and collector run in separate processes. A one-time load
        # leaves fresh Forming anchors ahead of the API's old candle tail.
        # Check only the lightweight version, bounded across all symbol reads.
        # Never replace changes that this collector has not flushed yet.
        now = time.monotonic()
        if not _MEMORY_CACHE_DIRTY and now >= _NEXT_VERSION_CHECK:
            from app.services.runtime_state import get_runtime_state, get_runtime_state_updated_at

            try:
                version = get_runtime_state_updated_at(DIVERGENCE_CHART_CACHE_KEY)
                if not _MEMORY_CACHE_LOADED or (version is not None and version != _MEMORY_CACHE_VERSION):
                    payload = get_runtime_state(DIVERGENCE_CHART_CACHE_KEY, default=None)
                    if isinstance(payload, dict):
                        _MEMORY_CACHE.clear()
                        _MEMORY_CACHE.update(payload)
                        _MEMORY_CACHE_VERSION = version
                        _MEMORY_CACHE_LOADED = True
            except Exception:
                pass  # Keep the last usable chart during a database outage.
            _NEXT_VERSION_CHECK = now + _VERSION_CHECK_SECONDS
        return dict(_MEMORY_CACHE)


def flush_divergence_chart_cache() -> bool:
    """Persist all chart changes in one PostgreSQL write after a polling cycle."""
    global _MEMORY_CACHE_DIRTY, _NEXT_VERSION_CHECK
    with _CACHE_LOCK:
        if not _MEMORY_CACHE_DIRTY:
            return False
        snapshot = dict(_MEMORY_CACHE)
        _MEMORY_CACHE_DIRTY = False

    from app.services.runtime_state import set_runtime_state

    try:
        set_runtime_state(DIVERGENCE_CHART_CACHE_KEY, snapshot)
        with _CACHE_LOCK:
            _NEXT_VERSION_CHECK = 0.0
    except Exception:
        with _CACHE_LOCK:
            _MEMORY_CACHE_DIRTY = True
        raise
    return True


def clear_divergence_chart_cache() -> None:
    global _MEMORY_CACHE_DIRTY, _MEMORY_CACHE_LOADED
    with _CACHE_LOCK:
        _MEMORY_CACHE.clear()
        _MEMORY_CACHE_LOADED = True
        _MEMORY_CACHE_DIRTY = True
    flush_divergence_chart_cache()


def stash_divergence_charts(symbol: str, snaps: dict[str, dict[str, Any]]) -> None:
    """Stage chart tails in memory; the poll coordinator persists them once."""
    global _MEMORY_CACHE_DIRTY
    sym = str(symbol or "").upper()
    if not sym:
        return
    _load_chart_cache()
    with _CACHE_LOCK:
        for tf in DIVERGENCE_SCAN_TIMEFRAMES:
            if tf not in snaps:
                continue  # not computed this pass; keep the chart from its last close
            snap = snaps.get(tf) or {}
            charts = snap.get("chart_candles")
            if not charts:
                _MEMORY_CACHE.pop(f"{sym}|{tf}", None)
                continue
            _MEMORY_CACHE[f"{sym}|{tf}"] = {
                "chart_candles": charts,
                "pivot_pair_chart": snap.get("pivot_pair_chart"),
            }
        _MEMORY_CACHE_DIRTY = True


def get_divergence_chart_payload(symbol: str, timeframe: str) -> dict[str, Any]:
    sym = str(symbol or "").upper()
    tf = str(timeframe or "").lower()
    _load_chart_cache()
    with _CACHE_LOCK:
        return dict(_MEMORY_CACHE.get(f"{sym}|{tf}") or {})
