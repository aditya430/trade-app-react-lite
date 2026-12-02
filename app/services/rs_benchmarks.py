"""Named price benchmarks; percentile-rating and rotation models stay independent."""
from app.services.analysis_cache import ReadCache

BENCHMARKS = {
    'nifty50': {'name':'Nifty 50','instrument_key':'NSE_INDEX|Nifty 50'},
    'nifty500': {'name':'Nifty 500 (CNX 500)','instrument_key':'NSE_INDEX|Nifty 500'},
    'banknifty': {'name':'Bank Nifty','instrument_key':'NSE_INDEX|Nifty Bank'},
    'midcap100': {'name':'Nifty Midcap 100 (CNX Midcap)','instrument_key':'NSE_INDEX|NIFTY MIDCAP 100'},
    'smallcap100': {'name':'Nifty Smallcap 100 (CNX Smallcap)','instrument_key':'NSE_INDEX|NIFTY SMLCAP 100'},
}
EXTRA_BENCHMARKS = ('banknifty','midcap100','smallcap100')
_HISTORY = ReadCache(16)


def metadata():
    return [{'key':key,**value} for key,value in BENCHMARKS.items()]


def load_extra(start,end,fetch):
    """At most three shared index reads, never one download per stock.

    This is only called by stock comparisons/details, not the default overview.
    Existing broker/candle caches provide longer-lived persistence. Retry a
    temporarily unavailable index after a bounded short read-cache interval.
    """
    from concurrent.futures import ThreadPoolExecutor
    def one(key):
        def read():
            try:return fetch(BENCHMARKS[key]['instrument_key'],start,end) or []
            except Exception:return []
        return _HISTORY.get((key,str(start),str(end)),id(fetch),read,ttl=60)
    with ThreadPoolExecutor(max_workers=3,thread_name_prefix='rs-index-comparison') as pool:
        return dict(zip(EXTRA_BENCHMARKS,pool.map(one,EXTRA_BENCHMARKS)))


def growth(values,first,last):
    return values[last]/values[first] if first in values and last in values else None
