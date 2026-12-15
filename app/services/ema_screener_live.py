"""Thirty-minute daily-EMA observations in the existing read-model worker."""

import math
import sqlite3
from collections import Counter
from datetime import datetime, time, timedelta

from sqlalchemy import select, text

from app.db import SessionLocal
from app.models import AppRuntimeState, StrategyReadModel

from .ema_screener import IDENTITY, PERIODS, RULE_VERSION, TOLERANCE, bullish_bounce, signal_fields, state_label
from .market_data_store import IST

STATE = "ema:intraday-check:v1"
INTERVAL = 1800
FRESH_SECONDS = 120
_NEXT = None
_DAILY_NEXT = None


def refresh_completed(now=None):
    """Reuse Lite's read-model job; at most one saved-data check per 15 minutes."""
    global _DAILY_NEXT
    now=(now or datetime.now(IST)).astimezone(IST)
    if now.time()<time(18) or _DAILY_NEXT and now<_DAILY_NEXT:return False
    _DAILY_NEXT=now+timedelta(minutes=15)
    from .ema_screener import prepare
    return prepare(now)


def session_slot(now):
    from .cash_analysis_calendar import build
    from .market_hours import saved_exchange_holidays

    local = now.astimezone(IST)
    if not time(9, 15) <= local.time() < time(15, 30) or not build(saved_exchange_holidays()).session(local.date()):
        return None
    opened = datetime.combine(local.date(), time(9, 15), IST)
    slot = int((local - opened).total_seconds() // INTERVAL)
    return slot, min(
        opened + timedelta(seconds=(slot + 1) * INTERVAL), datetime.combine(local.date(), time(15, 30), IST)
    )


def positive(value):
    return value if type(value) in (int, float) and math.isfinite(value) and value > 0 else None


def observation(node, key, now):
    from .market_quote_timestamp import quote_timestamp

    if (
        not isinstance(node, dict)
        or node.get("instrument_token") != key
        or node.get("paper_observation")
        or node.get("source") == "manual_current_price"
    ):
        return None
    stamp = quote_timestamp(node.get("timestamp"))
    at = datetime.fromisoformat(stamp).astimezone(IST) if stamp else None
    traded = quote_timestamp(node.get("last_trade_time"))
    if node.get("last_trade_time") is not None:
        last_trade = datetime.fromisoformat(traded).astimezone(IST) if traded else None
        if not last_trade or last_trade.date() != now.astimezone(IST).date() or last_trade > now:
            return None
    price = positive(node.get("last_price"))
    ohlc = node.get("ohlc") or {}
    low, high, opened = [positive(ohlc.get(k)) for k in ("low", "high", "open")]
    if not at or at.date() != now.astimezone(IST).date() or not 0 <= (now - at).total_seconds() <= FRESH_SECONDS:
        return None
    if not all((price, low, high, opened)) or not low <= price <= high or not low <= opened <= high:
        return None
    return {"price": price, "low": low, "high": high, "open": opened, "at": stamp}


def match(reference, quote, now):
    """Today's provisional close updates each prior daily EMA once, never per tick."""
    close, low, previous = quote["price"], quote["low"], reference["close"]
    values, matches = {}, {}
    for p in PERIODS:
        prior = positive(reference.get("emas", {}).get(str(p)))
        if prior is None:
            values.update({f"EMA {p}": None, f"Distance {p} %": None, f"EMA {p} state": "Unavailable"})
            continue
        current = prior + (close - prior) * 2 / (p + 1)
        distance = (close / current - 1) * 100
        near = abs(distance) <= TOLERANCE + 1e-9
        bounce = bullish_bounce(previous, prior, low, close, current)
        values.update(
            {
                f"EMA {p}": current,
                f"Distance {p} %": distance,
                f"EMA {p} state": state_label(p, close, current, near, bounce),
            }
        )
        if near or bounce:
            matches[str(p)] = {"near": near, "bounce": bounce}
    if not matches:
        return None
    day = str(now.astimezone(IST).date())
    return {
        **values,
        **signal_fields(quote["at"]),
        "ema_matches": matches,
        "EMA matches": " · ".join(values[f"EMA {p} state"] for p in matches),
        "Signal basis": "Intraday snapshot",
        "Signal date": day,
        "Observed at": quote["at"],
        "Day open": quote["open"],
        "Day high": quote["high"],
        "Day low": quote["low"],
        "price": close,
        "change_pct": (close / previous - 1) * 100,
        "signal_at": quote["at"],
    }


def refresh(now=None, *, factory=None, client_factory=None, clock=None):
    global _NEXT
    clock = clock or ((lambda: now) if now is not None else (lambda: datetime.now(IST)))
    now = (now or datetime.now(IST)).astimezone(IST)
    if _NEXT and now < _NEXT:
        return False
    slot = session_slot(now)
    if not slot:
        return False
    factory = factory or SessionLocal
    _NEXT = slot[1]  # Includes failures: never turn a missing provider into a tight retry loop.
    with factory() as db, db.begin():
        if db.bind.dialect.name == "postgresql" and not db.scalar(
            text("SELECT pg_try_advisory_xact_lock(hashtext(:key))"), {"key": STATE}
        ):
            return False
        record = db.get(AppRuntimeState, STATE)
        saved = record.payload or {} if record else {}
        if (saved.get("session"), saved.get("slot"), saved.get("rules")) == (str(now.date()), slot[0], RULE_VERSION):
            return False
        claim = {
            "session": str(now.date()),
            "slot": slot[0],
            "rules": RULE_VERSION,
            "started_at": now.isoformat(),
            "slot_end": slot[1].isoformat(),
            "next_update_at": (now + timedelta(seconds=60)).isoformat(),
            "phase": "running",
        }
        if record:
            record.payload = claim
            record.updated_at = now
        else:
            db.add(AppRuntimeState(key=STATE, payload=claim, updated_at=now))
    from .cash_analysis_calendar import build
    from .ema_screener import prepare
    from .market_hours import saved_exchange_holidays

    cutoff = str(build(saved_exchange_holidays()).completed(now))
    prepare(now)  # Cheap revision check; late repairs/mapping changes rebuild saved references only when needed.
    with factory() as db:
        metadata = (
            db.scalar(select(StrategyReadModel.metadata_json).where(StrategyReadModel.strategy_id == IDENTITY)) or {}
        )
    references = metadata.get("ema_reference") or {} if metadata.get("reference_session") == cutoff else {}
    from .market_data_store import STORE
    from .terminal_snapshots import publish
    from .terminal_universes import constituents
    from .upstox_client import UpstoxClient

    symbols, _ = constituents("nifty500")
    wanted = {s: r for s, r in references.items() if any(positive(v) for v in r.get("emas", {}).values())}
    pending = {s: "daily EMA reference unavailable" for s in symbols if s not in wanted}
    rows, explanations = [], {}
    client = (client_factory or UpstoxClient)()
    items = list(wanted.items())
    for offset in range(0, len(items), 100):
        batch = items[offset : offset + 100]
        keys = [ref["instrument_key"] for _, ref in batch]
        try:
            nodes = STORE.quote_nodes(keys, max_age=FRESH_SECONDS)
        except (OSError, RuntimeError, sqlite3.Error):
            nodes = {}
        nodes = {key: node for key, node in nodes.items() if observation(node, key, clock())}
        missing = [key for key in keys if key not in nodes]
        if missing and client.is_authenticated():
            try:
                # Same account-wide coordinator/budgets, no demand registration,
                # history, order endpoint, extra thread or raw quote archive.
                response = client._request("GET", "/market-quote/quotes", params={"instrument_key": ",".join(missing)})
                nodes.update(
                    {
                        str(n.get("instrument_token") or key): n
                        for key, n in (response.get("data") or {}).items()
                        if isinstance(n, dict)
                    }
                )
            except Exception:
                for symbol, _ in items[offset:]:
                    pending[symbol] = "shared quote request unavailable or budget deferred"
                break
        for symbol, ref in batch:
            checked_at = clock()
            quote = observation(nodes.get(ref["instrument_key"]), ref["instrument_key"], checked_at)
            if quote is None:
                pending[symbol] = "fresh cash session quote unavailable"
                continue
            found = match(ref, quote, checked_at)
            explanations[symbol] = (
                found["EMA matches"] if found else "No EMA proximity or bullish bounce at this observation"
            )
            if found:
                rows.append({"symbol": symbol, "setup_id": f"{symbol}:{now.date()}", **found})
    rows.sort(key=lambda row: (-row["signal_order"], row["symbol"]))
    explanations.update(pending)
    diagnostics = {
        "as_of": str(now.date()),
        "intraday": True,
        "complete": False,
        "universe_total": len(symbols),
        "eligible": len(symbols),
        "evaluated": len(symbols) - len(pending),
        "pending_count": len(pending),
        "pending": dict(sorted(pending.items())[:5]),
        "counts": dict(Counter(pending.values())),
    }
    with factory() as db, db.begin():
        publish(
            IDENTITY,
            {
                **metadata,
                "as_of": str(now.date()),
                "watchlist": rows,
                "source_at": clock().isoformat(),
                "status": "partial",
                "signal_basis": "Intraday snapshot",
                "screener_diagnostics": diagnostics,
                "stock_explanations": explanations,
            },
            db=db,
        )
        state = db.get(AppRuntimeState, STATE)
        state.payload = {**claim, "phase": "ready", "next_update_at": slot[1].isoformat()}
        state.updated_at = now
    return True
