"""Database persistence for the futures dashboard's two strategies.

* F&O Monthly Momentum lives in ``fno_momentum_trades``: one row per stock per
  monthly review (Candidate -> Selected -> Open -> Closed, or Blocked).
  ``load_fno_state``/``save_fno_state`` keep the dict shape the lifecycle in
  ``futures_dashboard`` already works with, so its rules are unchanged.
* Index PnF lives in ``index_pnf_trades``: live trades copied from
  ``pnf_index_stints`` (read only) and kept in step on entry and exit.

Neither strategy writes to any pre-existing table.
"""
from __future__ import annotations

import hashlib
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Mapping

from sqlalchemy.exc import IntegrityError

from app.db import SessionLocal
from app.models import FnoMomentumPositionLeg, FnoMomentumTrade, IndexPnfTrade

POSITION_FIELDS = (
    "cash_entry_price", "cash_last_price", "futures_instrument_key", "futures_contract", "futures_expiry",
    "futures_entry_price", "futures_last_price", "lot_size", "lots", "hedge_type", "hedge_status",
    "hedge_instrument_key", "hedge_contract", "hedge_expiry", "hedge_strike", "hedge_lot_size",
    "hedge_entry_price", "hedge_last_price", "entry_at", "rolled_at", "roll_count", "exit_at", "exit_price",
    "exit_reason",
)
DATE_FIELDS = {"futures_expiry", "hedge_expiry", "entry_at", "rolled_at", "exit_at"}
CANDIDATE_FIELDS = {"symbol", "score", "cash_selection_reason", "weekly_close"}


def _plain(value: Any) -> Any:
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    return value


def _jsonable(value: Any) -> Any:
    if isinstance(value, (Decimal, date, datetime)):
        return _plain(value)
    if isinstance(value, Mapping):
        return {str(key): _jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(item) for item in value]
    return value


def _as_date(value: Any) -> date | None:
    if value in (None, ""):
        return None
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def _as_datetime(value: Any) -> datetime | None:
    if value in (None, ""):
        return None
    if isinstance(value, datetime):
        return value
    try:
        return datetime.fromisoformat(str(value))
    except ValueError:
        return None


def _row_dict(row: FnoMomentumTrade) -> dict[str, Any]:
    payload = {field: _plain(getattr(row, field)) for field in POSITION_FIELDS}
    details = row.details if isinstance(row.details, Mapping) else {}
    # Preserve explicitly stored exit-leg details for the dashboard's hedged
    # versus unhedged closed-trade views without adding another migration.
    detail_fields = {key: _plain(details.get(key)) for key in (
        "futures_exit_price", "future_exit_price", "exit_futures_price",
        "hedge_exit_price", "exit_hedge_price") if details.get(key) is not None}
    return {**{k: v for k, v in payload.items() if v is not None}, **detail_fields,
            "details": details, "cash_symbol": row.symbol, "status": row.status,
            "cash_selection_reason": row.selection_reason, "review_date": _plain(row.review_date),
            "position_id": details.get("position_id"), "id": row.id}


def _candidate_dict(row: FnoMomentumTrade) -> dict[str, Any]:
    details = dict(row.details or {})
    details.pop("_report_meta", None)
    return {**details, "symbol": row.symbol, "score": _plain(row.score),
            "weekly_close": _plain(row.cash_entry_price) if row.status == "Candidate" else (row.details or {}).get("weekly_close"),
            "cash_selection_reason": row.selection_reason}


def _position_key(position: Mapping[str, Any]) -> str:
    existing = str(position.get("position_id") or position.get("position_key") or "").strip()
    if existing:
        return existing[:80]
    stable = "|".join(str(position.get(key) or "") for key in (
        "cash_symbol", "symbol", "futures_contract", "entry_at", "futures_entry_price"
    ))
    return hashlib.sha256(stable.encode("utf-8")).hexdigest()


def _leg_dict(row: FnoMomentumPositionLeg) -> dict[str, Any]:
    payload = dict(row.details) if isinstance(row.details, Mapping) else {}
    payload.update({
        "position_id": row.position_key, "symbol": row.symbol, "cash_symbol": row.symbol,
        "status": row.status, "review_date": _plain(row.review_date), "entry_at": _plain(row.entry_at),
        "exit_at": _plain(row.exit_at), "futures_contract": row.futures_contract,
        "futures_expiry": _plain(row.futures_expiry), "futures_entry_price": _plain(row.futures_entry_price),
        "futures_last_price": _plain(row.futures_last_price), "futures_exit_price": _plain(row.futures_exit_price),
        "lot_size": row.lot_size, "lots": row.lots, "hedge_contract": row.hedge_contract,
        "hedge_expiry": _plain(row.hedge_expiry), "hedge_strike": _plain(row.hedge_strike),
        "hedge_entry_price": _plain(row.hedge_entry_price), "hedge_last_price": _plain(row.hedge_last_price),
        "hedge_exit_price": _plain(row.hedge_exit_price), "hedge_lot_size": row.hedge_lot_size,
        "exit_reason": row.exit_reason,
    })
    return {key: value for key, value in payload.items() if value is not None}


def load_fno_state() -> dict[str, Any]:
    """Latest review, open/closed positions and blocked entries as the lifecycle's state dict."""
    db = SessionLocal()
    try:
        rows = db.query(FnoMomentumTrade).order_by(FnoMomentumTrade.review_date, FnoMomentumTrade.rank.nullslast(), FnoMomentumTrade.symbol).all()
        legs = db.query(FnoMomentumPositionLeg).order_by(FnoMomentumPositionLeg.entry_at, FnoMomentumPositionLeg.position_key).all()
    finally:
        db.close()
    if not rows and not legs:
        return {}
    reports: dict[str, dict[str, Any]] = {}
    for row in rows:
        report = reports.setdefault(row.review_date.isoformat(), {"date": row.review_date.isoformat(), "stocks": [], "actions": []})
        meta = (row.details or {}).get("_report_meta") if isinstance(row.details, Mapping) else None
        if isinstance(meta, Mapping):
                report.update(meta)
        report["stocks"].append(_candidate_dict(row))
        if row.rank is not None:
            report["actions"].append({"action": "entry", "symbol": row.symbol, "rank": row.rank, "reason": row.selection_reason,
                                      "cash_entry_price": (row.details or {}).get("selected_cash_price")})
    for report in reports.values():
        report["actions"].sort(key=lambda action: action["rank"])
        report["selection_count"] = len(report["actions"])
    latest = reports[max(reports)] if reports else {
        "date": max((_plain(leg.review_date) for leg in legs if leg.review_date), default=None),
        "stocks": [], "actions": [], "selection_count": 0,
    }
    holdings = {row.symbol: _row_dict(row) for row in rows if row.status == "Open"}
    closed = [_row_dict(row) for row in rows if row.status == "Closed"]
    processed_expiries: set[str] = set()
    for leg in legs:
        item = _leg_dict(leg)
        if leg.status == "Open":
            holdings[leg.symbol] = item
        elif leg.status == "Closed":
            closed.append(item)
        expiry_key = str((leg.details or {}).get("rebalance_expiry") or "") if isinstance(leg.details, Mapping) else ""
        if expiry_key:
            processed_expiries.add(expiry_key)
    # A leg row is the source of truth for each symbol once that symbol has
    # entered the contract-level ledger; keep untouched legacy open rows too.
    ledger_symbols = {leg.symbol for leg in legs if leg.status == "Open"}
    for symbol in ledger_symbols:
        if symbol not in holdings:
            continue
        holdings[symbol] = next(_leg_dict(leg) for leg in reversed(legs) if leg.symbol == symbol and leg.status == "Open")
    deduped_closed: dict[str, dict[str, Any]] = {}
    for item in closed:
        key = str(item.get("position_id") or "")
        if not key:
            key = "|".join(str(item.get(name) or "") for name in (
                "cash_symbol", "symbol", "futures_contract", "entry_at", "exit_at"
            ))
        deduped_closed[key] = item
    closed = list(deduped_closed.values())
    latest_date = _as_date(latest["date"])
    blocked = [{"symbol": row.symbol, "reason": row.blocked_reason, "as_of": _plain(row.updated_at)}
               for row in rows if row.status == "Blocked" and row.review_date == latest_date]
    updated_rows = [row.updated_at for row in rows] + [row.updated_at for row in legs]
    return {"report": latest, "reports": reports,
            "portfolio": {"holdings": holdings, "closed_trades": closed, "history": [], "blocked_entries": blocked,
                          "processed_expiry_rebalances": sorted(processed_expiries)},
            "updated_at": _plain(max(updated_rows)) if updated_rows else None}


def save_fno_state(state: Mapping[str, Any]) -> None:
    """Write the lifecycle's state dict back as rows (idempotent upserts keyed by review date + symbol)."""
    report = state.get("report") if isinstance(state.get("report"), Mapping) else {}
    review_date = _as_date(report.get("date"))
    portfolio = state.get("portfolio") if isinstance(state.get("portfolio"), Mapping) else {}
    with SessionLocal.begin() as db:
        existing = {(row.review_date, row.symbol): row for row in db.query(FnoMomentumTrade).all()}
        existing_legs = {row.position_key: row for row in db.query(FnoMomentumPositionLeg).all()}

        def upsert(day: date, symbol: str) -> FnoMomentumTrade:
            row = existing.get((day, symbol))
            if row is None:
                row = FnoMomentumTrade(review_date=day, symbol=symbol, status="Candidate", roll_count=0)
                db.add(row)
                existing[(day, symbol)] = row
            return row

        # Retire the review row for each closed contract cycle before writing
        # the next active cycle for that symbol.  The separate leg ledger below
        # remains authoritative if both cycles share a review date.
        for trade in portfolio.get("closed_trades") or []:
            if not isinstance(trade, Mapping):
                continue
            symbol = str(trade.get("cash_symbol") or trade.get("symbol") or "").upper()
            closed_review_date = _as_date(trade.get("review_date"))
            if not symbol:
                continue
            matching = existing.get((closed_review_date, symbol)) if closed_review_date else None
            if matching is None:
                position_id = str(trade.get("position_id") or "")
                matching = next((row for row in existing.values() if row.symbol == symbol and row.status == "Open"
                                 and position_id and str((row.details or {}).get("position_id") or "") == position_id), None)
            if matching is not None and matching.status == "Open":
                matching.status = "Closed"
                matching.exit_at = _as_date(trade.get("exit_at"))
                matching.exit_price = trade.get("futures_exit_price") or trade.get("exit_price")
                matching.exit_reason = trade.get("exit_reason")
                matching.details = {**(matching.details or {}), "position_id": trade.get("position_id"),
                                    "futures_exit_price": trade.get("futures_exit_price"),
                                    "hedge_exit_price": trade.get("hedge_exit_price")}

        if review_date:
            for stock in report.get("stocks") or []:
                symbol = str(stock.get("symbol") or "").upper()
                if not symbol:
                    continue
                row = upsert(review_date, symbol)
                row.score = stock.get("score")
                row.selection_reason = stock.get("cash_selection_reason") or row.selection_reason
                if row.status == "Candidate":
                    row.cash_entry_price = stock.get("weekly_close")
                row.details = {k: v for k, v in stock.items() if k not in CANDIDATE_FIELDS} | {"weekly_close": stock.get("weekly_close")}
                meta = {key: report.get(key) for key in (
                    "initial_selection_pending", "selection_cycle", "roll_after_expiry"
                ) if key in report}
                if meta:
                    row.details = {**(row.details or {}), "_report_meta": meta}
            for action in report.get("actions") or []:
                symbol = str(action.get("symbol") or "").upper()
                if symbol and str(action.get("action") or "").lower() in {"entry", "buy", "new"}:
                    row = upsert(review_date, symbol)
                    row.rank = action.get("rank")
                    row.details = {**(row.details or {}), "selected_cash_price": action.get("cash_entry_price")}
                    if row.status == "Candidate":
                        row.status = "Selected"
        for symbol, holding in (portfolio.get("holdings") or {}).items():
            symbol = str(holding.get("cash_symbol") or symbol).upper()
            open_rows = [row for (day, sym), row in existing.items() if sym == symbol and row.status == "Open"]
            position_review_date = _as_date(holding.get("review_date"))
            row = open_rows[0] if open_rows else upsert(position_review_date or review_date or _as_date(holding.get("entry_at")) or date.today(), symbol)
            row.status = "Open"
            row.blocked_reason = None
            row.selection_reason = holding.get("cash_selection_reason") or row.selection_reason
            for field in POSITION_FIELDS:
                if field in holding:
                    value = holding[field]
                    setattr(row, field, _as_date(value) if field in DATE_FIELDS else value)
            row.details = {**(row.details or {}), "position_id": _position_key(holding),
                           "weekly_close": row.cash_entry_price}

        def write_leg(position: Mapping[str, Any], status: str) -> None:
            symbol = str(position.get("cash_symbol") or position.get("symbol") or "").upper()
            if not symbol:
                return
            position_key = _position_key(position)
            row = existing_legs.get(position_key)
            if row is None:
                row = FnoMomentumPositionLeg(position_key=position_key, symbol=symbol, status=status)
                db.add(row)
                existing_legs[position_key] = row
            row.symbol = symbol
            row.status = status
            row.review_date = _as_date(position.get("review_date"))
            row.entry_at = _as_date(position.get("entry_at") or position.get("entry_date"))
            row.exit_at = _as_date(position.get("exit_at"))
            row.futures_contract = position.get("futures_contract")
            row.futures_expiry = _as_date(position.get("futures_expiry"))
            row.futures_entry_price = position.get("futures_entry_price") or position.get("entry_price")
            row.futures_last_price = position.get("futures_last_price") or position.get("last_price")
            row.futures_exit_price = position.get("futures_exit_price") or position.get("future_exit_price")
            row.lot_size = position.get("lot_size")
            row.lots = position.get("lots") or 1
            row.hedge_contract = position.get("hedge_contract")
            row.hedge_expiry = _as_date(position.get("hedge_expiry"))
            row.hedge_strike = position.get("hedge_strike")
            row.hedge_entry_price = position.get("hedge_entry_price")
            row.hedge_last_price = position.get("hedge_last_price")
            row.hedge_exit_price = position.get("hedge_exit_price")
            row.hedge_lot_size = position.get("hedge_lot_size")
            row.exit_reason = position.get("exit_reason")
            row.details = _jsonable({**dict(position), "position_id": position_key, "status": status})

        for trade in portfolio.get("closed_trades") or []:
            if not isinstance(trade, Mapping):
                continue
            write_leg(trade, "Closed")
        for holding in (portfolio.get("holdings") or {}).values():
            if isinstance(holding, Mapping):
                write_leg(holding, "Open")
        if review_date:
            for item in portfolio.get("blocked_entries") or []:
                symbol = str(item.get("symbol") or "").upper()
                row = existing.get((review_date, symbol))
                if row is not None and row.status in {"Candidate", "Selected", "Blocked"}:
                    row.status = "Blocked"
                    row.blocked_reason = item.get("reason")


def sync_index_pnf_trades(stints: list[Mapping[str, Any]]) -> None:
    """Upsert live index stints (as returned by list_pnf_index_stints) into index_pnf_trades."""
    # One row per stint: a repeated id would be inserted twice in the same flush.
    stints = list({s["id"]: s for s in stints or [] if s.get("id") is not None}.values())
    if not stints:
        return
    try:
        _upsert_index_pnf_trades(stints)
    except IntegrityError:
        # Another refresh inserted the same new stint first; the retry sees it and updates it.
        _upsert_index_pnf_trades(stints)


def _upsert_index_pnf_trades(stints: list[Mapping[str, Any]]) -> None:
    with SessionLocal.begin() as db:
        existing = {row.stint_id: row for row in db.query(IndexPnfTrade).filter(
            IndexPnfTrade.stint_id.in_([s["id"] for s in stints])).all()}
        now = datetime.now().astimezone()
        for stint in stints:
            row = existing.get(stint["id"])
            if row is None:
                row = existing[stint["id"]] = IndexPnfTrade(stint_id=stint["id"])
                db.add(row)
            row.symbol = stint.get("symbol")
            row.source = stint.get("source")
            row.side = str(stint.get("side") or "").upper()
            row.status = "Open" if stint.get("active") else "Closed"
            row.lots = stint.get("lots")
            row.entry_at = _as_datetime(stint.get("joined_at"))
            row.entry_price = stint.get("entry_price")
            row.last_price = stint.get("ltp")
            row.stop_price = stint.get("stop_price")
            row.target_1 = stint.get("target_1")
            row.target_2 = stint.get("target_2")
            row.exit_at = _as_datetime(stint.get("exited_at"))
            row.exit_price = stint.get("exit_price")
            row.exit_reason = stint.get("exit_reason")
            row.pnl_points = stint.get("pnl_points")
            row.pnl_inr = stint.get("pnl_inr")
            row.lot_size = stint.get("lot_size")
            row.t1_hit_at = _as_datetime(stint.get("t1_hit_at"))
            row.t1_closed_lots = stint.get("t1_closed_lots")
            row.costs_inr = stint.get("costs_inr")
        _fill_index_futures(list(existing.values()), stints)
        for row in existing.values():
            if row in db.new or db.is_modified(row,include_collections=False):row.synced_at=now


def _minute_close_at(instrument_key: str, moment: datetime | None) -> float | None:
    """Completed 5-minute-bar approximation, never a later or hours-old candle."""
    from datetime import timedelta
    from zoneinfo import ZoneInfo
    from app.services.candle_cache import get_historical_candles_cached
    from app.services.chart_timeframes import candles_from_payload
    from app.services.upstox_client import UpstoxClient

    if moment is None or moment.tzinfo is None:
        return None
    moment=moment.astimezone(ZoneInfo('Asia/Kolkata'))
    day = moment.date().isoformat()
    # Ask for day..today and keep that day: a single past day on a cache that already holds
    # later data made the cache request a backwards range (Upstox 400 UDAPI1015).
    today = datetime.now(moment.tzinfo).date().isoformat()
    payload = get_historical_candles_cached(UpstoxClient(), instrument_key, "5minute", day, max(day, today))
    candles = [c for c in candles_from_payload(((payload or {}).get("data") or {}).get("candles") or [])
               if c["time"][:10] == day]
    # 5m-only rule: the completed 5-minute bar that closed at most 5 minutes before the moment.
    before = [c for c in candles if 0 <= (moment-datetime.fromisoformat(c["time"])-timedelta(minutes=5)).total_seconds() <= 300]
    pick = before[-1] if before else None
    return pick["close"] if pick else None


def futures_pnl_inr(row) -> float | None:
    """Closed-trade P&L on the future, mirroring the engine's spot P&L: T1 lots exit at the
    future's price when T1 hit, remaining lots at the final exit, times lot size, less costs."""
    entry, exit_price = row.futures_entry_price, row.futures_exit_price
    lots, lot_size = row.lots, row.futures_lot_size
    if entry is None or exit_price is None or not lots or not lot_size:
        return None
    direction = 1 if str(row.side).upper() == "LONG" else -1
    t1_lots = min(int(row.t1_closed_lots or 0), int(lots)) if row.t1_hit_at is not None else 0
    if t1_lots and row.futures_t1_exit_price is None:
        return None
    points = (t1_lots * (float(row.futures_t1_exit_price or 0) - float(entry))
              + (int(lots) - t1_lots) * (float(exit_price) - float(entry))) * direction
    return round(points * int(lot_size) - float(row.costs_inr or 0), 2)


def _fill_index_futures(rows: list[IndexPnfTrade], stints=None) -> None:
    """Copy only frozen live executions; never resolve or backfill on a display read.

    Legacy mirror fields remain intact for audit. A newly selected contract or
    a later quote/candle must not supply any historical execution price.
    """
    from .index_futures_accounting import audit, ledger, VERSION
    sources = {s['id']: s for s in stints or []}
    for row in rows:
        source = sources.get(row.stint_id) or {}
        manual=(source.get('exit_snapshot') or {}).get('futures_manual_exit')
        if manual:
            row.futures_exit_price=manual['new_exit_price']
            if manual.get('new_pnl_inr') is not None:row.futures_pnl_inr=manual['new_pnl_inr']
            continue
        book = ledger(source)
        if book.get('version') != VERSION:
            continue
        result = audit(source)
        if not result['entry_verified']:
            continue
        row.futures_instrument_key = result['instrument_key']
        row.futures_contract = result['contract']
        row.futures_expiry = _as_date(result['expiry'])
        row.futures_lot_size = result['lot_size']
        row.futures_entry_price = result['entry_price']
        if result['mark'] is not None:
            row.futures_last_price = result['mark']
        if result['t1_price'] is not None:
            row.futures_t1_exit_price = result['t1_price']
        if result['realized_verified']:
            row.futures_exit_price = result['exit_price']
            row.futures_pnl_inr = result['net_pnl_inr']
    # Refresh marks only for already recorded open contracts. Historical exits
    # and contract identities are never supplied from these current quotes.
    from .market_hours import now_ist
    today=now_ist().date()
    open_rows=[r for r in rows if r.status=='Open' and r.futures_instrument_key
               and _as_date(r.futures_expiry) and _as_date(r.futures_expiry)>=today]
    if not open_rows:return
    try:
        from .market_data_store import STORE
        from .index_option_accounting import number
        nodes=STORE.quote_nodes(sorted({r.futures_instrument_key for r in open_rows}),max_age=15)
        prices={str(v.get('instrument_token') or k):number(v.get('last_price')) for k,v in nodes.items() if isinstance(v,dict)}
        for row in open_rows:
            price=prices.get(row.futures_instrument_key)
            if price is not None and price>0:row.futures_last_price=price
    except Exception:
        pass  # The last stored open mark remains available.


def list_index_pnf_trades(limit: int = 500) -> list[dict[str, Any]]:
    db = SessionLocal()
    try:
        rows = db.query(IndexPnfTrade).order_by(IndexPnfTrade.entry_at.desc().nullslast()).limit(limit).all()
        return [{column.name: _plain(getattr(row, column.name)) for column in IndexPnfTrade.__table__.columns} for row in rows]
    finally:
        db.close()
