"""Persist and advance NIFTY/BANKNIFTY PnF strategy trade lifecycles."""
from __future__ import annotations

from app.services.paper_execution import paper_cycle
import logging
import math
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any, Mapping, Optional
from zoneinfo import ZoneInfo

from sqlalchemy.exc import OperationalError, ProgrammingError
from sqlalchemy import text

from app.db import SessionLocal
from app.models import PnfIndexStint, PnfIndexStructuralStint
from app.services.pnf_index_scanner import (
    collect_pnf_index_rows,
    normalize_pnf_index_settings,
)

logger = logging.getLogger(__name__)

PNF_INDEX_SOURCE = "pnf_trigger"
PNF_INDEX_STRUCTURAL_SOURCE = "pnf_structural_no_target"
PNF_INDEX_DIVERGENCE_SOURCE = "divergence_overlay"
STOP_EXIT_REASONS = frozenset({"stop", "breakeven_stop"})

# How far in-the-money the shadow option is chosen, in index points. A SHORT
# signal shadows buying a PE with strike this far ABOVE spot; a LONG signal
# shadows buying a CE with strike this far BELOW spot. This is a live-quote
# shadow captured at the same real moments as the index-level entry/exit --
# not a historical options replay (intraday option chain history isn't
# available here), so it only works for stints opened/closed while this is
# live. The option leg is tracked as a single all-or-nothing position sized
# at the same lot count as the index leg, entered at the stint's open and
# exited at the stint's FINAL close -- it does not separately replicate the
# index leg's own T1-partial-then-trail mechanics for a second time. The
# contract is always the MONTHLY expiry for both NIFTY and BANKNIFTY (see
# _resolve_itm_option), never the weekly chain.
ITM_OPTION_POINTS = 200.0

# Flat brokerage per closed trade (whole position, regardless of lots).
INDEX_FUTURES_COST_PER_TRADE_INR = 1500.0
INDEX_OPTION_COST_PER_TRADE_INR = 400.0
_UNSET = object()


def _safe_float(value: Any) -> Optional[float]:
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    if parsed != parsed or parsed <= 0:
        return None
    return parsed


def _cached_spot_price(key,now):
    """Trigger observation only; idle watchdogs must never poll broker quotes."""
    try:
        from .market_data_store import STORE
        from .monthly_options_data import quote_node
        from .paper_execution import observation,fresh,in_session
        node=STORE.quote_nodes([key],max_age=15).get(key,{})
        q=observation({**quote_node(node),'instrument_key':key},now,key=key)
        return _safe_float(q.get('ltp')) if in_session(now) and fresh(q,now,key=key) else None
    except Exception:return None


def stint_model(source: str | None):
    """v2 structural trades live in their own table; every other source in pnf_index_stints."""
    return PnfIndexStructuralStint if source == PNF_INDEX_STRUCTURAL_SOURCE else PnfIndexStint


def _aware_utc(value: datetime | None = None) -> datetime:
    resolved = value or datetime.now(timezone.utc)
    if resolved.tzinfo is None:
        return resolved.replace(tzinfo=timezone.utc)
    return resolved.astimezone(timezone.utc)


def _is_missing_table(exc: Exception) -> bool:
    message = str(getattr(exc, "orig", exc)).lower()
    return any(
        table in message
        for table in (
            "pnf_index_stints",
            "pnf_index_structural_stints",
        )
    ) and (
        "does not exist" in message
        or "undefinedtable" in message
        or "undefinedcolumn" in message
        or "no such table" in message
        or "no such column" in message
    )


def _structural_table_available(db) -> bool:
    """Return whether the v2 ledger table is usable in this database.

    Index v2 was introduced after the original PnF ledger.  A collector must
    keep the v1 book running while an older database is being upgraded, rather
    than failing the complete post-processing cycle because the new table is
    not present yet.  In that fallback mode structural rows are stored in the
    original table with their explicit source value and remain recoverable.
    """
    try:
        db.query(PnfIndexStructuralStint.id).limit(1).all()
        return True
    except (OperationalError, ProgrammingError) as exc:
        if not _is_missing_table(exc):
            raise
        db.rollback()
        logger.warning(
            "Index PnF v2 ledger table is not available; using the legacy ledger "
            "until Alembic migration cc338dc42efa is applied"
        )
        return False


def _json_safe(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in value]
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, Decimal):
        return float(value)
    return value


def _stint_payload(stint: PnfIndexStint, *, current_ltp: Any = None) -> dict[str, Any]:
    snapshot = stint.entry_snapshot if isinstance(stint.entry_snapshot, dict) else {}
    return {
        "id": stint.id,
        "symbol": stint.symbol_name,
        "origin": stint.origin or "live",
        "backtest_run_key": stint.backtest_run_key,
        "source": stint.source,
        "side": stint.side,
        "signal_key": stint.signal_key,
        "timeframe": snapshot.get("timeframe"),
        "is_provisional": bool(snapshot.get("is_provisional")),
        "entry_price": float(stint.entry_price),
        "lots": int(stint.lots),
        "lot_size": int(stint.lot_size),
        "quantity": int(stint.lots) * int(stint.lot_size),
        "remaining_lots": int(stint.remaining_lots),
        "stop_price": float(stint.stop_price) if stint.stop_price is not None else None,
        "target_1": float(stint.target_1) if stint.target_1 is not None else None,
        "target_2": float(stint.target_2) if stint.target_2 is not None else None,
        "exit_profile": snapshot.get("exit_profile") or ("structural_no_target" if stint.source == PNF_INDEX_STRUCTURAL_SOURCE else "current"),
        "t1_hit_at": stint.t1_hit_at.isoformat() if stint.t1_hit_at else None,
        "t1_exit_price": float(stint.t1_exit_price) if stint.t1_exit_price is not None else None,
        "t1_closed_lots": int(stint.t1_closed_lots or 0),
        "joined_at": stint.joined_at.isoformat(),
        "last_seen_at": stint.last_seen_at.isoformat(),
        "active": bool(stint.active),
        "exit_price": float(stint.exit_price) if stint.exit_price is not None else None,
        "exited_at": stint.exited_at.isoformat() if stint.exited_at else None,
        "exit_reason": stint.exit_reason,
        "pnl_points": float(stint.pnl_points) if stint.pnl_points is not None else None,
        "pnl_inr": float(stint.pnl_inr) if stint.pnl_inr is not None else None,
        "costs_inr": float(stint.costs_inr) if stint.costs_inr is not None else None,
        "ml_win_probability": (
            float(stint.ml_win_probability)
            if stint.ml_win_probability is not None
            else None
        ),
        "ml_probability_basis": stint.ml_probability_basis,
        "ltp": _safe_float(current_ltp),
        "entry_snapshot": snapshot,
        "exit_monitor": (stint.exit_snapshot or {}).get('exit_monitor') or snapshot.get('exit_monitor') or {},
        "pending_exit": (snapshot.get('pending_paper_exit') or {}).get('reason') if stint.active else None,
        "exit_snapshot": stint.exit_snapshot if isinstance(stint.exit_snapshot,dict) else {},
        "feature_snapshot": (
            stint.feature_snapshot if isinstance(stint.feature_snapshot, dict) else {}
        ),
        "option_type": stint.option_type,
        "option_strike": float(stint.option_strike) if stint.option_strike is not None else None,
        "option_expiry": stint.option_expiry,
        "option_instrument_key": stint.option_instrument_key,
        "option_lot_size": int(stint.option_lot_size) if stint.option_lot_size is not None else None,
        "option_entry_price": float(stint.option_entry_price) if stint.option_entry_price is not None else None,
        "option_entry_at": stint.option_entry_at.isoformat() if stint.option_entry_at else None,
        "option_exit_price": float(stint.option_exit_price) if stint.option_exit_price is not None else None,
        "option_exit_at": stint.option_exit_at.isoformat() if stint.option_exit_at else None,
        "option_pnl_points": float(stint.option_pnl_points) if stint.option_pnl_points is not None else None,
        "option_pnl_inr": float(stint.option_pnl_inr) if stint.option_pnl_inr is not None else None,
        "option_status": stint.option_status,
    }


def _candidate_rows(chain_results: list[dict[str, Any]]) -> list[dict[str, Any]]:
    candidates: list[dict[str, Any]] = []
    for row in collect_pnf_index_rows(chain_results):
        if row.get("status") != "ok" or not row.get("qualified") or not row.get("side"):
            continue
        settings = normalize_pnf_index_settings(row.get("settings"))
        identity = (
            row.get("pnf_column_id")
            if settings.one_entry_per_column
            else row.get("analyzed_at")
        )
        if not identity:
            continue
        candidate = dict(row)
        candidate["source"] = PNF_INDEX_SOURCE
        candidate["exit_profile"] = "current"
        candidate["signal_key"] = (
            f"{row.get('settings_fingerprint') or 'default'}:{identity}"
        )[:180]
        candidates.append(candidate)

        structural = dict(row)
        structural["source"] = PNF_INDEX_STRUCTURAL_SOURCE
        structural["exit_profile"] = "structural_no_target"
        structural["target_1"] = None
        structural["target_2"] = None
        structural["target_source"] = "none"
        structural["signal_key"] = (
            f"structural:{row.get('settings_fingerprint') or 'default'}:{identity}"
        )[:180]
        candidates.append(structural)

    return candidates


def _target_reached(side: str, price: float, target: Optional[float]) -> bool:
    if target is None:
        return False
    return price >= target if side == "long" else price <= target


def pnf_structure_exit(side, current):
    """Raw entry-chart structure closes a leg independently of entry gates."""
    if current.get('status') != 'ok':return None
    if side == 'long':
        return 'opposite_signal' if current.get('dbs_break') else 'high_pole' if current.get('high_pole') else None
    if side == 'short':
        return 'opposite_signal' if current.get('dtb_break') else 'low_pole' if current.get('low_pole') else None
    return None


def _stop_reached(
    side: str,
    price: float,
    stop: Optional[float],
) -> bool:
    if stop is None:
        return False
    return price <= stop if side == "long" else price >= stop


def advance_pnf_index_stint(
    stint: PnfIndexStint,
    *,
    ltp: Any,
    now: datetime,
    eod_flatten_time: str,
) -> Optional[str]:
    """Advance targets/stops in-place and return a final exit reason, if any."""
    price = _safe_float(ltp)
    if price is None:
        return None

    side = str(stint.side)
    entry = float((stint.entry_snapshot or {}).get('strategy_entry_price') or stint.entry_price)
    # PnF trades exit on DBS/High Pole for longs or DTB/Low Pole for shorts (and v1 targets); the
    # recorded stop is informational and no longer closes the trade.
    if str(stint.source or "") not in {PNF_INDEX_SOURCE, PNF_INDEX_STRUCTURAL_SOURCE}:
        stop = entry if stint.t1_hit_at is not None else _safe_float(stint.stop_price)
        if _stop_reached(side, price, stop):
            return "breakeven_stop" if stint.t1_hit_at is not None else "stop"

    if str(stint.source or "") == PNF_INDEX_STRUCTURAL_SOURCE:
        return None

    target_2 = _safe_float(stint.target_2)
    if stint.t1_hit_at is not None and _target_reached(side, price, target_2):
        return "target_2"

    target_1 = _safe_float(stint.target_1)
    if stint.t1_hit_at is None and _target_reached(side, price, target_1):
        closed_lots = max(1, int(stint.lots) // 2)
        stint.t1_hit_at = now
        stint.t1_exit_price = price
        stint.t1_closed_lots = closed_lots
        stint.remaining_lots = max(0, int(stint.lots) - closed_lots)
        if stint.remaining_lots == 0 or target_2 is None:
            return "target_1"

    return None


IST = ZoneInfo("Asia/Kolkata")
CATCH_UP_GAP = timedelta(minutes=3)


def session_rows_as_5minute(payload: dict[str, Any] | None) -> dict[str, Any]:
    """Roll the streamed 1-minute session rows into full 09:15-anchored 5-minute rows.

    Strategies now evaluate 5-minute candles; a bucket is emitted only when all five
    source minutes are present, so a forming bar never mixes into 5-minute history.
    """
    buckets: dict[datetime, list[list[Any]]] = {}
    for row in ((payload or {}).get("data") or {}).get("candles") or []:
        try:
            stamp = datetime.fromisoformat(str(row[0]))
        except (TypeError, ValueError, IndexError):
            continue
        minute = stamp.hour * 60 + stamp.minute
        if not 555 <= minute < 930:
            continue
        start = stamp.replace(second=0, microsecond=0) - timedelta(minutes=(minute - 555) % 5)
        buckets.setdefault(start, []).append(row)
    out = []
    for start in sorted(buckets):
        rows = sorted(buckets[start], key=lambda r: str(r[0]))
        if len({str(r[0]) for r in rows}) != 5:
            continue
        volume = sum(float(r[5] or 0) for r in rows if len(r) > 5)
        out.append([start.isoformat(), rows[0][1], max(r[2] for r in rows), min(r[3] for r in rows), rows[-1][4], volume,
                    rows[-1][6] if len(rows[-1]) > 6 else 0])
    return {"data": {"candles": out}}


def _index_minute_bars(symbol: str, since: datetime, until: datetime, *, local_only=False) -> list[dict[str, Any]]:
    """Completed 5-minute index candles after ``since`` and up to ``until`` (best effort, cached).

    Was 1-minute; stops/targets are now replayed on 5-minute high/low (later fills accepted).
    """
    try:
        from app.services.candle_cache import get_historical_candles_cached,get_cached_candle_payload,get_cached_session_candle_payload
        from app.services.chart_timeframes import candles_from_payload
        from app.services.fetcher import SYMBOL_TO_INSTRUMENT_KEY
        from app.services.upstox_client import UpstoxClient

        key = SYMBOL_TO_INSTRUMENT_KEY.get(symbol)
        if not key:
            return []
        start, end = since.astimezone(IST).date(), until.astimezone(IST).date()
        if local_only:
            stored=get_cached_candle_payload(key,'5minute') or {}
            session=session_rows_as_5minute(get_cached_session_candle_payload(key,session_date=end,interval='1minute'))
            bars=candles_from_payload(((stored.get('data') or {}).get('candles') or [])+((session.get('data') or {}).get('candles') or []))
        else:
            payload = get_historical_candles_cached(UpstoxClient(), key, "5minute", start.isoformat(), end.isoformat())
            bars = candles_from_payload(((payload or {}).get("data") or {}).get("candles") or [])
    except Exception:
        logger.warning("Missed-bar replay unavailable for %s", symbol, exc_info=True)
        return []
    out = []
    for bar in bars:
        stamp = datetime.fromisoformat(bar["time"])
        if since <= stamp and stamp + timedelta(minutes=5) <= until:  # 5-minute bar fully after the last check
            out.append({**bar, "ts": stamp})
    return out


def replay_missed_bars(stint: PnfIndexStint, bars: list[dict[str, Any]]) -> Optional[tuple[str, float, datetime]]:
    """Apply stops/targets bar by bar for the time the collector did not watch this trade.

    Mirrors advance_pnf_index_stint on each bar's range. A level crossed inside a bar fills at
    the level; a bar that opens beyond it (gap) fills at that bar's open. Structural (v2)
    trades have no targets, so only their stops apply. Returns (reason, price, time) on exit.
    """
    side = str(stint.side)
    long = side == "long"
    structural = str(stint.source or "") == PNF_INDEX_STRUCTURAL_SOURCE
    pnf_leg = str(stint.source or "") in {PNF_INDEX_SOURCE, PNF_INDEX_STRUCTURAL_SOURCE}
    lower=max(_aware_utc(stint.joined_at),_aware_utc(stint.last_seen_at))
    for bar in sorted(bars,key=lambda b:b['ts']):
        if _aware_utc(bar['ts'])<lower:continue
        open_, high, low, when = float(bar["open"]), float(bar["high"]), float(bar["low"]), bar["ts"]+timedelta(minutes=5)  # fill stamped at the 5-minute bar close
        entry = float((getattr(stint, 'entry_snapshot', None) or {}).get('strategy_entry_price') or stint.entry_price)
        stop = entry if stint.t1_hit_at is not None else _safe_float(stint.stop_price)
        if pnf_leg: stop = None  # PnF legs exit on raw DBS/DTB or High/Low Pole patterns
        if stop is not None and (low <= stop if long else high >= stop):
            fill = min(open_, stop) if long else max(open_, stop)
            return ("breakeven_stop" if stint.t1_hit_at is not None else "stop"), fill, when
        if structural:
            continue
        target_1, target_2 = _safe_float(stint.target_1), _safe_float(stint.target_2)
        if stint.t1_hit_at is None and target_1 is not None and (high >= target_1 if long else low <= target_1):
            fill = max(open_, target_1) if long else min(open_, target_1)
            closed_lots = max(1, int(stint.lots) // 2)
            stint.t1_hit_at, stint.t1_exit_price, stint.t1_closed_lots = when, fill, closed_lots
            stint.remaining_lots = max(0, int(stint.lots) - closed_lots)
            if stint.remaining_lots == 0 or target_2 is None:
                return "target_1", fill, when
            continue  # the same bar's later move cannot be ordered; check T2 from the next bar
        if stint.t1_hit_at is not None and target_2 is not None and (high >= target_2 if long else low <= target_2):
            return "target_2", (max(open_, target_2) if long else min(open_, target_2)), when
    return None


def _resolve_itm_option(symbol: str, side: str, spot_price: float) -> Optional[dict[str, Any]]:
    """Live option-chain lookup for the ~ITM_OPTION_POINTS-ITM contract on
    this signal's side. Returns None (never raises) if the chain, a usable
    strike, or Upstox auth isn't available -- callers treat that as
    "unavailable" and move on; the index-level entry is never blocked by this.

    Always resolves the MONTHLY expiry for both NIFTY and BANKNIFTY (never
    the weekly chain), per request -- this intentionally does not reuse
    get_expiry_candidates()/DEFAULT_OPTION_CHAIN_EXPIRY, since those default
    NIFTY to "current_week" first. "next_month" is only a fallback for when
    the current month's chain briefly has no rows (e.g. right at rollover).
    """
    MONTHLY_EXPIRY_CANDIDATES = ("current_month", "next_month")
    try:
        from app.services.fetcher import SYMBOL_TO_INSTRUMENT_KEY, _extract_option_chain_rows, _normalize_chain_entry
        from app.services.upstox_client import UpstoxClient

        price = _safe_float(spot_price)
        instrument_key = SYMBOL_TO_INSTRUMENT_KEY.get(str(symbol).upper())
        if price is None or not instrument_key:
            return None
        option_type = "PE" if side == "short" else "CE"
        target_strike = price + ITM_OPTION_POINTS if side == "short" else price - ITM_OPTION_POINTS
        client = UpstoxClient()
        if not client.is_authenticated():
            return None
        key_field = "put_instrument_key" if option_type == "PE" else "call_instrument_key"
        ltp_field = "put_ltp" if option_type == "PE" else "call_ltp"
        for expiry in MONTHLY_EXPIRY_CANDIDATES:
            try:
                payload = client.get_option_chain(instrument_key, expiry_date=expiry)
                raw_rows = _extract_option_chain_rows(payload)
                if not raw_rows:
                    continue
                rows = [
                    row for row in (_normalize_chain_entry(raw) for raw in raw_rows)
                    if row.get("strike_price") is not None
                ]
                if not rows:
                    continue
                chosen = min(rows, key=lambda row: abs(row["strike_price"] - target_strike))
                option_key = chosen.get(key_field)
                ltp = _safe_float(chosen.get(ltp_field))
                if not option_key or ltp is None or ltp <= 0:
                    continue
                return {
                    "option_type": option_type,
                    "option_strike": chosen["strike_price"],
                    "option_expiry": chosen.get("expiry") or expiry,
                    "option_instrument_key": option_key,
                    "option_entry_price": ltp,
                }
            except Exception:
                continue
        return None
    except Exception:
        logger.debug("ITM option shadow resolution failed for %s", symbol, exc_info=True)
        return None


def _capture_option_quote(instrument_key: str) -> Optional[float]:
    """Live LTP for an already-resolved option instrument key. Never raises."""
    try:
        from app.services.upstox_client import UpstoxClient

        client = UpstoxClient()
        if not client.is_authenticated():
            return None
        payload = client.get_market_quotes([instrument_key])
        for node in (payload.get("data") or {}).values():
            if not isinstance(node, dict):
                continue
            price = _safe_float(node.get("last_price"))
            if price is not None and price > 0:
                return price
        return None
    except Exception:
        logger.debug("Option quote capture failed for %s", instrument_key, exc_info=True)
        return None


def _option_exit_quote(instrument_key: str, *, quantity=1, now=None) -> tuple[Optional[float], Optional[str]]:
    """Only a fresh executable bid for this exact contract can price an exit."""
    from .index_option_accounting import live_quote
    proof=live_quote(instrument_key,'sell',quantity,now=now)
    return (proof['price'],'fresh exact-contract bid') if proof else (None,None)


def _option_entry_shadow(symbol, side, spot, lots, now):
    """Best-effort comparison leg; an unavailable quote never blocks the index book."""
    from .index_option_accounting import live_quote
    try:
        selected = _resolve_itm_option(symbol, side, spot)
        if not selected:
            return {}
        from .instrument_master import get_master_rows
        from .futures_dashboard import _as_date
        key = selected['option_instrument_key']
        metadata = next((r for r in get_master_rows() if r.get('instrument_key') == key), None)
        if not metadata:
            return {}
        lot = int(metadata.get('lot_size') or 0)
        expiry = _as_date(metadata.get('expiry'))
        if lot <= 0 or not expiry or expiry < now.astimezone(IST).date():
            return {}
        proof = live_quote(key, 'buy', lot * lots, now=now)
        if not proof:
            return {}
        return {**selected, 'option_entry_price': proof['price'],
                'option_entry_at': proof['observed_at'], 'option_lot_size': lot,
                'option_expiry': expiry.isoformat(), 'proof': proof}
    except Exception:
        logger.debug('Option comparison entry unavailable for %s', symbol, exc_info=True)
        return {}


def _entry_session_issue(candidate, now, settings):
    from .pnf_index_scanner import _is_session_open
    from .market_hours import saved_exchange_holidays
    from .index_option_accounting import stamp
    local = now.astimezone(IST)
    if (not _is_session_open(local, settings) or local.weekday() >= 5
            or local.date().isoformat() in saved_exchange_holidays()):
        return 'outside_entry_session'
    analyzed = stamp(candidate.get('analyzed_at'))
    if not analyzed:
        return 'missing_signal_timestamp'
    if analyzed.astimezone(IST).date() != local.date():
        return 'stale_signal_session'
    if analyzed > now + timedelta(seconds=2):
        return 'future_signal_timestamp'
    return None


def _close_stint(
    stint: PnfIndexStint,
    *,
    price: float,
    now: datetime,
    reason: str,
    snapshot: Mapping[str, Any],
    cost_per_lot_inr: float,
    historical: bool = False,
    futures_proof: Mapping[str, Any] | None = None,
    option_proof: Any = _UNSET,
) -> bool:
    if _aware_utc(now)<_aware_utc(stint.joined_at):return False
    entry = float(stint.entry_price)
    multiplier = 1.0 if stint.side == "long" else -1.0
    t1_lots = int(stint.t1_closed_lots or 0)
    exit_lots = max(0, int(stint.lots) - t1_lots)
    gross_lot_points = 0.0
    if t1_lots and stint.t1_exit_price is not None:
        gross_lot_points += (
            (float(stint.t1_exit_price) - entry) * multiplier * t1_lots
        )
    gross_lot_points += (price - entry) * multiplier * exit_lots
    costs = INDEX_FUTURES_COST_PER_TRADE_INR
    stint.active = False
    stint.remaining_lots = 0
    stint.exit_price = price
    stint.exited_at = now
    stint.exit_reason = reason
    stint.last_seen_at = now
    stint.exit_snapshot = _json_safe(snapshot)
    stint.pnl_points = gross_lot_points / max(int(stint.lots), 1)
    stint.costs_inr = costs
    stint.pnl_inr = gross_lot_points * int(stint.lot_size) - costs

    from .index_futures_accounting import capture_exit
    capture_exit(stint, now, historical=historical, proof=futures_proof)
    pending=(stint.entry_snapshot or {}).get('pending_paper_exit') or {}
    trigger=_aware_utc(datetime.fromisoformat(pending['signal_at'])) if pending.get('signal_at') else now
    stint.exit_snapshot={**stint.exit_snapshot,'exit_monitor':{
        **(stint.entry_snapshot or {}).get('exit_monitor',{}),'state':'closed',
        'triggered_at':trigger.isoformat(),'filled_at':now.isoformat(),
        'delay_seconds':max(0,(_aware_utc(now)-trigger).total_seconds()),'reason':reason}}

    if stint.option_instrument_key and stint.option_entry_price is not None:
        from .index_option_accounting import live_quote,audit,VERSION
        option_lot_size=int(stint.option_lot_size or 0)
        entry_verified=audit(_stint_payload(stint))['entry_verified']
        proof=None
        if not historical and entry_verified:
            proof=live_quote(stint.option_instrument_key,'sell',option_lot_size*int(stint.lots),now=now) if option_proof is _UNSET else option_proof
        if proof:
            entry_proof=(stint.entry_snapshot or {}).get('option_quote_entry')
            option_entry=float(stint.option_entry_price)
            option_costs=(stint.entry_snapshot or {}).get('option_round_trip_cost_inr')
            if entry_proof and entry_proof.get('version')==VERSION and option_costs is not None:
                stint.option_exit_price=proof['price'];stint.option_exit_at=_aware_utc(datetime.fromisoformat(proof['observed_at']))
                stint.option_pnl_points=proof['price']-option_entry
                stint.option_pnl_inr=stint.option_pnl_points*option_lot_size*int(stint.lots)-float(option_costs)
                stint.option_status='closed'
                stint.exit_snapshot={**(stint.exit_snapshot or {}),'option_quote_exit':proof,'option_exit_basis':'fresh exact-contract bid'}
            else:stint.option_status='needs_review'
        else:
            stint.option_status='exit_unpriced'
            stint.exit_snapshot={**(stint.exit_snapshot or {}),'option_exit_issue':'Historical stop discovered during catch-up: no contemporaneous option fill recorded.' if historical else 'Fresh timestamped option bid/depth unavailable at the exit; no fill fabricated.'}
    return True


def _slot_is_occupied(
    active: list[PnfIndexStint],
    candidate: Mapping[str, Any],
    *,
    separate_profiles: bool = True,
) -> bool:
    symbol = str(candidate.get("symbol") or "").upper()
    source = str(candidate.get("source") or "")
    for stint in active:
        if not stint.active or stint.symbol_name != symbol:
            continue
        # v1 and v2 are separate paper/research profiles.  They must not block
        # one another: an active v1 trade is not an open v2 trade.  The legacy
        # fallback keeps the old cross-source lock because both profiles share
        # one physical table until the structural migration is applied.
        if (
            not separate_profiles
            and source == PNF_INDEX_STRUCTURAL_SOURCE
            and stint.source == PNF_INDEX_SOURCE
        ):
            return True
        if stint.source != source:
            continue
        if source == PNF_INDEX_SOURCE:
            return True
        entry_snapshot = stint.entry_snapshot if isinstance(stint.entry_snapshot, dict) else {}
        if entry_snapshot.get("timeframe") == candidate.get("timeframe"):
            return True
    return False


def _send_lifecycle_alerts(
    opened: list[dict[str, Any]],
    closed: list[dict[str, Any]],
) -> None:
    try:
        from app.services.telegram import (
            send_pnf_index_alert,
            send_pnf_index_exit_alert,
        )

        for row in opened:
            send_pnf_index_alert(
                row=row,
                stable_key=f"pnf_index_stint:entry:{row.get('id')}:{row.get('signal_key')}",
            )
        for row in closed:
            send_pnf_index_exit_alert(
                row=row,
                stable_key=f"pnf_index_stint:exit:{row.get('id')}:{row.get('exit_reason')}",
            )
    except Exception:
        logger.exception("Index PnF lifecycle Telegram dispatch failed")


@paper_cycle('futuresIndexPnf')
def sync_pnf_index_stints(
    chain_results: list[dict[str, Any]],
    *,
    now: datetime | None = None,
    send_alerts: bool = True,
    exits_only: bool = False,
) -> dict[str, Any]:
    """Advance active stints, enforce entry locks/cooldown, and persist new entries."""
    now_utc = _aware_utc(now)
    index_rows = {
        str(row.get("symbol") or "").upper(): row
        for row in collect_pnf_index_rows(chain_results)
    }
    candidates = [] if exits_only else _candidate_rows(chain_results)
    opened: list[dict[str, Any]] = []
    closed: list[dict[str, Any]] = []
    blocked: list[dict[str, Any]] = []
    db = SessionLocal()
    try:
        # API exit monitor and collector may overlap. Serialize the complete
        # decision/fill transaction across processes; a busy cycle retries.
        if db.bind.dialect.name=='postgresql' and not db.scalar(text("SELECT pg_try_advisory_xact_lock(hashtext('index-pnf-lifecycle'))")):
            return {'status':'busy','opened':[],'closed':[],'active':[],'blocked':[]}
        structural_available = _structural_table_available(db)
        active_rows = [
            *db.query(PnfIndexStint).filter(PnfIndexStint.active.is_(True),PnfIndexStint.origin=='live').all(),
        ]
        if structural_available:
            active_rows.extend(
                db.query(PnfIndexStructuralStint)
                .filter(PnfIndexStructuralStint.active.is_(True),PnfIndexStructuralStint.origin=='live')
                .all()
            )
        active = sorted(
            active_rows,
            key=lambda stint: stint.joined_at,
        )
        from .index_futures_rollover import register_contracts, review_issue, contract_state, rollover_stint
        try:register_contracts(active, now_utc)
        except (OSError, OperationalError):
            logger.warning('Index held-contract stream registration unavailable')

        # A new PnF signal reverses the previous PnF leg. Divergence legs stay
        # independent and are closed only by their own SL/targets.
        pnf_sides = {
            str(candidate.get("symbol")): str(candidate.get("side"))
            for candidate in candidates
            if candidate.get("source") in {PNF_INDEX_SOURCE, PNF_INDEX_STRUCTURAL_SOURCE}
        }
        for stint in tuple(active):
            if _aware_utc(stint.joined_at)>now_utc:
                blocked.append({'id':stint.id,'symbol':stint.symbol_name,'blocked_reason':'future_dated_ledger_entry'});continue
            current = index_rows.get(stint.symbol_name) or {}
            pending=(stint.entry_snapshot or {}).get('pending_paper_exit')
            def monitoring(state,issue=None):
                value={'state':state,'checked_at':now_utc.isoformat(),
                       'source_at':current.get('analyzed_at'),'reason':(pending or {}).get('reason'),
                       'triggered_at':(pending or {}).get('signal_at'),'issue':issue}
                stint.entry_snapshot={**(stint.entry_snapshot or {}),'exit_monitor':value}
            settings = normalize_pnf_index_settings(current.get("settings"))
            from .paper_execution import set_book,live_quote
            from .fetcher import SYMBOL_TO_INSTRUMENT_KEY
            set_book('index003' if stint.source==PNF_INDEX_SOURCE else 'futuresIndexPnf')
            future_book=(stint.entry_snapshot or {}).get('futures_execution') or {}
            issue=review_issue(stint,now_utc)
            if issue:
                monitoring('accounting_review',issue)
                continue  # Expired/invalid evidence cannot be repaired with a later live quote.
            rollover_due=bool(future_book.get('entry') and contract_state(future_book,now_utc)=='due')
            last_seen = _aware_utc(stint.last_seen_at) if stint.last_seen_at else None
            if not pending and last_seen and now_utc-last_seen>CATCH_UP_GAP:
                # Replay discovers the trigger only. It never writes a past fill
                # or mutates partial-exit quantities on the live ORM record.
                from types import SimpleNamespace
                sample=SimpleNamespace(**{k:getattr(stint,k) for k in ('side','source','joined_at','last_seen_at','entry_price','entry_snapshot','stop_price','target_1','target_2','t1_hit_at','t1_exit_price','t1_closed_lots','remaining_lots','lots')})
                bars=_index_minute_bars(stint.symbol_name,last_seen,now_utc,local_only=True) if exits_only else _index_minute_bars(stint.symbol_name,last_seen,now_utc)
                missed=replay_missed_bars(sample,bars)
                if missed:
                    pending={'reason':missed[0],'signal_at':_aware_utc(missed[2]).isoformat()}
                    stint.entry_snapshot={**(stint.entry_snapshot or {}),'pending_paper_exit':pending}
            # Retain an observed structure exit while an exact executable quote
            # is unavailable; a later poll must not lose the one-off break.
            structural_reason = pnf_structure_exit(stint.side, current) if stint.source in {PNF_INDEX_SOURCE, PNF_INDEX_STRUCTURAL_SOURCE} else None
            if not pending and structural_reason:
                pending={'reason':structural_reason,'signal_at':now_utc.isoformat()}
                stint.entry_snapshot={**(stint.entry_snapshot or {}),'pending_paper_exit':pending}
            index_key=SYMBOL_TO_INSTRUMENT_KEY.get(stint.symbol_name)
            if exits_only and not pending and not rollover_due:
                # Structural exits need no executable quote until a pattern is
                # observed. v1 targets may use a shared live spot observation
                # to wake execution; ordinary marks stay with existing workers.
                spot=_cached_spot_price(index_key,now_utc) if stint.source!=PNF_INDEX_STRUCTURAL_SOURCE and index_key else None
                target=stint.target_1 if stint.t1_hit_at is None else stint.target_2
                target_due=spot is not None and _target_reached(stint.side,spot,_safe_float(target))
                if not target_due:
                    monitoring('monitoring' if current.get('status')=='ok' else 'source_unavailable',None if current.get('status')=='ok' else 'Completed PnF source candles unavailable')
                    if current.get('status')=='ok':stint.last_seen_at=now_utc
                    continue
            price,index_quote=live_quote(index_key,now_utc) if index_key else (None,{})
            if price is None:
                monitoring('pending_quote' if pending else 'unavailable','Fresh index observation unavailable')
                continue
            current={**current,'ltp':price,'paper_quote':index_quote}
            # Existing comparison legs must have executable prices before a
            # partial or final transition. The exact frozen contract is used.
            futures_proof=None
            if future_book.get('entry'):
                from .index_futures_accounting import _capture
                # Use post-I/O time and retain this exact BBO through commit.
                quote_clock=_aware_utc(datetime.fromisoformat(index_quote['execution_at'])) if index_quote.get('execution_at') else now_utc
                futures_proof=_capture(stint,int(stint.remaining_lots or stint.lots),quote_clock)
                if not futures_proof:
                    monitoring('pending_quote' if pending else 'unavailable','Frozen futures quote recovery pending: fresh executable bid/ask and displayed depth are required')
                    continue
            # The option comparison is independent. Its unavailable quote must
            # never keep an executable futures exit open.
            execution_time=_aware_utc(datetime.fromisoformat(futures_proof['observed_at'])) if futures_proof else _aware_utc(datetime.fromisoformat(index_quote['execution_at'])) if index_quote.get('execution_at') else now_utc
            stint.last_seen_at = execution_time
            reason = (pending or {}).get('reason')
            if reason is None and (
                stint.source in {PNF_INDEX_SOURCE, PNF_INDEX_STRUCTURAL_SOURCE}
                and pnf_sides.get(stint.symbol_name)
                and pnf_sides[stint.symbol_name] != stint.side
            ):
                reason = "opposite_signal"
            if reason is None and stint.source in {PNF_INDEX_SOURCE, PNF_INDEX_STRUCTURAL_SOURCE}:
                reason = pnf_structure_exit(stint.side, current)
            if reason is None:
                previous_t1 = stint.t1_hit_at
                reason = advance_pnf_index_stint(
                    stint,
                    ltp=price,
                    now=execution_time,
                    eod_flatten_time=settings.eod_flatten_time,
                )
                if previous_t1 is None and stint.t1_hit_at and 0 < int(stint.t1_closed_lots or 0) < int(stint.lots):
                    from .index_futures_accounting import capture_progress
                    capture_progress(stint, execution_time, partial=True,proof=futures_proof)
            if reason:
                from .index_option_accounting import cached_quote
                option_proof=cached_quote(stint.option_instrument_key,'sell',int(stint.option_lot_size or 0)*int(stint.lots),now=execution_time) if stint.option_instrument_key else None
                did_close=_close_stint(
                    stint,
                    price=price,
                    now=execution_time,
                    reason=reason,
                    snapshot=current,
                    cost_per_lot_inr=settings.estimated_cost_per_lot_inr,
                    futures_proof=futures_proof,
                    option_proof=option_proof,
                )
                if did_close:closed.append(_stint_payload(stint, current_ltp=price))
            else:
                if rollover_due:
                    from .index_option_accounting import stamp
                    source_at=stamp(current.get('source_candle_at') or current.get('analyzed_at'))
                    if current.get('status')!='ok' or not source_at or not 0<=(execution_time-source_at).total_seconds()<=180:
                        monitoring('rollover_pending','Rollover waits for fresh completed PnF inputs; existing exit rules remain in force')
                        continue
                    child,issue=rollover_stint(db,stint,now=execution_time,spot=price,index_quote=index_quote,
                                               old_proof=futures_proof,snapshot=current)
                    if child:
                        active.append(child)
                        opened.append(_stint_payload(child,current_ltp=price))
                        closed.append(_stint_payload(stint,current_ltp=price))
                    else:monitoring('rollover_pending',issue)
                    continue
                monitoring('monitoring' if current.get('status')=='ok' else 'source_unavailable',None if current.get('status')=='ok' else 'Completed PnF source candles unavailable')
                from .index_futures_accounting import capture_progress
                capture_progress(stint, execution_time,proof=futures_proof)

        for candidate in candidates:
            symbol = str(candidate.get("symbol") or "").upper()
            side = str(candidate.get("side") or "")
            source = str(candidate.get("source") or "")
            signal_key = str(candidate.get("signal_key") or "")
            entry=_safe_float(candidate.get('entry_price')) or _safe_float(candidate.get('ltp'))
            stop = _safe_float(candidate.get("sl"))
            lots = int(candidate.get("lots") or 0)
            lot_size = int(candidate.get("lot_size") or 0)
            if not symbol or side not in {"long", "short"} or entry is None or stop is None:
                blocked.append({**candidate, "blocked_reason": "missing_entry_or_stop"})
                continue
            if lots <= 0 or lot_size <= 0:
                blocked.append({**candidate, "blocked_reason": "invalid_size"})
                continue
            if entry <= 0 or stop <= 0 or (stop >= entry if side == "long" else stop <= entry):
                blocked.append({**candidate, "blocked_reason": "invalid_stop_direction"})
                continue
            if _slot_is_occupied(
                active,
                candidate,
                separate_profiles=structural_available,
            ):
                blocked.append({**candidate, "blocked_reason": "active_stint"})
                continue
            model = (
                stint_model(source)
                if structural_available or source != PNF_INDEX_STRUCTURAL_SOURCE
                else PnfIndexStint
            )
            used = (
                db.query(model.id)
                .filter_by(
                    symbol_name=symbol,
                    source=source,
                    side=side,
                    signal_key=signal_key,
                )
                .limit(1)
                .first()
            )
            if used is not None:
                blocked.append({**candidate, "blocked_reason": "signal_already_entered"})
                continue

            settings = normalize_pnf_index_settings(candidate.get("settings"))
            stop_query = db.query(model).filter(
                model.symbol_name == symbol,
                model.exit_reason.in_(STOP_EXIT_REASONS),
                model.exited_at.is_not(None),
            )
            if structural_available:
                stop_query = stop_query.filter(model.source == source)
            stops = [stop_query.order_by(model.exited_at.desc()).first()]
            latest_stop = max((row for row in stops if row is not None), key=lambda row: row.exited_at, default=None)
            if latest_stop and latest_stop.exited_at:
                stop_time = _aware_utc(latest_stop.exited_at)
                cooldown_end = stop_time + timedelta(minutes=settings.cooldown_minutes)
                if now_utc < cooldown_end:
                    blocked.append(
                        {
                            **candidate,
                            "blocked_reason": "stop_cooldown",
                            "cooldown_until": cooldown_end.isoformat(),
                        }
                    )
                    continue

            session_issue = _entry_session_issue(candidate, now_utc, settings)
            if session_issue:
                blocked.append({**candidate, 'blocked_reason': session_issue})
                continue

            from .paper_execution import set_book,live_quote
            from .fetcher import SYMBOL_TO_INSTRUMENT_KEY
            set_book('index003' if source==PNF_INDEX_SOURCE else 'futuresIndexPnf')
            index_key=SYMBOL_TO_INSTRUMENT_KEY.get(symbol)
            entry,index_quote=live_quote(index_key,now_utc) if index_key else (None,{})
            if entry is None:
                blocked.append({**candidate,'blocked_reason':'Current index observation unavailable; no fill'});continue
            if stop>=entry if side=='long' else stop<=entry:
                blocked.append({**candidate,'blocked_reason':'Current observed price invalidates the stop'});continue
            # Best-effort ITM option shadow -- never blocks the index-level
            # entry above if the chain/auth/strike lookup fails.
            from .index_futures_accounting import open_shadow
            futures_shadow = open_shadow(symbol, side, lots, now_utc, INDEX_FUTURES_COST_PER_TRADE_INR)
            if not futures_shadow:
                blocked.append({**candidate,'blocked_reason':'Fresh exact futures execution unavailable; no entry fill'});continue
            option_shadow = _option_entry_shadow(symbol, side, entry, lots, now_utc)

            stint = model(
                symbol_name=symbol,
                origin="live",
                source=source,
                side=side,
                signal_key=signal_key,
                entry_price=entry,
                lots=lots,
                lot_size=lot_size,
                remaining_lots=lots,
                t1_closed_lots=0,
                stop_price=stop,
                target_1=_safe_float(candidate.get("target_1")),
                target_2=_safe_float(candidate.get("target_2")),
                joined_at=now_utc,
                last_seen_at=now_utc,
                entry_snapshot=_json_safe({**candidate,'paper_quote':index_quote,'option_quote_entry':option_shadow.get('proof'),'option_round_trip_cost_inr':INDEX_OPTION_COST_PER_TRADE_INR,'futures_execution':futures_shadow}),
                feature_snapshot=_json_safe(candidate.get("feature_snapshot") or {}),
                ml_win_probability=_safe_float(candidate.get("ml_win_probability")),
                ml_probability_basis=str(candidate.get("ml_probability_basis") or "") or None,
                active=True,
                option_type=option_shadow.get("option_type"),
                option_strike=option_shadow.get("option_strike"),
                option_expiry=option_shadow.get("option_expiry"),
                option_instrument_key=option_shadow.get("option_instrument_key"),
                option_lot_size=option_shadow.get("option_lot_size"),
                option_entry_price=option_shadow.get("option_entry_price"),
                option_entry_at=_aware_utc(datetime.fromisoformat(option_shadow["option_entry_at"])) if option_shadow else None,
                option_status="open" if option_shadow else "unavailable",
            )
            db.add(stint)
            db.flush()
            active.append(stint)
            opened.append(_stint_payload(stint, current_ltp=entry))

        db.commit()
        active_payload = [
            _stint_payload(stint, current_ltp=(index_rows.get(stint.symbol_name) or {}).get("ltp"))
            for stint in active
            if stint.active
        ]
    except (ProgrammingError, OperationalError) as exc:
        db.rollback()
        if _is_missing_table(exc):
            logger.error("pnf_index_stints table missing; run: alembic upgrade heads")
            return {
                "status": "missing_table",
                "opened": [],
                "closed": [],
                "active": [],
                "blocked": [],
            }
        raise
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()

    if send_alerts:
        _send_lifecycle_alerts(opened, closed)
    return {
        "status": "ok",
        "opened": opened,
        "closed": closed,
        "active": active_payload,
        "blocked": blocked,
    }


def update_pnf_index_stint_exit_price(stint_id: int, new_exit_price: Any) -> dict[str, Any]:
    """Manually correct a closed stint's booked exit price and recompute its
    P&L from the same formula _close_stint uses (points * lot_size - costs).
    Only closed stints have an exit price to edit; active ones are refused.

    When the whole position closed entirely at T1 (exit_lots == 0, e.g. the
    old 1-lot rounding bug), exit_price and t1_exit_price are the same
    booking price, so both are updated together to keep them consistent.
    """
    price = _safe_float(new_exit_price)
    if price is None:
        raise ValueError("Exit price must be a positive number")
    db = SessionLocal()
    try:
        # Ids are unique across both books (shared sequence).
        stint = (db.query(PnfIndexStint).filter_by(id=int(stint_id)).one_or_none()
                 or db.query(PnfIndexStructuralStint).filter_by(id=int(stint_id)).one_or_none())
        if stint is None:
            raise ValueError("Stint not found")
        if stint.active or stint.exit_price is None:
            raise ValueError("Only a closed stint has an exit price to edit")
        entry = float(stint.entry_price)
        multiplier = 1.0 if stint.side == "long" else -1.0
        lots = int(stint.lots)
        t1_lots = int(stint.t1_closed_lots or 0)
        exit_lots = max(0, lots - t1_lots)
        if exit_lots > 0:
            gross_lot_points = 0.0
            if t1_lots and stint.t1_exit_price is not None:
                gross_lot_points += (float(stint.t1_exit_price) - entry) * multiplier * t1_lots
            gross_lot_points += (price - entry) * multiplier * exit_lots
            stint.exit_price = price
        else:
            # Closed entirely at T1 (or stopped before ever reaching it):
            # the whole position's booking price is what's being edited.
            gross_lot_points = (price - entry) * multiplier * lots
            stint.exit_price = price
            if t1_lots:
                stint.t1_exit_price = price
        costs = INDEX_FUTURES_COST_PER_TRADE_INR
        stint.pnl_points = round(gross_lot_points / max(lots, 1), 4)
        stint.costs_inr = round(costs, 2)
        stint.pnl_inr = round(gross_lot_points * int(stint.lot_size) - costs, 2)
        db.commit()
        return _stint_payload(stint)
    except (ProgrammingError, OperationalError) as exc:
        db.rollback()
        if _is_missing_table(exc):
            raise ValueError("pnf_index_stints table missing; run: alembic upgrade head") from exc
        raise
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def list_pnf_index_stints(
    *,
    active_only: bool = False,
    include_backtest: bool = False,
    limit: int = 100,
    include_structural: bool = False,
) -> list[dict[str, Any]]:
    """Read active/history rows for the index desk; tolerate a pending migration."""
    db = SessionLocal()
    try:
        rows = []
        books = (PnfIndexStint, PnfIndexStructuralStint) if include_structural else (PnfIndexStint,)
        for book in books:
            query = db.query(book)
            if not include_backtest:
                query = query.filter(book.origin == "live")
            if active_only:
                query = query.filter(book.active.is_(True))
            try:
                rows.extend(query.order_by(book.joined_at.desc()).limit(max(1, min(limit, 1000))).all())
            except (OperationalError, ProgrammingError) as exc:
                if book is PnfIndexStructuralStint and _is_missing_table(exc):
                    db.rollback()
                    logger.warning(
                        "Index PnF v2 ledger table is not available while reading history"
                    )
                    continue
                raise
        rows = sorted(rows, key=lambda row: row.joined_at, reverse=True)[: max(1, min(limit, 1000))]
        return [_stint_payload(row) for row in rows]
    except OperationalError as exc:
        db.rollback()
        logger.warning("Index stint history unavailable: %s", exc)
        return []
    except ProgrammingError as exc:
        db.rollback()
        if _is_missing_table(exc):
            # Silently returning [] here used to hide exactly this: a
            # pending migration (e.g. the option_* columns) makes every
            # query fail with "column ... does not exist", and both the
            # Active stints and Trade history tables would then look
            # merely empty instead of showing why. Log it so it's visible.
            logger.warning("pnf_index_stints query failed (missing table/column; "
                           "run: python3 -m alembic upgrade head): %s", exc)
            return []
        raise
    finally:
        db.close()


__all__ = (
    "PNF_INDEX_DIVERGENCE_SOURCE",
    "PNF_INDEX_SOURCE",
    "STOP_EXIT_REASONS",
    "advance_pnf_index_stint",
    "list_pnf_index_stints",
    "sync_pnf_index_stints",
    "update_pnf_index_stint_exit_price",
)
