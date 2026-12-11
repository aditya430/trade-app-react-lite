"""Bounded read caches. Source versions invalidate results; no trading state is cached."""
import copy
import inspect
import threading
import time
from functools import wraps
from app.services import operations_monitor as operations


class ReadCache:
    def __init__(self, max_entries=24, clock=time.monotonic, name="analysis"):
        self.name = name
        self.max_entries, self.clock = max_entries, clock
        self.values = {}; self.lock = threading.RLock(); self.flights = {}

    def clear(self):
        with self.lock: self.values.clear()

    def get(self, key, version, build, *, ttl=30, force=False, clone=True):
        if version is None:
            operations.count(f'cache:{self.name}:bypass')
            return build()
        with self.lock:
            row = self.values.get(key)
            if not force and row and row[0] == version and self.clock()-row[1] < ttl:
                operations.count(f'cache:{self.name}:hit')
                return copy.deepcopy(row[2]) if clone else row[2]
            flight = self.flights.get((key,version))
            if flight is None:
                flight={'event':threading.Event()};self.flights[(key,version)]=flight;owner=True
            else: owner=False
        operations.count(f'cache:{self.name}:miss' if owner else f'cache:{self.name}:shared wait')
        if not owner:
            if not flight['event'].wait(45): raise TimeoutError('Analysis refresh is still running; try again shortly')
            if 'error' in flight: raise flight['error']
            return copy.deepcopy(flight['value']) if clone else flight['value']
        started = time.monotonic()
        try:
            value = build()
            with self.lock:
                if len(self.values)>=self.max_entries:self.values.pop(next(iter(self.values)))
                self.values[key] = (version,self.clock(),value)
                flight['value'] = value
            return copy.deepcopy(value) if clone else value
        except BaseException as exc: flight['error']=exc;raise
        finally:
            operations.timing(f'cache:{self.name}:build', time.monotonic()-started, 'error' in flight)
            with self.lock:self.flights.pop((key,version),None);flight['event'].set()


HISTORY = ReadCache(2, name="history")
RESPONSES = ReadCache(24, name="responses")
CHAIN = ReadCache(2, name="chain")


def file_version(path):
    try:
        s=path.stat();return (str(path),s.st_mtime_ns,s.st_size,s.st_ino)
    except OSError:return None


def load_rs_history():
    from app.services import cash_daily_history as source
    version=file_version(source.LIVE_HISTORY)
    if version is not None: version=(version,id(source.load_daily_history))
    # RS calculations treat the loaded history as read-only. No gzip/JSON decode
    # per HTTP request, and no expensive copy of the entire stock history.
    return HISTORY.get('rs-history',version,source.load_daily_history,ttl=3600,clone=False)


def rs_version():
    from datetime import datetime
    from zoneinfo import ZoneInfo
    from app.services.cash_daily_history import LIVE_HISTORY
    from app.services.rs_classification import classification_metadata
    version=file_version(LIVE_HISTORY)
    return (version,classification_metadata()['version'],datetime.now(ZoneInfo('Asia/Kolkata')).date().isoformat()) if version else None


def cached_rs(fn):
    from .instrument_master import display_read
    signature=inspect.signature(fn)
    @wraps(fn)
    @display_read
    def read(*args,**kwargs):
        values=signature.bind(*args,**kwargs);values.apply_defaults()
        key=(fn.__name__,repr(sorted(values.arguments.items())))
        return RESPONSES.get(key,rs_version(),lambda:fn(*args,**kwargs),ttl=30,force=bool(values.arguments.get('refresh')))
    return read


def chain_snapshot(kind):
    from app.services.runtime_state import get_runtime_state, get_runtime_state_updated_at
    from .price_analysis import snapshot
    stored=snapshot()
    version=(get_runtime_state_updated_at('chain_results_cache'),stored.get('updated_at'))
    def build():
        from app.services.mtf_dashboard import build_mtf_watchlist
        from app.services.fo_scanner_divergence import scan_fo_divergence_setups
        source=get_runtime_state('chain_results_cache',{}) or {}
        merged={r['symbol']:r for r in source.get('results',[]) if r.get('symbol')}
        for row in stored.get('results',[]):
            old=merged.get(row['symbol'],{})
            overview=dict(old.get('chain_overview') or {})
            for key,value in row.get('chain_overview',{}).items():
                previous=overview.get(key) or {}
                # A failed/missing refresh cannot erase a newer usable result.
                old_time=str(previous.get('scan_time') or previous.get('last_candle_time') or '')
                if value.get('status')=='ok' and str(value.get('scan_time') or row.get('source_at') or '')>=old_time or not previous:overview[key]=value
            merged[row['symbol']]={**old,**row,'chain_overview':overview}
        results=list(merged.values())
        source={**source,'results':results,'updated_at':max(filter(None,[source.get('updated_at'),stored.get('updated_at')]),default=None)}
        rows,stats=scan_fo_divergence_setups(results,direction_filter='all',timeframes=('4h','daily','weekly'),ob_os_only=True,divergence_type_filter='regular') if results else ([],{'universe':0})
        rows=[{**r,'side':r.get('side') or r.get('signal')} for r in rows]
        divergence={'status':'ok' if results else 'not_started','snapshot_updated_at':source.get('updated_at'),
            'rows':rows,'watchlist':rows,'holdings':[],'closed_trades':[],'stats':stats,'universe_count':stats.get('universe',0),
            'timeframes':['4h','daily','weekly'],
            'strength_explanation':'Divergence strength = min(100, floor(12 × absolute RSI difference + 3 × absolute price change %)). A magnitude score, not a win probability.',
            'lifecycle_explanation':'Forming: both price and RSI qualify using available left candles. Swing confirmed: two subsequent completed candles establish both swings. Reversal confirmed: a completed candle also breaks the intervening price low and RSI trough for bearish signals, or price high and RSI peak for bullish signals. RSI anchors must be distinct swings at the same price timestamps; intervening RSI cannot cross their connecting line. Neither confirmation guarantees a future move. Invalidated signals remain for ten candles.'}
        if not results:divergence['reason']="Waiting for the collector's F&O divergence snapshots."
        elif stats.get('awaiting_revalidation'):
            divergence['reason']=f"{stats['awaiting_revalidation']} cached timeframes await RSI-swing revalidation on the next collector refresh. Old-rule signals are excluded."
        coverage={k:stored.get(k) for k in ('universe_count','evaluated_count','issues','source')}
        divergence['data_coverage']=coverage
        mtf=build_mtf_watchlist(source);mtf['data_coverage']=coverage
        if not results:
            reason='Stored-price analysis is preparing. No completed PostgreSQL candles have been evaluated yet; this is not a zero-signal result.'
            divergence['reason']=reason;mtf['reason']=reason
        return {'mtf':mtf,'divergence':divergence}
    return CHAIN.get('chain-analysis',version,build,ttl=60)[kind]
