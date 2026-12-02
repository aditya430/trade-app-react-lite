"""Small analytical collector; no legacy all-strategy collector or trade writes."""

import logging
from datetime import timedelta

LOG = logging.getLogger(__name__)
_BENCHMARK_SESSION = {}


def prepare_rs_benchmarks():
    """Prepare shared daily comparisons once per completed session, off-page."""
    from datetime import datetime
    from zoneinfo import ZoneInfo

    from app.relative_strength_api import SECTOR_INDICES
    from app.services.candle_cache import get_historical_candles_cached
    from app.services.cash_daily_history import completed_exchange_session
    from app.services.rs_benchmarks import BENCHMARKS
    from app.services.upstox_client import UpstoxClient

    client = UpstoxClient()
    if not client.is_authenticated():
        return
    cutoff = completed_exchange_session(datetime.now(ZoneInfo('Asia/Kolkata')), allow_network=False)
    keys = {v['instrument_key'] for v in BENCHMARKS.values()} | {'NSE_INDEX|' + name for name in SECTOR_INDICES.values()}
    for key in sorted(keys):
        if _BENCHMARK_SESSION.get(key) == cutoff:
            continue
        try:
            payload = get_historical_candles_cached(client, key, 'day', str(cutoff - timedelta(days=800)), str(cutoff))
            from app.services.chart_timeframes import candles_from_payload
            rows = candles_from_payload((payload.get('data') or {}).get('candles') or [])
            if rows and str(rows[-1]['time'])[:10] == cutoff.isoformat():
                _BENCHMARK_SESSION[key] = cutoff
        except Exception:
            LOG.warning('Stored RS benchmark preparation deferred: %s', key)


def saved_daily_candles(key, first, last):
    """Compact RS inputs from PostgreSQL/cache; no broker calls or new threads."""
    from datetime import datetime, time
    from zoneinfo import ZoneInfo

    from app.db import SessionLocal
    from app.services.candle_cache import get_cached_candle_payload
    from app.services.candle_projection import read
    from app.services.chart_timeframes import candles_from_payload

    zone = ZoneInfo('Asia/Kolkata')
    rows = candles_from_payload((get_cached_candle_payload(key, 'day').get('data') or {}).get('candles') or [])
    try:
        stored = read(key, ('day',), datetime.combine(first, time.min, zone),
                      datetime.combine(last + timedelta(days=1), time.min, zone), factory=SessionLocal, limit=4000)
        rows += candles_from_payload([row for _, row in stored])
    except LookupError:
        pass
    by_day = {}
    for row in rows:
        stamp = datetime.fromisoformat(str(row['time']).replace('Z', '+00:00'))
        day = (stamp.replace(tzinfo=zone) if stamp.tzinfo is None else stamp.astimezone(zone)).date()
        if first <= day <= last:
            by_day[day] = row
    return [by_day[day] for day in sorted(by_day)]


def refresh():
    from app.services.market_hours import is_market_hours, now_ist
    from app.services.upstox_client import UpstoxClient

    if not is_market_hours():
        return
    client = UpstoxClient()
    if not client.is_authenticated():
        return
    from app.services.candle_cache import get_historical_candles_cached
    from app.services.fetcher import (
        _build_technical_summary,
        _extract_candles,
        _extract_option_chain_rows,
        build_chain_overview,
        get_instrument_key,
    )
    from app.services.index_display_snapshots import preserve
    from app.services.instrument_master import display_fno_symbols
    from app.services.monthly_options_data import _quotes
    from app.services.runtime_state import set_runtime_state

    now = now_ist()
    rows = []
    # Three index chains only. No stock option-chain universe or broad technical
    # recomputation; strategies request exact held/qualified option contracts.
    for symbol in ("NIFTY", "BANKNIFTY", "SENSEX"):
        try:
            key = get_instrument_key(symbol)
            overview = build_chain_overview(_extract_option_chain_rows(client.get_option_chain(key)))
            bars = _extract_candles(
                get_historical_candles_cached(
                    client, key, "5minute", (now.date() - timedelta(days=35)).isoformat(), now.date().isoformat()
                )
            )
            days = _extract_candles(
                get_historical_candles_cached(
                    client, key, "day", (now.date() - timedelta(days=666)).isoformat(), now.date().isoformat()
                )
            )
            overview["technicals"] = _build_technical_summary(overview, bars, days)
            overview["chain_observed_at"] = now.isoformat()
            overview["technicals_observed_at"] = now.isoformat()
            rows.append(dict(symbol=symbol, chain_overview=overview, status="ok"))
        except Exception:
            LOG.warning("Index analysis unavailable: %s", symbol, exc_info=True)
    symbols = display_fno_symbols()
    mapped = {symbol: get_instrument_key(symbol) for symbol in symbols}
    live = _quotes(client, mapped.values())
    for symbol, key in mapped.items():
        q = live.get(key, {})
        rows.append(
            dict(
                symbol=symbol,
                status="ok",
                instrument_type="STOCK",
                chain_overview={"spot_price": q.get("ltp"), "quoted_at": q.get("quoted_at")},
            )
        )
    set_runtime_state("chain_results_cache", {"results": rows, "updated_at": now.isoformat()})
    preserve(rows, now.isoformat())


def divergence():
    from app.services.market_hours import is_market_hours
    from app.services.price_analysis import refresh_batch

    if is_market_hours():
        refresh_batch(batch=4)
