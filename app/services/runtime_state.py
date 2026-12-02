"""PostgreSQL-backed runtime state store (replaces root JSON cache files)."""
from __future__ import annotations

import json
import logging
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, Callable, Optional, TypeVar

from app.db import SessionLocal
from app.models import AppRuntimeState

logger = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parents[2]

LEGACY_STATE_FILES: dict[str, Path] = {
    "chain_results_cache": PROJECT_ROOT / ".latest_chain_results.json",
    "locked_suggestions": PROJECT_ROOT / ".locked_suggestions.json",
    "sl_hit_cooldown": PROJECT_ROOT / ".sl_hit_cooldown.json",
    "trade_reset_guard": PROJECT_ROOT / ".trade_reset_guard.json",
    "ha_option_tick_cache": PROJECT_ROOT / ".ha_option_tick_cache.json",
    "ha_strategy_state": PROJECT_ROOT / ".ha_strategy_state.json",
    "telegram_dedup": PROJECT_ROOT / ".telegram_dedup.json",
    "market_alert_state": PROJECT_ROOT / ".market_alert_state.json",
}

T = TypeVar("T")


def _json_safe(value: Any) -> Any:
    """Recursively convert values to JSON-serializable forms."""
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, dict):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in value]
    return value


def _coerce_dict(value: Any, default: dict[str, Any]) -> dict[str, Any]:
    return value if isinstance(value, dict) else default


def _bootstrap_from_legacy(key: str) -> Any | None:
    path = LEGACY_STATE_FILES.get(key)
    if path is None or not path.exists():
        return None
    try:
        payload = json.loads(path.read_text())
    except Exception as exc:
        logger.warning("Failed to read legacy runtime state %s from %s: %s", key, path.name, exc)
        return None
    try:
        set_runtime_state(key, payload)
        logger.info("Migrated runtime state %s from legacy file %s", key, path.name)
    except Exception as exc:
        logger.warning("Failed to persist migrated runtime state %s: %s", key, exc)
    return payload


def get_runtime_state(key: str, default: Optional[T] = None) -> T | Any:
    db = SessionLocal()
    try:
        row = db.get(AppRuntimeState, key)
        if row is not None:
            return row.payload
    except Exception as exc:
        logger.warning("Failed to load runtime state %s: %s", key, exc)
        return default
    finally:
        db.close()

    migrated = _bootstrap_from_legacy(key)
    if migrated is not None:
        return migrated
    return default


def get_runtime_state_updated_at(key: str) -> Optional[datetime]:
    """Return a state row's lightweight version timestamp without decoding JSON.

    Large runtime payloads (notably ``chain_results_cache``) are several
    megabytes.  Streamlit can call this on every rerun and only deserialize the
    payload when the timestamp changes.
    """
    db = SessionLocal()
    try:
        return db.query(AppRuntimeState.updated_at).filter(AppRuntimeState.key == key).scalar()
    except Exception as exc:
        logger.warning("Failed to read runtime state version %s: %s", key, exc)
        return None
    finally:
        db.close()


def set_runtime_state(key: str, payload: Any) -> None:
    safe_payload = _json_safe(payload)
    db = SessionLocal()
    try:
        row = db.get(AppRuntimeState, key)
        if row is None:
            db.add(AppRuntimeState(key=key, payload=safe_payload))
        else:
            row.payload = safe_payload
        db.commit()
        from app.services.market_archive import capture_state
        capture_state(key,safe_payload)
    except Exception as exc:
        db.rollback()
        logger.warning("Failed to persist runtime state %s: %s", key, exc)
    finally:
        db.close()


def delete_runtime_state(key: str) -> None:
    db = SessionLocal()
    try:
        row = db.get(AppRuntimeState, key)
        if row is not None:
            db.delete(row)
            db.commit()
            from app.services.market_archive.capture import capture,state_allowed
            if state_allowed(key):capture('app_snapshot',{'archive_tombstone':True},dataset=key,context={'operation':'deleted'})
    except Exception as exc:
        db.rollback()
        logger.warning("Failed to delete runtime state %s: %s", key, exc)
    finally:
        db.close()


def load_dict_state(key: str, default: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    fallback = default if default is not None else {}
    return _coerce_dict(get_runtime_state(key, fallback), fallback)


def save_dict_state(key: str, payload: dict[str, Any]) -> None:
    set_runtime_state(key, payload)


def load_object_state(
    key: str,
    default_factory: Callable[[], T],
    *,
    validator: Callable[[Any], bool] | None = None,
) -> T:
    value = get_runtime_state(key)
    if validator is None:
        return value if value is not None else default_factory()
    if validator(value):
        return value
    return default_factory()
