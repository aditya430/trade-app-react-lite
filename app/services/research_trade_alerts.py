"""This week's still-open entries from prepared Research books; no evaluation."""

import json
import math
from datetime import datetime, time, timedelta, timezone
from hashlib import sha256
from zoneinfo import ZoneInfo

from sqlalchemy import select, text

from app.db import SessionLocal
from app.models import StrategyReadModel

from .app_auth import can_access_scanner, can_read_research
from .strategy_catalog import STRATEGIES

IST = ZoneInfo("Asia/Kolkata")
BUYING_BOOKS = {
    "monthlyOptionBuying": "monthlyOptionBuyingUnhedged",
    "weeklyOptionBuying": "weeklyOptionBuyingUnhedged",
}
ENTRY_KEYS = (
    "entry_at",
    "entry_time",
    "entry_date",
    "entered_at",
    "opened_at",
    "futures_entry_at",
    "option_entry_at",
    "cash_entry_at",
    "index_entry_at",
    "joined_at",
)
FIELDS = (
    "symbol",
    "Symbol",
    "symbol_name",
    "trade_id",
    "position_id",
    "id",
    "book",
    "book_variant",
    "ledger_book",
    "profile",
    "instrument_key",
    "futures_instrument_key",
    "option_instrument_key",
    "contract",
    "futures_contract",
    "buy_contract",
    "option_contract",
    "side",
    "signal",
    "direction",
    "entry_price",
    "futures_entry_price",
    "option_entry_price",
    "quantity",
    "qty",
    "shares",
    "lot_size",
    "lots",
    "status",
    "origin",
    "entry_reason",
    "entry_type",
    "rolled_from",
    "rollover_from",
    "rolled_from_stint_id",
    *ENTRY_KEYS,
)


def stamp(value):
    try:
        if not isinstance(value, str):
            return None
        at = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return (at if at.tzinfo else at.replace(tzinfo=IST)).astimezone(timezone.utc)
    except (ValueError, TypeError):
        return None


def number(value):
    try:
        value = float(value) if not isinstance(value, bool) else None
        return value if value is not None and math.isfinite(value) else None
    except (ValueError, TypeError):
        return None


def active_book(row, scanner):
    """Retired buying ledgers still have exits, but cannot produce new notices."""
    current = BUYING_BOOKS.get(scanner["id"])
    if current is None:
        return True
    variant = row.get("book_variant")
    if variant:
        return variant == "unhedged"
    # Older saved projections may retain the exact ledger identity only.
    return row.get("ledger_book") == current or row.get("book") in ("unhedged", current) or str(
        row.get("position_id") or ""
    ).startswith(current + ":")


def entry(row, scanner, after, now):
    if scanner.get("workspace") == "index" or not active_book(row, scanner):
        return None
    if row.get("origin") in ("research", "backtest"):
        return None
    if str(row.get("status") or "").strip().lower() in (
        "candidate", "pending", "armed", "watchlist", "entry_pending",
        "closed", "exited", "flat", "cancelled", "canceled", "rejected", "failed", "expired",
    ):
        return None
    if "roll" in str(row.get("entry_reason") or row.get("entry_type") or "").lower() or any(
        row.get(key) for key in ("rolled_from", "rollover_from", "rolled_from_stint_id")
    ):
        return None  # Contract continuation is an existing trade, not a new thesis.
    dated = next(((key, at) for key in ENTRY_KEYS if (at := stamp(row.get(key)))), None)
    if not dated or not after <= dated[1] <= now:
        return None
    symbol = str(row.get("symbol") or row.get("Symbol") or row.get("symbol_name") or "").strip().upper()
    if not symbol:
        return None
    price = next(
        (
            n
            for key in ("futures_entry_price", "option_entry_price", "entry_price")
            if (n := number(row.get(key))) is not None and n > 0
        ),
        None,
    )
    if price is None:
        return None  # Prepared candidates must never become fill alerts.
    contract = next(
        (row.get(key) for key in ("futures_contract", "buy_contract", "option_contract", "contract") if row.get(key)),
        None,
    )
    if isinstance(contract, dict):
        contract = contract.get("contract") or contract.get("instrument_key")
    book = "unhedged" if scanner["id"] in BUYING_BOOKS else row.get("book_variant") or row.get("book") or ""
    identity = [
        scanner["id"],
        book,
        row.get("profile"),
        row.get("trade_id") or row.get("position_id") or row.get("id"),
        symbol,
        row.get("futures_instrument_key") or row.get("option_instrument_key") or row.get("instrument_key") or contract,
        str(row.get("side") or row.get("signal") or ""),
        dated[1].isoformat(),
    ]
    return {
        "id": sha256(json.dumps(identity, default=str).encode()).hexdigest()[:32],
        "scanner_id": scanner["id"],
        "strategy": scanner["name"],
        "symbol": symbol,
        "segment": scanner.get("workspace"),
        "status": "Open",
        "side": row.get("side") or row.get("signal") or row.get("direction"),
        "entry_price": price,
        "entry_at": row[dated[0]],
        "sort_at": dated[1].isoformat(),
        "contract": contract if isinstance(contract, str) else None,
        "book": book,
        "entry_label": "Rollover entry" if "roll" in str(row.get("entry_reason") or "").lower() else "New entry",
    }


def history(user, *, after=None, version="", offset=0, limit=25, now=None):
    if not can_read_research(user):
        raise PermissionError("Research access required")
    if type(offset) is not int or not 0 <= offset <= 100000 or limit not in (25, 50):
        raise ValueError("Invalid trade-alert page")
    current = now or datetime.now(timezone.utc)
    current = (current if current.tzinfo else current.replace(tzinfo=timezone.utc)).astimezone(timezone.utc)
    local = current.astimezone(IST)
    start = datetime.combine(local.date() - timedelta(days=local.weekday()), time(), IST).astimezone(timezone.utc)
    reset = start + timedelta(days=7)
    meta = {
        "server_time": current.isoformat(),
        "week_start": start.isoformat(),
        "reset_at": reset.isoformat(),
        "note": "Still-open current-week entries · resets Monday 00:00 IST · closed trades, prior-week holdings, retired option books and Index strategies excluded",
    }
    # The list belongs to the current trading week, not the first browser visit.
    # Accept older clients' baselines, but never let a redeploy hide this week's
    # entries. Prior-week positions remain excluded by their actual entry date.
    if after is not None and ((previous := stamp(after)) is None or previous > current):
        raise ValueError("Invalid trade-alert baseline")
    since = start
    permitted = {
        s["id"]: s
        for s in STRATEGIES
        if s.get("positions")
        and s.get("workspace") != "index"
        and can_access_scanner(user, s["id"])
        and (not s.get("admin_only") or user.get("is_admin"))
    }
    with SessionLocal() as db:
        revisions = (
            list(
                db.execute(
                    select(
                        StrategyReadModel.strategy_id,
                        StrategyReadModel.versions,
                        StrategyReadModel.source_at,
                        StrategyReadModel.summary["open_count"].label("opened"),
                        StrategyReadModel.summary["closed_count"].label("closed"),
                    ).where(StrategyReadModel.strategy_id.in_(permitted))
                )
            )
            if permitted
            else []
        )
        token = sha256(
            json.dumps(
                [
                    "research-entries-v5-active-books",
                    sorted(permitted),
                    since.isoformat(),
                    offset,
                    limit,
                    # Canonical counts change on fills, not every quote mark.
                    # Older publishers without counts retain their version check.
                    [
                        (
                            r.strategy_id,
                            [r.opened, r.closed]
                            if all(type(n) is int and n >= 0 for n in (r.opened, r.closed))
                            else [r.versions, str(r.source_at)],
                        )
                        for r in sorted(revisions)
                    ],
                ],
                default=str,
            ).encode()
        ).hexdigest()[:32]
        meta.update(version=token, after=since.isoformat())
        if token == version:
            return {"status": "unchanged", **meta}
        if not revisions:
            return {"status": "ok", "events": [], "total": 0, "offset": offset, "next_offset": None, **meta}
        # Read only the canonical open book; never expand the closed ledger.
        # Filter dates in PostgreSQL and project scalar display fields only.
        dates = " OR ".join(f"left(e.value->>'{key}',10) BETWEEN :first_day AND :last_day" for key in ENTRY_KEYS)
        records = db.execute(
            text(f"""
            SELECT s.strategy_id,COALESCE((SELECT jsonb_object_agg(f.key,f.value)
                FROM jsonb_each(e.value) f WHERE f.key=ANY(:fields)),'{{}}'::jsonb) AS value
            FROM strategy_read_models s CROSS JOIN LATERAL
                jsonb_array_elements(CASE WHEN jsonb_typeof(s.open_rows::jsonb)='array'
                THEN s.open_rows::jsonb ELSE '[]'::jsonb END) e(value)
            WHERE s.strategy_id=ANY(:ids) AND jsonb_typeof(e.value)='object' AND ({dates})
        """),
            {
                "ids": list(permitted),
                "fields": list(FIELDS),
                "first_day": (since.astimezone(IST).date() - timedelta(days=1)).isoformat(),
                "last_day": (local.date() + timedelta(days=1)).isoformat(),
            },
        ).all()
        rows = {
            item["id"]: item
            for record in records
            if (item := entry(record.value, permitted[record.strategy_id], since, current))
        }
        ordered = sorted(rows.values(), key=lambda r: (r["sort_at"], r["id"]), reverse=True)
        page = ordered[offset : offset + limit]
        return {
            "status": "ok",
            "events": page,
            "total": len(ordered),
            "offset": offset,
            "next_offset": offset + len(page) if offset + len(page) < len(ordered) else None,
            **meta,
        }
