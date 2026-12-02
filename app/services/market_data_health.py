"""Cross-process authentication health; never store broker tokens here."""
from datetime import datetime, timezone

KEY = "market_data_auth_health"


def record_auth_health(blocked):
    from app.services.runtime_state import get_runtime_state, set_runtime_state
    previous = get_runtime_state(KEY, default={}) or {}
    if previous.get("auth_blocked") is blocked:
        return
    set_runtime_state(KEY, {"auth_blocked": blocked, "updated_at": datetime.now(timezone.utc).isoformat()})


def auth_blocked():
    from app.services.runtime_state import get_runtime_state
    return bool((get_runtime_state(KEY, default={}) or {}).get("auth_blocked"))
