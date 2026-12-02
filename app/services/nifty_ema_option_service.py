"""NIFTY EMA OTM option paper scanner and PostgreSQL-backed learning ledger."""
from __future__ import annotations

from app.services.paper_execution import paper_cycle
import copy
import logging
import threading
from contextlib import contextmanager
from uuid import UUID
from dataclasses import asdict
from datetime import datetime, timedelta
from hashlib import sha256
from typing import Any

from app.services.nifty_ema_option_model import (
    IST, VERSION, Settings, advisory_probability, completed_candles,
    ema, evaluate_signal, select_otm_contract, validate_option_quote, _finite, _stamp,
)

logger = logging.getLogger(__name__)
STATE_KEY = "nifty_ema_otm_paper_v1"
_LOCK = threading.RLock()
_LAST_SNAPSHOT: dict[str, Any] = {}


def _state() -> dict[str, Any]:
    from app.db import SessionLocal
    from app.models import AppRuntimeState
    with SessionLocal() as session:
        row = session.get(AppRuntimeState, STATE_KEY)
        return copy.deepcopy(row.payload) if row and isinstance(row.payload, dict) else {}


def _persist(transform, on_saved=None, *, review=False):
    """Ledger and bell events commit together; database failures must propagate."""
    from sqlalchemy import select, text
    from app.db import SessionLocal
    from app.models import AppRuntimeState, TradeEvent
    from .accounting_write import accounting_write
    transaction = accounting_write(SessionLocal) if review else SessionLocal.begin()
    with transaction as session:
        if session.bind.dialect.name == "postgresql":
            session.execute(text("SELECT pg_advisory_xact_lock(hashtext(:key))"), {"key": STATE_KEY})
        row = session.execute(select(AppRuntimeState).where(AppRuntimeState.key == STATE_KEY).with_for_update()).scalar_one_or_none()
        old = row.payload if row else {}
        prior_events = {event["id"] for event in old.get("events", [])}
        updated = transform(copy.deepcopy(old))
        positions = {p["id"]: p for p in updated.get("open_positions", []) + updated.get("closed_trades", [])}
        for event in updated.get("events", []):
            if event["id"] in prior_events:
                continue
            trade = positions.get(event["trade_id"])
            key = sha256(event["id"].encode()).hexdigest()
            if not trade or session.get(TradeEvent, key):
                continue
            closed = event["type"] == "exit"
            session.add(TradeEvent(event_key=key, scanner_id="niftyEmaOtm", trade_key=trade["id"],
                                   symbol="NIFTY", event_type="paper_closed" if closed else "paper_opened",
                                   previous_state="open" if closed else "watchlist", current_state="closed" if closed else "open",
                                   event_time=_stamp(event["time"]), observed_at=_stamp(event["time"]), side=trade["side"],
                                   price=trade.get("exit_price", trade["entry_price"]), entry_price=trade["entry_price"], details=trade))
        if row:
            row.payload = updated
        else:
            session.add(AppRuntimeState(key=STATE_KEY, payload=updated))
        if on_saved:on_saved(session,updated)
    return updated


def exit_review_version(position):
    return sha256(repr((position.get('entry_price'),position.get('quantity'),position.get('cost'),position.get('cost_per_lot_roundtrip'),position.get('exit_time'),position.get('exit_price'),len(position.get('exit_corrections',[])))).encode()).hexdigest()[:24]


def read_closed_exit(trade_id):
    """Load the authoritative review version, independent of screen snapshots."""
    position=next((p for p in _state().get('closed_trades',[]) if str(p.get('id'))==str(trade_id)),None)
    if not position:raise LookupError('Closed option trade not found. Refresh the closed positions list')
    if position.get('status')!='closed':raise ValueError('Only closed positions can be corrected')
    return _display_position(position)


def correct_closed_exit(trade_id,price,exit_time,*,actor,note,expected_version,request_id=None,now=None):
    """An audited manual correction; never replays a quote or creates an order."""
    now=_stamp(now or datetime.now(IST));price=_finite(price)
    if price is None or price<=0:raise ValueError('Enter a positive exit premium')
    if not isinstance(exit_time,str) or not exit_time.strip():raise ValueError('Enter an exit date and time in IST')
    when=_stamp(exit_time)
    if when>now:raise ValueError('Exit time cannot be in the future')
    if not str(note or '').strip():raise ValueError('Add a correction note')
    if request_id is not None:request_id=str(UUID(str(request_id)))
    note=str(note).strip()[:500]
    def apply(state):
        position=next((p for p in state.get('closed_trades',[]) if str(p['id'])==str(trade_id)),None)
        if not position:raise LookupError('Closed option trade not found')
        if position.get('status')!='closed':raise ValueError('Only closed positions can be corrected')
        corrections=position.get('exit_corrections',[])
        prior=next((c for c in corrections if request_id and c.get('request_id')==request_id),None)
        if prior:
            if (prior.get('actor'),prior.get('new_price'),prior.get('new_time'),prior.get('note'),prior.get('expected_version'))!=(str(actor),price,when.isoformat(),note,expected_version):
                raise RuntimeError('This save identifier was already used for another correction. Reload saved values.')
            if prior is not corrections[-1]:raise RuntimeError('This correction was saved, then changed again. Reload saved values.')
            return state
        if expected_version!=exit_review_version(position):raise RuntimeError('This exit changed since it was opened. Refresh and review again')
        if when<_stamp(position['entry_time']):raise ValueError('Exit time cannot precede entry time')
        position.setdefault('exit_corrections',[]).append({'actor':str(actor),'reviewed_at':now.isoformat(),
            'old_price':position.get('exit_price'),'old_time':position.get('exit_time'),'new_price':price,'new_time':when.isoformat(),'note':note,
            'request_id':request_id,'expected_version':expected_version})
        gross=(price-float(position['entry_price']))*int(position['quantity'])
        cost=_finite(position.get('cost'))
        if cost is None and _finite(position.get('cost_per_lot_roundtrip')) is not None:
            cost=float(position['cost_per_lot_roundtrip'])*int(position.get('lots') or 1)
        # Missing historical costs stay unavailable. Today's defaults are not
        # evidence of what was charged to a legacy trade.
        position.update(exit_price=price,exit_time=when.isoformat(),ltp=price,gross_pnl=round(gross,2),cost=cost,net_pnl=round(gross-cost,2) if cost is not None else None,
            change_pct=round((price/position['entry_price']-1)*100,2),exit_price_source='manual_review',exit_time_source='manual_review')
        for event in state.get('events',[]):
            if str(event.get('trade_id'))==str(trade_id) and event.get('type')=='exit':event['time']=when.isoformat()
        return state
    def save_event(session,state):
        from app.models import TradeEvent
        from sqlalchemy import select
        position=next(p for p in state['closed_trades'] if str(p['id'])==str(trade_id))
        events=session.scalars(select(TradeEvent).where(TradeEvent.scanner_id=='niftyEmaOtm',TradeEvent.trade_key==str(trade_id),TradeEvent.current_state=='closed')).all()
        for event in events:
            event.price=price;event.event_time=when;event.details=copy.deepcopy(position)
        # Publish only the read model in this same bounded transaction. Full
        # system-health/archive publication must not delay a committed save.
        from .strategy_read_models import publish
        publish('niftyEmaOtm',read_payload(state),db=session)
    state=_persist(apply,on_saved=save_event,review=True)
    global _LAST_SNAPSHOT
    _LAST_SNAPSHOT=copy.deepcopy(state)
    return next(_display_position(p) for p in state['closed_trades'] if str(p['id'])==str(trade_id))


@contextmanager
def _cycle_lease():
    from app.db import CoordinationSessionLocal
    from sqlalchemy import text
    with CoordinationSessionLocal() as lease:
        postgres=lease.get_bind().dialect.name=='postgresql'
        acquired=not postgres or lease.scalar(text("SELECT pg_try_advisory_lock(hashtext('nifty-ema-otm-cycle'))"))
        try:yield acquired
        finally:
            if acquired and postgres:lease.execute(text("SELECT pg_advisory_unlock(hashtext('nifty-ema-otm-cycle'))"))


def _merge_cycle(current, baseline, prepared):
    # Manual closed-trade reviews may finish while quotes are downloading.
    # Preserve those edits, and refuse to replace any concurrently changed live
    # state. Process ownership prevents competing network/execution cycles.
    excluded={'closed_trades','events'}
    if ({k:v for k,v in current.items() if k not in excluded} != {k:v for k,v in baseline.items() if k not in excluded}
            or {p['id'] for p in current.get('closed_trades',[])}!={p['id'] for p in baseline.get('closed_trades',[])}):
        raise RuntimeError('NIFTY ledger changed during evaluation; retry with current data')
    result=copy.deepcopy(prepared)
    closed={p['id']:p for p in current.get('closed_trades',[])}
    result['closed_trades']=[copy.deepcopy(closed.get(p['id'],p)) for p in result.get('closed_trades',[])]
    events={e['id']:e for e in current.get('events',[])}
    result['events']=[copy.deepcopy(events.get(e['id'],e)) for e in result.get('events',[])]
    return result


def _quote(client, key: str) -> dict[str, Any]:
    from app.services.monthly_options_data import _quotes
    return _quotes(client,[key]).get(key,{'instrument_key':key})


def _five_minute_bars(rows: list[dict], now: datetime) -> list[dict]:
    """Build only complete five-minute buckets from the supported 1-minute feed."""
    buckets: dict[datetime, dict[datetime, dict]] = {}
    for row in rows:
        try:
            stamp = _stamp(row["time"])
            if stamp.second or stamp.microsecond or stamp + timedelta(minutes=1) > now:
                continue
            prices = {key: _finite(row.get(key)) for key in ("open", "high", "low", "close")}
            if any(value is None or value <= 0 for value in prices.values()):
                continue
            if prices["low"] > min(prices["open"], prices["close"]) or prices["high"] < max(prices["open"], prices["close"]):
                continue
            start = stamp.replace(minute=stamp.minute-stamp.minute%5)
            buckets.setdefault(start, {})[stamp] = {**row, **prices}
        except (KeyError, ValueError, TypeError):
            continue
    bars = []
    for start, group in sorted(buckets.items()):
        slots = [start+timedelta(minutes=i) for i in range(5)]
        if any(slot not in group for slot in slots):
            continue
        parts = [group[slot] for slot in slots]
        bars.append({"time": start.isoformat(), "open": parts[0]["open"], "high": max(p["high"] for p in parts),
                     "low": min(p["low"] for p in parts), "close": parts[-1]["close"],
                     "volume": sum(_finite(p.get("volume")) or 0 for p in parts)})
    return completed_candles(bars, now)


def _market_input(now: datetime) -> tuple[list[dict[str, Any]], Any, str | None]:
    from app.services.nifty_ema_inputs import read
    from app.services.upstox_client import UpstoxClient
    from app.services.broker_request_control import NIFTY_EMA
    client = UpstoxClient()
    # Dedicated request pools: index candles, quotes and the option chain for this
    # book must stay fresh even when broad polling exhausts the shared budget.
    client.budget_family = NIFTY_EMA
    if not client.is_authenticated():
        raise ValueError("Upstox connection is required for NIFTY candles and option quotes")
    try:
        bars, health, issue = read(client, now, _five_minute_bars)
        client.nifty_candle_health = health
        return bars, client, issue
    except Exception as exc:
        logger.exception("NIFTY candles unavailable; option risk monitoring continues")
        from app.services.operations_monitor import error
        error('nifty_ema_otm.inputs', type(exc).__name__, 'NIFTY spot candle preparation failed; held option monitoring continues')
        issue = "NIFTY spot candles are preparing; automatic retry is pending. Held option monitoring continues."
        client.nifty_candle_health = dict(state='unavailable', reason=issue, error_type=type(exc).__name__, checked_at=now.isoformat())
        return [], client, issue


def _chain_contract(client, side: str, spot: float, now: datetime, settings: Settings) -> dict[str, Any] | None:
    raw = client._request("GET", "/option/contract", params={"instrument_key": "NSE_INDEX|Nifty 50"})
    contracts = [row for row in (raw.get("data") or []) if isinstance(row, dict)]
    contract = select_otm_contract(contracts, side, spot, now, settings)
    if contract is None:
        return None
    try:
        lot_size = int(contract["lot_size"])
    except (TypeError, ValueError):
        return None
    return contract if lot_size > 0 else None


from app.services.paper_execution import fresh as quote_fresh


def _fresh(quote: dict, now: datetime, settings: Settings) -> bool:
    try:
        return quote_fresh(quote, now, settings.max_quote_age_seconds)
    except (ValueError, TypeError):
        return False


def _cost(position: dict, settings: Settings) -> float:
    return float(position.get("cost_per_lot_roundtrip", settings.cost_per_lot_roundtrip)) * int(position.get("lots", 1))


def _paper_exit(position: dict[str, Any], quote: dict[str, Any], now: datetime,
                reason: str, settings: Settings) -> dict[str, Any] | None:
    from app.services.paper_execution import price
    bid = price(quote,now,key=position["instrument_key"],side="bid",quantity=position["quantity"])
    if bid is None:
        return None
    gross = (bid - float(position["entry_price"])) * int(position["quantity"])
    return {**position, "status": "closed", "exit_time": now.isoformat(), "exit_price": bid, "ltp": bid,
            "exit_reason": reason, "exit_quote":dict(quote), "gross_pnl": round(gross, 2), "cost": _cost(position, settings),
            "net_pnl": round(gross - _cost(position, settings), 2), "price_observed_at": quote["quoted_at"],
            "change_pct": round((bid / position["entry_price"] - 1) * 100, 2), "quote_stale": False}


def _settings_snapshot(settings: Settings) -> dict:
    return {key: value.isoformat() if hasattr(value, "isoformat") else value for key, value in asdict(settings).items()}


def _learning(trades, setup, side):
    return advisory_probability([t for t in trades if t.get("version") == VERSION], setup, side)


def advance(state: dict, bars: list, client, now: datetime, settings: Settings = Settings(), data_error=None, clock=None) -> dict:
    """Advance a locked ledger. All fills use observed quotes, never historical levels."""
    state.setdefault("open_positions", [])
    state.setdefault("closed_trades", [])
    state.setdefault("events", [])
    state.setdefault("consumed_signals", [])
    state.pop("last_error", None)
    if data_error:
        state["last_error"] = data_error
    signal = evaluate_signal(bars, now, settings)
    if data_error and signal.get('status') == 'candidate':
        signal.update(status='blocked', reasons=[data_error])
    if bars:
        fast, slow = ema([bar["close"] for bar in bars], 9), ema([bar["close"] for bar in bars], 21)
        state["chart"] = [{**bar, "ema9": fast[i], "ema21": slow[i]} for i, bar in enumerate(bars) if i >= max(0, len(bars) - 100)]
    day = now.date().isoformat()
    for position in list(state["open_positions"]):
        # An exit cannot be cancelled by a later candle or temporary quote failure.
        reason = position.get("pending_exit_reason")
        last_bar = position.get("processed_bar_time", position["signal_bar_time"])
        for index, bar in enumerate(bars):
            if bar["time"] <= last_bar:
                continue
            direction = 1 if position["side"] == "CE" else -1
            params = position.get("parameters", {})
            if params.get("ema21_trail_after_1r") and position.get("trail_active"):
                # After 1R: exit on any completed close beyond EMA 21, or a reversal candle (body against
                # the trade, or a rejection wick) that closes beyond EMA 9.
                if direction * (bar["close"] - position["index_stop"]) <= 0:
                    reason = reason or "index_structural_stop"
                    position.setdefault("exit_trigger_time", bar["time"])
                line = slow[index]
                span = bar["high"] - bar["low"]
                wick = (bar["high"] - max(bar["open"], bar["close"])) if direction == 1 else (min(bar["open"], bar["close"]) - bar["low"])
                reversal = direction * (bar["close"] - bar["open"]) < 0 or (span > 0 and wick / span >= params.get("rejection_wick_fraction", 0.5))
                below21 = line is not None and direction * (bar["close"] - line) < 0
                below9 = fast[index] is not None and direction * (bar["close"] - fast[index]) < 0
                if not reason and (below21 or (reversal and below9)):
                    reason = "ema21_trailing_stop"
                    position.setdefault("exit_trigger_time", bar["time"])
                    position["exit_signal"] = {"bar_time": bar["time"], "confirmed_at": (_stamp(bar["time"])+timedelta(minutes=5)).isoformat(),
                                              "open": bar["open"], "high": bar["high"], "low": bar["low"], "close": bar["close"],
                                              "ema9": fast[index], "ema21": line, "trigger": "close_beyond_ema21" if below21 else "reversal_close_beyond_ema9",
                                              "candle": "bearish" if direction * (bar["close"] - bar["open"]) < 0 else "rejection" if reversal else "plain"}
                position["processed_bar_time"] = bar["time"]
                continue
            if direction * (bar["close"] - position["index_stop"]) <= 0:
                reason = reason or "index_structural_stop"
                position.setdefault("exit_trigger_time", bar["time"])
            if (not reason and position.get("parameters", {}).get("ema21_close_exit", False)
                    and slow[index] is not None and direction * (bar["close"] - slow[index]) < 0):
                reason = "ema21_close_exit"
                position.setdefault("exit_trigger_time", bar["time"])
                position["exit_signal"] = {"bar_time": bar["time"], "confirmed_at": (_stamp(bar["time"])+timedelta(minutes=5)).isoformat(),
                                          "close": bar["close"], "ema9": fast[index], "ema21": slow[index]}
            if not reason and direction * (bar["close"] - position["index_entry"]) >= position["initial_index_risk"]:
                if params.get("ema21_trail_after_1r"):
                    position["trail_active"] = True
                    position.setdefault("trail_activated_at", bar["time"])
                    position["processed_bar_time"] = bar["time"]
                    continue
                prior = bars[max(0, index-3):index]
                if len(prior) == 3:
                    trail = min(row["low"] for row in prior) if direction == 1 else max(row["high"] for row in prior)
                    position["index_stop"] = max(position["index_stop"], trail) if direction == 1 else min(position["index_stop"], trail)
            position["processed_bar_time"] = bar["time"]
        try:
            quote = _quote(client, position["instrument_key"])
        except Exception:
            logger.exception("Held NIFTY option quote unavailable")
            quote = {}
        observed_at = _stamp(clock() if clock else now)
        bid = _finite(quote.get("bid"))
        fresh = bid is not None and bid > 0 and _fresh(quote, observed_at, settings)
        position["quote_stale"] = not fresh
        if fresh:
            gross = (bid - position["entry_price"]) * position["quantity"]
            position.update(ltp=bid, gross_pnl=round(gross, 2), cost=_cost(position, settings),
                            unrealized_pnl=round(gross-_cost(position, settings), 2),
                            change_pct=round((bid/position["entry_price"]-1)*100, 2), price_observed_at=quote["quoted_at"])
            premium_stop = position.get("premium_stop_price", position["entry_price"]*(1-settings.option_hard_stop_fraction))
            if bid <= premium_stop:
                reason = reason or "option_premium_stop"
        if str(position.get("entry_time", ""))[:10] < day:
            reason = reason or "missed_session_flat"
        if observed_at.time() >= settings.flat_time:
            reason = reason or "session_flat"
        if reason:
            position["pending_exit_reason"] = reason
            closed = _paper_exit(position, quote, observed_at, reason, settings)
            if closed:
                state["open_positions"].remove(position)
                state["closed_trades"].append(closed)
                state["events"].append({"id": position["id"]+":exit", "trade_id": position["id"], "type": "exit", "time": observed_at.isoformat(), "reason": reason})
            else:
                state["last_error"] = "Exit pending: fresh executable option bid unavailable"
    signal_id = str(signal.get("bar_time"))+":"+str(signal.get("side"))+":"+str(signal.get("setup"))
    consumed = set(state["consumed_signals"])
    if state.get("last_signal_id"):
        consumed.add(state["last_signal_id"])
    opened_today = sum(str(p.get("entry_time", ""))[:10] == day for p in state["open_positions"]+state["closed_trades"])
    if signal["status"] == "candidate":
        if signal_id in consumed:
            signal.update(status="consumed", reasons=["This completed-candle signal has already been used or skipped at capacity"])
        elif len(state["open_positions"]) >= settings.max_open_positions or opened_today >= settings.max_trades_per_day:
            consumed.add(signal_id)
            signal.update(status="blocked", reasons=["Paper capacity or daily entry limit reached; this signal will not queue"])
        else:
            try:
                index_quote = _quote(client, "NSE_INDEX|Nifty 50")
                spot = _finite(index_quote.get("ltp"))
                if not spot or not _fresh(index_quote, now, settings):
                    raise ValueError("Fresh NIFTY quote unavailable")
                if abs(spot/signal["index_close"]-1)*100 > settings.max_entry_drift_pct:
                    raise ValueError("NIFTY moved beyond 0.15% of the confirmed signal; entry skipped")
                direction = 1 if signal["side"] == "CE" else -1
                risk = direction*(spot-signal["index_stop"])
                if risk <= 0 or risk/spot*100 > settings.max_index_stop_pct:
                    raise ValueError("Current NIFTY price invalidates the initial structural risk")
                contract = _chain_contract(client, signal["side"], spot, now, settings)
                if not contract:
                    raise ValueError("No verified first-OTM contract and lot size")
                quote = _quote(client, contract["instrument_key"])
                filled_at = _stamp(clock() if clock else now)
                if evaluate_signal(bars, filled_at, settings)["status"] != "candidate":
                    raise ValueError("Signal expired while quotes were fetched; no delayed entry")
                if not _fresh(index_quote, filled_at, settings):
                    raise ValueError("NIFTY quote expired while the option contract was fetched")
                ask, error = validate_option_quote(quote, filled_at, settings)
                if error:
                    raise ValueError(error)
                quantity = int(contract["lot_size"])
                from app.services.paper_execution import price
                ask = price(quote,filled_at,key=contract["instrument_key"],side="ask",quantity=quantity)
                if ask is None: raise ValueError("Fresh executable ask and whole-lot depth unavailable")
                position = {"id": VERSION+":"+signal_id, "symbol": "NIFTY", "status": "open", "setup": signal["setup"],
                            "side": signal["side"], "entry_type": "LONG", "signal_bar_time": signal["bar_time"],
                            "processed_bar_time": signal["bar_time"], "entry_time": filled_at.isoformat(),
                            "entry_quote":dict(quote), "entry_price": ask, "ltp": quote["bid"], "index_entry": spot, "index_stop": signal["index_stop"],
                            "initial_index_risk": risk, "instrument_key": contract["instrument_key"], "strike": contract["strike"],
                            "expiry": contract["expiry"], "quantity": quantity, "lot_size": quantity, "lots": 1,
                            "premium_stop_price": ask*(1-settings.option_hard_stop_fraction), "stop_price": ask*(1-settings.option_hard_stop_fraction),
                            "option_quote_at_entry": copy.deepcopy(quote), "index_quote_at_entry": copy.deepcopy(index_quote),
                            "risk_rupees": round(ask*quantity*settings.option_hard_stop_fraction+settings.cost_per_lot_roundtrip, 2),
                            "cost_per_lot_roundtrip": settings.cost_per_lot_roundtrip, "cost": settings.cost_per_lot_roundtrip,
                            "gross_pnl": round((quote["bid"]-ask)*quantity, 2),
                            "unrealized_pnl": round((quote["bid"]-ask)*quantity-settings.cost_per_lot_roundtrip, 2),
                            "change_pct": round((quote["bid"]/ask-1)*100, 2), "price_observed_at": quote["quoted_at"], "quote_stale": False,
                            "parameters": _settings_snapshot(settings), "model_at_entry": _learning(state["closed_trades"], signal["setup"], signal["side"]),
                            "signal_at_entry": copy.deepcopy(signal), "rule_version": VERSION, "version": VERSION}
                state["open_positions"].append(position)
                consumed.add(signal_id)
                state["events"].append({"id": position["id"]+":entry", "trade_id": position["id"], "type": "entry", "time": filled_at.isoformat()})
                signal["status"] = "paper_opened"
            except (ValueError, TypeError, KeyError) as exc:
                signal.update(status="blocked", reasons=[str(exc)])
            except Exception:
                logger.exception("NIFTY paper entry data unavailable")
                signal.update(status="blocked", reasons=["Broker market data unavailable; no paper fill recorded"])
    state.update(last_signal=signal, updated_at=now.isoformat(), consumed_signals=sorted(consumed)[-10000:])
    state["events"] = state["events"][-500:]
    state.setdefault("signal_history", []).append(copy.deepcopy(signal))
    state["signal_history"] = state["signal_history"][-2000:]
    return state


@paper_cycle('niftyEmaOtm')
def run_cycle(now: datetime | None = None) -> dict[str, Any]:
    from app.services.market_hours import is_market_hours
    supplied_now = now
    now = _stamp(now or datetime.now(IST))
    if not is_market_hours(now):
        return read_payload()
    with _LOCK, _cycle_lease() as acquired:
        if not acquired:return read_payload()
        from app.services.market_data_store import register_state
        baseline=_state()
        register_state(baseline)
        bars, client, error = _market_input(now)
        # Fetch latency counts toward signal and quote freshness.
        now = _stamp(supplied_now or datetime.now(IST))
        # Quote/contract requests happen without a ledger row lock or a pooled
        # trading connection. Only the checked merge and event write are locked.
        prepared=advance(copy.deepcopy(baseline), bars, client, now, data_error=error, clock=None if supplied_now else lambda: datetime.now(IST))
        prepared['input_health'] = copy.deepcopy(getattr(client, 'nifty_candle_health', {}))
        state = _persist(lambda current: _merge_cycle(current,baseline,prepared))
        global _LAST_SNAPSHOT
        _LAST_SNAPSHOT = copy.deepcopy(state)
        return read_payload(state)


def _display_position(position: dict) -> dict:
    # Share the same ledger with Home, analytics and explainability adapters.
    net = position.get('net_pnl') if position.get('status') == 'closed' else position.get('unrealized_pnl')
    return {**position, "symbol": "NIFTY", "entry_at": position.get("entry_time"), "exit_at": position.get("exit_time"),
            "exit_review_version":exit_review_version(position),
            "entry_date": position.get("entry_time"), "exit_date": position.get("exit_time"),
            "net_pnl": net, "pnl_inr": net, "net_pnl_inr": net,
            "stop_price": position.get("premium_stop_price", position.get("entry_price", 0)*.65),
            "unrealized_return_pct": position.get("change_pct")}


def read_payload(state: dict[str, Any] | None = None) -> dict[str, Any]:
    if state is None:
        try:
            state = _state()
        except Exception:
            state = {**_LAST_SNAPSHOT, "last_error": "Database unavailable; showing last confirmed snapshot"}
    signal = state.get("last_signal") or {}
    setup, side = signal.get("setup"), signal.get("side")
    return {"scanner": "NIFTY EMA OTM", "mode": "paper_only", "version": VERSION,
            "updated_at": state.get("updated_at"), "signal": signal, "chart": state.get("chart") or [],
            "open_positions": [_display_position(p) for p in state.get("open_positions", [])],
            "closed_trades": [_display_position(p) for p in state.get("closed_trades", [])],
            "closed_positions": [_display_position(p) for p in state.get("closed_trades", [])],
            "learning": _learning(state.get("closed_trades") or [], setup, side) if setup and side else {"state": "collecting", "probability": None},
            "input_health": state.get("input_health") or {},
            "health": {"symbols_checked": 1, "data_errors": [{"symbol": "NIFTY", "reason": state['input_health']['reason']}]
                       if (state.get('input_health') or {}).get('reason') else []},
            "current_error": state.get("last_error"),
            "last_error": state.get("last_error"), "rules": {"timeframe": "NIFTY 5-minute", "option": "first listed OTM CE/PE, earliest eligible expiry", "exit": "New trades: before 1R, completed 5m close beyond EMA 21 or the index structural stop; after 1R, exit on any completed close beyond EMA 21, or a reversal/rejection candle closing beyond EMA 9 (ema21_trailing_stop). Always: 35% option premium stop and 15:20 IST flat. Existing trades retain stored rules.", "alignment": "CE: close > EMA 9 > EMA 21; PE: close < EMA 9 < EMA 21", "pullback": "EMA-9 touch and directional rejection, followed immediately by a strong completed candle beyond the rejection high/low"}}


def worker(stop_event: threading.Event) -> None:
    while not stop_event.is_set():
        try:
            run_cycle()
        except Exception:
            logger.exception("NIFTY EMA OTM paper cycle failed")
            try:
                with _LOCK:
                    state = _persist(lambda current: {**current, "last_error": "Market data or database unavailable; paper entry paused", "checked_at": datetime.now(IST).isoformat()})
                    global _LAST_SNAPSHOT
                    _LAST_SNAPSHOT = copy.deepcopy(state)
            except Exception:
                logger.exception("Cannot persist NIFTY EMA OTM scanner health")
        stop_event.wait(60)
