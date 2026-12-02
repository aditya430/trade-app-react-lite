"""Cheap, permission-scoped navigation counts. Never evaluates a strategy."""
from datetime import datetime, timezone
from app.services.operations_monitor import freshness


def book_open_counts(payload):
    """Keep aggregate ledger totals separate from a card's chosen book."""
    counts = {}
    for variant, book in (payload.get('books') or {}).items():
        if not isinstance(book, dict):continue
        opened = next((book[field] for field in ('holdings','open_positions','open_trades')
                       if isinstance(book.get(field),list)), None)
        if opened is not None:counts[variant] = len(opened)
    return counts


def activity_summary(health, user, strategy_routes, can_access):
    health = health if isinstance(health, dict) else {}
    strategies = {}
    allowed_ids = set(strategy_routes.values())
    for stored_id, row in health.items():
        # Older publishers use route names; newer paper workers use permission ids.
        strategy_id = strategy_routes.get(stored_id, stored_id)
        if strategy_id not in allowed_ids or not can_access(user, strategy_id):
            continue
        if not isinstance(row, dict):
            continue
        count = row.get("open_count")
        if isinstance(count, bool) or not isinstance(count, int) or count < 0:
            continue
        prior = strategies.get(strategy_id)
        if prior and str(prior.get("observed_at") or "") >= str(row.get("last_response_at") or ""):
            continue
        strategies[strategy_id] = {
            "open_count": count,
            "book_open_counts": {variant:value for variant,value in (row.get('book_open_counts') or {}).items()
                                 if isinstance(value,int) and not isinstance(value,bool) and value>=0},
            "freshness": freshness(row, strategy_id),
            "observed_at": row.get("last_response_at"),
            "status": row.get("status", "unknown"),
        }
    return {"strategies": strategies, "checked_at": datetime.now(timezone.utc).isoformat()}
