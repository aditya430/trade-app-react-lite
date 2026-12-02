"""Shared read-only request budgets and 429 cooldowns; never retries orders.

The SQLite coordinator is shared by API/collector processes in this checkout.
Only account hashes, endpoint families and times are stored, never credentials.
https://upstox.com/developer/api-documentation/rate-limiting/
"""
from __future__ import annotations
from contextlib import contextmanager
import copy
import hashlib
import json
import math
import os
import re
import sqlite3
import threading
import time
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import requests

from app.lite_paths import STATE
PATH = STATE / 'broker-request-budget.sqlite3'


class MarketDataDeferred(requests.HTTPError):
    def __init__(self, seconds, family, *, provider=False):
        self.retry_after = max(1, math.ceil(seconds))
        self.family = family
        self.provider_cooldown = bool(provider)
        response = requests.Response(); response.status_code = 429
        response.headers['Retry-After'] = str(self.retry_after)
        super().__init__(f"Market data {'provider cooldown' if provider else 'request budget'}: {family}; retry in {self.retry_after}s. Stored trades remain available; fresh prices are required for execution.", response=response)


def family(path):
    if 'historical-candle' in path: return 'history'
    if 'market-quote' in path: return 'quotes'
    if '/option/' in path: return 'options'
    if '/market/' in path: return 'calendar'
    return 'other_reads'


# The stored daily-close refresh needs ~750 history calls in one burst (one per
# stock). A dedicated pool stops live polling and paper strategies from starving
# it; it still honours a provider (429) cooldown on the shared history pool.
#
# The NIFTY EMA option paper book needs a fresh 1-minute index fetch, index and
# option quotes and, on entry, the option chain within ~90 s of each candle. It
# gets its own small pools so broad polling cannot make its signals stale.
DAILY_CLOSE = 'history_daily_close'
NIFTY_EMA = 'nifty_ema'
HISTORY_BACKFILL = 'history_backfill'
GAP_FIBO = 'gap_fibo'
LIVE_REPAIR = 'history_live_repair'
# budget name -> {shared family -> dedicated pool}
POOLS = {
    DAILY_CLOSE: {'history': DAILY_CLOSE},
    HISTORY_BACKFILL: {'history': HISTORY_BACKFILL},
    GAP_FIBO: {'history': 'history_gap_fibo', 'quotes': 'quotes_gap_fibo'},
    LIVE_REPAIR: {'history': LIVE_REPAIR},
    NIFTY_EMA: {'history': 'history_nifty_ema', 'quotes': 'quotes_nifty_ema', 'options': 'options_nifty_ema'},
}
FAMILY_LIMITS = {
    LIVE_REPAIR: ((1, 2), (60, 60), (1800, 300)),
    'history_gap_fibo': ((1, 4), (60, 30), (1800, 450)),
    'quotes_gap_fibo': ((1, 4), (60, 20), (1800, 360)),
    HISTORY_BACKFILL: ((1, 1), (60, 30), (1800, 300)),
    DAILY_CLOSE: ((1, 10), (60, 300), (1800, 900)),
    'history_nifty_ema': ((1, 5), (60, 20), (1800, 300)),
    'quotes_nifty_ema': ((1, 5), (60, 40), (1800, 600)),
    'options_nifty_ema': ((1, 5), (60, 10), (1800, 100)),
}
DEFAULT_LIMITS = ((1,20),(60,400),(1800,1600))
# Upstox allows 2000 quote calls per 30 min; keep ~5% headroom.
SHARED_LIMITS = {'quotes': ((1,20),(60,400),(1800,1900))}
BASE_FAMILY = {pool: shared for pools in POOLS.values() for shared, pool in pools.items()}
# Dedicated worker pools are reservations, not extra provider allowance. All
# of their actual calls also count against the same endpoint-family ceiling.
PROVIDER_LIMITS = ((1, 40), (60, 450), (1800, 1900))


class RequestControl:
    def __init__(self, path=PATH, clock=time.time, limits=DEFAULT_LIMITS):
        self.path, self.clock, self.limits = Path(path), clock, limits
        self.lock = threading.RLock(); self.initialized = False
        # Serializes this process's writers so worker threads queue here
        # instead of competing for SQLite's file lock.
        self.write_lock = threading.Lock()
        self.cache = {}; self.inflight = {}

    @contextmanager
    def connect(self):
        # Other API/collector processes share the file; wait for their short
        # writes rather than failing a whole scanner cycle on transient contention.
        db = sqlite3.connect(self.path, timeout=15)
        try:
            with self.lock:
                if not self.initialized:
                    db.execute('PRAGMA journal_mode=WAL')
                    db.execute('CREATE TABLE IF NOT EXISTS requests (account TEXT, family TEXT, at REAL)')
                    # Which worker thread spent the call, to find heavy pollers.
                    if 'caller' not in {r[1] for r in db.execute('PRAGMA table_info(requests)')}:
                        db.execute('ALTER TABLE requests ADD COLUMN caller TEXT')
                    db.execute('CREATE INDEX IF NOT EXISTS ix_budget ON requests(account,family,at)')
                    db.execute('CREATE TABLE IF NOT EXISTS cooldown (account TEXT, family TEXT, until REAL, strikes INTEGER, PRIMARY KEY(account,family))')
                    db.execute('CREATE TABLE IF NOT EXISTS quote_cache (account TEXT, instrument TEXT, received REAL, payload TEXT, PRIMARY KEY(account,instrument))')
                    db.execute('CREATE TABLE IF NOT EXISTS quote_execution_refresh (account TEXT, instrument TEXT, attempted REAL, PRIMARY KEY(account,instrument))')
                    db.execute('CREATE TABLE IF NOT EXISTS history_sessions (account TEXT, resource TEXT, session TEXT, received REAL, payload BLOB, PRIMARY KEY(account,resource,session))')
                    db.execute('CREATE TABLE IF NOT EXISTS history_coverage (account TEXT, resource TEXT, first TEXT, last TEXT, received REAL)')
                    db.execute('CREATE INDEX IF NOT EXISTS ix_history_coverage ON history_coverage(account,resource,first,last)')
                    db.execute('CREATE TABLE IF NOT EXISTS history_flights (account TEXT, resource TEXT, owner TEXT, expires REAL, PRIMARY KEY(account,resource))')
                    db.commit(); os.chmod(self.path, 0o600); self.initialized = True
            with db: yield db
        finally: db.close()

    def reserve(self, account, group):
        with self.write_lock: return self._reserve(account, group)

    def _reserve(self, account, group):
        now = self.clock()
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            for pool in dict.fromkeys((group, BASE_FAMILY.get(group, group))):
                cooldown = db.execute('SELECT until FROM cooldown WHERE account=? AND family=?',(account,pool)).fetchone()
                if cooldown and cooldown[0] > now: raise MarketDataDeferred(cooldown[0]-now, group, provider=True)
            base = BASE_FAMILY.get(group, group)
            pools = [base, *(pool for pool, parent in BASE_FAMILY.items() if parent == base)]
            if len(pools) > 1:
                marks = ','.join('?' for _ in pools)
                combined = [r[0] for r in db.execute(f'SELECT at FROM requests WHERE account=? AND family IN ({marks}) AND at>? ORDER BY at', (account,*pools,now-1800))]
                for window, limit in PROVIDER_LIMITS:
                    recent = [t for t in combined if t > now-window]
                    if len(recent) >= limit: raise MarketDataDeferred(recent[-limit]+window-now+.01, base)
                # Gap + Fibo is an optional research/paper consumer. Even its
                # own slice must leave shared capacity for the other books.
                if group in {'history_gap_fibo','quotes_gap_fibo'} and len(combined)>=1400:
                    raise MarketDataDeferred(combined[-1400]+1800-now+.01,group)
                if base=='history' and group not in {LIVE_REPAIR,'history_nifty_ema'} and len(combined)>=1750:
                    raise MarketDataDeferred(combined[-1750]+1800-now+.01,group)
            times = [r[0] for r in db.execute('SELECT at FROM requests WHERE account=? AND family=? AND at>? ORDER BY at',(account,group,now-1800))]
            for window, limit in FAMILY_LIMITS.get(group) or (SHARED_LIMITS.get(group, self.limits) if self.limits is DEFAULT_LIMITS else self.limits):
                recent = [t for t in times if t > now-window]
                if len(recent) >= limit: raise MarketDataDeferred(recent[-limit]+window-now+.01, group)
            db.execute('INSERT INTO requests (account,family,at,caller) VALUES (?,?,?,?)',(account,group,now,re.sub(r'[_-]\d+$','',threading.current_thread().name)))
            db.execute('DELETE FROM requests WHERE at<?',(now-1800,))

    def throttled(self, account, group, retry_after=None):
        # A provider 429 applies to every worker using that API, including
        # dedicated pools. A local pool exhaustion never creates this cooldown.
        group = BASE_FAMILY.get(group, group)
        now = self.clock(); delay = None
        try: delay = float(retry_after)
        except (TypeError,ValueError):
            try: delay = parsedate_to_datetime(retry_after).timestamp()-now
            except (TypeError,ValueError,OverflowError): pass
        if delay is not None and not math.isfinite(delay): delay = None
        with self.write_lock, self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            old = db.execute('SELECT until,strikes FROM cooldown WHERE account=? AND family=?',(account,group)).fetchone()
            strikes = old[1]+1 if old and old[0] > now-1800 else 1
            delay = max(1, delay if delay is not None else min(900,60*2**min(strikes-1,4)))
            until = max(old[0] if old else 0, now+delay)
            db.execute('INSERT INTO cooldown VALUES (?,?,?,?) ON CONFLICT(account,family) DO UPDATE SET until=excluded.until,strikes=excluded.strikes',(account,group,until,strikes))
        return max(1, math.ceil(until-now))

    def status(self):
        if not self.path.exists(): return {'limited':False,'cooldowns':[]}
        with self.connect() as db:
            now = self.clock()
            rows = db.execute('SELECT family,MAX(until) FROM cooldown WHERE until>? GROUP BY family',(now,)).fetchall()
            usage = db.execute('SELECT family,caller,COUNT(*) FROM requests WHERE at>? GROUP BY family,caller',(now-1800,)).fetchall()
        families = {}
        for group, caller, count in usage:
            base = BASE_FAMILY.get(group, group)
            item = families.setdefault(base, {'family':base,'calls_30m':0,'limit_30m':1900 if base in {'history','quotes','options'} else 1600,'callers':{}})
            item['calls_30m'] += count
            item['callers'][caller or 'unknown'] = item['callers'].get(caller or 'unknown',0)+count
        return {'limited':bool(rows),'cooldowns':[{'family':g,'retry_after_seconds':max(1,math.ceil(t-self.clock())),
                   'retry_at':datetime.fromtimestamp(t,timezone.utc).isoformat()} for g,t in rows], 'usage':list(families.values())}

    def get(self, token, method, path, kwargs, send, *, budget=None, history_resolution_seconds=None, cache_response=True, refresh_history=False):
        if not cache_response:
            return self._get(token,method,path,kwargs,send,budget=budget,cache_read=False,cache_write=False)
        if method.upper()=='GET' and 'historical-candle' in path:
            from app.services.shared_market_history import descriptor,coordinated
            spec=descriptor(path,kwargs,self.clock(),history_resolution_seconds)
            if spec:return coordinated(self,token,spec,lambda:self._get(token,method,path,kwargs,send,budget=budget,cache_read=False),refresh=refresh_history)
        return self._get(token,method,path,kwargs,send,budget=budget)

    def _get(self, token, method, path, kwargs, send, *, budget=None,cache_read=True,cache_write=True):
        # No order submission, token exchange or other mutations are cached/retried.
        market_read=any(part in path for part in ('historical-candle','market-quote','/option/','/market/holidays','/market/timings'))
        if method.upper() != 'GET' or not market_read: return send()
        account = hashlib.sha256(str(token or '').encode()).hexdigest()
        key = hashlib.sha256(json.dumps([account,path,kwargs],sort_keys=True,default=str).encode()).hexdigest()
        current_day = datetime.fromtimestamp(self.clock(),ZoneInfo('Asia/Kolkata')).date().isoformat()
        current_history = 'historical-candle' in path and current_day in json.dumps([path,kwargs],default=str)
        ttl = 1 if 'market-quote' in path else 2 if 'intraday' in path or '/option/chain' in path or current_history else 300 if 'historical-candle' in path else 60
        with self.lock:
            cached = self.cache.get(key)
            if cache_read and cached and self.clock()-cached[0] < ttl: return copy.deepcopy(cached[1])
            flight = self.inflight.get(key)
            if flight is None:
                flight = {'event':threading.Event()}; self.inflight[key] = flight; owner = True
            else: owner = False
        if not owner:
            if not flight['event'].wait(35): raise requests.Timeout('Shared market-data request timed out')
            if 'error' in flight: raise flight['error']
            return copy.deepcopy(flight['result'])
        try:
            group = family(path)
            group = POOLS.get(budget, {}).get(group, group)
            self.reserve(account, group)
            try: result = send()
            except requests.HTTPError as exc:
                if exc.response is not None and exc.response.status_code == 429:
                    wait = self.throttled(account,group,exc.response.headers.get('Retry-After'))
                    raise MarketDataDeferred(wait,group,provider=True) from exc
                raise
            if isinstance(result,dict) and (result.get('status')=='error' or result.get('errors')):
                if any(str(row.get('errorCode') or row.get('code'))=='UDAPI10005' for row in result.get('errors',[]) if isinstance(row,dict)):
                    raise MarketDataDeferred(self.throttled(account,group),group,provider=True)
                flight['result']=result;return result
            flight['result'] = result
            with self.lock:
                if not cache_write:return result
                if len(self.cache) >= 1024: self.cache.pop(next(iter(self.cache)))
                self.cache[key] = (self.clock(),copy.deepcopy(result))
            return result
        except BaseException as exc:
            flight['error'] = exc; raise
        finally:
            with self.lock: self.inflight.pop(key,None); flight['event'].set()


CONTROL = RequestControl()


def status():
    try: return CONTROL.status()
    except sqlite3.Error: return {'limited':False,'cooldowns':[],'warning':'Local request-budget health unavailable'}
