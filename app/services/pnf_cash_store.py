"""Cash model state, persisted in the database (app_runtime_state table).

This used to be a private local JSON file per root directory, guarded by an
fcntl file lock. It is now a row in the shared ``app_runtime_state`` table
(see app/models.py::AppRuntimeState), one row per distinct root directory —
mirroring the old one-file-per-root scheme — guarded by a Postgres advisory
transaction lock instead of a filesystem lock. This is the same pattern
already used for other JSON-blob state in this codebase (see
app/services/runtime_state.py and app/services/demo_trade_queue.py).

The public API (load_state/update_state/change_state/add_report) and the
``root: Path`` parameter are unchanged, so every caller — pnf_cash_v2.py,
pnf_cash_auto.py, cash_visibility.py, pnf_cash_desk.py, and the test suite —
keeps working without modification.
"""
from __future__ import annotations

import hashlib
import json
import zlib
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import text

from app.db import SessionLocal
from app.models import AppRuntimeState

from app.lite_paths import STATE
ROOT = STATE / 'cash'

_DEFAULT_STATE = {"revision": 0, "reports": {}, "breadth": {}, "threshold": 50.0,
                  "portfolio": {"holdings": {}, "processed_weeks": [], "history": []}}


def _state_key(root: Path) -> str:
    """One database row per distinct root directory, exactly like the old per-root file."""
    key = f"pnf_cash_state:{Path(root).resolve()}"
    # app_runtime_state.key is VARCHAR(120); deep paths (e.g. pytest tmp dirs) get a stable digest.
    if len(key) > 120:
        key = f"pnf_cash_state:sha256:{hashlib.sha256(key.encode()).hexdigest()}"
    return key


def _lock_id(key: str) -> int:
    """Stable Postgres advisory-lock id derived from the state key (32-bit signed range)."""
    return zlib.crc32(key.encode()) & 0x7FFFFFFF


def load_state(root: Path = ROOT) -> dict:
    db = SessionLocal()
    try:
        row = db.get(AppRuntimeState, _state_key(root))
        if row is not None:
            return row.payload
    finally:
        db.close()
    return deepcopy(_DEFAULT_STATE)


def update_state(expected_revision: int, mutate, root: Path = ROOT) -> dict:
    key = _state_key(root)
    with SessionLocal.begin() as db:
        # Serialize all readers/writers of this root's state across processes.
        db.execute(text("SELECT pg_advisory_xact_lock(:lock_id)"), {"lock_id": _lock_id(key)})
        row = db.get(AppRuntimeState, key)
        state = deepcopy(row.payload) if row is not None else deepcopy(_DEFAULT_STATE)
        previous = {'portfolio':deepcopy(state.get('portfolio') or {}),'legacy_import':deepcopy(state.get('legacy_import'))}
        if state["revision"] != expected_revision:
            raise ValueError("Cash data changed in another session. Refresh and review again.")
        mutate(state)
        from .cash_trade_alerts import enqueue
        queued_alerts = enqueue(db, root, previous, state)
        state["revision"] += 1
        if row is None:
            db.add(AppRuntimeState(key=key, payload=state))
        else:
            row.payload = state
    from .cash_trade_alerts import WAKE
    if queued_alerts:WAKE.set()
    return state


def add_report(state: dict, report: dict) -> None:
    previous = state["reports"].get(report["date"])
    if previous and previous["sha256"] != report["sha256"]:
        raise ValueError("A different report is already saved for this date; it has not been overwritten.")
    state["reports"][report["date"]] = report


def change_state(mutate, root: Path = ROOT) -> dict:
    """Retry only revision races; never silently overwrite a newer UI edit."""
    for attempt in range(5):
        revision = load_state(root)["revision"]
        try:
            return update_state(revision, mutate, root)
        except ValueError as exc:
            if "another session" not in str(exc) or attempt == 4:
                raise
    raise RuntimeError("Cash state remained busy")


def _empty_for_legacy_import(state: dict) -> bool:
    """A worker heartbeat may have created a row before the JSON migration ran."""
    ignored = {"revision", "last_weekly_cycle_triggered_at"}
    meaningful = {key: value for key, value in state.items() if key not in ignored}
    expected = {key: value for key, value in _DEFAULT_STATE.items() if key not in ignored}
    return meaningful == expected


def restore_legacy_state_if_empty(root: Path = ROOT) -> bool:
    """Recover only an untouched store; never overwrite settings or trade history."""
    path = Path(root) / "state.json"
    if not path.is_file() or not _empty_for_legacy_import(load_state(root)):
        return False
    legacy = json.loads(path.read_text())
    if not isinstance(legacy, dict) or not isinstance(legacy.get("portfolio"), dict):
        raise ValueError("Invalid legacy weekly ranking state")
    if not (legacy.get("generated_reports") or legacy.get("reports") or legacy.get("auto_config")):
        return False
    restored = False

    def migrate(current):
        nonlocal restored
        # change_state holds the store's transaction lock and rechecks revisions.
        if not _empty_for_legacy_import(current):
            return
        revision = current["revision"]
        current.clear()
        current.update(deepcopy(_DEFAULT_STATE))
        current.update(deepcopy(legacy))
        current["revision"] = revision
        current["legacy_import"] = {"source": str(path), "source_revision": legacy.get("revision"),
                                    "imported_at": datetime.now(timezone.utc).isoformat()}
        restored = True

    change_state(migrate, root)
    return restored
