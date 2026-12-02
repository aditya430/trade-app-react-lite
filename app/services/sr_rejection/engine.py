"""Completed futures candles and observed quotes only. No I/O or broker orders."""
from __future__ import annotations

import copy
import hashlib
import json
import math
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from app.services.sr_zones import calculate_sr_zones

IST = ZoneInfo("Asia/Kolkata")
SCANNER = "srRejection"
VERSION = "sr-rejection-v2-1h-context"


@dataclass(frozen=True)
class Settings:
    enabled: bool = True
    kill_switch: bool = False
    long_enabled: bool = True
    short_enabled: bool = True
    min_price: float = 100.0
    min_history: int = 100
    context_min_history: int = 100
    pivot_bars: int = 3
    zone_lookback: int = 250
    zone_width_pct: float = 6.0
    zone_min_strength: float = 2.0
    zone_max_count: int = 8
    zone_tolerance_atr: float = 0.25
    approach_bars: int = 3
    approach_min_atr: float = 0.25
    wick_body_ratio: float = 2.0
    wick_range_min: float = 0.45
    rejection_body_max: float = 0.35
    confirmation_body_min: float = 0.60
    confirmation_close_fraction: float = 0.25
    atr_period: int = 14
    stop_atr_buffer: float = 0.1
    reward_risk: float = 2.0
    max_risk_pct: float = 3.5
    max_entry_drift_pct: float = 0.15
    quote_max_age_seconds: int = 30
    confirmation_max_age_seconds: int = 90
    spread_max_pct: float = 0.20
    max_positions: int = 5
    cost_per_lot: float = 500.0
    entry_start_minute: int = 570
    entry_end_minute: int = 870
    square_off_minute: int = 915


def stamp(value):
    t = value if isinstance(value, datetime) else datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    return t.replace(tzinfo=IST) if t.tzinfo is None else t.astimezone(IST)


def ident(*parts):
    return hashlib.sha256("|".join(map(str, parts)).encode()).hexdigest()


def fingerprint(c):
    return ident(VERSION, json.dumps(asdict(c), sort_keys=True))


def validate(c):
    if not 0 < c.confirmation_body_min <= 1 or not 0 < c.rejection_body_max <= 1:
        raise ValueError("Candle body fractions must be between zero and one")
    if not 0 < c.wick_range_min <= 1 or not 0 < c.confirmation_close_fraction <= .5:
        raise ValueError("Wick and confirmation-close fractions are invalid")
    if not 555 <= c.entry_start_minute < c.entry_end_minute < c.square_off_minute <= 930:
        raise ValueError("Entry start must precede entry end and square-off within market hours")
    if c.min_history < max(c.atr_period + 1, 2 * c.pivot_bars + c.approach_bars + 1):
        raise ValueError("Minimum history cannot be shorter than indicator/pivot warmup")
    for key in ("min_price", "zone_width_pct", "zone_min_strength", "wick_body_ratio", "reward_risk", "max_risk_pct", "quote_max_age_seconds", "confirmation_max_age_seconds", "spread_max_pct"):
        if not math.isfinite(getattr(c, key)) or getattr(c, key) <= 0: raise ValueError(f"{key} must be positive")
    for key in ("min_history", "context_min_history", "pivot_bars", "zone_lookback", "zone_max_count", "approach_bars", "atr_period", "max_positions", "quote_max_age_seconds", "confirmation_max_age_seconds", "entry_start_minute", "entry_end_minute", "square_off_minute"):
        if not isinstance(getattr(c, key), int) or getattr(c, key) < 1: raise ValueError(f"{key} must be a positive integer")
    for key in ("zone_tolerance_atr", "approach_min_atr", "stop_atr_buffer", "max_entry_drift_pct", "cost_per_lot"):
        if not math.isfinite(getattr(c, key)) or getattr(c, key) < 0: raise ValueError(f"{key} must be nonnegative")
    if c.context_min_history < 2*c.pivot_bars+1: raise ValueError("Hourly history must cover confirmed pivots")
    if c.zone_lookback < max(c.min_history,c.context_min_history): raise ValueError("Zone lookback must cover minimum history")
    return c


def normalize_minutes(rows, now):
    out = {}
    for row in rows:
        try:
            t = stamp(row.get("time", row.get("ts")))
            values = {k: float(row[k]) for k in ("open", "high", "low", "close")}
            if any(not math.isfinite(v) or v <= 0 for v in values.values()): continue
            if not values["low"] <= min(values["open"], values["close"]) <= max(values["open"], values["close"]) <= values["high"]: continue
            if t.second or t.microsecond or t > now or not 555 <= t.hour * 60 + t.minute < 930: continue
            out[t] = {"time": t.isoformat(), **values, "volume": float(row.get("volume") or 0)}
        except (ValueError, TypeError, KeyError): continue
    return [out[t] for t in sorted(out)]


def completed15(rows, now):
    return completed_bars(rows,now,minutes=15,source_minutes=5)


def completed_bars(rows, now, *, minutes=60, source_minutes=5):
    """Session-anchored bars with every source interval present; no short final hour."""
    normalized = normalize_minutes(rows, now)
    groups = {}
    for b in normalized:
        t = stamp(b["time"]); offset = (t.hour * 60 + t.minute - 555) % minutes
        start = t - timedelta(minutes=offset)
        groups.setdefault(start, {})[t] = b
    result = []
    for start, parts in sorted(groups.items()):
        end = start + timedelta(minutes=minutes)
        if end > now or end.date()!=start.date() or end.hour*60+end.minute>930 or any(start + timedelta(minutes=i) not in parts for i in range(0,minutes,source_minutes)): continue
        bars = [parts[start + timedelta(minutes=i)] for i in range(0,minutes,source_minutes)]
        result.append({"time": start.isoformat(), "end": end.isoformat(), "open": bars[0]["open"],
                       "high": max(b["high"] for b in bars), "low": min(b["low"] for b in bars),
                       "close": bars[-1]["close"], "volume": sum(b["volume"] for b in bars)})
    return result


def atr(bars, period):
    if len(bars) < period + 1: return None
    ranges = [max(b["high"] - b["low"], abs(b["high"] - bars[i-1]["close"]), abs(b["low"] - bars[i-1]["close"])) for i, b in enumerate(bars) if i]
    value = sum(ranges[:period]) / period
    for v in ranges[period:]: value = (value * (period-1) + v) / period
    return value if value > 0 else None


def fresh(q, now, c):
    from app.services.paper_execution import fresh as checked, observation
    observation(q, now)
    return checked(q,now,c.quote_max_age_seconds,report=True)


def book(q, now, c, quantity, direction, entry):
    from app.services.paper_execution import price
    return price(q, now, side='ask' if (direction == 1) == entry else 'bid', quantity=quantity,
                 max_age=c.quote_max_age_seconds, spread_pct=c.spread_max_pct if entry else None)


def evaluate_rejection(symbol, contract, prior, rejection, c, zones=None, *, context=None):
    """Zone input ends BEFORE rejection starts; never include its wick in pivots."""
    row = {"symbol": symbol, "status": "Unavailable", "checks": {}, "reasons": []}
    def check(key, passed, reason):
        row["checks"][key] = {"passed": passed, "reason": reason}
        if passed is not True: row["reasons"].append(reason)
    try: tick = float(contract.get("tick_size") or 0)
    except (TypeError, ValueError): tick = 0
    check("contract", bool(contract.get("instrument_key") and contract.get("lot_size") and tick > 0), "Exact current-month futures contract, lot size and tick required")
    check("history", len(prior) >= c.min_history, f"At least {c.min_history} completed earlier 15-minute futures candles required")
    # The hour containing the rejection is still forming at its start. It must
    # never influence the zones, even if the snapshot is evaluated later.
    hourly={}
    for b in context or []:
        try:
            start,end=stamp(b['time']),stamp(b['end'])
            if end-start==timedelta(hours=1) and end<=stamp(rejection['time']) and (start.hour*60+start.minute-555)%60==0 and 555<=start.hour*60+start.minute and end.hour*60+end.minute<=930:
                hourly[start]=b
        except (KeyError,ValueError,TypeError):continue
    context=[hourly[t] for t in sorted(hourly)]
    check("hourly_context",len(context)>=c.context_min_history,f"At least {c.context_min_history} completed 1-hour futures candles before rejection required for S/R zones")
    value = atr(prior, c.atr_period)
    check("atr", value is not None, "Wilder ATR uses only candles completed before rejection")
    if row["reasons"]: return [], row
    height = rejection["high"] - rejection["low"]
    body = abs(rejection["close"] - rejection["open"])
    check("price", rejection["close"] >= c.min_price, f"Futures price must be at least ₹{c.min_price:g}")
    if height <= 0:
        check("range", False, "Rejection candle must have positive range")
        return [], row
    zones = zones if zones is not None else calculate_sr_zones(context[-c.zone_lookback:], context[-1]["close"], pivot_period=c.pivot_bars,
                loopback_period=c.zone_lookback, channel_width_pct=c.zone_width_pct, min_strength=c.zone_min_strength, max_zones=c.zone_max_count)
    upper = rejection["high"] - max(rejection["open"], rejection["close"])
    lower = min(rejection["open"], rejection["close"]) - rejection["low"]
    candidates = []; row["direction_checks"] = {}
    for direction, side in ((1, "LONG"), (-1, "SHORT")):
        checks = copy.deepcopy(row["checks"])
        wick = lower if direction == 1 else upper
        opposite = upper if direction == 1 else lower
        move = -direction * (prior[-1]["close"] - prior[-1-c.approach_bars]["close"])
        relevant = []
        for raw in zones:
            z = asdict(raw) if not isinstance(raw, dict) else dict(raw)
            near = (rejection["low"] <= z["top"] + c.zone_tolerance_atr * value and rejection["close"] > z["top"] and prior[-1]["close"] >= z["bottom"]) if direction == 1 else (rejection["high"] >= z["bottom"] - c.zone_tolerance_atr * value and rejection["close"] < z["bottom"] and prior[-1]["close"] <= z["top"])
            if near: relevant.append(z)
        checks.update({
            "side_enabled": {"passed": c.long_enabled if direction == 1 else c.short_enabled, "reason": f"{side.title()} direction enabled"},
            "rejection_body": {"passed": body / height <= c.rejection_body_max, "reason": f"Rejection body ≤ {c.rejection_body_max:.0%} of range"},
            "rejection_wick": {"passed": wick >= c.wick_body_ratio * max(body, tick) and wick / height >= c.wick_range_min and wick > opposite, "reason": f"Directional wick ≥ {c.wick_body_ratio:g}× body, ≥ {c.wick_range_min:.0%} of range and larger than opposite wick"},
            "approach": {"passed": move >= c.approach_min_atr * value, "reason": f"Price approaches the zone over {c.approach_bars} earlier bars by ≥ {c.approach_min_atr:g} ATR"},
            "zone": {"passed": bool(relevant), "reason": "Rejection wick tests a previously confirmed zone and closes back outside it"},
        })
        row["direction_checks"][side] = checks
        if all(x["passed"] is True for x in checks.values()):
            zone = min(relevant, key=lambda z: abs((rejection["low"] if direction == 1 else rejection["high"]) - (z["top"] if direction == 1 else z["bottom"])))
            raw_stop = rejection["low"] - c.stop_atr_buffer * value if direction == 1 else rejection["high"] + c.stop_atr_buffer * value
            stop = math.floor(raw_stop / tick) * tick if direction == 1 else math.ceil(raw_stop / tick) * tick
            key = ident(SCANNER, contract["instrument_key"], rejection["time"], side)
            candidates.append({"setup_id": key, "symbol": symbol, "side": side, "direction": direction,
                "status": "Watching", "contract": copy.deepcopy(contract), "rejection": copy.deepcopy(rejection),
                "zone": {**zone, "known_at": context[-1]["end"], "timeframe":"1h"}, "atr": value, "stop_price": round(stop, 8),
                "context_timeframe":"1h", "context_candles":copy.deepcopy(context[-c.zone_lookback:]),
                "parameters": asdict(c), "settings_version": fingerprint(c), "version": VERSION,
                "rejection_at": rejection["time"], "checks": checks, "reasons": [], "timeframe": "15m"})
    if not candidates:
        best = max(row["direction_checks"].values(), key=lambda group: sum(x["passed"] is True for x in group.values()))
        row["checks"] = best; row["reasons"] = [x["reason"] for x in best.values() if x["passed"] is not True]
    row.update(status="Watching" if candidates else "No setup", reason="Valid rejection; waiting for next completed confirmation candle" if candidates else "No qualifying support/resistance rejection on the latest completed candle")
    return candidates, row


def confirm(setup, bars, now):
    c = Settings(**setup["parameters"]); d = setup["direction"]
    expected = stamp(setup["rejection"]["end"])
    b = next((b for b in bars if stamp(b["time"]) == expected and stamp(b["end"]) <= now), None)
    if b is None:
        if now >= expected + timedelta(minutes=15):
            setup.update(status="Expired", reason="Required next 15-minute confirmation candle is missing")
        return
    r = setup["rejection"]; height = b["high"] - b["low"]
    passed = height > 0 and d * (b["close"] - b["open"]) > 0 and abs(b["close"] - b["open"]) / height >= c.confirmation_body_min
    extreme = (b["high"] - b["close"]) / height if d == 1 and height else (b["close"] - b["low"]) / height if height else 1
    passed = passed and extreme <= c.confirmation_close_fraction and d * (b["close"] - (r["high"] if d == 1 else r["low"])) > 0
    setup["checks"]["confirmation"] = {"passed": bool(passed), "reason": f"Next candle closes beyond rejection extreme, body ≥ {c.confirmation_body_min:.0%}, close in outer {c.confirmation_close_fraction:.0%}"}
    setup["confirmation"] = copy.deepcopy(b)
    setup["confirmation_at"] = b["time"]
    if not passed: setup.update(status="Rejected", reason="Next completed candle did not confirm the rejection"); return
    if now - stamp(b["end"]) > timedelta(seconds=c.confirmation_max_age_seconds):
        setup.update(status="Expired", reason="Confirmation was first observed too late; no retrospective entry"); return
    setup.update(status="Armed", armed_at=now.isoformat(), expires_at=(stamp(b["end"]) + timedelta(minutes=15)).isoformat(),
                 entry_trigger=b["high"] if d == 1 else b["low"], previous_price=b["close"], reason="Confirmed; waiting for a fresh break of the confirmation candle")


def advance(state, snapshots, now, c=Settings(), *, trading_day=True):
    state = copy.deepcopy(state or {}); now = stamp(now); validate(c)
    for key in ("setups", "evaluations"): state.setdefault(key, {})
    for key in ("open_positions", "closed_trades", "events"): state.setdefault(key, [])
    clock = now.hour * 60 + now.minute
    for setup in state["setups"].values():
        if setup["status"] in ("Watching", "Armed") and setup.get('version')!=VERSION:
            setup.update(status="Expired",reason="Entry rules updated: new setups require completed 1-hour S/R context")
        if setup["status"] in ("Watching", "Armed") and (stamp(setup["rejection_at"]).date() != now.date() or clock >= Settings(**setup["parameters"]).entry_end_minute):
            setup.update(status="Expired", reason="Session or entry window ended; no delayed entry")
    # Exits always precede admission. Stored levels/costs remain unchanged.
    for p in list(state["open_positions"]):
        snap = snapshots.get(p["symbol"], {}); q = (snap.get("quotes") or {}).get(p["futures_instrument_key"], {})
        frozen = Settings(**p["parameters"]); d = p["direction"]
        exit_price = book(q, now, frozen, p["quantity"], d, False)
        p["price_stale"] = exit_price is None
        if exit_price is not None:
            gross = d * (exit_price - p["entry_price"]) * p["quantity"]
            p.update(ltp=exit_price, last_price=exit_price, gross_pnl=gross, net_pnl=gross-p["cost"], pnl_inr=gross-p["cost"],
                     trade_return_pct=d * (exit_price / p["entry_price"] - 1) * 100, change_pct=q.get("daily_change_pct"), daily_change_pct=q.get("daily_change_pct"))
        reason = p.get("pending_exit_reason")
        if c.kill_switch: reason = reason or "ADMIN_KILL"
        if now.date().isoformat() > p["entry_at"][:10] or clock >= frozen.square_off_minute: reason = reason or "15:15_SQUARE_OFF"
        if exit_price is not None:
            if d * (exit_price - p["stop_price"]) <= 0: reason = reason or "STOP"
            elif d * (exit_price - p["target_1"]) >= 0: reason = reason or "TARGET_2R"
        if reason:
            p["pending_exit_reason"] = reason
            if exit_price is not None:
                p.update(status="closed", exit_at=now.isoformat(), exit_price=exit_price, exit_reason=reason, exit_quote=copy.deepcopy(q))
                state["open_positions"].remove(p); state["closed_trades"].append(p)
                if p["setup_id"] in state["setups"]:
                    state["setups"][p["setup_id"]].update(status="Closed", reason=f"Position closed: {reason}; setup remains consumed")
                state["events"].append({"id": ident(p["trade_id"], "closed"), "type": "closed", "trade_id": p["trade_id"], "time": now.isoformat()})
    for symbol, snap in sorted(snapshots.items()):
        bars = snap.get("bars", []); contract = snap.get("contract") or {}
        if not bars or snap.get("error"):
            state["evaluations"][symbol] = {"symbol": symbol, "status": "Unavailable", "reason": snap.get("error") or "Completed futures candles unavailable"}
            continue
        latest = bars[-1]
        if stamp(latest["time"]).date() != now.date(): continue
        for index in range(max(0, len(bars)-2), len(bars)):
            r = bars[index]
            if stamp(r["time"]).date() != now.date(): continue
            found, evaluation = evaluate_rejection(symbol, contract, bars[:index], r, c, snap.get("zones"),context=snap.get('context_bars'))
            state["evaluations"][symbol] = evaluation
            for setup in found:
                state["setups"].setdefault(setup["setup_id"], setup)
        for setup in [s for s in state["setups"].values() if s["symbol"] == symbol and s["status"] in ("Watching", "Armed")]:
            frozen = Settings(**setup["parameters"])
            if stamp(setup["rejection_at"]).date() != now.date(): setup.update(status="Expired", reason="Prior-session setup expired"); continue
            if setup["status"] == "Watching": confirm(setup, bars, now)
            if setup["status"] != "Armed": continue
            if now >= stamp(setup["expires_at"]): setup.update(status="Expired", reason="Confirmation break window expired"); continue
            key = setup["contract"]["instrument_key"]; q = (snap.get("quotes") or {}).get(key, {})
            if not fresh(q, now, frozen): setup["reason"] = "Fresh futures quote unavailable"; continue
            try: price = float(q["ltp"])
            except (ValueError, TypeError, KeyError): continue
            d, trigger = setup["direction"], setup["entry_trigger"]
            if not math.isfinite(price) or price <= 0: continue
            observed = stamp(q["quoted_at"])
            if observed <= stamp(setup.get("last_quote_at") or setup["confirmation"]["end"]): continue
            setup["last_quote_at"] = observed.isoformat()
            if d * (price / trigger - 1) * 100 > frozen.max_entry_drift_pct:
                setup.update(status="Missed", reason="Price moved beyond the entry tolerance; do not chase"); continue
            crossed = d * (price-trigger) > 0 and d * (setup["previous_price"]-trigger) <= 0
            setup["previous_price"] = price
            if not crossed: continue
            # A break is consumed even when liquidity/capacity blocks admission.
            setup["status"] = "Rejected"
            first = next((m for m in snap.get("minutes", []) if stamp(m["time"]) == stamp(setup["confirmation"]["end"])), None)
            if first is None or d * (float(first["open"])-trigger) > 0:
                setup["reason"] = "New candle gapped beyond the trigger or its opening price is unavailable"; continue
            if not trading_day or not c.enabled or c.kill_switch or not (c.long_enabled if d == 1 else c.short_enabled) or not frozen.entry_start_minute <= clock < frozen.entry_end_minute:
                setup["reason"] = "Paper entry disabled or exchange entry window closed"; continue
            if len(state["open_positions"]) >= c.max_positions:
                setup["reason"] = f"{c.max_positions}-slot capacity full; fresh signal consumed, not queued"; continue
            if any(p["symbol"] == symbol for p in state["open_positions"]):
                setup["reason"] = "This symbol already has an open position"; continue
            if any(p.get("price_stale") or p.get("pending_exit_reason") for p in state["open_positions"]):
                setup["reason"] = "An existing position has a stale mark or pending exit"; continue
            qty = int(setup["contract"]["lot_size"]); fill = book(q, now, frozen, qty, d, True)
            if fill is None:
                setup["reason"] = "Fresh executable futures bid/ask, spread or one-lot depth unavailable"; continue
            risk = d * (fill-setup["stop_price"])
            if risk <= 0 or risk / fill * 100 > frozen.max_risk_pct or d * (fill/trigger-1)*100 > frozen.max_entry_drift_pct:
                setup["reason"] = "Executable price exceeds the risk or entry-drift limit"; continue
            tick = setup["contract"]["tick_size"]
            raw_target = fill + d * frozen.reward_risk * risk
            target = round((math.ceil(raw_target/tick) if d == 1 else math.floor(raw_target/tick)) * tick, 8)
            setup.update(status="Entered", reason="Fresh futures confirmation break; one-lot paper entry recorded", target_1=target)
            setup["checks"]["admission"] = {"passed": True, "reason": "Fresh post-confirmation cross, entry window, gap/drift, one-lot depth, spread, capacity and risk checks passed"}
            p = {"trade_id": setup["setup_id"], "setup_id": setup["setup_id"], "symbol": symbol, "side": setup["side"], "direction": d,
                 "status": "open", "entry_at": now.isoformat(), "entry_price": fill, "entry_trigger": trigger,
                 "stop_price": setup["stop_price"], "target_1": target, "target_price": target,
                 "quantity": qty, "lot_size": qty, "lots": 1, "cost": frozen.cost_per_lot, "cost_basis": "round_trip_per_futures_lot",
                 "futures_instrument_key": key, "futures_contract": setup["contract"]["contract"], "futures_expiry": setup["contract"]["expiry"],
                 "parameters": setup["parameters"], "settings_version": setup["settings_version"], "version": VERSION,
                 "signal_at_entry": copy.deepcopy(setup), "entry_quote": copy.deepcopy(q), "zone": setup["zone"], "rejection_at": setup["rejection_at"], "confirmation_at": setup["confirmation_at"],
                 "ltp": fill, "last_price": fill, "gross_pnl": 0, "net_pnl": -frozen.cost_per_lot, "pnl_inr": -frozen.cost_per_lot,
                 "trade_return_pct": 0, "price_stale": False, "execution_basis": "futures", "timeframe": "15m", "context_timeframe":"1h"}
            state["open_positions"].append(p); setup.update(status="Entered", reason="Fresh futures confirmation break; one-lot paper entry recorded", target_1=target)
            state["events"].append({"id": ident(p["trade_id"], "opened"), "type": "opened", "trade_id": p["trade_id"], "time": now.isoformat()})
    for setup in state["setups"].values():
        setup["reasons"] = [setup.get("reason")] if setup.get("reason") else []
        if setup["status"] in ("Rejected", "Missed", "Expired"):
            setup["checks"]["admission"] = {"passed": False, "reason": setup.get("reason", "Signal consumed")}
    state["updated_at"] = now.isoformat()
    return state
