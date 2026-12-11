"""Completed-close relative performance with price-history catch-up."""
from datetime import date, datetime, timedelta
from math import isfinite
from functools import lru_cache
from zoneinfo import ZoneInfo
import threading
import time
from fastapi import APIRouter, HTTPException, Request

from app.services.analysis_cache import cached_rs, load_rs_history
from app.services.instrument_master import display_read
from app.services.rs_benchmarks import BENCHMARKS, load_extra, metadata as benchmark_metadata, growth as benchmark_growth

router = APIRouter(prefix='/api/scanners/relative-strength', tags=['analysis'])
# Only broad-sector indices are attached to sector groups. Industry groups use
# their constituent peers, never a broader Financial Services index as a proxy.
SECTOR_INDICES = {
    'Automobile and Auto Components': 'Nifty Auto', 'Financial Services': 'Nifty Fin Service',
    'Information Technology': 'Nifty IT', 'Fast Moving Consumer Goods': 'Nifty FMCG',
    'Metals & Mining': 'Nifty Metal', 'Realty': 'Nifty Realty',
    'Oil Gas & Consumable Fuels': 'NIFTY OIL AND GAS',
    'Oil, Gas & Consumable Fuels': 'NIFTY OIL AND GAS',
    'Consumer Durables': 'NIFTY CONSR DURBL', 'Healthcare': 'NIFTY HEALTHCARE',
    'Chemicals': 'Nifty Chemicals',
}
UNIVERSES = {'nifty50': 'Nifty 50', 'nifty500': 'Nifty 500', 'nifty750': 'Nifty Total Market 750', 'fno': 'F&O stocks'}


def universe_symbols(universe, fallback):
    from pathlib import Path
    import csv
    if universe in ('nifty50', 'nifty500'):
        path = Path(__file__).resolve().parent / 'data' / f'{universe}_constituents.csv'
        if not path.exists():
            raise HTTPException(503, f'{UNIVERSES[universe]} constituent list is not installed.')
        with path.open(newline='', encoding='utf-8-sig') as handle:
            return [s for s in (str(r.get('Symbol') or '').strip().upper() for r in csv.DictReader(handle)) if s]
    if universe == 'fno':
        from app.services.instrument_master import display_fno_symbols
        return display_fno_symbols()
    return fallback() if callable(fallback) else fallback


@lru_cache(maxsize=4096)
def _close_day(stamp):
    if len(stamp) > 10:
        timestamp = datetime.fromisoformat(stamp.replace('Z', '+00:00'))
        ist = ZoneInfo('Asia/Kolkata')
        return (timestamp.replace(tzinfo=ist) if timestamp.tzinfo is None else timestamp.astimezone(ist)).date().isoformat()
    return date.fromisoformat(stamp).isoformat()


def closes(rows):
    result = {}
    for row in rows:
        try:
            stamp, value = (str(row.get('time') or row.get('date') or row.get('ts')), row['close']) if isinstance(row, dict) else (str(row[0]), row[1])
            day = _close_day(stamp)
            value = float(value)
            if isfinite(value) and value > 0:
                result[day] = value
        except (ValueError, TypeError, KeyError, IndexError):
            continue
    return result


def compare(histories, benchmarks, start, end, sector_indices=None):
    from app.services.rs_classification import classify_stock, classification_metadata, UNKNOWN
    from statistics import median

    maps = {key: closes(rows) for key, rows in benchmarks.items()}
    common = sorted(set(maps.get('nifty50', {})) & set(maps.get('nifty500', {})))
    starts, ends = [d for d in common if d <= start], [d for d in common if d <= end]
    if not starts or not ends:
        raise ValueError('Both indices need completed daily history covering the selected range.')
    first, last = starts[-1], ends[-1]
    if first >= last or (date.fromisoformat(start)-date.fromisoformat(first)).days > 7 or (date.fromisoformat(end)-date.fromisoformat(last)).days > 7:
        raise ValueError('Index history is stale or the range contains fewer than two completed sessions.')
    # Optional index gaps must not move the comparison dates or break ratings.
    maps={key:maps.get(key,{}) for key in dict.fromkeys((*BENCHMARKS,*maps))}
    index_growth = {key:benchmark_growth(values,first,last) for key,values in maps.items()}
    index_returns = {key:(value-1)*100 if value is not None else None for key,value in index_growth.items()}
    benchmark_status = {key:'Available' if value is not None else 'Missing index close on the comparison dates' for key,value in index_growth.items()}
    result, buckets = [], {'sector': {}, 'industry': {}}
    for symbol, bars in sorted(histories.items()):
        values = closes(bars)
        row = {'symbol': symbol, **classify_stock(symbol), 'start_date': first, 'end_date': last, 'status': 'Available', 'benchmark_status':dict(benchmark_status)}
        for key in maps:
            row.update({key+'_return_pct':index_returns[key], 'rs_'+key+'_ratio':None, 'rs_'+key+'_pct':None, 'excess_'+key+'_pp':None})
        if first not in values or last not in values:
            row['benchmark_status']={key:'Missing stock close on comparison dates' for key in maps}
            row['status'] = 'Missing stock close on comparison dates'
        else:
            growth = values[last]/values[first]
            stock_ret = (growth-1)*100
            row.update(start_price=values[first], end_price=values[last], stock_return_pct=stock_ret,
                       rs_ratio=growth/index_growth['nifty50'])
            for key, ret in index_returns.items():
                row[key+'_return_pct'] = ret
                if ret is not None:
                    row['rs_'+key+'_ratio'] = growth/index_growth[key]
                    row['rs_'+key+'_pct'] = (growth/index_growth[key]-1)*100
                    row['excess_'+key+'_pp'] = stock_ret-ret
            for dimension in buckets:
                if row[dimension] != UNKNOWN:
                    buckets[dimension].setdefault(row[dimension], []).append(row)
        result.append(row)

    summaries = {}
    for dimension, groups in buckets.items():
        summary = []
        for name, members in sorted(groups.items()):
            med_growth = median(1+r['stock_return_pct']/100 for r in members)
            ratio = med_growth/index_growth['nifty50']
            entry = {
                dimension: name, 'count': len(members),
                'above_rs1': sum(r['rs_ratio'] > 1 for r in members),
                'median_rs_ratio': ratio, 'median_stock_return_pct': (med_growth-1)*100,
                'rs_vs_nifty50_pct': (ratio-1)*100,
                'rs_vs_nifty500_pct': (med_growth/index_growth['nifty500']-1)*100,
                'nifty50_return_pct': index_returns['nifty50'], 'nifty500_return_pct': index_returns['nifty500'],
                'strength': 'leading' if ratio > 1 else 'lagging' if ratio < 1 else 'neutral',
            }
            if dimension == 'sector':
                entry.update(_sector_index(name, (sector_indices or {}).get(name), first, last))
            else:
                entry['sector'] = members[0]['sector']
            summary.append(entry)
        summaries[dimension] = sorted(summary, key=lambda r: (-r['median_rs_ratio'], r[dimension]))

    # Exclude the row stock from its own benchmark. Singletons and unknown
    # classifications must not appear as neutral (1.0) peer comparisons.
    for row in result:
        for dimension, groups in buckets.items():
            peers = [r for r in groups.get(row[dimension], []) if r['symbol'] != row['symbol']]
            row['rs_vs_'+dimension] = None
            row[dimension+'_peer_count'] = len(peers)
            row[dimension+'_peer_return_pct'] = None
            status = 'Available'
            if row['status'] != 'Available':
                status = 'Stock comparison prices unavailable'
            elif row[dimension] == UNKNOWN:
                status = dimension.title()+' mapping unavailable'
            elif not peers:
                status = 'No other '+dimension+' peers with comparison prices in this universe'
            else:
                peer_growth = median(1+r['stock_return_pct']/100 for r in peers)
                row['rs_vs_'+dimension] = (1+row['stock_return_pct']/100)/peer_growth
                row[dimension+'_peer_return_pct'] = (peer_growth-1)*100
            row[dimension+'_peer_status'] = status

    return {
        'rows': result, 'start_date': first, 'end_date': last, 'benchmark_returns': index_returns, 'benchmarks':benchmark_metadata(), 'benchmark_status':benchmark_status,
        'available': sum(r['status'] == 'Available' for r in result), 'total': len(result),
        'above_rs1': sum(r.get('rs_ratio', 0) > 1 for r in result),
        **{state+'_'+('sectors' if dim == 'sector' else 'industries'): sum(s['strength'] == state for s in summaries[dim])
           for dim in ('sector', 'industry') for state in ('leading', 'lagging')},
        'sector_summary': summaries['sector'], 'industry_summary': summaries['industry'],
        'classification': {
            **classification_metadata(),
            'sector_mapped': sum(r['sector'] != UNKNOWN for r in result),
            'industry_mapped': sum(r['industry'] != UNKNOWN for r in result),
            'unmapped_symbols': [r['symbol'] for r in result if r['industry'] == UNKNOWN],
        },
    }


def _sector_index(sector, candles, first, last):
    """Sector index return on the same comparison dates, or None when it lacks either close."""
    values = closes(candles or [])
    ret = (values[last]/values[first]-1)*100 if first in values and last in values else None
    return {'index_name': SECTOR_INDICES.get(sector), 'index_return_pct': ret}


@router.get('')
@display_read
@cached_rs
def relative_strength(start: date | None = None, end: date | None = None, universe: str = 'fno'):
    from app.services.cash_daily_history import load_daily_history, completed_day
    from app.lite_market import saved_daily_candles as _daily_candles
    from app.services.fetcher import SYMBOL_TO_INSTRUMENT_KEY
    from app.services.pnf_cash_store import load_state
    now = datetime.now(ZoneInfo('Asia/Kolkata'))
    end = end or now.date()
    start = start or end-timedelta(days=91)
    if start >= end or end > now.date() or (end-start).days > 3660:
        raise HTTPException(400, 'Choose a start before the end, no future dates, and at most ten years.')
    if universe not in UNIVERSES:
        raise HTTPException(400, f"Universe must be one of: {', '.join(UNIVERSES)}.")
    payload = load_rs_history()
    histories = payload.get('histories') or {}
    symbols = universe_symbols(universe, lambda: load_state().get('auto_config', {}).get('symbols') or list(histories))
    stored = lambda symbol: histories.get(symbol) or histories.get(symbol.replace('-', '_'))
    histories = {symbol: stored(symbol) or [] for symbol in dict.fromkeys(symbols)}
    if not histories:
        raise HTTPException(503, 'No cash universe history is stored yet. Run the cash data collector on the connected installation first.')
    # End on a day the stored stock closes also reach; index candles can be a
    # session ahead when the daily stock refresh has not run yet.
    stock_through = max((d for bars in histories.values() for d in closes(bars[-1:])), default=None)
    cutoff = min(end, completed_day(now), *([date.fromisoformat(stock_through)] if stock_through else []))
    benchmarks = {key: _daily_candles(SYMBOL_TO_INSTRUMENT_KEY[symbol], start-timedelta(days=10), cutoff)
                  for key, symbol in [('nifty50', 'NIFTY'), ('nifty500', 'NIFTY500')]}
    benchmarks.update(load_extra(start-timedelta(days=10),cutoff,_daily_candles))
    from concurrent.futures import ThreadPoolExecutor
    from app.services.rs_classification import classify_stock
    wanted = sorted({classify_stock(symbol)['sector'] for symbol in histories} & set(SECTOR_INDICES))
    with ThreadPoolExecutor(6) as pool:
        # Context variables do not cross ThreadPoolExecutor boundaries.
        fetched = pool.map(display_read(lambda sector: _daily_candles('NSE_INDEX|' + SECTOR_INDICES[sector], start-timedelta(days=10), cutoff)), wanted)
        sector_indices = dict(zip(wanted, fetched))
    try:
        result = compare(histories, benchmarks, start.isoformat(), cutoff.isoformat(), sector_indices)
    except ValueError as exc:
        raise HTTPException(503, str(exc)) from exc
    return {
        **result,
        'universe': universe,
        'universe_label': UNIVERSES[universe],
        'requested_start': start.isoformat(),
        'requested_end': end.isoformat(),
        'history_updated_at': payload.get('updated_at'),
        'note': 'Completed daily closes only. RS ratio > 1 = outperforming Nifty 50. RS% = (stock growth / index growth − 1) × 100. Sector/industry peer RS = stock growth / median growth of other stocks in the selected universe and group. No other usable peers = unavailable. Group summaries include all group members. Price returns exclude dividends.',
    }


def new_leaders(current, previous):
    """Stocks (RS ratio > 1 vs Nifty 50) and sectors (median RS > 1) leading now but not on the prior close."""
    def stocks(result):
        return {r['symbol']: r for r in result['rows'] if r.get('rs_ratio') is not None and r['rs_ratio'] > 1}
    def sectors(result):
        return {s['sector']: s for s in result['sector_summary'] if s['strength'] == 'leading' and s['sector'] != 'Unclassified'}
    end, alerts = current['end_date'], []
    old_stocks, old_sectors = stocks(previous), sectors(previous)
    old_ratio = {r['symbol']: r.get('rs_ratio') for r in previous['rows']}
    old_sector_ratio = {s['sector']: s.get('median_rs_ratio') for s in previous['sector_summary']}
    for name, row in sorted(sectors(current).items()):
        if name not in old_sectors and old_sector_ratio.get(name) is not None:
            alerts.append({'id': f'{end}:sector:{name}', 'kind': 'sector', 'name': name, 'rs_ratio': row['median_rs_ratio'],
                           'previous_rs_ratio': old_sector_ratio.get(name), 'end_date': end})
    for name, row in sorted(stocks(current).items(), key=lambda item: -item[1]['rs_ratio']):
        # A stock without a ratio on the prior close (new listing, missing close) is not a change.
        if name not in old_stocks and old_ratio.get(name) is not None:
            alerts.append({'id': f'{end}:stock:{name}', 'kind': 'stock', 'name': name, 'sector': row.get('sector'),
                           'rs_ratio': row['rs_ratio'], 'previous_rs_ratio': old_ratio.get(name), 'end_date': end})
    return alerts


def rs_changes(current, previous):
    """Record genuine transitions only; missing prior history is not a change."""
    def state(ratio):return 'leading' if ratio>1 else 'lagging' if ratio<1 else 'neutral'
    result=[]
    for kind,collection,name_key,ratio_key in (('stock','rows','symbol','rs_ratio'),('sector','sector_summary','sector','median_rs_ratio')):
        prior={r[name_key]:r.get(ratio_key) for r in previous[collection]}
        for row in current[collection]:
            name=row[name_key];old=prior.get(name);new=row.get(ratio_key)
            if name=='Unclassified' or old is None or new is None or not isfinite(old) or not isfinite(new) or state(old)==state(new):continue
            result.append({'id':f"{current['end_date']}:{kind}:{name}", 'kind':kind,'name':name,'sector':row.get('sector'),
                           'previous_rs_ratio':old,'rs_ratio':new,'previous_status':state(old),'status':state(new),'end_date':current['end_date']})
    return sorted(result,key=lambda a:(a['kind'],a['name']))


_ALERT_CACHE = {}


ALERT_WINDOW_DAYS = 91


def _legacy_leader_snapshot(now):
    """What turned leading on the latest completed close: F&O stocks over a rolling
    three-month window, compared with the same-length window one close earlier."""
    import os
    from app.services.cash_daily_history import LIVE_HISTORY, completed_day
    from app.services.market_context_reads import daily_candles
    from app.services.instrument_master import display_fno_symbols
    payload = load_rs_history()
    saved = payload.get('histories') or {}
    symbols = display_fno_symbols()
    histories = {symbol:saved.get(symbol) or saved.get(symbol.replace('-', '_')) or [] for symbol in symbols}
    through = max((day for rows in histories.values() for day in closes(rows[-1:])), default=None)
    if not through:raise HTTPException(503, 'Completed F&O stock history is not available yet.')
    cutoff = min(now.date(), completed_day(now), date.fromisoformat(through))
    window = timedelta(days=ALERT_WINDOW_DAYS)
    benchmarks = {name:daily_candles(key, cutoff-window-timedelta(days=12), cutoff)
                  for name,key in [('nifty50','NSE_INDEX|Nifty 50'),('nifty500','NSE_INDEX|Nifty 500')]}
    try:
        stamp = os.stat(LIVE_HISTORY).st_mtime
    except OSError:
        stamp = None
    from app.services.rs_classification import classification_metadata
    key = (now.date().isoformat(), cutoff.isoformat(), stamp, tuple(symbols),
           repr(benchmarks), classification_metadata()['version'])
    if key not in _ALERT_CACHE:
        try:
            current = compare(histories, benchmarks, (now.date()-window).isoformat(), cutoff.isoformat())
            prior_end = date.fromisoformat(current['end_date']) - timedelta(days=1)
            previous = compare(histories, benchmarks, (prior_end-window).isoformat(), prior_end.isoformat())
        except ValueError as exc:raise HTTPException(503, str(exc)) from exc
        _ALERT_CACHE.clear()
        _ALERT_CACHE[key] = {'alerts': new_leaders(current, previous), 'changes':rs_changes(current,previous), 'end_date': current['end_date'],
                             'previous_date': previous['end_date'], 'period_start': current['start_date'],
                             'window_label': 'rolling 3 months', 'universe_label': UNIVERSES['fno']}
    return dict(_ALERT_CACHE[key])


def _build_leader_alerts():
    from sqlalchemy.exc import SQLAlchemyError
    now = datetime.now(ZoneInfo('Asia/Kolkata'))
    result = {'alerts': [], 'changes': []}
    warnings = []
    try:
        result.update(_legacy_leader_snapshot(now))
    except HTTPException as exc:
        warnings.append('Three-month RS check: '+str(exc.detail))
    try:
        rotation = monitor_rotation_alerts(now=now, stored_only=True)
        result['alerts'] = result.get('alerts', []) + rotation['alerts']
        result['changes'] = result.get('changes', []) + rotation['alerts']
        result['rotation_as_of'] = rotation['as_of']
        if rotation.get('warning'):
            warnings.append(rotation['warning'])
    except (HTTPException, ValueError, SQLAlchemyError) as exc:
        warnings.append('Rotation check: '+str(getattr(exc, 'detail', exc)))
    from app.services import rs_alert_history
    try:
        rs_alert_history.record(result)
        result['alerts']=rs_alert_history.active_alerts(result.get('alerts',[]))
        result['history_saved'] = True
    except SQLAlchemyError:
        result['alerts']=[]
        result['history_saved'] = False
        warnings.append('RS history could not be saved. Check the database in System Health.')
    if warnings:
        result['history_error'] = ' · '.join(warnings)
    return result


from concurrent.futures import ThreadPoolExecutor
from app.services.snapshot_cache import Snapshot

_ALERT_VIEW = Snapshot('rs-alerts', lambda:_build_leader_alerts(), 60, nonblocking=True,
    executor=ThreadPoolExecutor(max_workers=1,thread_name_prefix='rs-alert-read'),
    empty={'alerts':[], 'changes':[], 'history_saved':False})


@router.get('/alerts')
@display_read
def leader_alerts():
    # Bell polling must never calculate rankings, download history or write events.
    result = _ALERT_VIEW.get()
    now = datetime.now(ZoneInfo('Asia/Kolkata'))
    def active(alert):
        try:return datetime.fromisoformat(alert['expires_at']) > now
        except (KeyError, TypeError, ValueError):return False
    return {**result, 'alerts':[alert for alert in result.get('alerts',[]) if active(alert)]}


@router.get('/alerts/history')
@display_read
def alert_history(request:Request,limit:int=100,offset:int=0):
    from app.services import rs_alert_history
    from sqlalchemy.exc import SQLAlchemyError
    if not 1<=limit<=200 or offset<0:raise HTTPException(400,'Invalid history page.')
    try:return rs_alert_history.list_events(request.state.user.get('id') or request.state.user['username'],limit,offset)
    except SQLAlchemyError as exc:raise HTTPException(503,'RS history is unavailable. Check the database in System Health.') from exc


@router.post('/alerts/history/read')
def read_alert_history(payload:dict,request:Request):
    from app.services import rs_alert_history
    from sqlalchemy.exc import SQLAlchemyError
    try:return rs_alert_history.mark_read(request.state.user.get('id') or request.state.user['username'],payload.get('ids',[]))
    except ValueError as exc:raise HTTPException(400,str(exc)) from exc
    except SQLAlchemyError as exc:raise HTTPException(503,'Could not save read status. Check the database in System Health.') from exc


# Preview calculations are cached separately from the existing three-month RS
# checks. A changed daily file, membership list or classification invalidates it.
_ROTATION_CACHE = {}
_ROTATION_LOCK = threading.RLock()
_ROTATION_SAVED_KEY = None


def _completed_rotation_session(now):
    from app.services.cash_daily_history import completed_exchange_session
    try:
        return completed_exchange_session(now, allow_network=False)
    except ValueError as exc:
        raise HTTPException(503, str(exc)) from exc


@router.get('/today')
@display_read
def live_today(universe: str = 'fno', benchmark: str = 'nifty500'):
    """Separate live marks; never archives an incomplete daily RS observation."""
    from app.services.rs_live_today import build_today, read_quotes, session_phase
    from app.services.market_data_store import IST
    from app.services.market_hours import saved_exchange_holidays
    from app.services.cash_daily_history import completed_exchange_session
    from app.services.rs_classification import classify_stock
    from app.services.instrument_master import get_master_rows, display_fno_symbols, display_catalogue_status
    from app.services.pnf_cash_breadth import resolve_instruments
    if universe not in UNIVERSES or benchmark not in BENCHMARKS:
        raise HTTPException(400, 'Choose a supported universe and benchmark.')
    now = datetime.now(IST)
    phase = session_phase(now, saved_exchange_holidays())
    previous = completed_exchange_session(now.replace(hour=9, minute=15), allow_network=False).isoformat()
    # Quote previous closes need no multi-year history decode or download.
    histories={}
    if universe=='fno':symbols=display_fno_symbols()
    elif universe=='nifty750':
        import csv
        from pathlib import Path
        with (Path(__file__).resolve().parent/'data'/'cash_v2_total_market_sectors.csv').open(encoding='utf-8-sig') as file:symbols=[r['Symbol'] for r in csv.DictReader(file)]
    else:symbols=universe_symbols(universe,[])
    symbols=sorted(set(symbols))
    try:instruments = resolve_instruments(symbols, get_master_rows())
    except Exception:instruments = {}
    key = BENCHMARKS[benchmark]['instrument_key']
    try:
        quotes, warning = read_quotes([*instruments.values(), key], benchmark_key=key, now=now, phase=phase)
    except Exception:
        quotes, warning = {}, 'Shared live quotes are unavailable. Connect the existing market feed; no daily-history download is started by this view.'
    result = build_today(symbols, instruments, quotes, histories, now=now, previous_session=previous,
                         benchmark=benchmark, classify=classify_stock, phase=phase)
    return {**result, 'universe': universe, 'universe_label': UNIVERSES[universe], 'warning': warning, 'catalogue':display_catalogue_status()}


@router.get('/trading-shortlist')
@display_read
def trading_shortlist(universe: str = 'fno', benchmark: str = 'nifty500'):
    """Live analytical setup levels; never advances a strategy or places orders."""
    from app.services.rs_shortlist_data import rating_snapshot, candles_for_today
    from app.services.rs_trading_shortlist import build_shortlist
    today = live_today(universe=universe, benchmark=benchmark)
    now = datetime.fromisoformat(today['generated_at'])
    ratings, warning = rating_snapshot(today['previous_session'])
    candles, pending = candles_for_today(today, ratings, now)
    return build_shortlist(today, ratings, candles, now=now, rating_warning=warning,
                          history_pending=pending or bool(warning and warning.startswith('Preparing completed RS')))


@router.get('/rotation')
@display_read
@cached_rs
def rotation_monitor(end: date | None = None, universe: str = 'fno', benchmark: str = 'nifty500', refresh: bool = False):
    return rotation_snapshot(end=end, universe=universe, benchmark=benchmark, refresh=refresh)


def rotation_snapshot(*, end=None, universe='fno', benchmark='nifty500', now=None, payload=None, refresh=False, stored_only=False):
    import os
    from hashlib import sha256
    from app.services.cash_daily_history import LIVE_HISTORY, load_daily_history, request_daily_history_refresh
    from app.services.rs_classification import classification_metadata
    from app.services.rs_rotation import build_rotation, MODEL_VERSION
    from app.services.pnf_cash_store import load_state
    from app.lite_market import saved_daily_candles as _daily_candles
    if stored_only:
        from app.services.market_context_reads import daily_candles as _daily_candles
    from app.services.fetcher import SYMBOL_TO_INSTRUMENT_KEY
    now = now or datetime.now(ZoneInfo('Asia/Kolkata'))
    end = end or now.date()
    if universe not in UNIVERSES or benchmark not in ('nifty50', 'nifty500'):
        raise HTTPException(400, 'Choose a supported universe and either Nifty 50 or Nifty 500.')
    if end > now.date() or end < now.date()-timedelta(days=3660):
        raise HTTPException(400, 'Choose a date within the past ten years, with no future dates.')
    expected = _completed_rotation_session(now)
    live_request = payload is None
    payload = payload if payload is not None else load_rs_history()
    saved = payload.get('histories') or {}
    symbols = sorted(set(universe_symbols(universe, lambda: load_state().get('auto_config', {}).get('symbols') or list(saved))))
    histories = {s: saved.get(s) or saved.get(s.replace('-', '_')) or [] for s in symbols}
    # Use actual stock candle dates, never an older file-level 'through' label.
    # A provider lag can otherwise freeze the view even after newer bars arrive.
    desired = min(end, expected)
    stock_closes = {symbol: {day: value for day, value in closes(rows).items() if day <= desired.isoformat()}
                    for symbol, rows in histories.items()}
    through = max((day for values in stock_closes.values() for day in values if day <= desired.isoformat()), default=None)
    current_count = sum(expected.isoformat() in values for values in stock_closes.values())
    current_coverage = current_count / len(histories) if histories else 0
    cutoff = min(desired, date.fromisoformat(through)) if through else desired
    refresh_state = None
    if live_request and not stored_only and end >= expected and current_coverage < .95:
        refresh_state = request_daily_history_refresh(now=now, allow_outside_hours=refresh)
    if max((len(rows) for rows in histories.values()), default=0) < 61:
        raise HTTPException(503, 'Rotation needs at least 61 stored stock closes. Run the connected daily collector first.')
    if not any(histories.values()):
        raise HTTPException(503, 'No daily stock history is stored. Run the connected cash collector first.')
    if through is None:
        raise HTTPException(503, 'No valid completed stock closes exist on or before this date. Refresh daily history first.')
    classification = classification_metadata()
    try:
        stamp = os.stat(LIVE_HISTORY).st_mtime_ns
    except OSError:
        stamp = None
    tail_version = sha256(repr([(symbol, len(values), list(values.items())[-2:]) for symbol, values in stock_closes.items()]).encode()).hexdigest()
    key = (cutoff.isoformat(), universe, benchmark, stored_only, payload.get('updated_at'), stamp, tail_version,
           sha256('|'.join(symbols).encode()).hexdigest(), classification['version'], MODEL_VERSION)
    with _ROTATION_LOCK:
        cached = _ROTATION_CACHE.get(key)
        # Index closes can arrive after the stock file. Retry that incomplete
        # current-session view instead of caching it for the entire day.
        retry_lagging = cached and cached['as_of'] != cutoff.isoformat() and time.monotonic()-cached['_cached_at'] >= 60
        if cached is None or retry_lagging:
            candles = {name: _daily_candles(SYMBOL_TO_INSTRUMENT_KEY[symbol], cutoff-timedelta(days=450), cutoff)
                       for name, symbol in [('nifty50', 'NIFTY'), ('nifty500', 'NIFTY500')]}
            try:
                calculated = build_rotation(histories, candles, cutoff.isoformat(), benchmark=benchmark)
            except ValueError as exc:
                raise HTTPException(503, str(exc)) from exc
            if len(_ROTATION_CACHE) >= 12:
                _ROTATION_CACHE.pop(next(iter(_ROTATION_CACHE)))
            _ROTATION_CACHE[key] = {**calculated, 'universe': universe, 'universe_label': UNIVERSES[universe],
                                    'history_updated_at': payload.get('updated_at'), 'classification_version': classification['version'],
                                    'data_version': sha256(repr(key).encode()).hexdigest()[:16], '_cached_at': time.monotonic()}
        snapshot = {k: v for k, v in _ROTATION_CACHE[key].items() if k != '_cached_at'}
    fresh = snapshot['as_of'] == expected.isoformat() and cutoff == expected and current_coverage >= .95
    return {**snapshot, 'expected_session': expected.isoformat(), 'requested_end': end.isoformat(), 'fresh': fresh,
            'stock_history_through': through, 'history_refresh': refresh_state,
            'stocks_current': current_count, 'stocks_total': len(histories), 'stock_session_coverage_pct': round(current_coverage*100, 2),
            'alert_scope': 'Automatic bell alerts monitor Nifty Total Market 750 against Nifty 500. Other universes/benchmarks and past dates are analysis previews.',
            'warning': None if fresh else (
                f"Stock candles currently reach {through}; the latest completed session is {expected.isoformat()}. No new rotation alerts are emitted until fresh data arrives."
                if through and cutoff.isoformat() == through and through < expected.isoformat() and end >= expected
                else f"Latest-session stock coverage: {current_count}/{len(histories)}. Waiting for at least 95% before treating this snapshot as current or emitting alerts."
                if end >= expected and current_coverage < .95
                else f"Benchmark candles currently reach {snapshot['as_of']}; waiting for {cutoff.isoformat()}. No new rotation alerts are emitted until fresh data arrives."
                if snapshot['as_of'] < cutoff.isoformat()
                else 'Historical snapshot. No new rotation alerts are emitted from this preview.')}


def monitor_rotation_alerts(*, now=None, payload=None, stored_only=False):
    """Called by the daily collector and bell polling; unique IDs survive restarts."""
    global _ROTATION_SAVED_KEY
    from app.services.rs_rotation import rotation_events
    from app.services import rs_alert_history
    snapshot = rotation_snapshot(universe='nifty750', now=now, payload=payload, stored_only=stored_only)
    alerts = rotation_events(snapshot) if snapshot['fresh'] else []
    key = (snapshot['as_of'], snapshot.get('data_version', snapshot['history_updated_at']), snapshot['classification_version'])
    if snapshot['fresh'] and key != _ROTATION_SAVED_KEY:
        rs_alert_history.record({'changes': alerts})
        from app.services.terminal_display_snapshot import publish_rotation
        publish_rotation(snapshot)
        _ROTATION_SAVED_KEY = key
    return {'alerts': alerts, 'as_of': snapshot['as_of'], 'warning': snapshot['warning']}


@router.get('/group-performance')
@display_read
@cached_rs
def group_performance(end: date | None = None, universe: str = 'fno', refresh: bool = False):
    """Median returns and separately labelled group percentiles; no trading."""
    from app.services.cash_daily_history import load_daily_history, request_daily_history_refresh
    from app.services.pnf_cash_store import load_state
    from app.lite_market import saved_daily_candles as _daily_candles
    from app.services.rs_group_performance import build_group_performance
    now = datetime.now(ZoneInfo('Asia/Kolkata'))
    end = end or now.date()
    if universe not in UNIVERSES or end > now.date() or end < now.date()-timedelta(days=3660):
        raise HTTPException(400, 'Choose a supported universe and a date within the past ten years, with no future dates.')
    expected = _completed_rotation_session(now)
    desired = min(end, expected)
    payload = load_rs_history()
    saved = payload.get('histories') or {}
    symbols = sorted(set(universe_symbols(universe, lambda: load_state().get('auto_config', {}).get('symbols') or list(saved))))
    histories = {s: saved.get(s) or saved.get(s.replace('-', '_')) or [] for s in symbols}
    through = max((d for rows in histories.values() for d in closes(rows) if d <= desired.isoformat()), default=None)
    if through is None:
        raise HTTPException(503, 'No completed stock closes are stored for this date. Run the connected daily collector first.')
    cutoff = min(desired, date.fromisoformat(through))
    current_count = sum(desired.isoformat() in closes(rows) for rows in histories.values())
    refresh_state = None
    if end >= expected and current_count < len(histories)*.95:
        refresh_state = request_daily_history_refresh(now=now, allow_outside_hours=refresh)
    candles = _daily_candles('NSE_INDEX|Nifty 50', cutoff-timedelta(days=450), cutoff)
    try:
        result = build_group_performance(histories, closes(candles), cutoff.isoformat())
    except ValueError as exc:
        raise HTTPException(503, str(exc)) from exc
    count = sum(result['as_of'] in closes(rows) for rows in histories.values())
    fresh = result['as_of'] == expected.isoformat() and count >= len(histories)*.95
    from app.services.rs_classification import classification_metadata
    return {**result, 'classification': classification_metadata(),
            'universe': universe, 'universe_label': UNIVERSES[universe], 'fresh': fresh,
            'expected_session': expected.isoformat(), 'requested_end': end.isoformat(), 'history_refresh': refresh_state,
            'history_updated_at': payload.get('updated_at'), 'stocks_current': count,
            'warning': None if fresh else (f"Stored data as of {result['as_of']}; latest completed session {expected.isoformat()}. "
                f"Stocks with an as-of close: {count}/{len(histories)}. See each group's coverage."
                if end >= expected else 'Historical preview using the displayed completed session.')}


_STRENGTH_CACHE = {}
_STRENGTH_LOCK = threading.RLock()


def strength_snapshot(*, end=None, universe='fno', refresh=False, now=None, payload=None, archive_observed=False):
    import copy
    from hashlib import sha256
    from app.services.cash_daily_history import LIVE_HISTORY, load_daily_history, request_daily_history_refresh
    from app.services.rs_classification import classification_metadata
    from app.lite_market import saved_daily_candles as _daily_candles
    from app.services.rs_strength import build_strength, canonical_symbols, load_snapshots, save_snapshot
    now = now or datetime.now(ZoneInfo('Asia/Kolkata'))
    end = end or now.date()
    if universe not in UNIVERSES or end > now.date() or end < now.date()-timedelta(days=3660):
        raise HTTPException(400, 'Choose a supported universe and a date within the past ten years, with no future dates.')
    expected = _completed_rotation_session(now)
    desired = min(end, expected)
    live_request = payload is None
    from app.services.instrument_master import display_mode
    # Browsing must not wait behind the collector's rating publication.
    archive_enabled = live_request or archive_observed
    publish_enabled = archive_observed or live_request and not display_mode()
    payload = payload if payload is not None else load_rs_history()
    saved = payload.get('histories') or {}
    reference = canonical_symbols()
    display = reference if universe == 'nifty750' else universe_symbols(universe, reference)
    symbols = sorted(set(reference) | set(display))
    histories = {s: saved.get(s) or saved.get(s.replace('-', '_')) or [] for s in symbols}
    stock_dates = {s:closes(bars) for s,bars in histories.items()}
    through = max((d for s in reference for d in stock_dates.get(s,{}) if d <= desired.isoformat()), default=None)
    if through is None:
        raise HTTPException(503, 'No reference-universe daily closes are stored. Run the connected cash collector first.')
    current = sum(desired.isoformat() in stock_dates.get(s,{}) for s in reference)
    history_refresh = None
    if live_request and end >= expected and current < .95*len(reference):
        history_refresh = request_daily_history_refresh(now=now, allow_outside_hours=refresh)
    cutoff = min(desired, date.fromisoformat(through))
    benchmarks = {k: _daily_candles('NSE_INDEX|'+name, cutoff-timedelta(days=800), cutoff)
                  for k, name in [('nifty50', 'Nifty 50'), ('nifty500', 'Nifty 500')]}
    sessions = sorted(set(closes(benchmarks['nifty50'])) & set(closes(benchmarks['nifty500'])))
    days = [sessions[-1-offset] for offset in (5, 21) if len(sessions) > offset]
    archive_warning = None
    try:
        archived = load_snapshots(days) if archive_enabled else {}
    except Exception:
        archived = {}
        archive_warning = 'Rating history database unavailable; rank changes are reconstructed from current membership.'
    try:
        file_stamp = LIVE_HISTORY.stat().st_mtime_ns if live_request else None
    except OSError:
        file_stamp = None
    cache_key = (cutoff.isoformat(), payload.get('updated_at'), file_stamp, tuple(symbols), tuple(reference),
                 classification_metadata()['version'], sha256(repr(benchmarks).encode()).hexdigest(),
                 sha256(repr(archived).encode()).hexdigest()) if file_stamp is not None else None
    with _STRENGTH_LOCK:
        if cache_key and cache_key in _STRENGTH_CACHE:
            result = copy.deepcopy(_STRENGTH_CACHE[cache_key])
        else:
            try:
                result = build_strength(histories, benchmarks, cutoff.isoformat(), reference, archived=archived)
            except ValueError as exc:
                raise HTTPException(503, str(exc)) from exc
            if cache_key:
                if len(_STRENGTH_CACHE) >= 4:
                    _STRENGTH_CACHE.pop(next(iter(_STRENGTH_CACHE)))
                _STRENGTH_CACHE[cache_key] = copy.deepcopy(result)
    actual_count = sum(result['as_of'] in stock_dates.get(s,{}) for s in reference)
    fresh = result['as_of'] == expected.isoformat() and actual_count >= .95*len(reference)
    result['reference_symbols'] = reference
    archive_status = 'Historical preview — not stored'
    if fresh and publish_enabled and result['reference_eligible'] >= 2:
        try:
            save_snapshot(result)
            archive_status = 'Daily snapshot stored'
        except Exception:
            archive_status = 'Snapshot not stored — database unavailable'
            archive_warning = 'Could not archive this daily rating. Current calculations remain available.'
    elif result['reference_eligible'] < 2:
        archive_status = 'Insufficient eligible reference stocks — not stored'
    elif not fresh:
        archive_status = 'Incomplete or historical data — not stored'
    elif archive_enabled and not publish_enabled:
        archive_status = 'Daily snapshot publication is handled by the collector'
    result.update(universe=universe, universe_label=UNIVERSES[universe], requested_end=end.isoformat(), expected_session=expected.isoformat(),
                  fresh=fresh, history_refresh=history_refresh, archive_status=archive_status, archive_warning=archive_warning,
                  warning=None if fresh else f"As of {result['as_of']}; latest completed session {expected.isoformat()}. Reference stocks with as-of close: {actual_count}/{len(reference)}. No incomplete daily rating is archived.",
                  history_updated_at=payload.get('updated_at'))
    # Keep the reference calculation independent of visible universe/search.
    visible = set(display)
    result['rows'] = [r for r in result['rows'] if r['symbol'] in visible]
    return result, histories, benchmarks


@router.get('/strength-ranking')
@display_read
@cached_rs
def strength_ranking(end: date | None = None, universe: str = 'fno', refresh: bool = False):
    return strength_snapshot(end=end, universe=universe, refresh=refresh)[0]


@router.get('/strength-ranking/{symbol}')
@display_read
def strength_stock_detail(symbol: str, end: date | None = None, universe: str = 'fno'):
    from app.services.rs_strength import stock_detail
    result, histories, benchmarks = strength_snapshot(end=end, universe=universe)
    symbol = symbol.strip().upper()
    row = next((r for r in result['rows'] if r['symbol'] == symbol), None)
    if row is None:
        raise HTTPException(404, 'Stock is not in the selected display universe.')
    from app.services.rs_benchmarks import load_extra
    from app.lite_market import saved_daily_candles as _daily_candles
    cutoff=date.fromisoformat(result['as_of'])
    benchmarks={**benchmarks,**load_extra(cutoff-timedelta(days=800),cutoff,_daily_candles)}
    return {**stock_detail(histories, benchmarks, result['as_of'], symbol, row),
            **{k: result[k] for k in ('as_of', 'fresh', 'method', 'model_version', 'reference_universe', 'reference_total', 'reference_eligible', 'warning')}}


_OVERVIEW_CACHE={}
_OVERVIEW_LOCK=threading.RLock()


@router.get('/overview')
@display_read
@cached_rs
def rs_overview(end: date | None = None, universe: str = 'fno', benchmark: str = 'nifty500', refresh: bool = False):
    """Reuse one rating/history load for the landing page; never mix snapshot dates."""
    from hashlib import sha256
    from app.services.rs_overview import build_overview
    from app.services.rs_rotation import build_rotation
    from app.services.rs_classification import classification_metadata
    if benchmark not in ('nifty50','nifty500'):raise HTTPException(400,'Choose Nifty 50 or Nifty 500 as the rotation benchmark.')
    ranking,histories,benchmarks=strength_snapshot(end=end,universe=universe,refresh=refresh)
    symbols={r['symbol'] for r in ranking['rows']};selected={s:histories[s] for s in symbols}
    key=(universe,benchmark,ranking['as_of'],ranking.get('expected_session'),ranking.get('fresh'),classification_metadata()['version'],
         sha256(repr((selected,benchmarks,ranking)).encode()).hexdigest())
    with _OVERVIEW_LOCK:
        if key not in _OVERVIEW_CACHE:
            try:rotation=build_rotation(selected,benchmarks,ranking['as_of'],benchmark=benchmark,trail_sessions=20)
            except ValueError as exc:rotation=None;rotation_error=str(exc)
            else:rotation_error=None
            result=build_overview(ranking,rotation,selected,benchmarks,benchmark=benchmark)
            result['rotation_warning']=rotation_error
            result['snapshot_id']=sha256(repr(result).encode()).hexdigest()[:24]
            if len(_OVERVIEW_CACHE)>=4:_OVERVIEW_CACHE.pop(next(iter(_OVERVIEW_CACHE)))
            _OVERVIEW_CACHE[key]=result
        return {**_OVERVIEW_CACHE[key],'history_refresh':ranking.get('history_refresh')}


@router.get('/overview/pdf')
@display_read
def rs_overview_pdf(end: date | None = None, universe: str = 'fno', benchmark: str = 'nifty500',
                    sessions: int = 5, snapshot_id: str | None = None):
    """Authenticated by the same Relative Strength permission as /overview."""
    import base64
    from app.services.rs_overview_report import build_overview_pdf
    if sessions not in (1,5,20):raise HTTPException(400,'Choose 1, 5 or 20 completed sessions.')
    # An on-screen export must use that exact cached snapshot, including coverage.
    # This also avoids another history load just to download the same data.
    if snapshot_id:
        with _OVERVIEW_LOCK:
            result=next((r for r in _OVERVIEW_CACHE.values() if r.get('snapshot_id')==snapshot_id
                         and r['universe']==universe and r['benchmark']==benchmark
                         and (end is None or r['as_of']==end.isoformat())),None)
        if result is None:raise HTTPException(409,'This RS snapshot has changed or expired. Refresh the overview, then download again.')
    else:result=rs_overview(end=end,universe=universe,benchmark=benchmark,refresh=False)
    try:content=build_overview_pdf(result,sessions)
    except ImportError as exc:raise HTTPException(503,'PDF export requires the updated requirements.txt dependencies. Install them and restart the API.') from exc
    return {'filename':f'rs-overview-{universe}-{result["as_of"]}-{sessions}-sessions.pdf',
            'mime_type':'application/pdf','content_base64':base64.b64encode(content).decode('ascii'),
            'as_of':result['as_of'],'sessions':sessions,'snapshot_id':result['snapshot_id']}
