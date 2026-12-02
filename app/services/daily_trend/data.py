"""Bounded, incremental daily warmup; quotes never wait for a full-universe replay."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from functools import lru_cache
import gzip
import json
import time
import threading
from uuid import uuid4
from pathlib import Path

from .engine import IST, daily_bars, previous_session
from app.services.gap_fibo.data import quote_node

ROOT=Path(__file__).resolve().parents[3]/'data'/'daily_trend'
_DAILY={}
_HISTORY_RETRY={}
_LAST_TRY={}
_HISTORY_LOCKS={}
_HISTORY_GUARD=threading.Lock()
_CATALOGUE_ISSUES={}


def _prune_daily_locked(key):
    stores=(_DAILY,_HISTORY_RETRY,_LAST_TRY)
    dates=sorted({identity[1] for store in stores for identity in store
                  if isinstance(identity,tuple) and len(identity)==2 and identity[0]==key},reverse=True)
    keep=set(dates[:2])
    for store in stores:
        for identity in list(store):
            if isinstance(identity,tuple) and len(identity)==2 and identity[0]==key and identity[1] not in keep:
                store.pop(identity,None)


def _remember_daily(identity,rows):
    with _HISTORY_GUARD:
        _DAILY[identity]=rows
        _prune_daily_locked(identity[0])
    return rows


def input_error(exc):
    """Actionable diagnostics without persisting broker URLs or credentials."""
    status=getattr(getattr(exc,'response',None),'status_code',None)
    if status==429 or type(exc).__name__=='MarketDataDeferred':return 'Market-data request budget reached; retrying when capacity is available. Existing positions require fresh executable quotes.'
    if status in (401,403):return 'Market-data login expired or access denied; reconnect Upstox on this installation.'
    message=str(exc)
    if isinstance(exc,ValueError) and message.startswith(('Connect Upstox','Market data login required','No usable NSE stock futures')):return message
    return f'Futures data refresh failed ({type(exc).__name__}). Check market-data connectivity and the server error log; fresh executable prices are still required.'


def quotes(client,keys,now=None):
    from app.services.live_quotes import collect_stream_market_quote_nodes
    from app.services.market_quote_timestamp import quote_timestamp
    from .engine import stamp
    now=now or datetime.now(IST)
    keys=sorted(k for k in set(keys) if k)
    if not keys:return {}
    raw=collect_stream_market_quote_nodes(keys)
    for start in range(0,len(keys),500):
        # The shared stream snapshot can contain LTP only. It cannot establish
        # quote freshness or a tradable BBO; backfill those nodes explicitly.
        def complete(key):
            node=raw.get(key,{}) or {};when=quote_timestamp(node.get('timestamp'))
            if not when or not 0<=(now-stamp(when)).total_seconds()<=3:return False
            if key.startswith(('NSE_INDEX|','BSE_INDEX|','NSE_EQ|','BSE_EQ|')):
                return bool(node.get('last_price'))
            depth=node.get('depth') or {}
            return bool(depth.get('buy') and depth.get('sell'))
        absent=[key for key in keys[start:start+500] if not complete(key)]
        if absent:
            try:response=client.get_market_quotes(absent)
            except Exception:
                from app.services.paper_execution import in_live_cycle
                if not in_live_cycle():raise
                response={}
            for name,node in (response.get('data') or {}).items():
                if isinstance(node,dict):raw[node.get('instrument_token') or name]=node
    result={}
    from app.services.paper_execution import observation
    for key in keys:
        node=raw.get(key,{})
        q=quote_node(node)
        q['instrument_key']=q.get('instrument_key') or key
        q=observation(q,now,key=key)
        try:q['daily_change_pct']=(q['ltp']/float(node['ohlc']['close'])-1)*100
        except (KeyError,TypeError,ValueError,ZeroDivisionError):q['daily_change_pct']=None
        result[key]=q
    return result


@lru_cache(maxsize=2)
def catalogue(day):
    from app.services.instrument_master import get_equity_fo_underlyings
    from app.services.futures_dashboard import _derivative_rows, _contract_kind, _instrument_key, _lot_size, _contract_label
    from app.services.fetcher import get_instrument_key
    from app.services.rs_classification import classify_stock
    out={};issues=[]
    for symbol in get_equity_fo_underlyings():
        contracts=[]
        for expiry,row in _derivative_rows(symbol,datetime.fromisoformat(day).date()):
            if row.get('segment')!='NSE_FO' or 'FUT' not in _contract_kind(row):continue
            key=_instrument_key(row);lot=_lot_size(row)
            if key and lot:contracts.append({'instrument_key':key,'contract':_contract_label(row,symbol,expiry,'FUT',None),'expiry':expiry.isoformat(),'lot_size':lot,'tick_size':float(row.get('tick_size') or 0)/100})
        if contracts:
            try:cash_key=get_instrument_key(symbol)
            except ValueError:
                issues.append({'symbol':symbol,'reason':'Cash instrument missing from the installed symbol map; this stock is skipped'})
                continue
            out[symbol]={'contracts':sorted(contracts,key=lambda c:c['expiry']),'cash_key':cash_key,'sector':classify_stock(symbol)['sector']}
    _CATALOGUE_ISSUES.clear();_CATALOGUE_ISSUES[day]=issues
    if not out:raise ValueError('No usable NSE stock futures contracts in the instrument catalogue')
    return out


def history(client,key,previous,*,allow_download=True):
    # Futures and option paper books share this cache. Serialize same-key
    # downloads and use unique temporary files for multi-process atomic writes.
    with _HISTORY_GUARD:lock=_HISTORY_LOCKS.setdefault(key,threading.Lock())
    with lock:return _history(client,key,previous,allow_download=allow_download)


def _history(client,key,previous,*,allow_download=True):
    from app.services.stock_option_intra.research_data import history as download
    from app.services.stock_option_intra.data import candles
    from .engine import ident
    memory=(key,str(previous))
    with _HISTORY_GUARD:_prune_daily_locked(key)
    if memory in _DAILY:return _DAILY[memory]
    # Reuse the PostgreSQL archive populated by the shared one-year job. A
    # complete cash signal history needs no provider history request at all.
    from app.services.leader_daily.data import archived
    try:archive_rows=archived(key,str(previous),201)
    except Exception:archive_rows=[]
    if len(archive_rows)>=201 and archive_rows[-1]['time']==str(previous):
        _remember_daily(memory,archive_rows)
        _HISTORY_RETRY.pop(memory,None)
        return archive_rows
    path=ROOT/(ident(key)+'.json.gz');saved=[]
    try:
        with gzip.open(path,'rt') as stream:saved=json.load(stream)
    except (OSError,ValueError):pass
    # Periodic full refresh incorporates provider corporate-action adjustments.
    fresh_file=path.exists() and datetime.now().timestamp()-path.stat().st_mtime<7*86400
    if not fresh_file:saved=[]
    saved=daily_bars(saved+archive_rows,previous+timedelta(days=1))[-600:]
    if len(saved)>=201 and saved[-1]['time']==str(previous):
        _remember_daily(memory,saved);_HISTORY_RETRY.pop(memory,None);return saved
    if not allow_download:raise ValueError(f'PostgreSQL daily history warming: need at least 201 completed cash candles through {previous}; have {len(saved)}. Live evaluation does not launch historical downloads.')
    # A provider deadline governs downloads, never reads of data which another
    # worker or the Admin archive has completed in the meantime.
    retry=_HISTORY_RETRY.get(memory)
    if retry and retry[0]>time.monotonic():raise retry[1].with_traceback(None)
    start=datetime.fromisoformat(saved[-1]['time'][:10]).date()+timedelta(days=1) if saved else previous-timedelta(days=730)
    try:
        rows=saved+ (candles(download(client,key,'day',start,previous,stage='Daily Trend completed cash OHLC')) if start<=previous else [])
    except Exception as exc:
        _HISTORY_RETRY[memory]=(time.monotonic()+max(30,getattr(exc,'retry_after',None) or 60),exc)
        raise
    rows=daily_bars(rows,previous+timedelta(days=1))[-600:]
    # Retain real partial progress too. A late latest candle must not cause
    # every option/futures worker to redownload two years on every pass.
    if rows:
        ROOT.mkdir(parents=True,exist_ok=True)
        temp=path.with_name(path.name+'.'+uuid4().hex+'.tmp')
        try:
            with gzip.open(temp,'wt') as stream:json.dump(rows,stream,allow_nan=False)
            temp.replace(path)
        finally:temp.unlink(missing_ok=True)
    if not rows or rows[-1]['time']!=str(previous):
        through=rows[-1]['time'] if rows else 'none returned'
        error=ValueError(f'Completed cash OHLC pending for {key}: requested through {previous}; provider reached {through}. Automatic retry will request only the missing tail.')
        _HISTORY_RETRY[memory]=(time.monotonic()+300,error)
        raise error
    _HISTORY_RETRY.pop(memory,None)
    _remember_daily(memory,rows)
    return rows


def load_inputs(state,now):
    from app.services.market_data_store import register_state
    register_state(state)
    from app.services.upstox_client import UpstoxClient
    from app.services.monthly_options_data import market_calendar
    client=UpstoxClient()
    if not client.is_authenticated():raise ValueError('Connect Upstox for Daily Trend futures quotes and cash signal history')
    calendar_error=None
    try:holidays=market_calendar(client,now)
    except Exception:
        holidays=set();calendar_error='Exchange calendar unavailable; entries and rollover paused, quote-based exits continue'
    if now.weekday()>=5 or now.date().isoformat() in holidays:return {},False,holidays
    previous=previous_session(now.date(),holidays)
    try:meta=dict(catalogue(now.date().isoformat()))
    except Exception:
        if not state.get('open_positions'):raise
        meta={};calendar_error=calendar_error or 'Instrument catalog unavailable; entries and rollover paused, protective exits continue'
    held={p['symbol']:p for p in state.get('open_positions',[])}
    for symbol,p in held.items():
        from app.services.fetcher import get_instrument_key
        try:cash_key=get_instrument_key(symbol)
        except Exception:cash_key=None
        meta.setdefault(symbol,{'cash_key':cash_key,'sector':p['sector'],'contracts':[]})
        if not any(c['instrument_key']==p['futures_instrument_key'] for c in meta[symbol]['contracts']):
            meta[symbol]={**meta[symbol],'contracts':sorted(meta[symbol]['contracts']+[p['contract']],key=lambda c:c['expiry'])}
    if calendar_error:
        wanted={p['futures_instrument_key'] for p in held.values()};latest=quotes(client,wanted)
        return {s:{**meta[s],'daily':[],'quotes':{p['futures_instrument_key']:latest.get(p['futures_instrument_key'],{})},'error':calendar_error} for s,p in held.items()},False,holidays
    cold=[s for s in meta if (meta[s]['cash_key'],str(previous)) not in _DAILY]
    cold.sort(key=lambda s:(_LAST_TRY.get((meta[s]['cash_key'],str(previous)),0),s))
    warm=set(cold[:6])|set(held)
    live_session=555<=now.hour*60+now.minute<930
    # Off-hours REST preparation is capped; all symbols may read local archive rows.
    from app.services.broker_request_control import HISTORY_BACKFILL
    client.budget_family=HISTORY_BACKFILL if not live_session else None
    def one(item):
        symbol,m=item;base={**m,'daily':[],'quotes':{}}
        try:
            if (m['cash_key'],str(previous)) not in _DAILY:
                from app.services.leader_daily.data import archived
                try:stored=archived(m['cash_key'],str(previous),201)
                except Exception:stored=[]
                if len(stored)>=201 and stored[-1]['time']==str(previous):_remember_daily((m['cash_key'],str(previous)),stored)
            _LAST_TRY[(m['cash_key'],str(previous))]=time.monotonic()
            base['daily']=history(client,m['cash_key'],previous,allow_download=not live_session and symbol in warm)
        except Exception as exc:
            from app.services.stock_option_intra.research_data import live_failure
            base['error']=str(exc) if isinstance(exc,ValueError) and (str(exc).startswith('PostgreSQL daily history warming') or str(exc) in ('Daily history warmup queued','Waiting for latest completed cash OHLC')) else live_failure(exc,stage='Daily Trend completed cash OHLC')
        return symbol,base
    with ThreadPoolExecutor(max_workers=3,thread_name_prefix='daily-trend-history') as pool:inputs=dict(pool.map(one,sorted(meta.items())))
    if 555<=now.hour*60+now.minute<930:
        # A daily watchlist needs completed candles, not two live contracts
        # for every F&O stock. Reserve quotes for held and presently eligible
        # entries, plus a successor only when rollover is actually due.
        from .engine import Settings,signal
        from .service import settings
        config=settings();clock=now.hour*60+now.minute
        wanted={p['futures_instrument_key'] for p in held.values()}
        for symbol,p in held.items():
            pc=Settings(**p['parameters'])
            expiry=datetime.fromisoformat(p['futures_expiry']).date()
            if now.date()>=previous_session(expiry,holidays) and clock>=pc.rollover_minute:
                successor=next((c for c in meta[symbol]['contracts'] if c['expiry']>p['futures_expiry']),None)
                if successor:wanted.add(successor['instrument_key'])
        if config.enabled and not config.kill_switch:
            for symbol,base in inputs.items():
                setup,_=signal(symbol,base,now,config,holidays)
                if not setup or symbol in held:continue
                existing=state.get('setups',{}).get(setup['setup_id'],setup)
                pc=Settings(**existing['parameters'])
                if existing['status']!='Watching' or not pc.entry_start_minute<=clock<pc.entry_end_minute:continue
                contract=next((c for c in base['contracts'] if now.date()<previous_session(datetime.fromisoformat(c['expiry']).date(),holidays) or now.date()==previous_session(datetime.fromisoformat(c['expiry']).date(),holidays) and clock<pc.rollover_minute),None)
                if contract:wanted.update([base['cash_key'],contract['instrument_key']])
        latest=quotes(client,wanted)
        for base in inputs.values():
            base['cash_quote']=latest.get(base['cash_key'],{})
            base['quotes']={c['instrument_key']:latest.get(c['instrument_key'],{}) for c in base['contracts']}
    for issue in _CATALOGUE_ISSUES.get(now.date().isoformat(),[]):
        inputs.setdefault(issue['symbol'],{'daily':[],'contracts':[],'quotes':{},'error':issue['reason']})
    return inputs,True,holidays
