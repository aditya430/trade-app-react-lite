"""Stored-price analysis independent of option chains. Never downloads or trades."""
from datetime import datetime,timedelta
import threading
from uuid import uuid4
from app.services.market_data_store import IST,epoch
from app.services import candle_projection
from app.services.instrument_master import display_fno_symbols,display_cash_rows

STATE='stored_price_analysis_v1'
_LOCK=threading.Lock()
_MEMORY=None
_THREAD=None
_OWNER=uuid4().hex
_REMOTE_VERSION=object()


def aggregate(rows,minutes,now):
    """Cover each session bucket with real complete source bars; gaps stay gaps."""
    spans={'1minute':1,'5minute':5,'15minute':15,'30minute':30,'1hourly':60}
    by_time={}
    for interval,row in rows:
        if interval not in spans:continue
        at=datetime.fromtimestamp(epoch(row[0]),IST);step=spans[interval]
        if at.second or not 555<=at.hour*60+at.minute<930:continue
        finish=min(at+timedelta(minutes=step),at.replace(hour=15,minute=30))
        if finish>now:continue
        by_time.setdefault(at,[]).append((finish,row))
    starts=sorted({t.replace(hour=9,minute=15)+timedelta(minutes=((t.hour*60+t.minute-555)//minutes)*minutes) for t in by_time})
    out=[]
    for start in starts:
        finish=min(start+timedelta(minutes=minutes),start.replace(hour=15,minute=30))
        if finish>now:continue
        parts=[];cursor=start
        while cursor<finish:
            candidates=[v for v in by_time.get(cursor,[]) if v[0]<=finish]
            if not candidates:break
            cursor,row=max(candidates,key=lambda v:v[0]);parts.append(row)
        if cursor==finish and parts:
            out.append({'ts':start,'open':parts[0][1],'high':max(r[2] for r in parts),'low':min(r[3] for r in parts),'close':parts[-1][4],'volume':sum(r[5] or 0 for r in parts)})
    return out


def evaluate(symbol,intraday,daily,now,completed=None):
    from .fo_scanner_divergence import score_fo_divergence_scanner,_aggregate_weekly_candles,DIVERGENCE_SCANNER_KEYS
    overview={};counts={}
    for tf,minutes in [('1h',60),('4h',240)]:
        bars=completed[tf] if completed is not None else aggregate(intraday,minutes,now);counts[tf]=len(bars)
        if tf=='4h':overview[DIVERGENCE_SCANNER_KEYS[tf]]=score_fo_divergence_scanner(bars,symbol,timeframe_label=tf,provisional=True)
    days=[]
    for _,r in daily:
        at=datetime.fromtimestamp(epoch(r[0]),IST)
        if at.replace(hour=15,minute=30)>now:continue
        days.append({'ts':at,'open':r[1],'high':r[2],'low':r[3],'close':r[4],'volume':r[5] or 0})
    days=sorted({b['ts'].date():b for b in days}.values(),key=lambda b:b['ts'])
    for tf,bars in [('daily',days),('weekly',_aggregate_weekly_candles(days))]:
        overview[DIVERGENCE_SCANNER_KEYS[tf]]=score_fo_divergence_scanner(bars,symbol,timeframe_label=tf,provisional=True);counts[tf]=len(bars)
    # Only actual divergence candidates retain a small exact chart tail. Do not
    # rewrite the collector's entire cross-process chart cache every batch.
    from .fo_divergence_chart_cache import slim_divergence_snap
    for key,value in list(overview.items()):
        if 'divergence' not in key:continue
        slim=slim_divergence_snap(value)
        if value.get('has_divergence') or value.get('divergence_setups'):slim['chart_candles']=(value.get('chart_candles') or [])[-160:]
        overview[key]=slim
    available=[datetime.fromtimestamp(epoch(r[0]),IST) for _,r in intraday+daily]
    return {'symbol':symbol,'chain_overview':overview,'source':'postgres_recorded_candles','source_at':max(available).isoformat() if available else None,'counts':counts}


def refresh_batch(now=None,batch=4):
    global _MEMORY,_REMOTE_VERSION
    from .runtime_state import get_runtime_state,get_runtime_state_updated_at,set_runtime_state
    from .market_data_store import STORE
    if not STORE.lease('stored-price-analysis',_OWNER,ttl=90):
        # Followers must see corrections and deletion, but need not decode
        # the full analytical universe again when its version is unchanged.
        version=get_runtime_state_updated_at(STATE)
        with _LOCK:reload=_MEMORY is None or version!=_REMOTE_VERSION
        if reload:
            fresh=get_runtime_state(STATE,{}) or {}
            with _LOCK:
                _MEMORY=fresh
                _REMOTE_VERSION=version
        return _MEMORY
    _REMOTE_VERSION=object()
    from .market_archive.reader import session_factory
    from .pnf_cash_breadth import resolve_instruments
    now=now or datetime.now(IST)
    with _LOCK:state=_MEMORY
    if state is None:state=get_runtime_state(STATE,{}) or {}
    symbols=display_fno_symbols();keys=resolve_instruments(symbols,display_cash_rows())
    entries={r['symbol']:r for r in state.get('results',[])};checked=dict(state.get('checked',{}));issues=dict(state.get('issues',{}))
    before=({s:r.get('archive_version') for s,r in entries.items()},dict(issues))
    cohort=sorted(symbols,key=lambda s:(checked.get(s,''),s))[:batch]
    factory=session_factory()
    for symbol in cohort:
        checked[symbol]=now.isoformat();key=keys.get(symbol)
        if not key:issues[symbol]='Cash instrument mapping is not available yet';continue
        try:
            versions=candle_projection.analysis_rows(key,now,factory)
            version='|'.join(f'{interval}:{stamp.isoformat()}' for interval,stamp in sorted(versions.items()))
            if not version:issues[symbol]='Completed candle summaries are preparing in PostgreSQL';continue
            old=entries.get(symbol)
            if old and old.get('projection_version')==version:continue
            data=candle_projection.analysis_data(key,now,factory)
            completed={}
            for tf,interval in [('1h','1hourly_complete'),('4h','4hourly_complete')]:
                completed[tf]=[{'ts':datetime.fromtimestamp(epoch(r[0]),IST),'open':r[1],'high':r[2],'low':r[3],'close':r[4],'volume':r[5] or 0} for _,r in data[interval]]
            if not completed['1h'] and old:
                issues[symbol]='Completed hourly summaries are preparing; previous analysis retained';continue
            daily=data['day'];intraday=data['1hourly_complete']
            row=evaluate(symbol,intraday,daily,now,completed=completed)
            last=max((datetime.fromtimestamp(epoch(r[0]),IST) for group in data.values() for _,r in group),default=now)
            row.update(archive_version=version,projection_version=version,evaluated_at=now.isoformat());entries[symbol]=row
            missing=[tf for tf in ('1h','4h','daily','weekly') if (row['chain_overview'].get('fo_scanner_divergence_'+tf) or row['chain_overview'].get('fo_scanner_'+tf) or {}).get('status')=='insufficient_data']
            issues[symbol]='Insufficient completed bars: '+', '.join(missing) if missing else None
            if (now.date()-last.date()).days>4:issues[symbol]='Stored source is dated '+str(last.date())+'; new completed candles are pending'
        except Exception as exc:
            detail=str(getattr(exc,'orig',None) or exc).strip().splitlines()[0][:120] if str(exc).strip() else ''
            issues[symbol]='Stored-candle evaluation failed: '+type(exc).__name__+(' ('+detail+')' if detail else '')
    entries={s:r for s,r in entries.items() if s in symbols}
    changed=before!=({s:r.get('archive_version') for s,r in entries.items()},issues)
    state={'results':list(entries.values()),'updated_at':now.isoformat() if changed else state.get('updated_at') or now.isoformat(),'universe_count':len(symbols),'checked':checked,'issues':issues,'evaluated_count':len(entries),'source':'postgres_recorded_candles'}
    with _LOCK:_MEMORY=state
    # Checked/cohort progress stays in memory between real source changes.
    # Do not serialize and archive the whole universe for an idle heartbeat.
    if changed:
        set_runtime_state(STATE,state)
    return state


def snapshot():
    global _MEMORY
    with _LOCK:value=_MEMORY
    if value is not None:return value
    from .runtime_state import get_runtime_state
    value=get_runtime_state(STATE,{}) or {}
    with _LOCK:_MEMORY=value
    return value


def start_worker(stop):
    global _THREAD
    if _THREAD and _THREAD.is_alive():return
    def run():
        while not stop.is_set():
            try:refresh_batch()
            except Exception:
                import logging
                logging.getLogger(__name__).exception('Stored price analysis refresh failed')
            stop.wait(5)
    _THREAD=threading.Thread(target=run,name='stored-price-analysis',daemon=True);_THREAD.start()
