from __future__ import annotations

import hashlib


import json


import logging


from datetime import date, datetime, time, timezone


from typing import Any


from zoneinfo import ZoneInfo


from app.db import SessionLocal


from app.models import TradeEvent


from app.services.runtime_state import get_runtime_state, set_runtime_state


logger = logging.getLogger(__name__)


SCANNER_HEALTH_KEY = "admin_scanner_health_v1"


TRADE_EVENT_STATE_KEY = "admin_trade_event_state_v1"


MAX_TRACKED_IDENTITIES = 12000


from .strategy_catalog import STRATEGIES


SCANNER_EXPECTATIONS = {key:(row["cadence"],row["max_data_age_seconds"]) for row in STRATEGIES for key in (row["id"],row["api_path"]) if key}


EVENT_DETAILS_FIELDS = (
    "status", "setup", "setup_type", "side", "direction", "signal", "entry_type",
    "selection_reason", "eligibility_reason", "block_reason", "reason", "message",
    "entry_at", "entry_date", "entry_price", "exit_at", "exit_date", "exit_price",
    "entry_trigger", "entry_reason", "trigger_date", "trigger_at", "stop", "stop_price", "stop_loss", "target", "target_price", "target_1", "target_2",
    "last_price", "ltp", "cmp", "pnl", "pnl_inr", "pnl_pct", "exit_reason",
    "setup_date", "mother_date", "mother_high", "mother_low", "inside_dates", "nested_count", "signal_time", "signal_at", "breakout_first_seen",
    "review_date", "timeframe", "option_side", "option_strike", "strike_price",
)


def _text(value: Any, limit: int = 500) -> str | None:
    if value is None:
        return None
    if isinstance(value, (str, int, float, bool)):
        rendered = str(value)
    else:
        rendered = str(value)
    rendered = rendered.strip()
    return rendered[:limit] if rendered else None


def _json_safe(value: Any) -> Any:
    try:
        return json.loads(json.dumps(value, default=lambda item: item.isoformat() if hasattr(item, "isoformat") else str(item)))
    except (TypeError, ValueError):
        return {}


def _parse_time(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, date):
        parsed = datetime.combine(value, time.min)
    elif isinstance(value, str):
        raw = value.strip()
        if not raw:
            return None
        try:
            parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError:
            try:
                parsed = date.fromisoformat(raw[:10])
            except ValueError:
                return None
            parsed = datetime.combine(parsed, time.min)
    else:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _parse_source_time(value: Any, cadence: str) -> datetime | None:
    """Interpret date-only source stamps at the NSE close; intraday dates lack precision."""
    raw = value.isoformat() if isinstance(value, date) else str(value or "").strip()
    if raw and len(raw) == 10:
        try:
            day = date.fromisoformat(raw)
        except ValueError:
            return _parse_time(value)
        if cadence == "intraday":
            return None
        return datetime.combine(day, time(hour=15, minute=30), tzinfo=ZoneInfo("Asia/Kolkata")).astimezone(timezone.utc)
    return _parse_time(value)


def _event_time(row: dict[str, Any], state: str, now: datetime) -> datetime:
    ordered = {
        "closed": ("exit_at", "closed_at", "exit_date", "closed_date", "updated_at"),
        "open": ("entry_at", "entry_date", "opened_at", "created_at"),
        "new_entry": ("entry_signal_at", "signal_time", "signal_at", "setup_date", "date"),
        "watchlist": ("signal_time", "setup_date", "mother_date", "first_seen", "date", "review_date"),
    }.get(state, ())
    for key in ordered:
        parsed = _parse_time(row.get(key))
        if parsed:
            return parsed
    return now


def _trade_identity(scanner_id: str, row: dict[str, Any]) -> tuple[str, str]:
    symbol = str(row.get("symbol") or row.get("Symbol") or row.get("ticker") or row.get("stock") or "").strip().upper()
    if not symbol:
        return "", ""
    explicit = next((row.get(key) for key in ("trade_id", "position_id", "signal_id", "stint_id", "entry_id", "id") if row.get(key) not in (None, "")), None)
    identity_date = next((row.get(key) for key in (
        "entry_at", "entry_date", "setup_date", "mother_date", "signal_time", "signal_at",
        "breakout_first_seen", "review_date", "date", "created_at",
    ) if row.get(key) not in (None, "")), None)
    side = str(row.get("side") or row.get("direction") or row.get("signal") or "").strip().lower()
    price = next((row.get(key) for key in ("entry_price", "entry_trigger", "mother_high", "mother_low", "option_strike", "strike_price") if row.get(key) not in (None, "")), None)
    discriminator = f"id:{explicit}" if explicit is not None else f"date:{identity_date or 'current'}|side:{side}|level:{price or ''}"
    return symbol, f"{scanner_id}:{symbol}:{discriminator}"[:180]


def _rows_for_state(payload: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    groups = (
        ("closed", ("closed_trades", "closed_positions", "closed")),
        ("open", ("holdings", "open_positions", "open_trades")),
        ("new_entry", ("new_entries", "new_positions")),
        ("watchlist", ("watchlist",)),
    )
    found: list[tuple[str, dict[str, Any]]] = []
    seen: set[str] = set()
    for state, names in groups:
        for name in names:
            values = payload.get(name)
            if not isinstance(values, list):
                continue
            for row in values[:1000]:
                if not isinstance(row, dict):
                    continue
                symbol, identity = _trade_identity("", row)
                if not symbol:
                    continue
                if identity not in seen:
                    seen.add(identity)
                    found.append((state, row))
    if not any(state == "watchlist" for state, _ in found):
        fallback = payload.get("rows") or payload.get("stocks") or []
        if isinstance(fallback, list):
            for row in fallback[:1000]:
                if isinstance(row, dict):
                    symbol, identity = _trade_identity("", row)
                    if symbol and identity not in seen:
                        found.append(("watchlist", row))
                        seen.add(identity)
    return found


def canonical_scanner_health(records):
    """Collapse legacy route IDs and permission IDs without rewriting event IDs."""
    from .strategy_read_models import strategy_id
    result = {}
    for key, value in (records.items() if isinstance(records, dict) else ()):
        if not isinstance(value, dict):
            continue
        canonical = strategy_id(key)
        previous = result.get(canonical)
        observed = _parse_time(value.get('last_response_at')) or datetime.min.replace(tzinfo=timezone.utc)
        previous_at = _parse_time(previous.get('last_response_at')) if previous else None
        if previous is None or observed >= (previous_at or datetime.min.replace(tzinfo=timezone.utc)):
            result[canonical] = value
    return result


def input_diagnostics(payload):
    """Report coverage separately from strategy eligibility; never infer a fill."""
    from .operations_monitor import clean
    health = payload.get('health') if isinstance(payload.get('health'), dict) else {}
    issues = health.get('data_errors', payload.get('data_errors', [])) or []
    if not isinstance(issues, list):
        issues = [issues]
    details = []
    for issue in issues[:10]:
        issue = issue if isinstance(issue, dict) else {'reason': issue}
        reason = issue.get('reason') or issue.get('message') or issue.get('error')
        if isinstance(reason, dict):
            reason = reason.get('reason') or reason.get('message') or reason.get('type')
        details.append({'symbol': clean(issue.get('symbol') or 'Strategy', 100),
                        'reason': clean(reason or 'Required input unavailable', 400)})
    return {'input_issue_count': len(issues), 'input_issues': details,
            'symbols_checked': health.get('symbols_checked', payload.get('symbols_checked')),
            'entry_readiness': _text(payload.get('entry_readiness'), 100),
            'evaluation_error': clean(health.get('error') or payload.get('current_error'), 400) or None}


def record_scanner_snapshot(scanner_id: str, payload: Any, record_trade_events: bool=True) -> None:
    """Persist scanner freshness and only new lifecycle states from a response."""
    if not isinstance(payload, dict):
        return
    now = datetime.now(timezone.utc)
    from app.services.market_archive import capture
    capture('strategy_snapshot',payload,dataset=scanner_id)
    from app.services.strategy_read_models import publish
    publish(scanner_id,payload)
    groups = _rows_for_state(payload)
    counts = {key: 0 for key in ("watchlist", "new_entry", "open", "closed")}
    events: list[dict[str, Any]] = []
    previous_map = (get_runtime_state(TRADE_EVENT_STATE_KEY, default={}) or {}) if record_trade_events else {}
    if not isinstance(previous_map, dict):
        previous_map = {}
    state_map = {str(key): dict(value) for key, value in previous_map.items() if isinstance(value, dict)}
    state_changed = False

    for state, row in groups:
        symbol, trade_key = _trade_identity(scanner_id, row)
        if not symbol:
            continue
        counts[state] += 1
        if not record_trade_events:continue
        state_key = f"{scanner_id}|{trade_key}"
        previous = state_map.get(state_key) if isinstance(state_map.get(state_key), dict) else None
        previous_state = str(previous.get("state")) if previous and previous.get("state") else None
        if previous_state != state:
            state_changed = True
            version = int((previous or {}).get("version") or 0) + 1
            event_type = f"observed_{state}" if previous_state is None else f"{previous_state}_to_{state}"
            event_key = hashlib.sha256(f"{state_key}|{version}|{event_type}".encode()).hexdigest()
            event_time = _event_time(row, state, now)
            details = _json_safe({key: row[key] for key in EVENT_DETAILS_FIELDS if key in row})
            events.append({
                "event_key": event_key,
                "scanner_id": scanner_id,
                "trade_key": trade_key,
                "symbol": symbol,
                "event_type": event_type,
                "previous_state": previous_state,
                "current_state": state,
                "event_time": event_time,
                "observed_at": now,
                "side": _text(row.get("side") or row.get("direction") or row.get("signal"), 20),
                "price": _number(row.get("last_price") or row.get("ltp") or row.get("cmp") or row.get("price")),
                "entry_price": _number(row.get("entry_price") or row.get("entry")),
                "details": details,
            })
            state_map[state_key] = {"state": state, "version": version, "last_seen_at": now.isoformat()}
        else:
            seen = _parse_time(previous.get('last_seen_at'))
            if seen is None or (now-seen).total_seconds()>=300:
                state_map[state_key]["last_seen_at"] = now.isoformat()
                state_changed = True

    if len(state_map) > MAX_TRACKED_IDENTITIES:
        ordered = sorted(state_map.items(), key=lambda item: str((item[1] or {}).get("last_seen_at") or ""))
        state_map = dict(ordered[-MAX_TRACKED_IDENTITIES:])

    status = str(payload.get("status") or "ok").lower()
    latest_data = next((payload.get(key) for key in (
        "snapshot_updated_at", "updated_at", "as_of", "report_date", "data_through", "date",
    ) if payload.get(key) not in (None, "")), None)
    health = canonical_scanner_health(get_runtime_state(SCANNER_HEALTH_KEY, default={}))
    from .strategy_navigation import book_open_counts
    from .strategy_read_models import strategy_id
    health[strategy_id(scanner_id)] = {
        "status": status,
        "last_response_at": now.isoformat(),
        "last_data_at": _text(latest_data, 80),
        "source_data_at": next((_text(payload.get(key), 80) for key in (
            'source_updated_at', 'source_at', 'data_through', 'as_of', 'report_date', 'date'
        ) if payload.get(key)), None),
        "watchlist_count": counts["watchlist"],
        "new_entry_count": counts["new_entry"],
        "open_count": counts["open"],
        "book_open_counts": book_open_counts(payload),
        "closed_count": counts["closed"],
        "message": _text((payload.get("scanner_freshness") or {}).get("reason") or payload.get("reason") or payload.get("message"), 250),
        "scanner_freshness": payload.get("scanner_freshness"),
        **input_diagnostics(payload),
    }
    set_runtime_state(SCANNER_HEALTH_KEY, health)

    if not record_trade_events:events=[]
    persisted = True
    if events:
        db = SessionLocal()
        try:
            for event in events:
                if db.get(TradeEvent, event["event_key"]) is not None:
                    continue
                try:
                    with db.begin_nested():
                        db.add(TradeEvent(**event))
                        db.flush()
                except Exception as exc:
                    # Another API worker can win the unique-key race first.
                    if db.get(TradeEvent, event["event_key"]) is None:
                        raise exc
            db.commit()
        except Exception as exc:
            persisted = False
            db.rollback()
            error_text = str(exc).lower()
            if "trade_events" in error_text and any(marker in error_text for marker in ("does not exist", "undefined table", "no such table")):
                logger.info("Trade event migration is not installed yet; will retry after migration.")
            else:
                logger.exception("Could not persist scanner event history for %s", scanner_id)
        finally:
            db.close()
    # Save transition state after the event rows. If event persistence fails,
    # the next scanner response retries the same deterministic event key.
    if persisted and record_trade_events and state_changed:
        set_runtime_state(TRADE_EVENT_STATE_KEY, state_map)


def _number(value: Any) -> float | None:
    try:
        number = float(value)
        return number if number == number and abs(number) != float("inf") else None
    except (TypeError, ValueError):
        return None
