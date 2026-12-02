"""Shared completed-candle calculations and quote checks for Leadership strategies."""
import threading
from datetime import datetime, timedelta

import pandas as pd

from app.services.market_hours import IST

QUOTE_DEFAULTS = {"quote_max_age_seconds": 90}
DAILY = {}
MAX_DAILY_DATASETS = 64
_DAILY_LOCK = threading.RLock()

def stamp(value):
    t = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
    return (t.replace(tzinfo=IST) if t.tzinfo is None else t).astimezone(IST)

def ema(values, period):
    return pd.Series(values, dtype=float).ewm(span=int(period), adjust=False).mean().tolist()

def pivots(bars, key, n):
    result = []
    for i in range(n, len(bars)-n):
        window = [float(b[key]) for b in bars[i-n:i+n+1]]
        v = float(bars[i][key])
        if v == (max(window) if key == 'high' else min(window)) and window.count(v) == 1:
            result.append(i)
    return result

def fresh(q,now,p):
    from app.services.paper_execution import fresh as checked
    from app.services.paper_execution import observation
    observation(q, now)
    return checked(q,now,p['quote_max_age_seconds'],report=True) and bool(q.get('ltp'))

def daily(key,now,expected):
    from app.services.futures_dashboard import _daily_candles
    cache_key=(key,expected.isoformat())
    with _DAILY_LOCK:
        cached=DAILY.pop(cache_key,None)
        if cached is not None:
            DAILY[cache_key]=cached
            return cached
    bars=_daily_candles(key,now.date()-timedelta(days=750),expected)
    bars=[b for b in bars if stamp(b['time']).date()<=expected]
    if not bars or stamp(bars[-1]['time']).date()!=expected: raise ValueError('Latest completed daily candle unavailable')
    with _DAILY_LOCK:
        # An older completed-day copy must not accumulate on every session.
        for old in list(DAILY):
            if old[1] < cache_key[1]:
                del DAILY[old]
        DAILY[cache_key]=bars
        while len(DAILY)>MAX_DAILY_DATASETS:
            del DAILY[next(iter(DAILY))]
    return bars
