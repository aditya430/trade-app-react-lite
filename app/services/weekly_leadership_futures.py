"""Futures-only execution for the existing weekly Leadership/Trend ranking."""
from app.services.paper_execution import paper_cycle
from datetime import date,datetime,timedelta,time
from hashlib import sha256
import logging
import threading
from sqlalchemy import select,text
from app.db import SessionLocal
from app.models import PnfShortlistTradeStint as Stint,TradeEvent
from app.services.market_hours import now_ist,is_market_hours,is_fo_scanner_entry_allowed
from app.services.monthly_options import previous_session,trading_day
from app.services.strategy_primitives import fresh, QUOTE_DEFAULTS as DEFAULTS
from app.services.runtime_state import get_runtime_state,set_runtime_state

LOCK=threading.Lock();LOG=logging.getLogger(__name__);HEALTH='weekly_leadership_futures_v1'

def decision(snapshot,quote,level,now,exit_day,retained):
    if not fresh(quote,now,DEFAULTS): return None
    if not retained: return 'left_leadership'
    stop=max(float(snapshot.get('stop_price') or 0),float((level or {}).get('low') or 0))
    if stop and quote['ltp']<stop: return 'week_low_break'
    if now.date()>exit_day or (now.date()==exit_day and now.time().replace(tzinfo=None)>=time(15,15)): return 'rollover'
    return None

def record(db,row,state,now,payload):
    key=sha256(f'leadership:{row.id}:{state}'.encode()).hexdigest()
    if not db.get(TradeEvent,key):
        db.add(TradeEvent(event_key=key,scanner_id='fnoLeadership',trade_key=f'leadership:{row.id}',symbol=row.symbol_name,event_type=f'futures_{state}',previous_state='open' if state=='closed' else 'watchlist',current_state=state,event_time=now,observed_at=now,side='LONG',price=payload.get('exit_price',payload.get('entry_price')),entry_price=row.entry_price,details=payload))

def levels(key,ranking_date,client):
    from app.services.pnf_breakout_leadership_shortlist import _ranking_week
    from app.services.futures_dashboard import _daily_candles
    start,end=_ranking_week(ranking_date)
    bars=[b for b in _daily_candles(key,start,end) if start<=date.fromisoformat(b['time'][:10])<=end]
    if not bars: return None
    return {'level':max(b['high'] for b in bars),'low':min(b['low'] for b in bars),'instrument_key':key,'ranking_date':ranking_date}

def apply(db,ranking,contracts,quotes,week_levels,rolls,now,holidays):
    from app.services.pnf_breakout_leadership_shortlist import MAX_ENTRY_DRIFT_PCT
    if db.bind.dialect.name=='postgresql': db.execute(text("SELECT pg_advisory_xact_lock(hashtext('weekly_leadership_futures'))"))
    rows=list(db.scalars(select(Stint).where(Stint.source=='leadership_trend',Stint.side=='long').order_by(Stint.joined_at.desc()).with_for_update()))
    keep=set(ranking.get('long_symbols') or []);held={r.symbol_name for r in rows if r.active};entered=[];exited=[]
    exited_this_week={r.symbol_name for r in rows if not r.active and r.exit_reason!='rollover' and r.exited_at and r.exited_at.date()>date.fromisoformat(ranking['date'])}
    def open_row(symbol,contract,price,stop,extra):
        payload=dict(symbol=symbol,side='LONG',entry_price=price,entry_at=now.isoformat(),ltp=price,last_price=price,stop_price=stop,execution_basis='futures',futures_instrument_key=contract['instrument_key'],futures_contract=contract['contract'],futures_expiry=contract['expiry'],lot_size=int(contract['lot_size']),lots=1,ranking_date=ranking['date'],pnl_inr=0,price_stale=False,**extra)
        row=Stint(source='leadership_trend',symbol_name=symbol,side='long',setup='Prior-week futures high breakout',entry_price=price,joined_at=now,last_seen_at=now,entry_snapshot=payload,active=True)
        db.add(row);db.flush();record(db,row,'open',now,payload);entered.append(payload)
    for row in rows:
        if not row.active: continue
        snap=dict(row.entry_snapshot or {});key=snap.get('futures_instrument_key')
        if not key:
            # Historical cash-priced trades are not assigned invented futures fills.
            snap['execution_warning']='Legacy cash entry: futures execution cannot be reconstructed';row.entry_snapshot=snap;continue
        q=quotes.get(key,{})
        from app.services.paper_execution import price
        bid=price(q,now,key=key,side='bid',quantity=int(snap['lot_size']),after=row.joined_at)
        if bid is None: snap['price_stale']=True;row.entry_snapshot=snap;continue
        q={**q,'ltp':bid};snap['last_quote']=dict(q)
        level=week_levels.get(key)
        stop=max(float(snap.get('stop_price') or 0),float((level or {}).get('low') or 0))
        pnl=round((q['ltp']-float(row.entry_price))*int(snap['lot_size']),2)
        snap.update(stop_price=stop,ltp=q['ltp'],last_price=q['ltp'],quoted_at=q['quoted_at'],pnl_inr=pnl,net_pnl_inr=pnl,change_pct=(q['ltp']/float(row.entry_price)-1)*100,price_stale=False)
        reason=decision(snap,q,level,now,previous_session(date.fromisoformat(snap['futures_expiry']),holidays),row.symbol_name in keep)
        successor=rolls.get(key) if reason=='rollover' else None
        nextprice=price(quotes.get(successor['instrument_key'],{}),now,key=successor['instrument_key'],side='ask',quantity=int(successor['lot_size'])) if successor else None
        if reason=='rollover' and nextprice is None:
            snap['execution_warning']='Rollover pending: next-contract quote unavailable';row.entry_snapshot=snap;continue
        row.entry_snapshot=snap;row.last_seen_at=now
        if not reason: continue
        out={**snap,'exit_price':q['ltp'],'exit_quote':dict(q),'exit_at':now.isoformat(),'exit_reason':reason}
        row.active=False;row.exit_price=q['ltp'];row.exited_at=now;row.exit_reason=reason;row.exit_snapshot=out;record(db,row,'closed',now,out);exited.append(out)
        if successor:
            open_row(row.symbol_name,successor,nextprice,stop+nextprice-q['ltp'],{'entry_quote':dict(quotes[successor['instrument_key']]),'rolled_from':row.id,'rollover_reason':'expiry','lineage_id':snap.get('lineage_id',row.id)})
        else: exited_this_week.add(row.symbol_name)
    if is_fo_scanner_entry_allowed(now) and ranking.get('entries_allowed',True):
        for symbol in sorted(keep-held-exited_this_week):
            contract=contracts.get(symbol) or {};key=contract.get('instrument_key');q=quotes.get(key,{});level=week_levels.get(key)
            if not level or not contract.get('lot_size') or not fresh(q,now,DEFAULTS): continue
            if now.date()>=previous_session(date.fromisoformat(contract['expiry']),holidays): continue
            if level['level']<q['ltp']<=level['level']*(1+MAX_ENTRY_DRIFT_PCT/100):
                from app.services.paper_execution import price
                ask=price(q,now,key=key,side='ask',quantity=int(contract['lot_size']))
                if ask is not None and ask<=level['level']*(1+MAX_ENTRY_DRIFT_PCT/100):open_row(symbol,contract,ask,level['low'],{'week_high':level['level'],'entry_quote':dict(q)})
    return {'entered':entered,'exited':exited}

@paper_cycle('fnoLeadership')
def run_cycle(now=None):
    now=now_ist(now)
    if not is_market_hours(now) or not LOCK.acquire(False): return {'entered':[],'exited':[]}
    try:
        from app.services.upstox_client import UpstoxClient
        from app.services.monthly_options_data import market_calendar,_quotes
        from app.services.futures_dashboard import resolve_stock_future
        from app.services.pnf_breakout_leadership_shortlist import load_fo_leadership_trend_list,_latest_session_date
        client=UpstoxClient()
        if not client.is_authenticated(): raise ValueError('Upstox login required for futures execution')
        holidays=market_calendar(client,now)
        if not trading_day(now.date(),holidays): return {'entered':[],'exited':[]}
        ranking=load_fo_leadership_trend_list()
        with SessionLocal() as db: held=[dict(r.entry_snapshot or {}) for r in db.scalars(select(Stint).where(Stint.source=='leadership_trend',Stint.active.is_(True)))]
        valid_ranking=bool(ranking.get('date')) and 0<=(now.date()-date.fromisoformat(ranking['date'])).days<=10
        if not valid_ranking:
            ranking={**ranking,'date':now.date().isoformat(),'long_symbols':{r.get('symbol') for r in held},'entries_allowed':False}
        contracts={s:c for s in (ranking.get('long_symbols',[]) if valid_ranking else []) if (c:=resolve_stock_future(s,now.date()))};rolls={}
        keys={c['instrument_key'] for c in contracts.values()}|{r['futures_instrument_key'] for r in held if r.get('futures_instrument_key')}
        for r in held:
            if r.get('futures_expiry') and now.date()>=previous_session(date.fromisoformat(r['futures_expiry']),holidays):
                c=resolve_stock_future(r['symbol'],now.date(),after_expiry=date.fromisoformat(r['futures_expiry']))
                if c: rolls[r['futures_instrument_key']]=c;keys.add(c['instrument_key'])
        week_levels={k:level for k in keys if (level:=levels(k,ranking['date'],client))} if valid_ranking else {}
        quotes=_quotes(client,keys);now=now_ist()
        with SessionLocal() as db,db.begin(): result=apply(db,ranking,contracts,quotes,week_levels,rolls,now,holidays)
        set_runtime_state(HEALTH,{'status':'ok','checked_at':now.isoformat(),'ranking_date':ranking['date'],'futures_levels':week_levels,'entries_allowed':valid_ranking,'warning':None if valid_ranking else 'Ranking unavailable/stale; existing futures still monitored'})
        return result
    except Exception as exc:
        LOG.exception('Weekly leadership futures cycle failed')
        try:set_runtime_state(HEALTH,{'status':'error','checked_at':now.isoformat(),'error':str(exc)})
        except Exception:pass
        return {'entered':[],'exited':[]}
    finally: LOCK.release()

def overlay(holdings,closed,stints):
    by_entry={(r['symbol'],r['joined_at']):r for r in stints}
    def transform(item):
        matching=by_entry.get((item['symbol'],item['entry_at']))
        if not matching:return item
        snap=dict((matching.get('entry_snapshot') if matching.get('active') else matching.get('exit_snapshot')) or {})
        if not snap.get('futures_instrument_key'):return {**item,'execution_warning':'Legacy cash-price entry; not a verified futures fill'}
        return {**item,**snap,'entry_price':matching['entry_price'],'entry_at':matching['joined_at'],'quantity':int(snap['lot_size']),'side':'LONG','net_pnl_inr':snap.get('pnl_inr')}
    return [transform(r) for r in holdings],[transform(r) for r in closed]
