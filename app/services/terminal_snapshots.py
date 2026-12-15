"""Current verified results and a separately dated complete comparison baseline."""

from datetime import datetime, timezone

from app.db import SessionLocal
from app.models import AppRuntimeState, StrategyReadModel

PREFIX = "terminal:complete:"


def publish(identity, payload, *, db=None):
    from .strategy_read_models import publish as save

    if db is None:
        with SessionLocal() as session, session.begin():
            return publish(identity, payload, db=session)
    state = db.get(AppRuntimeState, PREFIX + identity)
    snapshots = dict(state.payload or {}) if state else {}
    # Migrate a genuinely complete prior snapshot, never a retained partial list.
    if not snapshots.get("current"):
        old = db.get(StrategyReadModel, identity)
        metadata = old.metadata_json if old else {}
        if old and (metadata.get("screener_diagnostics") or {}).get("complete") is True:
            snapshots["current"] = {
                "as_of": metadata.get("as_of"),
                "source_at": old.source_at.isoformat() if old.source_at else None,
                "items": old.watchlist_rows or [],
                **({"rules_version": metadata.get("rules_version")} if identity=="emaScanner" else {}),
            }
    complete = (payload.get("screener_diagnostics") or {}).get("complete") is True
    if complete:
        current = {
            "as_of": payload["as_of"],
            "source_at": payload.get("source_at"),
            "items": payload.get("watchlist") or [],
            **({"rules_version": payload.get("rules_version")} if identity=="emaScanner" else {}),
        }
        if snapshots.get("current", {}).get("as_of") != current["as_of"]:
            snapshots["previous"] = snapshots.get("current")
        snapshots["current"] = current
    if snapshots and (state is None or state.payload != snapshots):
        if state:
            state.payload = snapshots
            state.updated_at = datetime.now(timezone.utc)
        else:
            db.add(AppRuntimeState(key=PREFIX + identity, payload=snapshots))
    return save(identity, payload, db=db)
