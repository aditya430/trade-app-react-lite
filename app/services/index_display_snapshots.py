"""Last usable index observations for display. Never used by execution gates."""
from copy import deepcopy
from datetime import datetime, timezone
from math import isfinite
from threading import RLock

KEY='index_display_last_valid_v1'
SYMBOLS={'NIFTY','BANKNIFTY','SENSEX'}
FIELDS={'spot_price','expiry','total_call_oi','total_put_oi','total_call_oi_change','total_put_oi_change',
    'pcr','pcr_bias','market_bias','pressure_score','oi_narrative','top_put_strike','top_call_strike',
    'nearest_support','nearest_resistance','support_levels','resistance_levels','technicals',
    'futures_snapshot','divergence_report','mtf_entry','pnf_index_scanner','technicals_observed_at'}
ALIASES={'NIFTY50':'NIFTY','NIFTY 50':'NIFTY','NSE_INDEX|NIFTY 50':'NIFTY',
    'NIFTY BANK':'BANKNIFTY','NSE_INDEX|NIFTY BANK':'BANKNIFTY','BSE_INDEX|SENSEX':'SENSEX'}
LOCK=RLock()


def canonical(value):
    value=str(value or '').strip().upper()
    return ALIASES.get(value,value)


def timestamp(value):
    try:
        stamp=datetime.fromisoformat(str(value).replace('Z','+00:00'))
        return stamp.replace(tzinfo=stamp.tzinfo or timezone.utc)
    except (ValueError,TypeError):return None


def observed_at(row, fallback=None):
    overview=row.get('chain_overview') or {}
    # The cycle's publication time is not the observation time of a reused chain.
    return next((str(value) for value in (overview.get('chain_observed_at'),row.get('scan_time'),
        overview.get('updated_at'),row.get('captured_at'),fallback) if timestamp(value)),None)


def compact(value):
    if isinstance(value,dict):
        return {k:compact(v) for k,v in value.items() if k not in
            {'rows','overview_rows','candles','chart_candles','source_candles','chart','audit_rows','evaluations'}}
    if isinstance(value,list):return [compact(v) for v in value[:64]]
    if isinstance(value,float) and not isfinite(value):return None
    return deepcopy(value)


def overview_fields(overview):
    return {k:compact(v[:5] if k in {'support_levels','resistance_levels'} and isinstance(v,list) else v)
        for k,v in overview.items() if k in FIELDS}


def usable(overview):
    if not isinstance(overview,dict):return False
    for key in ('spot_price','pcr','total_call_oi','total_put_oi'):
        try:
            value=float(overview.get(key))
            if not isinstance(overview.get(key),bool) and isfinite(value) and value>0:return True
        except (ValueError,TypeError):pass
    tech=overview.get('technicals') or {}
    if isinstance(tech,dict):
        for key in ('current_price','ema_9','ema_21','ema_50'):
            try:
                value=float(tech.get(key))
                if not isinstance(tech.get(key),bool) and isfinite(value) and value>0:return True
            except (ValueError,TypeError):pass
    return False


def preserve(results, captured_at, *, read=None, write=None):
    # Index pollers share a collector process. Serialize compact read/modify/write
    # so simultaneous Nifty and Bank Nifty failures cannot erase each other.
    with LOCK:return _preserve(results,captured_at,read=read,write=write)


def _preserve(results, captured_at, *, read=None, write=None):
    from .runtime_state import get_runtime_state,set_runtime_state
    read=read or get_runtime_state;write=write or set_runtime_state
    candidates=[r for r in results if canonical(r.get('symbol')) in SYMBOLS and usable(r.get('chain_overview'))]
    if not candidates:return
    saved=read(KEY,{}) or {};changed=False
    for row in candidates:
        symbol=canonical(row['symbol']);overview=overview_fields(row['chain_overview'])
        old=saved.get(symbol) or {}
        at=observed_at(row,captured_at);stamp=timestamp(at);prior=timestamp(old.get('captured_at'))
        if prior and (not stamp or stamp<prior):continue
        if old.get('chain_overview')==overview and (not row['chain_overview'].get('chain_observed_at') or stamp==prior):continue
        saved[symbol]={'symbol':symbol,'chain_overview':overview,'captured_at':at};changed=True
    if changed:write(KEY,saved)


def select(symbol, cache, *, read=None):
    from .runtime_state import get_runtime_state
    symbol=canonical(symbol);saved=(read or get_runtime_state)(KEY,{}) or {}
    previous=saved.get(symbol) or {}
    candidates=[r for r in cache.get('results',[]) if canonical(r.get('symbol'))==symbol and usable(r.get('chain_overview'))]
    row=max(candidates,key=lambda r:timestamp(observed_at(r,cache.get('updated_at'))) or datetime.min.replace(tzinfo=timezone.utc),default=None)
    if row:
        overview=overview_fields(row['chain_overview'])
        at=observed_at(row,cache.get('updated_at'));prior=timestamp(previous.get('captured_at'));stamp=timestamp(at)
        if prior and (not stamp or stamp<prior):return previous,previous.get('captured_at'),True
        if previous.get('chain_overview')==overview and not row['chain_overview'].get('chain_observed_at'):at=previous.get('captured_at') or at
        return {**row,'symbol':symbol,'chain_overview':overview},at,False
    return previous,previous.get('captured_at'),bool(previous)


def preserve_chain_on_candle_failure(symbol, overview, *, read=None,write=None):
    """Retain already fetched display evidence without making the poll tradable."""
    if canonical(symbol) not in SYMBOLS:return
    from .runtime_state import get_runtime_state
    read=read or get_runtime_state
    previous=(read(KEY,{}) or {}).get(canonical(symbol)) or {}
    old=previous.get('chain_overview') or {};tech=old.get('technicals') or {}
    has_tech=usable({'technicals':tech})
    # Previous technical values must not acquire the fresh chain's timestamp.
    view={**overview,'technicals':{**(tech if has_tech else {}),'status':'last_captured' if has_tech else 'error',
        'reasons':[*tech.get('reasons',[]),'Candle data is unavailable; technicals could not refresh.']},
        'technicals_observed_at':old.get('technicals_observed_at') or previous.get('captured_at') if has_tech else None,
        'divergence_report':{},'mtf_entry':{},'pnf_index_scanner':{}}
    preserve([{'symbol':symbol,'chain_overview':view}],overview.get('chain_observed_at'),read=read,write=write)
