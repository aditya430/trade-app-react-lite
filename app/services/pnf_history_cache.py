"""Version-aware side cache for raw PnF candle/history arrays.

The main chain snapshot is loaded into every Streamlit session. Raw PnF input
series account for several megabytes of that payload but are only required by
PnF chart/recompute paths, so keep them in a separate runtime-state row.
"""

from __future__ import annotations

import threading
import time
from datetime import datetime
from typing import Any, Iterable

PNF_HISTORY_CACHE_KEY = "pnf_history_cache_comp_v1"
PNF_HISTORY_VERSION_CHECK_SECONDS = 5.0

PNF_HISTORY_KEYS = (
    "pnf_daily_candles",
    "pnf_daily_closes",
    "pnf_daily_ts",
    "pnf_daily_volumes",
    "pnf_intraday_closes",
    "pnf_intraday_candles",
)

_MEMORY_CACHE: dict[str, dict[str, Any]] = {}
_MEMORY_CACHE_LOADED = False
_MEMORY_CACHE_DIRTY = False
_MEMORY_CACHE_VERSION: datetime | None = None
_LAST_VERSION_CHECK_MONOTONIC = 0.0
_CACHE_LOCK = threading.RLock()


def slim_pnf_snapshot(snapshot: dict[str, Any]) -> dict[str, Any]:
    """Return a copy suitable for the shared chain snapshot."""
    if not isinstance(snapshot, dict):
        return {}
    slim = dict(snapshot)
    for key in PNF_HISTORY_KEYS:
        slim.pop(key, None)
    return slim


def _runtime_cache_version() -> datetime | None:
    from app.services.runtime_state import get_runtime_state_updated_at

    return get_runtime_state_updated_at(PNF_HISTORY_CACHE_KEY)


def _load_history_cache(*, force_version_check: bool = False) -> None:
    """Load once and refresh when the collector publishes a newer side cache."""
    global _LAST_VERSION_CHECK_MONOTONIC, _MEMORY_CACHE_LOADED, _MEMORY_CACHE_VERSION

    now = time.monotonic()
    with _CACHE_LOCK:
        check_due = (
            force_version_check
            or not _MEMORY_CACHE_LOADED
            or now - _LAST_VERSION_CHECK_MONOTONIC >= PNF_HISTORY_VERSION_CHECK_SECONDS
        )
        if not check_due or _MEMORY_CACHE_DIRTY:
            return
        _LAST_VERSION_CHECK_MONOTONIC = now
        version = _runtime_cache_version()
        if _MEMORY_CACHE_LOADED and version == _MEMORY_CACHE_VERSION:
            return

        from app.services.runtime_state import get_runtime_state

        payload = get_runtime_state(PNF_HISTORY_CACHE_KEY, default={})
        normalized = payload if isinstance(payload, dict) else {}
        _MEMORY_CACHE.clear()
        _MEMORY_CACHE.update(
            {
                str(symbol).upper(): dict(history)
                for symbol, history in normalized.items()
                if isinstance(history, dict)
            }
        )
        _MEMORY_CACHE_LOADED = True
        _MEMORY_CACHE_VERSION = version


def stash_pnf_history(symbol: str, snapshot: dict[str, Any]) -> None:
    """Stage one symbol's heavy PnF inputs in the collector process."""
    global _MEMORY_CACHE_DIRTY
    target = str(symbol or "").strip().upper()
    if not target:
        return
    _load_history_cache()
    history = {
        key: snapshot[key]
        for key in PNF_HISTORY_KEYS
        if snapshot.get(key) not in (None, [], {})
    }
    with _CACHE_LOCK:
        if history:
            # Tiered cycles update intraday closes more frequently than daily
            # PnF history. Merge so a 15m update cannot discard daily arrays.
            _MEMORY_CACHE[target] = {**(_MEMORY_CACHE.get(target) or {}), **history}
        else:
            _MEMORY_CACHE.pop(target, None)
        _MEMORY_CACHE_DIRTY = True


def flush_pnf_history_cache(*, active_symbols: Iterable[str] | None = None) -> bool:
    """Persist staged histories once after all symbol workers complete."""
    global _MEMORY_CACHE_DIRTY, _MEMORY_CACHE_VERSION
    with _CACHE_LOCK:
        if active_symbols is not None:
            active = {str(symbol or "").strip().upper() for symbol in active_symbols}
            stale = set(_MEMORY_CACHE) - active
            for symbol in stale:
                _MEMORY_CACHE.pop(symbol, None)
            if stale:
                _MEMORY_CACHE_DIRTY = True
        if not _MEMORY_CACHE_DIRTY:
            return False
        payload = dict(_MEMORY_CACHE)

    from app.services.runtime_state import set_runtime_state

    set_runtime_state(PNF_HISTORY_CACHE_KEY, payload)
    version = _runtime_cache_version()
    with _CACHE_LOCK:
        _MEMORY_CACHE_DIRTY = False
        _MEMORY_CACHE_VERSION = version
    return True


def get_pnf_history_payload(symbol: str) -> dict[str, Any]:
    """Return one symbol's raw PnF history, reloading on published versions."""
    target = str(symbol or "").strip().upper()
    if not target:
        return {}
    _load_history_cache()
    with _CACHE_LOCK:
        return dict(_MEMORY_CACHE.get(target) or {})


def hydrate_pnf_snapshot(symbol: str, snapshot: dict[str, Any] | None) -> dict[str, Any]:
    """Merge side-cached histories into a copy of a slim PnF snapshot."""
    hydrated = dict(snapshot or {})
    # Legacy/full snapshots already carry their own raw inputs. Avoid a side
    # cache read during rolling deployment and in isolated scanner tests.
    if any(hydrated.get(key) not in (None, [], {}) for key in PNF_HISTORY_KEYS):
        return hydrated
    history = get_pnf_history_payload(symbol)
    for key in PNF_HISTORY_KEYS:
        if hydrated.get(key) in (None, [], {}) and history.get(key) not in (None, [], {}):
            hydrated[key] = history[key]
    return hydrated
