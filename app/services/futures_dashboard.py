from __future__ import annotations

from app.services.paper_execution import paper_cycle


import uuid


from datetime import date, datetime, timedelta, timezone


from typing import Any, Iterable, Mapping


import threading


import time


from app.services.instrument_master import STOCK_SYMBOL_ALIASES, get_master_rows


from app.services.market_hours import is_market_hours, now_ist


from app.services.growth_momentum_15 import scan_growth_momentum_15


from app.services.fo_scanner import filter_fo_stock_results


from app.services.runtime_state import get_runtime_state


from app.services.futures_dashboard_store import load_fno_state, save_fno_state


def _number(value: Any) -> float | None:
    try:
        return round(float(value), 2)
    except (TypeError, ValueError):
        return None


def _as_date(value: Any) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    try:
        if text.replace(".", "", 1).isdigit():
            timestamp = float(text)
            if timestamp > 10_000_000_000:
                timestamp /= 1000
            return datetime.fromtimestamp(timestamp, timezone.utc).date()
    except (TypeError, ValueError, OSError, OverflowError):
        pass
    for fmt in ("%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y", "%Y-%m-%dT%H:%M:%S"):
        try:
            return datetime.strptime(text[:19], fmt).date()
        except ValueError:
            continue
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).date()
    except ValueError:
        return None


def _symbol_variants(symbol: Any) -> set[str]:
    raw = str(symbol or "").strip().upper()
    values = {raw, raw.replace("-", " "), raw.replace("-", ""), raw.replace("&", "AND")}
    alias = STOCK_SYMBOL_ALIASES.get(raw)
    if alias:
        values.update({alias.upper(), alias.upper().replace("-", " "), alias.upper().replace("-", "")})
    return {value for value in values if value}


def _contract_kind(row: Mapping[str, Any]) -> str:
    return " ".join(str(row.get(key) or "").upper() for key in ("instrument_type", "instrumentType", "option_type", "optionType"))


def _instrument_key(row: Mapping[str, Any]) -> str | None:
    value = row.get("instrument_key") or row.get("instrumentKey") or row.get("instrument_token")
    return str(value) if value else None


def _lot_size(row: Mapping[str, Any]) -> int | None:
    try:
        value = int(float(row.get("lot_size") or row.get("lotSize") or 0))
        return value if value > 0 else None
    except (TypeError, ValueError):
        return None


def _strike(row: Mapping[str, Any]) -> float | None:
    return _number(row.get("strike_price") or row.get("strikePrice"))


def _contract_label(row: Mapping[str, Any], symbol: str, expiry: date, kind: str, strike: float | None = None) -> str:
    label = row.get("trading_symbol") or row.get("tradingSymbol") or row.get("symbol")
    if label:
        return str(label)
    suffix = f" {strike:g} {kind}" if strike is not None else f" {kind}"
    return f"{symbol.upper()} {expiry.strftime('%b%y').upper()}{suffix}"


_FO_INDEX: dict[str, Any] = {"day": None, "by_variant": {}}


_FO_INDEX_LOCK = threading.Lock()


_SAVED_FO_LOTS = {"rows": None, "day": None, "sizes": {}}


_SAVED_FO_LOTS_LOCK = threading.Lock()


def stored_stock_future_lot_size(symbol, stored=None):
    """Display-only lot lookup from the saved catalogue; never warms/downloads it.

    Index the small futures subset once per catalogue version/session, rather
    than walking the complete options catalogue for each Dashboard position.
    This matches the current-month/next-listed fallback used by D-Breakout.
    """
    from .instrument_master import _stored_snapshot
    rows = _stored_snapshot(warm=False).get("rows") or ()
    day = now_ist().date()
    with _SAVED_FO_LOTS_LOCK:
        if _SAVED_FO_LOTS["rows"] is not rows or _SAVED_FO_LOTS["day"] != day:
            nearest = {}
            for row in rows:
                if row.get("segment") not in {"NSE_FO", "BSE_FO"} or "FUT" not in _contract_kind(row):
                    continue
                expiry = _as_date(row.get("expiry") or row.get("expiry_date") or row.get("expiryDate"))
                if not expiry or expiry < day or not _instrument_key(row):
                    continue
                names = set().union(*(_symbol_variants(row.get(k)) for k in ("underlying_symbol", "asset_symbol", "name", "symbol")))
                for name in names:
                    if name not in nearest or expiry < nearest[name][0]:
                        nearest[name] = (expiry, _lot_size(row))
            _SAVED_FO_LOTS.update(rows=rows, day=day, sizes=nearest)
        candidates = [_SAVED_FO_LOTS["sizes"][name] for name in _symbol_variants(symbol) if name in _SAVED_FO_LOTS["sizes"]]
        size = min(candidates, key=lambda item: item[0])[1] if candidates else None
    if size and size > 1:
        return size
    try:
        return int(float(stored)) if stored is not None and int(float(stored)) > 1 else None
    except (TypeError, ValueError, OverflowError):
        return None


def _fo_rows_by_variant() -> dict[str, list[tuple[date, Mapping[str, Any]]]]:
    """F&O contracts grouped by every underlying-name variant, built once per instrument-master day.

    Scanning the full master per lookup cost ~0.5 s each (1.4M variant checks); this
    makes each lookup a dictionary hit with identical matching rules.
    """
    day = now_ist().date()
    from app.services.instrument_master import display_mode
    if display_mode():
        if _FO_INDEX['day']==day and _FO_INDEX['by_variant']:return _FO_INDEX['by_variant']
        result={}
        for row in get_master_rows():
            if row.get('segment') not in ('NSE_FO','BSE_FO'):continue
            expiry=_as_date(row.get('expiry') or row.get('expiry_date') or row.get('expiryDate'))
            if not expiry or not _instrument_key(row):continue
            for name in set().union(*(_symbol_variants(row.get(k)) for k in ('underlying_symbol','asset_symbol','name','symbol'))):result.setdefault(name,[]).append((expiry,row))
        return result
    with _FO_INDEX_LOCK:
        if _FO_INDEX["day"] == day and _FO_INDEX['by_variant']:
            return _FO_INDEX["by_variant"]
        by_variant: dict[str, list[tuple[date, Mapping[str, Any]]]] = {}
        try:
            master = get_master_rows()
        except Exception:
            master = []
        for row in master:
            if not isinstance(row, Mapping) or str(row.get("segment") or "").upper() not in {"NSE_FO", "BSE_FO"}:
                continue
            expiry = _as_date(row.get("expiry") or row.get("expiry_date") or row.get("expiryDate"))
            if expiry is None or not _instrument_key(row):
                continue
            names: set[str] = set()
            for key in ("underlying_symbol", "asset_symbol", "name", "symbol"):
                names.update(_symbol_variants(row.get(key)))
            for name in names:
                by_variant.setdefault(name, []).append((expiry, row))
        if by_variant:_FO_INDEX.update(day=day, by_variant=by_variant)
        return by_variant


def _derivative_rows(symbol: str, as_of: date | None = None) -> list[tuple[date, Mapping[str, Any]]]:
    """Read usable stock derivative rows from the current instrument master."""
    as_of = as_of or now_ist().date()
    index = _fo_rows_by_variant()
    seen: set[int] = set()
    rows: list[tuple[date, Mapping[str, Any]]] = []
    for name in _symbol_variants(symbol):
        for expiry, row in index.get(name, ()):
            if expiry >= as_of and id(row) not in seen:
                seen.add(id(row))
                rows.append((expiry, row))
    return rows


def resolve_stock_future(symbol: str, as_of: date | None = None, *, after_expiry: date | None = None) -> dict[str, Any] | None:
    """Resolve a stock future.

    New entries require a contract expiring in the current calendar month.  A
    rollover explicitly chooses the next listed expiry after the old future;
    this prevents silently opening next-month contracts as a fresh entry.
    """
    as_of = as_of or now_ist().date()
    candidates: list[tuple[date, Mapping[str, Any]]] = []
    for expiry, row in _derivative_rows(symbol, as_of):
        kind = _contract_kind(row)
        if "FUT" not in kind:
            continue
        if after_expiry is not None:
            if expiry <= after_expiry:
                continue
        elif expiry.year != as_of.year or expiry.month != as_of.month:
            continue
        candidates.append((expiry, row))
    if not candidates:
        return None
    expiry, row = min(candidates, key=lambda item: item[0])
    return {
        "instrument_key": _instrument_key(row), "contract": _contract_label(row, symbol, expiry, "FUT"),
        "expiry": expiry.isoformat(), "lot_size": _lot_size(row), "symbol": symbol.upper(),
    }


def resolve_atm_protective_put(symbol: str, expiry: date, spot: float | None, *, as_of: date | None = None) -> dict[str, Any] | None:
    """Resolve the closest listed put with the same expiry as the futures leg."""
    puts: list[tuple[float, Mapping[str, Any]]] = []
    for candidate_expiry, row in _derivative_rows(symbol, as_of):
        if candidate_expiry != expiry:
            continue
        kind = _contract_kind(row)
        if not ("PE" in kind or "PUT" in kind):
            continue
        strike = _strike(row)
        if strike is None:
            continue
        puts.append((strike, row))
    if not puts:
        return None
    reference = float(spot) if spot else puts[0][0]
    strike, row = min(puts, key=lambda item: abs(item[0] - reference))
    return {
        "instrument_key": _instrument_key(row), "contract": _contract_label(row, symbol, expiry, "PE", strike),
        "expiry": expiry.isoformat(), "strike": strike, "lot_size": _lot_size(row), "symbol": symbol.upper(),
    }


QUOTE_TTL_SECONDS = 15


_QUOTES: dict[str, tuple[float, float | None]] = {}


def prefetch_quotes(instrument_keys: Iterable[str | None]) -> None:
    """One batched broker request for many contracts; _quote_ltp then reads it for QUOTE_TTL_SECONDS."""
    now = time.monotonic()
    wanted = sorted({k for k in instrument_keys if k and not (k in _QUOTES and now - _QUOTES[k][0] < QUOTE_TTL_SECONDS)})
    if not wanted:
        return
    # Remember misses too, so a failed or empty batch never falls back to one request per row
    # (that pattern triggered Upstox 429 rate limits).
    for key in wanted:
        _QUOTES[key] = (now, None)
    try:
        from app.services.upstox_client import UpstoxClient
        client = UpstoxClient()
        for start in range(0, len(wanted), 400):
            payload = client.get_market_quotes(wanted[start:start + 400]) or {}
            for node in (payload.get("data") or {}).values():
                price = _number(node.get("last_price")) if isinstance(node, Mapping) else None
                token = str(node.get("instrument_token") or "") if isinstance(node, Mapping) else ""
                if price is not None and token:
                    _QUOTES[token] = (now, price)
    except Exception:
        return


_FNO_EXPIRY_SESSION_CACHE: dict[tuple[str, str], date] = {}


def _daily_candles(instrument_key: str, start: date, end: date) -> list[dict[str, Any]]:
    """Read daily candles for expiry scheduling and missed-session recovery."""
    try:
        from app.services.instrument_master import display_mode
        if display_mode():
            from app.services.market_context_reads import daily_candles
            return daily_candles(instrument_key, start, end)
        from app.services.candle_cache import get_historical_candles_cached
        from app.services.chart_timeframes import candles_from_payload
        from app.services.upstox_client import UpstoxClient

        payload = get_historical_candles_cached(
            UpstoxClient(), instrument_key, "day", start.isoformat(), end.isoformat()
        )
        raw = ((payload or {}).get("data") or {}).get("candles") or []
        return candles_from_payload(raw)
    except Exception:
        return []


def _previous_market_session(
    expiry: date, instrument_key: str | None = None, *, as_of: date | None = None,
) -> date:
    """Get the last observed exchange session strictly before contract expiry.

    Broker daily candles account for exchange holidays.  A weekday fallback
    keeps paper lifecycle tests and deployments without historical access
    deterministic.
    """
    fallback = expiry - timedelta(days=1)
    while fallback.weekday() >= 5:
        fallback -= timedelta(days=1)
    today = as_of or now_ist().date()
    # Before the expected prior session, don't infer the schedule from the
    # latest candle: that candle is naturally several days old and would pull
    # the rebalance forward. On the expected session, assume it is open; a
    # later refresh can correct for a holiday using completed daily candles.
    if today <= fallback:
        return fallback
    if instrument_key:
        cache_key = (str(instrument_key), expiry.isoformat())
        cached = _FNO_EXPIRY_SESSION_CACHE.get(cache_key)
        if cached:
            return cached
        end = min(expiry - timedelta(days=1), today)
        candles = _daily_candles(instrument_key, expiry - timedelta(days=14), end)
        sessions = [_as_date(candle.get("time") or candle.get("ts")) for candle in candles]
        sessions = [day for day in sessions if day is not None and day < expiry]
        if sessions:
            result = max(sessions)
            if result <= today and (fallback - result).days <= 4:
                _FNO_EXPIRY_SESSION_CACHE[cache_key] = result
                return result
    return fallback


def _quote_ltp(instrument_key: str | None) -> float | None:
    """Best-effort broker quote for a hedge option; failure never opens a fake price."""
    if not instrument_key:
        return None
    cached = _QUOTES.get(instrument_key)
    if cached and time.monotonic() - cached[0] < QUOTE_TTL_SECONDS:
        return cached[1]  # may be None: a recent batch had no price for it
    try:
        from app.services.upstox_client import UpstoxClient
        payload = UpstoxClient().get_market_quote_payload(instrument_key)
    except Exception:
        return None
    nodes: list[Any] = [payload]
    if isinstance(payload, Mapping):
        nodes.extend([payload.get("data"), payload.get("data", {}).get(instrument_key) if isinstance(payload.get("data"), Mapping) else None])
    while nodes:
        node = nodes.pop(0)
        if isinstance(node, Mapping):
            for key in ("last_price", "lastPrice", "ltp", "close", "close_price"):
                value = _number(node.get(key))
                if value is not None:
                    return value
            nodes.extend(value for value in node.values() if isinstance(value, Mapping))
    return None


def _chain_price_index(results: Iterable[Mapping[str, Any]]) -> dict[str, dict[str, Any]]:
    prices: dict[str, dict[str, Any]] = {}
    for result in results:
        if not isinstance(result, Mapping):
            continue
        symbol = str(result.get("symbol") or "").upper()
        overview = result.get("chain_overview") if isinstance(result.get("chain_overview"), Mapping) else {}
        snapshot = overview.get("futures_snapshot") if isinstance(overview.get("futures_snapshot"), Mapping) else {}
        prices[symbol] = {
            "cash_last_price": _number(overview.get("spot_price")),
            "futures_last_price": _number(snapshot.get("futures_price")),
        }
    return prices


def _find_entry_candidates(state: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Return only explicitly approved cash-selection entries.

    A dashboard view must never convert every ranked stock into a derivative
    trade.  The monthly selector publishes actions with action=entry/buy/new,
    or a pending_entries list, and this lifecycle opens those precise rows.
    """
    candidates: list[dict[str, Any]] = []
    portfolio = state.get("portfolio") if isinstance(state.get("portfolio"), Mapping) else {}
    for source in portfolio.get("pending_entries") or []:
        if isinstance(source, Mapping):
            candidates.append(dict(source))
    report = state.get("report") if isinstance(state.get("report"), Mapping) else {}
    for source in report.get("actions") or []:
        if not isinstance(source, Mapping):
            continue
        if str(source.get("action") or "").lower() in {"entry", "buy", "new"}:
            candidates.append(dict(source))
    return candidates


def _open_position(candidate: Mapping[str, Any], prices: Mapping[str, Mapping[str, Any]], as_of: date) -> tuple[dict[str, Any] | None, str | None]:
    symbol = str(candidate.get("cash_symbol") or candidate.get("symbol") or "").upper()
    if not symbol:
        return None, "missing_cash_symbol"
    contract = resolve_stock_future(symbol, as_of)
    if contract is None:
        return None, "current_month_future_unavailable"
    from .paper_execution import live_quote
    from .fetcher import get_instrument_key
    clock=now_ist()
    if as_of!=clock.date():return None,'Historical or future paper entry date is not allowed'
    lots=int(candidate.get('lots') or 1)
    cash_entry,cash_proof=live_quote(get_instrument_key(symbol),clock)
    future_entry,future_proof=live_quote(contract['instrument_key'],clock,side='ask',quantity=int(contract['lot_size'])*lots)
    if cash_entry is None or future_entry is None:
        return None, "cash_or_future_quote_unavailable"
    expiry = _as_date(contract["expiry"])
    hedge = resolve_atm_protective_put(symbol, expiry, cash_entry, as_of=as_of) if expiry else None
    hedge_price,hedge_proof=live_quote(hedge['instrument_key'],clock,side='ask',quantity=int(hedge['lot_size'])*lots) if hedge else (None,None)
    if hedge and hedge_price is None:return None,'Protective put executable ask unavailable; no partial entry'
    clock=max([clock]+[datetime.fromisoformat(q['execution_at']) for q in (cash_proof,future_proof,hedge_proof) if q and q.get('execution_at')])
    from .paper_execution import price
    if (price(cash_proof,clock,key=get_instrument_key(symbol)) is None
            or price(future_proof,clock,key=contract['instrument_key'],side='ask',quantity=int(contract['lot_size'])*lots) is None
            or hedge and price(hedge_proof,clock,key=hedge['instrument_key'],side='ask',quantity=int(hedge['lot_size'])*lots) is None):
        return None,'Entry quote expired before all legs were observed; no partial entry'
    return {
        "position_id": uuid.uuid4().hex,
        "cash_symbol": symbol, "cash_entry_price": cash_entry, "cash_last_price": cash_entry,
        "futures_instrument_key": contract["instrument_key"], "futures_contract": contract["contract"],
        "futures_expiry": contract["expiry"], "futures_entry_price": future_entry, "futures_last_price": future_entry,
        "lot_size": contract["lot_size"], "lots": int(candidate.get("lots") or 1),
        "review_date": as_of.isoformat(),
        "entry_at": clock.isoformat(), "signal_at":candidate.get("entry_at") or candidate.get("entry_date"), "future_entry_quote":future_proof, "cash_entry_quote":cash_proof,
        "status": "Open", "execution": "current_month_stock_future",
        "hedge_type": "ATM protective put", "hedge_status": "Open" if hedge else "Unavailable",
        "hedge_instrument_key": hedge.get("instrument_key") if hedge else None,
        "hedge_contract": hedge.get("contract") if hedge else None, "hedge_expiry": hedge.get("expiry") if hedge else None,
        "hedge_strike": hedge.get("strike") if hedge else None, "hedge_lot_size": hedge.get("lot_size") if hedge else None,
        "hedge_entry_price": hedge_price, "hedge_last_price":hedge_price, "hedge_entry_quote":hedge_proof,
        "cash_selection_reason": candidate.get("reason") or candidate.get("entry_reason"),
    }, None


def _publish_monthly_candidate_review_if_due(
    results: list[dict[str, Any]], as_of: date, *, force: bool = False,
) -> dict[str, Any]:
    """Publish a paper selection without adding positions mid-cycle.

    A live portfolio is reshuffled only by the expiry-eve rebalance. This
    prevents a second batch being added at the start of a month while the
    preceding month's futures are still active.
    """
    state = load_fno_state()
    report = state.get("report") if isinstance(state.get("report"), Mapping) else {}
    existing_date = _as_date(report.get("date"))
    portfolio = state.get("portfolio") if isinstance(state.get("portfolio"), Mapping) else {}
    has_holdings = bool(portfolio.get("holdings"))
    if not force and (has_holdings or (existing_date and existing_date.year == as_of.year and existing_date.month == as_of.month)):
        return state
    candidates = _live_fno_momentum_candidates(results)
    if not filter_fo_stock_results(results or []):
        return state
    selected = sorted(candidates, key=lambda row: float(row.get("score") or -10_000), reverse=True)[:5]
    actions = [{
        "action": "entry", "symbol": row.get("symbol"), "cash_entry_price": row.get("weekly_close"),
        "reason": row.get("cash_selection_reason"), "rank": index,
    } for index, row in enumerate(selected, 1)]
    state["report"] = {
        "date": as_of.isoformat(), "stocks": candidates, "actions": actions,
        "selection_count": len(selected), "initial_selection_pending": bool(actions) and not has_holdings,
        "selection_cycle": f"monthly:{as_of:%Y-%m}",
    }
    state.setdefault("portfolio", {})
    state.setdefault("reports", {})
    state["reports"][as_of.isoformat()] = state["report"]
    state["updated_at"] = now_ist().isoformat()
    save_fno_state(state)
    return state


def _close_monthly_future_position(
    symbol: str, holding: Mapping[str, Any], as_of: date, session: date,
) -> tuple[dict[str, Any] | None, str | None]:
    """Close both paper legs at the prior session mark, with a live quote on that session."""
    future_key = str(holding.get("futures_instrument_key") or "")
    hedge_key = str(holding.get("hedge_instrument_key") or "")

    clock=now_ist()
    if as_of!=clock.date():return None,'Historical or future paper exit date is not allowed'
    expiry=_as_date(holding.get('futures_expiry'))
    if not expiry or expiry<clock.date():return None,'Expired frozen contract needs settlement review; no live replacement fill'
    def leg_price(instrument_key: str, quantity: int):
        from .index_option_accounting import live_quote
        proof=live_quote(instrument_key,'sell',quantity,now=clock) if instrument_key else None
        return (proof['price'],'fresh_executable_bid',proof) if proof else (None,'unavailable',None)

    lots = int(holding.get('lots') or 0)
    futures_exit, future_basis, future_proof = leg_price(future_key, int(holding.get('lot_size') or 0)*lots)
    if futures_exit is None and future_key:
        # Top-of-book often shows less than one whole stock-futures lot; at the
        # expiry roll use the fresh best bid rather than stay stuck in the old month.
        from .index_option_accounting import live_quote
        thin=live_quote(future_key,'sell',1,now=clock)
        if thin:futures_exit,future_basis,future_proof=thin['price'],'fresh_bid_partial_depth',thin
    if futures_exit is None:
        return None, "expiry_rebalance_future_exit_price_unavailable"
    hedge_exit, hedge_basis, hedge_proof = leg_price(hedge_key, int(holding.get('hedge_lot_size') or 0)*lots)
    if hedge_exit is None and hedge_key:
        # A near-worthless protective put often shows less than a whole lot on
        # the bid. Its value is immaterial, so accept the fresh best bid
        # (<= ₹2) rather than leave the whole position stuck at expiry.
        from .index_option_accounting import live_quote
        thin=live_quote(hedge_key,'sell',1,now=clock)
        if thin and float(thin['price'])<=2.0:
            hedge_exit,hedge_basis,hedge_proof=thin['price'],'fresh_bid_partial_depth_near_worthless_put',thin
    if holding.get("hedge_entry_price") is not None and hedge_key and hedge_exit is None:return None,"Protective put exit pending; executable bid unavailable"
    closed = dict(holding)
    closed.update({
        "position_id": str(holding.get("position_id") or uuid.uuid4().hex),
        "cash_symbol": str(holding.get("cash_symbol") or symbol).upper(),
        "symbol": str(holding.get("cash_symbol") or symbol).upper(),
        "status": "Closed", "exit_at": clock.isoformat(), "exit_signal_session":session.isoformat(),
        "exit_price": futures_exit, "futures_exit_price": futures_exit,
        "hedge_exit_price": hedge_exit, "futures_last_price": futures_exit,
        "hedge_last_price": hedge_exit if hedge_exit is not None else holding.get("hedge_last_price"),
        "exit_reason": "monthly_momentum_expiry_rebalance",
        "exit_price_basis": future_basis,
        "hedge_exit_price_basis": hedge_basis,
        "future_exit_quote": future_proof, "hedge_exit_quote": hedge_proof,
        "exit_price_note": "Actual observed executable bid; recorded when observed",
    })
    return closed, None


def _open_roll_position(
    candidate: Mapping[str, Any], as_of: date, after_expiry: date,
    previous: Mapping[str, Any] | None = None,
) -> tuple[dict[str, Any] | None, str | None]:
    """Open the next monthly future and its same-expiry ATM protective put."""
    symbol = str(candidate.get("cash_symbol") or candidate.get("symbol") or "").upper()
    if not symbol:
        return None, "missing_cash_symbol"
    contract = resolve_stock_future(symbol, as_of, after_expiry=after_expiry)
    if contract is None:
        return None, "next_month_future_unavailable"
    from .paper_execution import live_quote
    from .fetcher import get_instrument_key
    clock=now_ist()
    if as_of!=clock.date():return None,'Historical or future paper entry date is not allowed'
    lots=int((previous or {}).get('lots') or candidate.get('lots') or 1)
    futures_entry,future_proof=live_quote(contract['instrument_key'],clock,side='ask',quantity=int(contract['lot_size'])*lots)
    if futures_entry is None:
        return None, "next_month_future_quote_unavailable"
    spot,cash_proof=live_quote(get_instrument_key(symbol),clock)
    if spot is None:
        return None, "cash_price_unavailable_for_hedge_strike"
    expiry = _as_date(contract.get("expiry"))
    hedge = resolve_atm_protective_put(symbol, expiry, spot, as_of=as_of) if expiry else None
    hedge_price,hedge_proof=live_quote(hedge['instrument_key'],clock,side='ask',quantity=int(hedge['lot_size'])*lots) if hedge else (None,None)
    if hedge and hedge_price is None:return None,'Protective put executable ask unavailable; no partial entry'
    clock=max([clock]+[datetime.fromisoformat(q['execution_at']) for q in (cash_proof,future_proof,hedge_proof) if q and q.get('execution_at')])
    from .paper_execution import price
    if (price(cash_proof,clock,key=get_instrument_key(symbol)) is None
            or price(future_proof,clock,key=contract['instrument_key'],side='ask',quantity=int(contract['lot_size'])*lots) is None
            or hedge and price(hedge_proof,clock,key=hedge['instrument_key'],side='ask',quantity=int(hedge['lot_size'])*lots) is None):
        return None,'Rollover quote expired before all legs were observed; no partial entry'
    roll_count = int((previous or {}).get("roll_count") or 0) + (1 if previous else 0)
    return {
        "position_id": uuid.uuid4().hex, "cash_symbol": symbol, "symbol": symbol,
        "cash_entry_price": spot, "cash_last_price": spot,
        "futures_instrument_key": contract.get("instrument_key"), "futures_contract": contract.get("contract"),
        "futures_expiry": contract.get("expiry"), "futures_entry_price": futures_entry,
        "futures_last_price": futures_entry, "lot_size": contract.get("lot_size"),
        "lots": int((previous or {}).get("lots") or candidate.get("lots") or 1),
        "review_date": as_of.isoformat(), "entry_at": clock.isoformat(), "future_entry_quote":future_proof, "cash_entry_quote":cash_proof, "hedge_entry_quote":hedge_proof, "status": "Open",
        "execution": "next_month_stock_future", "hedge_type": "ATM protective put",
        "hedge_status": "Open" if hedge else "Unavailable",
        "hedge_instrument_key": hedge.get("instrument_key") if hedge else None,
        "hedge_contract": hedge.get("contract") if hedge else None,
        "hedge_expiry": hedge.get("expiry") if hedge else None,
        "hedge_strike": hedge.get("strike") if hedge else None,
        "hedge_lot_size": hedge.get("lot_size") if hedge else None,
        "hedge_entry_price": hedge_price, "hedge_last_price": hedge_price,
        "cash_selection_reason": candidate.get("cash_selection_reason") or candidate.get("reason"),
        "rank": candidate.get("rank"), "score": candidate.get("score"),
        "return_6m_pct": candidate.get("return_6m_pct"), "return_12m_pct": candidate.get("return_12m_pct"),
        "rolled_at": as_of.isoformat() if previous else None, "roll_count": roll_count,
    }, None


def _correct_monthly_rollover_reasons(payload: dict[str, Any]) -> bool:
    """Repair only exits whose recorded qualifying rank proves a rollover.

    Keep the original reason for audit; never infer a past rank from today's
    watchlist or change prices, quantities, timestamps or P&L.
    """
    changed = False
    portfolio = payload.get("portfolio") or {}
    for row in portfolio.get("closed_trades") or []:
        rank = _number(row.get("rank_at_exit"))
        if row.get("exit_reason") == "monthly_momentum_rank_drop" and rank is not None and 1 <= rank <= 5:
            row["exit_reason_correction"] = {
                "previous": row["exit_reason"], "corrected_at": now_ist().isoformat(),
                "reason": "Recorded rank remained within the selected five at expiry",
            }
            row["exit_reason"] = "monthly_momentum_expiry_rollover"
            changed = True
    return changed


def sync_fno_monthly_momentum_from_chain(results: list[dict[str, Any]], *, as_of: date | None = None) -> None:
    live = as_of is None
    _sync_fno_monthly_momentum_from_chain(results, as_of=as_of)


@paper_cycle('futuresMomentum')
def _sync_fno_monthly_momentum_from_chain(results: list[dict[str, Any]], *, as_of: date | None = None) -> None:
    """Refresh positions, then rebalance on the last trading session before expiry.

    This is a paper-trading lifecycle.  It records contracts and prices but does
    not submit an Upstox order.  Live broker execution remains a separate,
    user-authorised integration.

    Live syncs (no ``as_of``) only roll, enter or retry entries during market
    hours; outside them they refresh marks and wait. An explicit ``as_of``
    (replays and tests) keeps the date-only behaviour.
    """
    trading_open = is_market_hours() and (as_of is None or as_of==now_ist().date())
    as_of = as_of or now_ist().date()
    chain_results = results or []
    if not chain_results:
        cached = get_runtime_state("chain_results_cache", default={}) or {}
        chain_results = list(cached.get("results") or []) if isinstance(cached, Mapping) else []
    state = load_fno_state()
    if not isinstance(state, Mapping):
        return
    payload = dict(state)
    reasons_corrected = _correct_monthly_rollover_reasons(payload)
    portfolio = dict(payload.get("portfolio") or {})
    holdings = dict(portfolio.get("holdings") or {})
    history = list(portfolio.get("history") or [])
    closed_trades = [dict(row) for row in portfolio.get("closed_trades") or [] if isinstance(row, Mapping)]
    blocked: list[dict[str, Any]] = []
    price_index = _chain_price_index(chain_results)
    # The chain cache rarely carries these contracts' prices, so quote them directly (one batch).
    prefetch_quotes(key for item in holdings.values() if isinstance(item, Mapping)
                    for key in (item.get("futures_instrument_key"), item.get("hedge_instrument_key")))
    prices_changed = False
    for symbol, source in list(holdings.items()):
        if not isinstance(source, Mapping):
            continue
        holding = dict(source)
        key = str(holding.get("cash_symbol") or symbol).upper()
        latest = price_index.get(key) or {}
        before = (holding.get("cash_last_price"), holding.get("futures_last_price"), holding.get("hedge_last_price"))
        holding["cash_last_price"] = _number(latest.get("cash_last_price")) or _number(holding.get("cash_last_price"))
        holding["futures_last_price"] = (_quote_ltp(holding.get("futures_instrument_key"))
                                         or _number(latest.get("futures_last_price"))
                                         or _number(holding.get("futures_last_price")))
        hedge_ltp = _quote_ltp(holding.get("hedge_instrument_key"))
        if hedge_ltp is not None:
            holding["hedge_last_price"] = hedge_ltp
        prices_changed = prices_changed or before != (
            holding.get("cash_last_price"), holding.get("futures_last_price"), holding.get("hedge_last_price")
        )
        holdings[key] = holding

    processed = {str(value) for value in portfolio.get("processed_expiry_rebalances") or []}
    expiry_sessions: dict[str, date] = {}
    expiring: dict[str, date] = {}
    for symbol, source in holdings.items():
        if not isinstance(source, Mapping):
            continue
        expiry = _as_date(source.get("futures_expiry"))
        if expiry is None or expiry.isoformat() in processed:
            continue
        session = _previous_market_session(
            expiry, str(source.get("futures_instrument_key") or "") or None, as_of=as_of
        )
        expiry_sessions[expiry.isoformat()] = session
        if as_of >= session:
            expiring[str(symbol).upper()] = expiry

    if not trading_open:
        # Pre-open marks are the previous session's: never roll, enter or publish a
        # new review on them. Keep the refreshed marks and act once the market opens.
        if prices_changed or reasons_corrected:
            portfolio["holdings"] = holdings
            payload["portfolio"] = portfolio
            payload["updated_at"] = now_ist().isoformat()
            save_fno_state(payload)
        return

    # Re-rank once at expiry eve. Do not select a fresh monthly batch at month
    # start while the still-valid current-month futures are open.
    if expiring:
        if not filter_fo_stock_results(chain_results):
            for symbol, expiry in expiring.items():
                blocked.append({"symbol": symbol, "reason": "fno_universe_unavailable_for_expiry_rebalance",
                                "as_of": as_of.isoformat(), "expiry": expiry.isoformat()})
            portfolio["blocked_entries"] = blocked
            payload["portfolio"] = portfolio
            payload["updated_at"] = now_ist().isoformat()
            save_fno_state(payload)
            return
        else:
            refreshed = _publish_monthly_candidate_review_if_due(chain_results, as_of, force=True)
            if isinstance(refreshed, Mapping):
                payload["report"] = dict(refreshed.get("report") or {})
                payload["reports"] = dict(refreshed.get("reports") or {})
            report = payload.get("report") if isinstance(payload.get("report"), Mapping) else {}
            candidates = _live_fno_momentum_candidates(chain_results)
            ranked = sorted(candidates, key=lambda row: float(row.get("score") or -10_000), reverse=True)
            selected = ranked[:5]
            target_symbols = {str(row.get("symbol") or "").upper() for row in selected}
            next_holdings: dict[str, dict[str, Any]] = {
                str(symbol).upper(): dict(item) for symbol, item in holdings.items()
                if str(symbol).upper() not in expiring and isinstance(item, Mapping)
            }
            closed_now: list[dict[str, Any]] = []
            failed_symbols: set[str] = set()
            cutover_expiries = set(expiring.values())
            default_after_expiry = max(cutover_expiries) if cutover_expiries else as_of

            for symbol, expiry in expiring.items():
                holding = holdings.get(symbol) or holdings.get(symbol.upper()) or {}
                session = expiry_sessions[expiry.isoformat()]
                closed, error = _close_monthly_future_position(symbol, holding, as_of, session)
                if closed is None:
                    blocked.append({"symbol": symbol, "reason": error, "as_of": as_of.isoformat(),
                                    "expiry": expiry.isoformat()})
                    next_holdings[symbol] = dict(holding)
                    failed_symbols.add(symbol)
                    continue
                closed_now.append(closed)

            available = max(0, 5 - len(next_holdings))
            opened_now: list[dict[str, Any]] = []
            for candidate in selected:
                symbol = str(candidate.get("symbol") or "").upper()
                if not symbol or symbol not in target_symbols or symbol in failed_symbols or symbol in next_holdings:
                    continue
                if available <= 0:
                    blocked.append({"symbol": symbol, "reason": "monthly_position_capacity_full",
                                    "as_of": as_of.isoformat()})
                    continue
                previous = holdings.get(symbol)
                reference_expiry = expiring.get(symbol, default_after_expiry)
                position, error = _open_roll_position(candidate, as_of, reference_expiry, previous)
                if position is None:
                    blocked.append({"symbol": symbol, "reason": error, "as_of": as_of.isoformat(),
                                    "after_expiry": reference_expiry.isoformat()})
                    continue
                position["rank"] = next((index for index, row in enumerate(selected, 1)
                                          if str(row.get("symbol") or "").upper() == symbol), None)
                next_holdings[symbol] = position
                opened_now.append(position)
                available -= 1

            for closed in closed_now:
                symbol = str(closed.get("cash_symbol") or closed.get("symbol") or "").upper()
                new_position = next_holdings.get(symbol)
                # Selection determines the exit reason, not whether the next
                # contract quote happened to be available on this attempt.
                retained = symbol in target_symbols
                reason = "monthly_momentum_expiry_rollover" if retained else "monthly_momentum_rank_drop"
                closed["exit_reason"] = reason
                if retained:
                    closed["rollover_status"] = "completed" if new_position else "pending_entry"
                    closed["rollover_to_contract"] = (new_position or {}).get("futures_contract")
                closed["rank_at_exit"] = next((index for index, row in enumerate(selected, 1)
                                               if str(row.get("symbol") or "").upper() == symbol), None)
                closed_trades.append(closed)
                history.append({"date": as_of.isoformat(), "actions": [{
                    "action": "rollover" if retained else "exit", "symbol": symbol,
                    "from_contract": closed.get("futures_contract"),
                    "to_contract": (new_position or {}).get("futures_contract"),
                    "reason": reason,
                }]})
            for opened in opened_now:
                history.append({"date": as_of.isoformat(), "actions": [{
                    "action": "entry", "symbol": opened.get("cash_symbol"),
                    "contract": opened.get("futures_contract"),
                    "hedge_contract": opened.get("hedge_contract"),
                    "reason": "monthly_momentum_expiry_rebalance",
                    "rank": opened.get("rank"),
                }]})

            # Mark an expiry processed only after every old leg had an exit mark.
            # This makes retries safe if quotes or historical candles were missing.
            successful_expiries = {expiry.isoformat() for symbol, expiry in expiring.items()
                                   if symbol not in failed_symbols}
            failed_expiries = {expiry.isoformat() for symbol, expiry in expiring.items()
                               if symbol in failed_symbols}
            newly_processed = successful_expiries - failed_expiries
            processed.update(newly_processed)
            for closed in closed_now:
                expiry_key = str(closed.get("futures_expiry") or "")
                if expiry_key in newly_processed:
                    closed["rebalance_expiry"] = expiry_key
            for position in opened_now:
                if default_after_expiry.isoformat() in newly_processed:
                    position["rebalance_expiry"] = default_after_expiry.isoformat()
            # Earlier successful drops from a partially failed cycle become
            # marked once the final old contract is also closed.
            for item in closed_trades:
                expiry_key = str(item.get("futures_expiry") or "")
                if expiry_key in newly_processed and item.get("exit_reason") in {
                    "monthly_momentum_expiry_rollover", "monthly_momentum_rank_drop"
                }:
                    item["rebalance_expiry"] = expiry_key

            report = dict(report)
            report.update({
                "date": as_of.isoformat(), "stocks": candidates,
                "actions": [{"action": "entry", "symbol": row.get("symbol"), "cash_entry_price": row.get("weekly_close"),
                             "reason": row.get("cash_selection_reason"), "rank": index}
                            for index, row in enumerate(selected, 1)],
                "selection_count": len(selected), "initial_selection_pending": False,
                "selection_cycle": f"expiry-rebalance:{','.join(sorted(newly_processed or failed_expiries))}",
                "roll_after_expiry": default_after_expiry.isoformat(),
            })
            payload["report"] = report
            payload.setdefault("reports", {})
            payload["reports"][as_of.isoformat()] = report
            holdings = next_holdings
            portfolio["holdings"] = holdings
            portfolio["closed_trades"] = closed_trades
            portfolio["history"] = history
            portfolio["processed_expiry_rebalances"] = sorted(processed)[-18:]
            portfolio["blocked_entries"] = blocked
            payload["portfolio"] = portfolio
            payload["updated_at"] = now_ist().isoformat()
            save_fno_state(payload)
            return

    # Initial monthly selection is only opened once, then retries only entries
    # still marked pending because a quote/contract was temporarily unavailable.
    state = _publish_monthly_candidate_review_if_due(chain_results, as_of)
    if isinstance(state, Mapping):
        payload = dict(state)
        reasons_corrected = _correct_monthly_rollover_reasons(payload) or reasons_corrected
        portfolio = dict(payload.get("portfolio") or {})
        holdings = dict(portfolio.get("holdings") or {})
        history = list(portfolio.get("history") or [])
        closed_trades = [dict(row) for row in portfolio.get("closed_trades") or [] if isinstance(row, Mapping)]
        report = dict(payload.get("report") or {})
        price_index = _chain_price_index(chain_results)

    changed = prices_changed or reasons_corrected
    for symbol, source in list(holdings.items()):
        if not isinstance(source, Mapping):
            continue
        holding = dict(source)
        key = str(holding.get("cash_symbol") or symbol).upper()
        latest = price_index.get(key) or {}
        before = (holding.get("cash_last_price"), holding.get("futures_last_price"), holding.get("hedge_last_price"))
        holding["cash_last_price"] = _number(latest.get("cash_last_price")) or _number(holding.get("cash_last_price"))
        holding["futures_last_price"] = (_quote_ltp(holding.get("futures_instrument_key")) or _number(latest.get("futures_last_price"))
                                         or _number(holding.get("futures_last_price")))
        hedge_ltp = _quote_ltp(holding.get("hedge_instrument_key"))
        if hedge_ltp is not None:
            holding["hedge_last_price"] = hedge_ltp
        # Price-only refreshes must be saved too; previously only entries/rollovers were persisted.
        changed = changed or before != (holding.get("cash_last_price"), holding.get("futures_last_price"), holding.get("hedge_last_price"))
        holdings[key] = holding

    blocked = []
    if report.get("initial_selection_pending"):
        existing = {str(item.get("cash_symbol") or symbol).upper() for symbol, item in holdings.items() if isinstance(item, Mapping)}
        for candidate in _find_entry_candidates(payload):
            symbol = str(candidate.get("cash_symbol") or candidate.get("symbol") or "").upper()
            if not symbol or symbol in existing:
                continue
            position, reason = _open_position(candidate, price_index, as_of)
            if position is None:
                blocked.append({"symbol": symbol, "reason": reason, "as_of": as_of.isoformat()})
                continue
            candidate_rank = candidate.get("rank")
            position["rank"] = candidate_rank
            holdings[symbol] = position
            existing.add(symbol)
            history.append({"date": as_of.isoformat(), "actions": [{"action": "entry", "symbol": symbol, "contract": position["futures_contract"], "hedge_contract": position.get("hedge_contract"), "reason": "cash_selection_current_month_future"}]})
            changed = True
        report["initial_selection_pending"] = bool(blocked)
    elif str(report.get("selection_cycle") or "").startswith("expiry-rebalance:"):
        # A leg may have closed successfully while its next-month quote was
        # temporarily unavailable. Retry only the saved top-five selections;
        # dropped names are absent from this list and cannot re-enter by loop.
        after_expiry = _as_date(report.get("roll_after_expiry"))
        if after_expiry is not None:
            existing = {str(item.get("cash_symbol") or symbol).upper() for symbol, item in holdings.items()
                        if isinstance(item, Mapping)}
            available = max(0, 5 - len(existing))
            for candidate in _find_entry_candidates(payload):
                symbol = str(candidate.get("cash_symbol") or candidate.get("symbol") or "").upper()
                if not symbol or symbol in existing:
                    continue
                if available <= 0:
                    blocked.append({"symbol": symbol, "reason": "monthly_position_capacity_full",
                                    "as_of": as_of.isoformat()})
                    continue
                previous = next((row for row in reversed(closed_trades)
                                 if str(row.get("cash_symbol") or row.get("symbol") or "").upper() == symbol
                                 and _as_date(row.get("futures_expiry")) == after_expiry
                                 and row.get("exit_reason") == "monthly_momentum_expiry_rollover"), None)
                position, reason = _open_roll_position(candidate, as_of, after_expiry, previous)
                if position is None:
                    blocked.append({"symbol": symbol, "reason": reason, "as_of": as_of.isoformat(),
                                    "after_expiry": after_expiry.isoformat()})
                    continue
                position["rank"] = candidate.get("rank")
                holdings[symbol] = position
                if previous is not None:
                    previous["rollover_status"] = "completed"
                    previous["rollover_to_contract"] = position.get("futures_contract")
                existing.add(symbol)
                available -= 1
                changed = True
                history.append({"date": as_of.isoformat(), "actions": [{
                    "action": "entry", "symbol": symbol, "contract": position.get("futures_contract"),
                    "hedge_contract": position.get("hedge_contract"),
                    "reason": "monthly_momentum_expiry_rebalance_retry", "rank": position.get("rank"),
                }]})

    if changed or blocked:
        portfolio["holdings"] = holdings
        portfolio["closed_trades"] = closed_trades
        portfolio["history"] = history
        portfolio["blocked_entries"] = blocked
        payload["portfolio"] = portfolio
        payload["report"] = report
        if report.get("date"):
            payload.setdefault("reports", {})[str(report["date"])] = report
        payload["updated_at"] = now_ist().isoformat()
        save_fno_state(payload)


def _live_fno_momentum_candidates(results: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    """Return every active F&O underlying that currently meets monthly momentum rules."""
    if results is None:
        cache = get_runtime_state("chain_results_cache", default={}) or {}
        results = cache.get("results") if isinstance(cache, Mapping) else []
    fno_symbols = {str(row.get("symbol") or "").upper() for row in filter_fo_stock_results(results or []) if row.get("symbol")}
    if not fno_symbols:
        return []
    scan = scan_growth_momentum_15(limit=None, symbols=fno_symbols)
    rows: list[dict[str, Any]] = []
    for row in scan.get("rows") or []:
        rows.append({
            "symbol": row.get("Symbol"), "weekly_close": row.get("Price"),
            "score": row.get("Momentum score"), "return_6m_pct": row.get("6M return %"),
            "return_12m_pct": row.get("12M return %"), "ema50": None, "ema200": None,
            "cash_selection_reason": "6/12M momentum · Close > EMA-50 > EMA-200 · within 20% of 52W high",
            "data_through": row.get("Data through"),
        })
    return rows


FNO_WATCHLIST_SIZE = 10


def _position_net_pnl(row: Mapping[str, Any], fut_entry, fut_ltp, hedge_entry, hedge_ltp) -> dict[str, Any]:
    """Overall position P&L in rupees: the long future's P&L plus the protective put's (usually a cost)."""
    lots = int(row.get("lots") or 1)
    lot_size, hedge_lot_size = row.get("lot_size"), row.get("hedge_lot_size") or row.get("lot_size")
    futures_pnl = round((fut_ltp - fut_entry) * lot_size * lots, 2) if fut_entry and fut_ltp and lot_size else None
    hedge_pnl = round((hedge_ltp - hedge_entry) * hedge_lot_size * lots, 2) if hedge_entry and hedge_ltp and hedge_lot_size else None
    hedge_cost = round(hedge_entry * hedge_lot_size * lots, 2) if hedge_entry and hedge_lot_size else None
    net = round(futures_pnl + (hedge_pnl or 0), 2) if futures_pnl is not None else None
    return {"futures_pnl_inr": futures_pnl, "unhedged_pnl_inr": futures_pnl,
            "hedge_pnl_inr": hedge_pnl, "hedge_cost_inr": hedge_cost,
            "hedged_pnl_inr": net, "net_pnl_inr": net}


def _fno_closed_pnl(row: Mapping[str, Any]) -> dict[str, Any]:
    """Return separate future-only and hedged P&L for a closed F&O Momentum trade.

    The monthly momentum lifecycle records the future exit in ``exit_price``.
    A few older rows may carry a more explicit exit key inside ``details``;
    accept both shapes so historical rows remain comparable.  If no hedge exit
    quote was persisted, the hedged view conservatively charges the protective
    put premium in full.  This is deliberately different from pretending the
    hedge was free.
    """
    details = row.get("details") if isinstance(row.get("details"), Mapping) else {}
    number = _number
    first = lambda *keys: next((value for key in keys
                                for value in (number(row.get(key)), number(details.get(key)))
                                if value is not None), None)
    futures_entry = first("futures_entry_price", "future_entry_price")
    futures_exit = first("futures_exit_price", "future_exit_price", "exit_futures_price", "exit_price")
    recorded_exit = futures_exit
    exit_basis = row.get('exit_price_basis') or details.get('exit_price_basis')
    entry_day = _as_date(row.get('entry_at') or details.get('entry_at'))
    exit_day = _as_date(row.get('exit_at') or details.get('exit_at'))
    unsafe = exit_basis in {'live_quote', 'last_stored_mark'} or (entry_day and exit_day and exit_day < entry_day)
    if unsafe:
        futures_exit = None
    lot_size = first("lot_size", "futures_lot_size")
    lots = first("lots") or 1
    side = str(row.get("side") or "LONG").upper()
    direction = -1 if side in {"SHORT", "SELL"} else 1
    futures_pnl = None
    if futures_entry is not None and futures_exit is not None and lot_size:
        futures_pnl = round((futures_exit - futures_entry) * lot_size * lots * direction, 2)

    hedge_entry = first("hedge_entry_price")
    hedge_exit = first("hedge_exit_price", "exit_hedge_price")
    if (row.get('hedge_exit_price_basis') or details.get('hedge_exit_price_basis')) in {'live_quote','last_stored_mark'}:
        hedge_exit = None
    hedge_lot_size = first("hedge_lot_size") or lot_size
    hedge_cost = round(hedge_entry * hedge_lot_size * lots, 2) if hedge_entry is not None and hedge_lot_size else None
    hedge_pnl = None
    if hedge_entry is not None and hedge_exit is not None and hedge_lot_size:
        # The protective put is bought, so its P&L is long option P&L.
        hedge_pnl = round((hedge_exit - hedge_entry) * hedge_lot_size * lots, 2)
    unhedged = futures_pnl
    if futures_pnl is None:
        return {"unhedged_pnl_inr": None, "hedged_pnl_inr": None,
                "hedge_cost_inr": hedge_cost, "hedge_pnl_inr": hedge_pnl,
                "pnl_basis": "Future exit needs review: legacy live/stored-price fallback or invalid chronology" if unsafe else "Future exit unavailable",
                "futures_exit_price": None, "futures_recorded_exit_price": recorded_exit}
    if hedge_pnl is not None:
        hedged = round(futures_pnl + hedge_pnl, 2)
        basis = "Future + protective put exit"
    elif hedge_cost is not None:
        hedged = round(futures_pnl - hedge_cost, 2)
        basis = "Future less protective put premium"
    else:
        hedged = futures_pnl
        basis = "Future only; hedge quote unavailable"
    return {"unhedged_pnl_inr": unhedged, "hedged_pnl_inr": hedged,
            "hedge_cost_inr": hedge_cost, "hedge_pnl_inr": hedge_pnl,
            "pnl_basis": basis + (' · historical daily-close approximation' if exit_basis == 'prior_session_daily_close' else ''), "futures_exit_price": futures_exit,
            "hedge_exit_price": hedge_exit}


def monthly_momentum_watchlist() -> tuple[list[dict], list[dict], dict, str | None]:
    """Read the shared watchlist without creating or closing futures positions."""
    state = load_fno_state()
    reports = state.get("reports") if isinstance(state.get("reports"), Mapping) else {}
    report_date, report = max(((str(key), value) for key, value in reports.items() if isinstance(value, Mapping)), default=(None, {}), key=lambda item: item[0])
    if isinstance(state.get("report"), Mapping): report = state["report"]; report_date = str(report.get("date") or report_date or "")
    live_candidates = _live_fno_momentum_candidates()
    ranked = sorted(live_candidates or [dict(row) for row in (report.get("stocks") or []) if isinstance(row, Mapping)],
                    key=lambda row: float(row.get("score") or -10_000), reverse=True)
    ranked = [{**row, "rank": index} for index, row in enumerate(ranked, 1)]
    # Only 5 are bought each month; show those plus the next 5 in line. The full list stays downloadable.
    watchlist = ranked[:FNO_WATCHLIST_SIZE]
    return watchlist, ranked, report, report_date


def fno_monthly_momentum_payload(*, refresh: bool = True) -> dict[str, Any]:
    # The collector normally owns this lifecycle.  Running a single safe sync
    # from the local dashboard also prevents a cold-start dashboard from
    # showing a candidate list with no corresponding monthly entry batch.
    if refresh:
        cache = get_runtime_state("chain_results_cache", default={}) or {}
        cached_results = cache.get("results") if isinstance(cache, Mapping) else []
        if cached_results:sync_fno_monthly_momentum_from_chain(cached_results)
    state = load_fno_state()
    portfolio = state.get("portfolio") if isinstance(state.get("portfolio"), Mapping) else {}
    holdings = portfolio.get("holdings") if isinstance(portfolio.get("holdings"), Mapping) else {}
    watchlist, ranked, report, report_date = monthly_momentum_watchlist()
    opens = []
    for symbol, holding in holdings.items():
        row = dict(holding) if isinstance(holding, Mapping) else {}; cash_entry = _number(row.get("cash_entry_price")); cash_ltp = _number(row.get("cash_last_price")); fut_entry = _number(row.get("futures_entry_price")); fut_ltp = _number(row.get("futures_last_price"));
        hedge_entry = _number(row.get("hedge_entry_price")); hedge_ltp = _number(row.get("hedge_last_price"))
        row.update({"symbol": str(row.get("cash_symbol") or symbol).upper(), "entry_price": fut_entry, "last_price": fut_ltp, "futures_ltp": fut_ltp, "hedge_ltp": hedge_ltp,
                    "entry_at": row.get("entry_at") or row.get("entry_date"), "status": "Open",
                    "cash_change_pct": round(((cash_ltp / cash_entry) - 1) * 100, 2) if cash_entry and cash_ltp else None,
                    # change_pct follows the live futures LTP; hedge_change_pct the protective put's.
                    "change_pct": round(((fut_ltp / fut_entry) - 1) * 100, 2) if fut_entry and fut_ltp else None,
                    "hedge_change_pct": round(((hedge_ltp / hedge_entry) - 1) * 100, 2) if hedge_entry and hedge_ltp else None,
                    **_position_net_pnl(row, fut_entry, fut_ltp, hedge_entry, hedge_ltp)})
        stop = _number(row.get("futures_stop_price") or row.get("stop_price"))
        lots = int(row.get("lots") or 1)
        futures_max_loss = abs(fut_entry - stop) * float(row.get("lot_size")) * lots if fut_entry and stop and row.get("lot_size") else 0.0
        # A long protective put can lose its entire premium. Include that
        # premium in the position's maximum loss alongside the futures stop.
        hedge_premium = abs(float(hedge_entry or 0)) * float(row.get("hedge_lot_size") or row.get("lot_size") or 0) * lots
        row["futures_max_loss_inr"] = round(futures_max_loss, 2) if futures_max_loss else None
        row["hedge_max_loss_inr"] = round(hedge_premium, 2) if hedge_premium else None
        row["max_loss_inr"] = round(futures_max_loss + hedge_premium, 2) if (futures_max_loss or hedge_premium) else None
        opens.append(row)
    closed = []
    for source in portfolio.get("closed_trades") or []:
        if not isinstance(source, Mapping):
            continue
        row = {**dict(source), "symbol": source.get("cash_symbol"), "status": "Closed"}
        row.update(_fno_closed_pnl(row))
        closed.append(row)
    return {"status": "ok", "report_date": report.get("date") or report_date, "rows": watchlist, "watchlist": watchlist, "watchlist_all": ranked, "holdings": opens, "closed_trades": closed, "new_entries": [row for row in (report.get("actions") or []) if isinstance(row, Mapping) and str(row.get("action") or "").lower() in {"entry", "buy", "new"}], "blocked_entries": portfolio.get("blocked_entries") or [], "data_source": "fno_momentum_trades", "reason": None if state else "No monthly F&O Momentum review has been published by the collector yet."}
