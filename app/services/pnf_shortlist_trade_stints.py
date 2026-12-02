"""Durable trade-status tracking for the three shortlist-derived F&O sections.

Each of these sections already renders a live view of "which trades are on
right now" from its own state (breakout PnF rows filtered by a shortlist, or
the long-only shortlist's own candidate/trade tracker). This module mirrors
that lifecycle into pnf_shortlist_trade_stints — a plain SQL table — so
status (open/closed, entry/exit price, when, why) survives independently of
each section's own cache and can be queried or reported on later.

SOURCES identifies which section a row came from:
  fno_cash_v2         - FnO Shortlist (Cash v2.0 formula), long + short
  leadership_trend    - FnO Shortlist (Leadership/Trend/Noise), long + short
  long_only_shortlist - Shortlisted candidates (long-only PnF)

Every write here is best-effort: never let a DB hiccup break the section's
own live rendering. Callers should wrap sync_stints()/record_closed_stint()
in a try/except (as done in the desk components).
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any, Optional

from sqlalchemy.exc import OperationalError, ProgrammingError

from app.db import SessionLocal
from app.models import PnfShortlistTradeStint, utcnow

logger = logging.getLogger(__name__)

SOURCES = {"fno_cash_v2", "leadership_trend", "long_only_shortlist"}


def _safe_float(value: Any) -> Optional[float]:
    if value is None:
        return None
    try:
        num = float(value)
    except (TypeError, ValueError):
        return None
    if num != num:  # NaN
        return None
    return num


def _parse_iso_ts(value: Any) -> Optional[datetime]:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None


def _json_safe_snapshot(row: Optional[dict[str, Any]]) -> dict[str, Any]:
    if not row:
        return {}
    return {k: v for k, v in row.items()
            if isinstance(v, (str, int, float, bool)) or v is None}


def _require_source(source: str) -> None:
    if source not in SOURCES:
        raise ValueError(f"Unknown shortlist source: {source!r} (expected one of {sorted(SOURCES)})")


def _is_missing_table(exc: Exception) -> bool:
    message = str(getattr(exc, "orig", exc)).lower()
    return "pnf_shortlist_trade_stints" in message and (
        "does not exist" in message or "undefinedtable" in message or "no such table" in message
    )


def shortlist_stints_table_ready() -> bool:
    db = SessionLocal()
    try:
        db.query(PnfShortlistTradeStint.id).limit(1).all()
        return True
    except (ProgrammingError, OperationalError) as exc:
        db.rollback()
        if _is_missing_table(exc):
            return False
        raise
    finally:
        db.close()


def persist_stint(
    symbol: str,
    *,
    source: str,
    side: str,
    entry_price: Any,
    setup: str = "Watch",
    joined_at: Any = None,
    last_seen: Any = None,
    row: Optional[dict[str, Any]] = None,
) -> bool:
    """Open a new active stint, or touch (update last_seen_at) the existing one."""
    _require_source(source)
    sym = str(symbol or "").upper()
    price = _safe_float(entry_price)
    if not sym or price is None:
        return False

    joined = _parse_iso_ts(joined_at) or utcnow()
    seen = _parse_iso_ts(last_seen) or joined
    setup_label = str(setup or "Watch")[:60]
    snapshot = _json_safe_snapshot(row)

    db = SessionLocal()
    try:
        stint = (
            db.query(PnfShortlistTradeStint)
            .filter_by(source=source, symbol_name=sym, side=side, active=True)
            .order_by(PnfShortlistTradeStint.joined_at.desc())
            .first()
        )
        if stint is None:
            db.add(PnfShortlistTradeStint(
                source=source, symbol_name=sym, side=side, setup=setup_label,
                entry_price=price, joined_at=joined, last_seen_at=seen,
                entry_snapshot=snapshot, active=True,
            ))
        else:
            stint.last_seen_at = seen
            stint.setup = setup_label
            existing = dict(stint.entry_snapshot or {})
            existing.update(snapshot)
            stint.entry_snapshot = existing
            stint.updated_at = utcnow()
        db.commit()
        return True
    except (ProgrammingError, OperationalError) as exc:
        db.rollback()
        if _is_missing_table(exc):
            logger.warning("pnf_shortlist_trade_stints table missing; run: alembic upgrade head")
            return False
        raise
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def close_stint(
    symbol: str,
    *,
    source: str,
    side: str,
    exit_reason: str,
    exit_price: Any = None,
    row: Optional[dict[str, Any]] = None,
    exited_at: Any = None,
) -> bool:
    """Close the active stint for (source, symbol, side), if one exists."""
    _require_source(source)
    sym = str(symbol or "").upper()
    if not sym:
        return False

    price = _safe_float(exit_price)
    exited = _parse_iso_ts(exited_at) or utcnow()
    db = SessionLocal()
    try:
        stint = (
            db.query(PnfShortlistTradeStint)
            .filter_by(source=source, symbol_name=sym, side=side, active=True)
            .order_by(PnfShortlistTradeStint.joined_at.desc())
            .first()
        )
        if stint is None:
            return False
        stint.active = False
        stint.exited_at = exited
        stint.exit_price = price
        stint.exit_reason = str(exit_reason or "dropped")[:32]
        stint.exit_snapshot = _json_safe_snapshot(row)
        stint.updated_at = utcnow()
        db.commit()
        return True
    except (ProgrammingError, OperationalError) as exc:
        db.rollback()
        if _is_missing_table(exc):
            logger.warning("pnf_shortlist_trade_stints table missing; run: alembic upgrade head")
            return False
        raise
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def record_closed_stint_if_new(
    symbol: str,
    *,
    source: str,
    side: str,
    entry_price: Any,
    exit_price: Any,
    exit_reason: str,
    joined_at: Any,
    exited_at: Any,
    setup: str = "Watch",
    row: Optional[dict[str, Any]] = None,
) -> bool:
    """Backfill an already-closed trade a section's own tracker reports,
    that never passed through persist_stint()/close_stint() here (e.g. it
    closed before this table existed). Deduplicates on
    (source, symbol, side, joined_at) so re-running this on every render
    never creates duplicate rows for the same trade.
    """
    _require_source(source)
    sym = str(symbol or "").upper()
    entry = _safe_float(entry_price)
    joined = _parse_iso_ts(joined_at)
    if not sym or entry is None or joined is None:
        return False

    db = SessionLocal()
    try:
        existing = (
            db.query(PnfShortlistTradeStint.id)
            .filter_by(source=source, symbol_name=sym, side=side, joined_at=joined)
            .first()
        )
        if existing is not None:
            return False
        exited = _parse_iso_ts(exited_at) or utcnow()
        db.add(PnfShortlistTradeStint(
            source=source, symbol_name=sym, side=side, setup=str(setup or "Watch")[:60],
            entry_price=entry, joined_at=joined, last_seen_at=exited,
            exit_price=_safe_float(exit_price), exited_at=exited,
            exit_reason=str(exit_reason or "dropped")[:32],
            entry_snapshot=_json_safe_snapshot(row), exit_snapshot=_json_safe_snapshot(row),
            active=False,
        ))
        db.commit()
        return True
    except (ProgrammingError, OperationalError) as exc:
        db.rollback()
        if _is_missing_table(exc):
            logger.warning("pnf_shortlist_trade_stints table missing; run: alembic upgrade head")
            return False
        raise
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def sync_stints(
    source: str,
    side: str,
    rows: list[dict[str, Any]],
    *,
    symbol_key: str = "symbol",
    entry_key: str = "breakout_entry_price",
    price_key: str = "ltp",
    setup_key: str = "setup",
    close_dropped: bool = True,
) -> None:
    """Reconcile one section's live "currently on this list" rows against
    the DB: open/touch a stint for every row present now.

    When close_dropped=True (default), any previously active stint whose
    symbol is no longer present is closed with exit_reason="dropped".
    Pass close_dropped=False for sources like leadership_trend where open
    positions should only close on an explicit stop/target exit, not because
    the symbol momentarily dropped off the scan.
    """
    _require_source(source)
    present: dict[str, dict[str, Any]] = {}
    for r in rows or []:
        sym = str(r.get(symbol_key) or "").upper()
        if sym:
            present[sym] = r

    for sym, r in present.items():
        entry = r.get(entry_key)
        if entry is None:
            entry = r.get(price_key)
        persist_stint(sym, source=source, side=side, entry_price=entry,
                      setup=r.get(setup_key) or "Watch", row=r)

    if not close_dropped:
        return

    db = SessionLocal()
    try:
        active_syms = [row.symbol_name for row in
                       db.query(PnfShortlistTradeStint.symbol_name)
                       .filter_by(source=source, side=side, active=True).all()]
    except (ProgrammingError, OperationalError) as exc:
        db.rollback()
        if _is_missing_table(exc):
            logger.warning("pnf_shortlist_trade_stints table missing; run: alembic upgrade head")
            return
        raise
    finally:
        db.close()

    for sym in active_syms:
        if sym not in present:
            close_stint(sym, source=source, side=side, exit_reason="dropped")


def expire_ranking_stints(
    source: str,
    side: str,
    current_ranking_date: str,
) -> int:
    """Close active stints whose entry ranking_date is older than the current
    Friday ranking.  Called on a new weekly ranking so stale watchlist entries
    from the prior week are cleared.  Open-position stints that matched the
    current ranking (joined this week) are left untouched — they close only
    when a stop/target exit is recorded.

    Returns the number of stints closed.
    """
    _require_source(source)
    db = SessionLocal()
    try:
        active = (
            db.query(PnfShortlistTradeStint)
            .filter_by(source=source, side=side, active=True)
            .all()
        )
    except (ProgrammingError, OperationalError) as exc:
        db.rollback()
        if _is_missing_table(exc):
            logger.warning("pnf_shortlist_trade_stints table missing; run: alembic upgrade head")
            return 0
        raise
    finally:
        db.close()

    closed = 0
    for stint in active:
        snap_date = str((stint.entry_snapshot or {}).get("ranking_date") or "")
        if snap_date and snap_date < current_ranking_date:
            close_stint(stint.symbol_name, source=source, side=side,
                        exit_reason="ranking_expired")
            closed += 1
    return closed


def list_stints(
    *,
    source: Optional[str] = None,
    side: Optional[str] = None,
    active_only: bool = False,
    limit: int = 200,
) -> list[dict[str, Any]]:
    db = SessionLocal()
    try:
        query = db.query(PnfShortlistTradeStint)
        if source:
            query = query.filter(PnfShortlistTradeStint.source == source)
        if side:
            query = query.filter(PnfShortlistTradeStint.side == side)
        if active_only:
            query = query.filter(PnfShortlistTradeStint.active.is_(True))
        rows = query.order_by(PnfShortlistTradeStint.joined_at.desc()).limit(max(1, limit)).all()
        return [_payload(row) for row in rows]
    except (ProgrammingError, OperationalError) as exc:
        if _is_missing_table(exc):
            logger.warning("pnf_shortlist_trade_stints table missing; run: alembic upgrade head")
            return []
        raise
    finally:
        db.close()


def _payload(row: PnfShortlistTradeStint) -> dict[str, Any]:
    entry = float(row.entry_price)
    exit_px = float(row.exit_price) if row.exit_price is not None else None
    move_pct = None
    if exit_px is not None and entry:
        move_pct = round((entry - exit_px) / entry * 100.0, 2) if row.side == "short" \
            else round((exit_px - entry) / entry * 100.0, 2)
    return {
        "source": row.source, "symbol": row.symbol_name, "side": row.side, "setup": row.setup,
        "entry_price": entry, "joined_at": row.joined_at.isoformat() if row.joined_at else None,
        "last_seen_at": row.last_seen_at.isoformat() if row.last_seen_at else None,
        "exit_price": exit_px, "exited_at": row.exited_at.isoformat() if row.exited_at else None,
        "exit_reason": row.exit_reason, "move_pct": move_pct, "active": bool(row.active),
        # Preserve the entry-time futures contract/lot snapshot for API P&L
        # and historical closed-trade reporting after the live bundle rotates.
        "entry_snapshot": row.entry_snapshot or {},
    }
