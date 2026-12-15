from __future__ import annotations

from copy import deepcopy


from datetime import datetime, timezone


from hashlib import sha256


import json


import math


from sqlalchemy import select, inspect, func, cast, update


from sqlalchemy.dialects.postgresql import JSONB, JSONPATH


from app.models import StrategyReadModel as Model, MarketArchiveEvent as Event, MarketArchivePayload as Payload


from app.services.runtime_state import _json_safe


from .position_valuation import open_row, closed_row, breakout_open_valuation, index_open_net_pnl


ROW_KEYS = {
    "rows",
    "holdings",
    "open_positions",
    "open_trades",
    "closed_trades",
    "closed_positions",
    "watchlist",
    "new_entries",
    "new_positions",
}


HUGE_KEYS = {"source_candles", "chart_candles", "chart", "audit_rows", "evaluations", "backtest", "research", "results"}


from .strategy_catalog import STRATEGIES


ALIASES = {row["api_path"]:row["id"] for row in STRATEGIES if row["api_path"] and row["positions"]}
ALIASES['fno-leadership']='fnoLeadership'  # private ranking dependency only
ALIASES['fno-leadership']='fnoLeadership'  # private ranking dependency only
ANALYTICAL_SOURCES=frozenset({'flagPole','high52Breakout','athBreakout','emaScanner'})


def strategy_id(value):
    return ALIASES.get(value, value)


_READY = set()


def ready(db):
    bind = db.get_bind()
    if bind in _READY:
        return True
    if inspect(db.connection()).has_table(Model.__tablename__):
        _READY.add(bind)
        return True
    return False


def compact(value, metadata=False):
    if isinstance(value, dict):
        return {
            k: compact(v, metadata)
            for k, v in value.items()
            if k not in HUGE_KEYS and (not metadata or k not in ROW_KEYS)
        }
    if isinstance(value, list):
        return [compact(v, metadata) for v in value]
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


def rows(payload, names):
    return next((payload[name] for name in names if isinstance(payload.get(name), list)), [])


def pnl(row, scanner):
    if scanner == "futuresMomentum":
        for key in ("unhedged_pnl_inr", "futures_pnl_inr"):
            if row.get(key) is not None:
                return float(row[key])
        entry = row.get("futures_entry_price") or row.get("entry_price")
        mark = row.get("exit_price") or row.get("futures_ltp") or row.get("futures_last_price")
        quantity = row.get("quantity") or (row.get("lot_size") or 0) * (row.get("lots") or 1)
        return (float(mark) - float(entry)) * float(quantity) if entry and mark and quantity else None
    for key in ("net_pnl", "net_pnl_inr", "option_net_pnl_inr", "futures_pnl_inr", "pnl_inr", "pnl", "unrealized_pnl"):
        if row.get(key) is not None:
            try:
                value = float(row[key])
                return value if math.isfinite(value) else None
            except (ValueError, TypeError):
                pass
    return None


def prepare(scanner, payload):
    opened = [open_row(row, scanner) for row in compact(rows(payload, ("holdings", "open_positions", "open_trades")))]
    watch = compact(rows(payload, ("watchlist", "rows")))
    closed = sorted(
        [closed_row(row, scanner) for row in compact(rows(payload, ("closed_trades", "closed_positions")))],
        key=lambda row: str(row.get("exit_at") or row.get("exited_at") or row.get("exit_date") or ""),
        reverse=True,
    )
    from .valuation import summary as valuation
    daily = {}
    values = []
    for row in closed:
        value = pnl(row, scanner)
        values.append(value)
        at = row.get("exit_at") or row.get("exited_at") or row.get("exit_date")
        if at:
            from app.services.market_data_store import IST, epoch

            stamp = epoch(at)
            if stamp is not None:
                day = datetime.fromtimestamp(stamp, IST).date().isoformat()
                daily.setdefault(day, []).append(value)
    realized = valuation(values)
    daily_closed = []
    for day, day_values in sorted(daily.items())[-366:]:
        totals = valuation(day_values)
        daily_closed.append({
            "exit_at": day + "T15:30:00+05:30", "pnl_inr": totals['amount'],
            "_summary": True, "priced": totals['priced'], "trades": len(day_values),
            "unpriced": len(day_values) - totals['priced'],
        })
    summary = {
        "open_count": len(opened),
        "watchlist_count": len(watch),
        "closed_count": len(closed),
        "realized_pnl": realized['amount'],
        "realized_priced": realized['priced'],
        "realized_valuation": realized,
        "daily_closed": daily_closed,
    }
    from .strategy_navigation import book_open_counts
    summary['book_open_counts'] = book_open_counts(payload)
    return {
        "summary": summary,
        "open_rows": opened,
        "watchlist_rows": watch,
        "closed_rows": closed,
        "metadata_json": compact(payload, metadata=True),
    }


def publish(scanner, payload, *, db=None):
    from app.db import SessionLocal

    scanner = strategy_id(scanner)
    if scanner not in (set(ALIASES.values()) | ANALYTICAL_SOURCES) or not isinstance(payload, dict):
        return False
    if db is None:
        with SessionLocal() as session, session.begin():
            return publish(scanner, payload, db=session)
    if not ready(db):
        return False
    from sqlalchemy import text

    if db.bind.dialect.name == "postgresql":
        db.execute(text("SELECT pg_advisory_xact_lock(hashtext(:key))"), {"key": "read-model:" + scanner})
    # Hashes and source ordering fit in a small row. Do not download/decode the
    # previous full watchlist and trade history on every worker publication.
    record = db.execute(
        select(Model.versions, Model.source_at).where(Model.strategy_id == scanner).with_for_update()
    ).first()
    # Thin legacy ledger adapters update positions without erasing watchlists or
    # richer metadata already published by their strategy worker.
    if record and payload.get("_positions_only"):
        previous = db.execute(
            select(Model.metadata_json, Model.watchlist_rows).where(Model.strategy_id == scanner)
        ).one()
        payload = {**previous.metadata_json, **payload, "watchlist": previous.watchlist_rows}
    source = (
        payload.get("source_at")
        or payload.get("updated_at")
        or payload.get("snapshot_updated_at")
        or payload.get("as_of")
        or payload.get("report_date")
    )
    from app.services.admin_system_health import _parse_time

    source = _parse_time(source)
    if record and source and record.source_at:
        old = record.source_at if record.source_at.tzinfo else record.source_at.replace(tzinfo=timezone.utc)
        if source < old:
            return False
    data = _json_safe(prepare(scanner, payload))
    versions = {
        key: sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        for key, value in data.items()
    }
    if record and record.versions == versions:
        return False
    now = datetime.now(timezone.utc)
    if record:
        changed = {key: value for key, value in data.items() if record.versions.get(key) != versions[key]}
        db.execute(
            update(Model).where(Model.strategy_id == scanner).values(
                **changed, versions=versions, source_at=source or record.source_at, updated_at=now
            )
        )
    else:
        db.add(Model(strategy_id=scanner, source_at=source, updated_at=now, versions=versions, **data))
    return True


def summary(user):
    from app.db import SessionLocal
    from app.services.app_auth import can_access_scanner

    allowed = [key for key in set(ALIASES.values()) if can_access_scanner(user, key)]
    with SessionLocal() as db:
        if not ready(db):
            return {
                "status": "unavailable",
                "strategies": {},
                "missing": allowed,
                "reason": "Dashboard preparation requires the database migration",
            }
        # Deliberately exclude watchlist, closed history and full metadata columns.
        found = db.execute(
            select(Model.strategy_id, Model.open_rows, Model.summary, Model.updated_at, Model.source_at).where(
                Model.strategy_id.in_(allowed)
            )
        ).all()
    found = [
        (key, mark_open_rows(opened, key), totals, updated, source) for key, opened, totals, updated, source in found
    ]
    result = {
        key: {
            "status": "ok",
            "holdings": opened,
            "open_positions": opened,
            "summary": totals,
            "snapshot_updated_at": updated.isoformat(),
            "source_at": source.isoformat() if source else None,
        }
        for key, opened, totals, updated, source in found
    }
    return {
        "status": "ok" if len(result) == len(allowed) else "partial",
        "strategies": result,
        "missing": sorted(set(allowed) - set(result)),
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }


def state_page(scanner, view, offset=0, limit=1000):
    from app.db import SessionLocal

    scanner = strategy_id(scanner)
    if view not in ("open", "watchlist", "closed"):
        raise ValueError("Invalid strategy view")
    if not 0 <= offset <= 1000000 or not 1 <= limit <= 5000:
        raise ValueError("Invalid history page")
    column = {"open": Model.open_rows, "watchlist": Model.watchlist_rows, "closed": Model.closed_rows}[view]
    with SessionLocal() as db:
        if not ready(db):
            return None
        # PostgreSQL slices the requested array before sending it over the wire.
        selected = (
            func.jsonb_path_query_array(cast(column, JSONB), cast(f"$[{offset} to {offset + limit - 1}]", JSONPATH))
            if db.bind.dialect.name == "postgresql"
            else column
        )
        record = db.execute(
            select(selected, Model.metadata_json, Model.summary, Model.updated_at).where(Model.strategy_id == scanner)
        ).first()
    if not record:
        return None
    all_rows, meta, totals, updated = record
    total = totals.get({"open": "open_count", "watchlist": "watchlist_count", "closed": "closed_count"}[view], 0)
    page = all_rows if selected is not column else all_rows[offset : offset + limit]
    response = {
        **meta,
        "_counts": totals,
        "_view": view,
        "_pagination": {"offset": offset, "limit": limit, "total": total, "has_more": offset + limit < total},
        "snapshot_updated_at": updated.isoformat(),
    }
    fields = {
        "open": ("holdings", "open_positions", "open_trades"),
        "watchlist": ("watchlist", "rows"),
        "closed": ("closed_trades", "closed_positions"),
    }[view]
    for field in fields:
        response[field] = page
    for key, book in response.get("books", {}).items():
        for field in fields:
            book[field] = [r for r in page if r.get("book_variant", r.get("book", key)) == key]
    return response


def saved_payload(scanner):
    """Read a previously published view without evaluating a strategy."""
    from app.db import SessionLocal
    with SessionLocal() as db:
        if not ready(db):return None
        row=db.get(Model,strategy_id(scanner))
        if not row:return None
        opened,closed,watch=row.open_rows,row.closed_rows,row.watchlist_rows
        return {**(row.metadata_json or {}),'holdings':opened,'open_positions':opened,'open_trades':opened,
            'closed_trades':closed,'closed_positions':closed,'watchlist':watch,'rows':watch,
            'snapshot_updated_at':row.updated_at.isoformat(),'_saved_view':True}


def mark_open_rows(rows, scanner):
    """Display marks from the existing stream only; never fill, fetch or mix contracts."""
    from app.services.market_data_store import STORE, IST
    from app.services.monthly_options_data import quote_node
    from app.services.paper_execution import fresh

    now = datetime.now(IST)
    # Heal old raw read models immediately as well as new worker publications.
    result = [open_row(row, scanner) for row in deepcopy(rows)]
    keys = {row.get("futures_instrument_key") or row.get("instrument_key") for row in result}
    keys.discard(None)
    nodes = STORE.quote_nodes(keys, max_age=15) if keys else {}
    for row in result:
        key = row.get("futures_instrument_key") or row.get("instrument_key")
        if scanner == "breakoutScanner" and key and "_FO|" in key:
            # This legacy book is valued on cash movement, scaled by one lot.
            # A futures quote cannot replace its cash mark or entry basis.
            continue
        try:
            partial = (
                row.get("remaining_lots") is not None
                and row.get("lots") is not None
                and float(row["remaining_lots"]) < float(row["lots"])
            )
        except (ValueError, TypeError):
            partial = True
        index = scanner in ("index003", "futuresIndexPnf")
        if not key or row.get("legs") or (not index and (row.get("t1_closed_lots") or row.get("realized_gross") or partial)):
            continue
        expiry = row.get("futures_expiry") or row.get("expiry")
        if "_FO|" in key and expiry and str(expiry)[:10] < now.date().isoformat():
            for field in (
                "last_price",
                "futures_ltp",
                "futures_last_price",
                "ltp",
                "net_pnl",
                "net_pnl_inr",
                "pnl_inr",
                "unrealized_pnl",
                "futures_pnl_inr",
                "unhedged_pnl_inr",
            ):
                row[field] = None
            row["price_stale"] = True
            continue
        q = quote_node(nodes[key]) if key in nodes else {}
        if not fresh(q, now, key=key):
            row["price_stale"] = True
            continue
        if "_FO|" in key and not (q.get("bid") and q.get("ask") and 0 < q["bid"] <= q["ask"]):
            continue
        short = str(row.get("side") or "").upper() == "SHORT" or row.get("entry_trigger") == "breakdown"
        mark = q.get("ask" if short else "bid") if "_FO|" in key else q.get("ltp")
        entry = row.get("futures_entry_price") or row.get("entry_price")
        quantity = (
            row.get("quantity")
            or row.get("qty")
            or (row.get("futures_lot_size") or row.get("lot_size") or 0)
            * (row.get("remaining_lots") or row.get("lots") or 1)
        )
        if scanner == "breakoutScanner":
            quantity = row.get("pnl_lot_size")
        if not mark or not entry or not quantity:
            continue
        if index:
            # Spot, option and futures prices are distinct. Preserve the source
            # spot P&L; revalue only the recorded contract, including partial T1.
            row.update(futures_ltp=mark, futures_last_price=mark,
                       last_price_at=q["quoted_at"], price_stale=False)
            row["net_pnl_inr"] = index_open_net_pnl(row)
            continue
        previous = row.get("futures_ltp") or row.get("futures_last_price") or row.get("last_price") or row.get("ltp")
        if previous is None:
            continue
        try:
            if not all(math.isfinite(float(value)) and float(value) > 0 for value in (mark, entry, quantity, previous)):
                continue
        except (ValueError, TypeError):
            continue
        delta = (float(mark) - float(previous)) * (-1 if short else 1) * float(quantity)
        row.update(last_price=mark, ltp=mark, last_price_at=q["quoted_at"], price_stale=False)
        if row.get("futures_instrument_key"):
            row.update(futures_ltp=mark, futures_last_price=mark)
        for field in ("trade_return_pct", "unrealized_return_pct"):
            if field in row:
                row[field] = round((float(mark) / float(entry) - 1) * (-100 if short else 100), 2)
        # Preserve the engine's costs, hedge and partial-fill accounting.
        fields = ("net_pnl", "net_pnl_inr", "pnl_inr", "unrealized_pnl", "futures_pnl_inr", "unhedged_pnl_inr")
        if scanner == "futuresMomentum":
            fields = ("futures_pnl_inr", "unhedged_pnl_inr")
        for field in fields:
            if row.get(field) is not None:
                try:
                    row[field] = round(float(row[field]) + delta, 2)
                except (ValueError, TypeError):
                    pass
    return result
