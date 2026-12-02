"""Audited display labels. Stable scanner IDs and trading rules never change."""
from __future__ import annotations
import copy
import re
from datetime import datetime, timezone
from uuid import uuid4
from sqlalchemy import select, text
from app.db import SessionLocal
from app.models import AppRuntimeState

KEY = "dashboard_display_names_v1"
AUDIT_PREFIX = "display_name_audit:"
WORKSPACES = {"home": "Dashboard", "cash": "Cash", "futures": "Futures", "index": "Index", "options": "Options", "otherAnalysis": "Screeners", "telegram": "Telegram Trading", "admin": "Admin"}
from .strategy_catalog import STRATEGIES
SCANNERS = {row["id"]:row["name"] for row in STRATEGIES}


def read_names(session=None):
    if session is None:
        with SessionLocal() as db:
            return read_names(db)
    row = session.get(AppRuntimeState, KEY)
    state = row.payload if row else {}
    workspaces = {**WORKSPACES, **state.get("workspaces", {})}
    if workspaces["home"] == "Home":
        workspaces["home"] = "Dashboard"
    if workspaces["otherAnalysis"] == "Other Analysis":
        workspaces["otherAnalysis"] = "Screeners"
    return {"revision": int(state.get("revision", 0)), "workspaces": workspaces, "scanners": {**SCANNERS, **state.get("scanners", {})}, "overrides": {"workspaces": state.get("workspaces", {}), "scanners": state.get("scanners", {})}}


def rename(kind, entity_id, name, actor, revision):
    if not isinstance(kind, str) or not isinstance(entity_id, str):
        raise ValueError("Choose a valid workspace or scanner")
    defaults = {"workspaces": WORKSPACES, "scanners": SCANNERS}.get(kind)
    if defaults is None or entity_id not in defaults:
        raise ValueError("Choose a valid workspace or scanner")
    if not isinstance(name, str) or len(name) > 80 or any(ord(c) < 32 or ord(c) == 127 for c in name) or re.search(r"[<>\u202a-\u202e\u2066-\u2069]", name):
        raise ValueError("Use a plain name of at most 80 characters")
    name = " ".join(name.split())
    with SessionLocal() as db, db.begin():
        if db.bind.dialect.name == "postgresql":
            db.execute(text("SELECT pg_advisory_xact_lock(hashtext(:key))"), {"key": KEY})
        row = db.execute(select(AppRuntimeState).where(AppRuntimeState.key == KEY).with_for_update()).scalar_one_or_none()
        state = copy.deepcopy(row.payload) if row else {}
        current = read_names(db)
        if type(revision) is not int or revision != current["revision"]:
            raise ValueError("Names changed in another session. Reload names before saving")
        value = name or defaults[entity_id]
        if any(key != entity_id and label.casefold() == value.casefold() for key, label in current[kind].items()):
            raise ValueError("That name is already used. Choose a distinct name")
        if value == current[kind][entity_id]:
            return current
        state.setdefault(kind, {})
        if not name or name == defaults[entity_id]: state[kind].pop(entity_id, None)
        else: state[kind][entity_id] = name
        state["revision"] = current["revision"] + 1
        audit = {"id": uuid4().hex, "kind": kind, "entity_id": entity_id, "old_name": current[kind][entity_id], "new_name": value, "actor": actor, "changed_at": datetime.now(timezone.utc).isoformat(), "revision": state["revision"]}
        if row: row.payload = state
        else: db.add(AppRuntimeState(key=KEY, payload=state))
        db.add(AppRuntimeState(key=AUDIT_PREFIX+audit["id"], payload=audit))
        db.flush()
        return read_names(db)


def audit_history():
    with SessionLocal() as db:
        return [row.payload for row in db.scalars(select(AppRuntimeState).where(AppRuntimeState.key.startswith(AUDIT_PREFIX)).order_by(AppRuntimeState.updated_at.desc()).limit(100))]


def replace_labels(value, names=None):
    """Replace canonical names once, longest first; new labels never cascade."""
    names = names or read_names()
    replacements = {label: names["scanners"][key] for key, label in SCANNERS.items()}
    replacements.update({label: names["workspaces"][key] for key, label in WORKSPACES.items()})
    replacements["Other Analysis"] = names["workspaces"]["otherAnalysis"]
    replacements["Home"] = names["workspaces"]["home"]
    if not replacements or not isinstance(value, str): return value
    pattern = r"(?<!\w)(" + "|".join(re.escape(key) for key in sorted(replacements, key=len, reverse=True)) + r")(?!\w)"
    return re.sub(pattern, lambda match: replacements[match.group()], value)
