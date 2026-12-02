"""Account-scoped workspace layouts. No market data or scanner invalidation."""
from functools import lru_cache
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from app.db import SessionLocal, engine
from app.models import AppWorkspaceView

WORKSPACES = frozenset({"home", "cash", "futures", "index", "options"})
VIEWS = frozenset({"classic", "positions", "compact", "chart"})


@lru_cache(maxsize=1)
def ensure_table():
    # Existing installations also bootstrap login tables this way. Alembic owns
    # the same additive schema for deployments that run migrations explicitly.
    AppWorkspaceView.__table__.create(engine, checkfirst=True)


def validate_choice(payload):
    if not isinstance(payload, dict) or set(payload) != {"workspace", "view"}:
        raise ValueError("Choose a workspace and view only.")
    workspace, view = payload["workspace"], payload["view"]
    if not isinstance(workspace, str) or workspace not in WORKSPACES:
        raise ValueError("This workspace does not support alternative views.")
    if not isinstance(view, str) or view not in VIEWS:
        raise ValueError("Choose a supported workspace view.")
    return workspace, view


def read_preferences(user_id):
    ensure_table()
    with SessionLocal() as session:
        rows = session.execute(select(AppWorkspaceView).where(AppWorkspaceView.user_id == int(user_id))).scalars()
        return {"status": "ok", "version": 1, "workspace_views": {
            row.workspace: row.view for row in rows if row.workspace in WORKSPACES and row.view in VIEWS
        }}


def save_preference(user_id, payload):
    workspace, view = validate_choice(payload)
    ensure_table()
    with SessionLocal() as session:
        insert = sqlite_insert if session.bind.dialect.name == "sqlite" else pg_insert
        statement = insert(AppWorkspaceView).values(
            user_id=int(user_id), workspace=workspace, view=view, updated_at=datetime.now(timezone.utc)
        )
        statement = statement.on_conflict_do_update(
            index_elements=["user_id", "workspace"],
            set_={"view": statement.excluded.view, "updated_at": statement.excluded.updated_at},
        )
        session.execute(statement)
        session.commit()
    return {"status": "ok", "workspace": workspace, "view": view}
