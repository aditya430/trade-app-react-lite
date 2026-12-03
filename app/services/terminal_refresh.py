"""Day-end saved-candle scans in the existing read-model worker only."""

import logging
import time as clock
from datetime import datetime, time, timedelta

from sqlalchemy import select, text

from app.db import SessionLocal
from app.models import AppRuntimeState, StrategyReadModel

from .cash_analysis_calendar import build
from .market_data_store import IST

STATE = "terminal:eod-refresh:v1"
RUN_AT = time(18)
RETRY_SECONDS = 900
_SCOPE = None
_NEXT = 0
LOG = logging.getLogger(__name__)


def next_session(calendar, day):
    day += timedelta(days=1)
    while not calendar.session(day):
        day += timedelta(days=1)
    return datetime.combine(day, RUN_AT, IST)


def rule_signature():
    from .flag_pole import RULES
    from .high_breakouts import RULE_VERSION

    return [[list(item) for item in RULES.items()], RULE_VERSION]


def display(saved=None, now=None):
    """Small public freshness status; no provider access or diagnostics dump."""
    from .market_hours import saved_exchange_holidays

    now = (now or datetime.now(IST)).astimezone(IST)
    calendar = build(saved_exchange_holidays())
    saved = saved or {}
    cutoff = calendar.completed(now)
    current = saved.get("session") == str(cutoff) and saved.get("rules") == rule_signature()
    if current and saved.get("status") == "complete":
        due = next_session(calendar, cutoff)
        message = "Day-end pattern scans complete. Showing saved results."
    elif now.time() < RUN_AT:
        due = (
            datetime.combine(now.date(), RUN_AT, IST)
            if calendar.session(now.date())
            else next_session(calendar, now.date())
        )
        message = "Pattern scans update after 6:00 PM IST; daytime refresh reads saved results."
    else:
        try:
            due = datetime.fromisoformat(saved.get("next_attempt_at", "")) if current else None
        except (ValueError, TypeError):
            due = None
        if due is None or due <= now:
            due = now + timedelta(seconds=RETRY_SECONDS)
        message = saved.get("message") if current else None
        message = message or "Waiting for the existing day-end worker. Showing saved results."
    return {
        "schedule": "18:00 Asia/Kolkata",
        "session": saved.get("session"),
        "status": saved.get("status", "scheduled") if current else "scheduled",
        "next_update_at": due.isoformat(),
        "message": message,
    }


def run(now=None):
    """At most one successful pass/session/rule set; incomplete data retries every 15m."""
    global _SCOPE, _NEXT
    now = (now or datetime.now(IST)).astimezone(IST)
    if now.time() < RUN_AT:
        return False  # No DB or candle reads during market hours.
    from .flag_pole import RULES
    from .flag_pole import prepare as flags
    from .high_breakouts import IDS, RULE_VERSION
    from .high_breakouts import prepare as highs
    from .market_hours import saved_exchange_holidays

    rules = rule_signature()
    scope = (str(now.date()), repr(rules))
    if scope == _SCOPE and clock.monotonic() < _NEXT:
        return False
    # Even an unavailable database must not cause a scan attempt every worker tick.
    _SCOPE, _NEXT = scope, clock.monotonic() + RETRY_SECONDS
    calendar = build(saved_exchange_holidays())
    cutoff = calendar.completed(now)
    with SessionLocal.begin() as db:
        if not db.scalar(text("SELECT pg_try_advisory_xact_lock(hashtext(:key))"), {"key": STATE}):
            return False
        record = db.get(AppRuntimeState, STATE)
        saved = record.payload if record else {}
        same = saved.get("session") == str(cutoff) and saved.get("rules") == rules
        if same and saved.get("status") == "complete":
            _SCOPE, _NEXT = scope, clock.monotonic() + 3600
            return False
        if same and record.updated_at and 0 <= (now - record.updated_at).total_seconds() < RETRY_SECONDS:
            _SCOPE, _NEXT = scope, clock.monotonic() + RETRY_SECONDS - (now - record.updated_at).total_seconds()
            return False
        failed = False
        for label, prepare in [("Flag & Pole", flags), ("High screens", highs)]:
            try:
                prepare(now)
            except Exception:
                failed = True
                LOG.exception("%s day-end saved-data scan unavailable", label)
        rows = {
            row.strategy_id: row
            for row in db.execute(
                select(StrategyReadModel.strategy_id, StrategyReadModel.metadata_json).where(
                    StrategyReadModel.strategy_id.in_(["flagPole", *IDS])
                )
            )
        }
        flag = rows.get("flagPole")
        flag_meta = flag.metadata_json if flag else {}
        complete = (
            not failed
            and flag_meta.get("rules") == RULES
            and flag_meta.get("as_of") == str(cutoff)
            and (flag_meta.get("screener_diagnostics") or {}).get("complete") is True
        )
        complete = complete and all(
            identity in rows
            and rows[identity].metadata_json.get("as_of") == str(cutoff)
            and rows[identity].metadata_json.get("rules_version") == RULE_VERSION
            for identity in IDS
        )
        payload = {
            "session": str(cutoff),
            "rules": rules,
            "status": "complete" if complete else "waiting",
            "next_attempt_at": (
                next_session(calendar, cutoff) if complete else now + timedelta(seconds=RETRY_SECONDS)
            ).isoformat(),
            "message": "Day-end pattern scans complete. Showing saved results."
            if complete
            else "Day-end update is waiting for stored daily candles or RS data. Saved results remain available; next check in 15 minutes.",
        }
        if record:
            record.payload, record.updated_at = payload, now
        else:
            db.add(AppRuntimeState(key=STATE, payload=payload, updated_at=now))
    _SCOPE, _NEXT = scope, clock.monotonic() + (3600 if complete else RETRY_SECONDS)
    return True
