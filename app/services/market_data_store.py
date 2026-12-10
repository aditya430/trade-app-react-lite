"""Persistent single-machine market bus, shared by API and collector processes.

Provider I1 OHLC and exact-contract BBO retain independent provenance. A current
OI snapshot is NEVER attached to an earlier minute candle. No zero-volume bars
or missing timestamps are invented. SQLite WAL provides atomic batched writes.
"""
from contextlib import contextmanager
from datetime import datetime, timedelta
import json
import hashlib
import math
import logging
import os
import re
from pathlib import Path
import sqlite3
import threading
import time
from zoneinfo import ZoneInfo

IST = ZoneInfo('Asia/Kolkata')
from app.lite_paths import STATE
PATH = STATE / 'market-data.sqlite3'


def epoch(value):
    try:
        if isinstance(value, datetime):return value.timestamp() if value.tzinfo else None
        if isinstance(value, (int,float)) or str(value).replace('.','',1).isdigit():
            n=float(value);return (n/1000 if n>1e11 else n) if math.isfinite(n) and n>0 else None
        t=datetime.fromisoformat(str(value).replace('Z','+00:00'))
        return t.timestamp() if t.tzinfo else None
    except (ValueError,TypeError,OverflowError,OSError):return None


def minute_row(row):
    try:
        at=epoch(row[0]); values=[float(v) for v in row[1:6]]
        if at is None or at%60 or len(values)!=5 or not all(math.isfinite(x) for x in values):return None
        o,h,l,c,v=values
        if not 0<l<=min(o,c)<=max(o,c)<=h or v<0:return None
        t=datetime.fromtimestamp(at,IST)
        if not 555<=t.hour*60+t.minute<930:return None
        return int(at),[t.isoformat(),o,h,l,c,v,None]
    except (ValueError,TypeError,IndexError):return None


def session_bounds(day, now, resolution=60):
    start=datetime.combine(day,datetime.min.time(),IST).replace(hour=9,minute=15).timestamp()
    close=start+375*60
    # Leave a short publication allowance, then require every completed minute.
    end=min(close, math.floor((now-2)/resolution)*resolution)
    return int(start),int(max(start,end))


class MarketStore:
    def __init__(self,path=PATH,clock=time.time):
        self.path=Path(path);self.clock=clock;self.lock=threading.RLock();self.ready=False

    @contextmanager
    def connect(self):
        self.path.parent.mkdir(parents=True,exist_ok=True)
        db=sqlite3.connect(self.path,timeout=15)
        try:
            with self.lock:
                if not self.ready:
                    db.execute('PRAGMA journal_mode=WAL')
                    db.executescript('''
                    CREATE TABLE IF NOT EXISTS candles (instrument TEXT, at INTEGER, source TEXT, observed REAL, complete INTEGER, payload TEXT, PRIMARY KEY(instrument,at,source));
                    CREATE INDEX IF NOT EXISTS candle_range ON candles(instrument,at);
                    CREATE INDEX IF NOT EXISTS candle_retention ON candles(at);
                    CREATE TABLE IF NOT EXISTS quotes (instrument TEXT PRIMARY KEY, observed REAL, provider_at REAL, payload TEXT);
                    CREATE TABLE IF NOT EXISTS demands (instrument TEXT, consumer TEXT, priority INTEGER, expires REAL, PRIMARY KEY(instrument,consumer));
                    CREATE INDEX IF NOT EXISTS demand_expiry ON demands(expires);
                    CREATE TABLE IF NOT EXISTS leases (name TEXT PRIMARY KEY, owner TEXT, expires REAL);
                    CREATE TABLE IF NOT EXISTS repairs (instrument TEXT, session TEXT, priority INTEGER, next_try REAL, attempts INTEGER DEFAULT 0, owner TEXT, expires REAL DEFAULT 0, error TEXT, PRIMARY KEY(instrument,session));
                    CREATE TABLE IF NOT EXISTS health (name TEXT PRIMARY KEY, payload TEXT);
                    ''')
                    db.commit();os.chmod(self.path,0o600);self.ready=True
            with db:yield db
        finally:db.close()

    def demand(self,keys,consumer='strategy',priority=50,ttl=300):
        now=self.clock();consumer=re.sub(r'[-_]\d+(?=$|[-_])','',str(consumer))[:100]
        keys={str(k) for k in keys if k and str(k).startswith(('NSE_','BSE_','MCX_'))}
        if not keys:return
        with self.connect() as db:
            db.executemany('INSERT INTO demands VALUES (?,?,?,?) ON CONFLICT(instrument,consumer) DO UPDATE SET expires=excluded.expires,priority=excluded.priority',[(k,consumer,int(priority),now+ttl) for k in keys])

    def targets(self,limit=1500):
        with self.connect() as db:
            return [r[0] for r in db.execute('SELECT instrument,MAX(priority) AS p FROM demands WHERE expires>? GROUP BY instrument ORDER BY p DESC,instrument LIMIT ?',(self.clock(),limit))]

    def priority(self,key,default=50):
        with self.connect() as db:
            value=db.execute('SELECT MAX(priority) FROM demands WHERE instrument=? AND expires>?',(key,self.clock())).fetchone()[0]
        return max(default,value or default)

    def lease(self,name,owner,ttl=45):
        now=self.clock()
        with self.lock,self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            row=db.execute('SELECT owner,expires FROM leases WHERE name=?',(name,)).fetchone()
            if row and row[0]!=owner and row[1]>now:return False
            db.execute('INSERT INTO leases VALUES (?,?,?) ON CONFLICT(name) DO UPDATE SET owner=excluded.owner,expires=excluded.expires',(name,owner,now+ttl))
            return True

    def owns(self,name,owner):
        with self.connect() as db:
            return bool(db.execute('SELECT 1 FROM leases WHERE name=? AND owner=? AND expires>?',(name,owner,self.clock())).fetchone())

    def release(self,name,owner):
        with self.connect() as db:db.execute('DELETE FROM leases WHERE name=? AND owner=?',(name,owner))

    def write(self,bars,quotes,owner=None):
        """One transaction per buffered batch; late packets cannot replace newer data."""
        if not bars and not quotes:return
        with self.connect() as db:
            if owner is not None:
                db.execute('BEGIN IMMEDIATE')
                if not db.execute('SELECT 1 FROM leases WHERE name="stream" AND owner=? AND expires>?',(owner,self.clock())).fetchone():return
            db.executemany('''INSERT INTO candles VALUES (?,?,?,?,?,?) ON CONFLICT(instrument,at,source) DO UPDATE SET
                observed=excluded.observed,complete=excluded.complete,payload=excluded.payload
                WHERE excluded.observed>=candles.observed AND excluded.complete>=candles.complete''',bars)
            db.executemany('''INSERT INTO quotes VALUES (?,?,?,?) ON CONFLICT(instrument) DO UPDATE SET
                observed=excluded.observed,provider_at=excluded.provider_at,payload=excluded.payload
                WHERE excluded.provider_at>=quotes.provider_at''',quotes)

    def rest(self,key,rows,observed):
        bars=[]
        for raw in rows:
            parsed=minute_row(raw)
            if parsed:
                at,row=parsed
                # This store's OHLC is deliberately OI-free; raw broker history
                # remains in shared_market_history for exact historical OI checks.
                bars.append((key,at,'rest',observed,int(at+60<=observed),json.dumps(row)))
        self.write(bars,[])

    def candles(self,key,day,*,complete=True):
        first=datetime.combine(day,datetime.min.time(),IST).timestamp();last=first+86400
        with self.connect() as db:
            rows=db.execute('SELECT at,payload,observed,source,complete FROM candles WHERE instrument=? AND at>=? AND at<? ORDER BY at,observed,source',(key,first,last)).fetchall()
        selected={}
        for at,payload,observed,source,final in rows:
            if complete and not final:continue
            # Provider REST is authoritative for completed OHLC when available.
            old=selected.get(at)
            if old is None or (int(final),bool(final) and source=='rest',observed)>(old[0],bool(old[0]) and old[1]=='rest',old[2]):selected[at]=(int(final),source,observed,json.loads(payload))
        return [selected[at][3] for at in sorted(selected)]

    def missing(self,key,day,resolution=60):
        start,end=session_bounds(day,self.clock(),resolution)
        present={int(epoch(r[0])) for r in self.candles(key,day)}
        return [at for at in range(start,end,60) if at not in present]

    def quote_nodes(self,keys=None,max_age=3):
        now=self.clock();result={}
        with self.connect() as db:
            if keys is None:rows=db.execute('SELECT instrument,observed,provider_at,payload FROM quotes WHERE provider_at>=?',(now-max_age,)).fetchall()
            else:
                rows=[];keys=list(set(keys))
                for i in range(0,len(keys),400):
                    part=keys[i:i+400]
                    if part:rows.extend(db.execute('SELECT instrument,observed,provider_at,payload FROM quotes WHERE instrument IN ('+','.join('?' for _ in part)+')',part).fetchall())
        for key,observed,provider_at,payload in rows:
            if 0<=now-provider_at<=max_age and 0<=now-observed<=max_age:result[key]=json.loads(payload)
        return result

    def recovery_pause(self,token,seconds=None,reason=None):
        # Hashes identify a connection generation without storing credentials.
        name='pause:'+hashlib.sha256(str(token or '').encode()).hexdigest()
        with self.connect() as db:
            if seconds is not None:
                db.execute('INSERT INTO health VALUES (?,?) ON CONFLICT(name) DO UPDATE SET payload=excluded.payload',
                    (name,json.dumps({'until':self.clock()+seconds,'reason':reason})))
            row=db.execute('SELECT payload FROM health WHERE name=?',(name,)).fetchone()
        value=json.loads(row[0]) if row else {}
        return bool(value.get('until',0)>self.clock())

    def enqueue(self,key,day,priority=50):
        with self.connect() as db:
            db.execute('INSERT INTO repairs(instrument,session,priority,next_try) VALUES (?,?,?,?) ON CONFLICT(instrument,session) DO UPDATE SET priority=MAX(priority,excluded.priority)',(key,str(day),priority,self.clock()))

    def job(self,owner):
        now=self.clock()
        with self.lock,self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            row=db.execute('SELECT instrument,session,attempts FROM repairs WHERE next_try<=? AND expires<=? ORDER BY priority DESC,(attempts>=3),next_try,instrument LIMIT 1',(now,now)).fetchone()
            if row:db.execute('UPDATE repairs SET owner=?,expires=? WHERE instrument=? AND session=?',(owner,now+45,row[0],row[1]))
        return row

    def finish(self,job,owner,error=None,delay=10):
        with self.connect() as db:
            args=(job[0],job[1],owner)
            if error:db.execute('UPDATE repairs SET next_try=?,attempts=attempts+1,error=?,owner=NULL,expires=0 WHERE instrument=? AND session=? AND owner=?',(self.clock()+delay,str(error)[:250],*args))
            else:db.execute('DELETE FROM repairs WHERE instrument=? AND session=? AND owner=?',args)

    def health(self,**payload):
        with self.connect() as db:db.execute('INSERT INTO health VALUES (?,?) ON CONFLICT(name) DO UPDATE SET payload=excluded.payload',('stream',json.dumps({'checked_at':self.clock(),**payload})))

    def feed_status(self):
        """Only the two live-loop inputs; full diagnostics are for Admin reads."""
        with self.connect() as db:
            last_feed, demands = db.execute(
                'SELECT (SELECT MAX(provider_at) FROM quotes),'
                '(SELECT COUNT(DISTINCT instrument) FROM demands WHERE expires>?)',
                (self.clock(),),
            ).fetchone()
        return {'last_feed_at': last_feed, 'requested_instruments': demands}

    def status(self):
        with self.connect() as db:
            row=db.execute('SELECT payload FROM health WHERE name="stream"').fetchone()
            lease=db.execute('SELECT expires FROM leases WHERE name="stream"').fetchone()
            pending=db.execute('SELECT COUNT(*),MIN(next_try) FROM repairs').fetchone()
            demands=db.execute('SELECT COUNT(DISTINCT instrument) FROM demands WHERE expires>?',(self.clock(),)).fetchone()[0]
            failures=db.execute('SELECT instrument,session,error FROM repairs WHERE error IS NOT NULL ORDER BY priority DESC LIMIT 10').fetchall()
            last_feed=db.execute('SELECT MAX(provider_at) FROM quotes').fetchone()[0]
            day=datetime.fromtimestamp(self.clock(),IST).date();start,end=session_bounds(day,self.clock())
            latest=db.execute('SELECT COUNT(DISTINCT instrument) FROM candles WHERE at=? AND complete=1',(end-60,)).fetchone()[0] if end>start else 0
        result=json.loads(row[0]) if row else {}
        return {**result,'owner_alive':bool(lease and lease[0]>self.clock()),'pending_repairs':pending[0], 'requested_instruments':demands,'last_feed_at':last_feed,'latest_minute_instruments':latest,
                'repair_errors':[dict(instrument=k,session=s,reason=e) for k,s,e in failures]}

    def cleanup(self):
        now=self.clock()
        from .market_archive.capture import enabled
        from .market_archive.spool import SPOOL
        preserved=not enabled() or bool(SPOOL.cursor('sqlite:hot:candles:complete') and SPOOL.cursor('sqlite:hot:quotes:complete'))
        with self.connect() as db:
            if preserved:
                from .candle_retention import ONE_MINUTE_DAYS
                db.execute('DELETE FROM candles WHERE at<?',(now-ONE_MINUTE_DAYS*86400,))
                db.execute('DELETE FROM quotes WHERE observed<?',(now-86400,))
            db.execute('DELETE FROM demands WHERE expires<?',(now,))
            db.execute('DELETE FROM repairs WHERE session<?',(datetime.fromtimestamp(now-7*86400,IST).date().isoformat(),))


STORE=MarketStore()


class FeedBuffer:
    """Validate provider minute OHLC; batch disk writes outside socket callbacks."""
    def __init__(self,store=STORE):
        self.store=store;self.lock=threading.Lock();self.bars={};self.quotes={}

    def ingest(self,key,feed):
        now=self.store.clock();provider_at=epoch(feed.get('feed_time'))
        if provider_at is None or not -2<=now-provider_at<=15:return
        for candle in feed.get('ohlc') or []:
            if str(candle.get('interval','')).lower() not in ('i1','1m','1min','1minute'):continue
            parsed=minute_row([candle.get('ts'),candle.get('open'),candle.get('high'),candle.get('low'),candle.get('close'),candle.get('volume')])
            if not parsed:continue
            at,row=parsed
            if at>provider_at or provider_at-at>86400:continue
            value=(key,at,'stream',provider_at,int(at+60<=provider_at),json.dumps(row))
            with self.lock:
                old=self.bars.get((key,at))
                if not old or value[3]>=old[3]:self.bars[(key,at)]=value
        ltpc=feed.get('ltpc') or {}
        try:
            price=float(ltpc.get('ltp'))
            if not math.isfinite(price) or price<=0:return
            node={'instrument_token':key,'last_price':price,'timestamp':int(provider_at*1000),'last_trade_time':ltpc.get('ltt'),
                  'ohlc':{'close':ltpc.get('cp')},'open_interest':feed.get('oi'),'volume':feed.get('volume'),'source':feed.get('source') or 'upstox_websocket_v3'}
            # No local-receipt timestamp or old last-trade time is passed off as BBO time.
            if all(float(feed.get(k) or 0)>0 for k in ('bid','ask','bid_size','ask_size')):
                bid,ask=float(feed['bid']),float(feed['ask'])
                if bid<=ask:node['depth']={'buy':[{'price':bid,'quantity':int(feed['bid_size'])}], 'sell':[{'price':ask,'quantity':int(feed['ask_size'])}]}
            value=(key,now,provider_at,json.dumps(node,allow_nan=False))
            with self.lock:
                old=self.quotes.get(key)
                if not old or provider_at>=old[2]:self.quotes[key]=value
        except (ValueError,TypeError,OverflowError):return

    def flush(self,owner=None):
        with self.lock:
            bars,self.bars=self.bars,{};quotes,self.quotes=self.quotes,{}
        try:self.store.write(list(bars.values()),list(quotes.values()),owner=owner)
        except Exception:
            # Keep newer concurrent arrivals if persistence was temporarily busy.
            with self.lock:
                for k,v in bars.items():
                    if k not in self.bars or self.bars[k][3]<v[3]:self.bars[k]=v
                for k,v in quotes.items():
                    if k not in self.quotes or self.quotes[k][2]<v[2]:self.quotes[k]=v
            raise


def register_state(state,store=None):
    """Keep held contracts ahead of candidate/chart demands at the stream cap."""
    store=store or STORE;held=set();armed=set()
    identity_fields={'instrument_key','futures_instrument_key','cash_key','option_instrument_key','hedge_instrument_key'}
    def keys(node,target,depth=0):
        if depth>6:return
        if isinstance(node,dict):
            for field,value in node.items():
                if field in identity_fields and isinstance(value,str) and value.startswith(('NSE_','BSE_','MCX_')):target.add(value)
                elif field in ('legs','contract','selected_contract','rollover_contract'):
                    keys(value,target,depth+1)
        elif isinstance(node,list):
            for value in node:keys(value,target,depth+1)
    def books(node,depth=0):
        if not isinstance(node,dict) or depth>3:return
        for name,value in node.items():
            if name in ('open_positions','holdings'):keys(value,held)
            elif name=='armed':
                for setup in value.values() if isinstance(value,dict) else value or []:keys(setup,armed)
            elif name=='setups':
                for setup in value.values() if isinstance(value,dict) else value or []:
                    if isinstance(setup,dict) and setup.get('status')=='Armed':keys(setup,armed)
            elif isinstance(value,dict) and name not in ('evaluations','setups','closed_trades','analytics','settings','parameters'):books(value,depth+1)
    books(state)
    try:
        store.demand(held,'held_positions',priority=200)
        store.demand(armed,'armed_signals',priority=150)
    except (sqlite3.Error,OSError):logging.getLogger(__name__).warning('Shared subscription store unavailable; executable quote recovery remains enabled')
