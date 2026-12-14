"""Two isolated option paper books linked to Weekly Leadership futures positions."""
from __future__ import annotations
from app.services.paper_execution import paper_cycle
from datetime import date,datetime,time,timedelta
from hashlib import sha256
import csv,io,json,logging,threading
from sqlalchemy import select,text
from sqlalchemy.exc import IntegrityError
from app.db import SessionLocal
from app.models import WeeklyLeadershipOptionTrade as Trade,PnfShortlistTradeStint as Stint,TradeEvent
from app.services.strategy_primitives import fresh, QUOTE_DEFAULTS as DEFAULTS, stamp
from app.services.monthly_options import previous_session,trading_day
from app.services.market_hours import now_ist,is_market_hours,is_fo_scanner_entry_allowed
from app.services.runtime_state import get_runtime_state,set_runtime_state
from app.services.weekly_leadership_pullback import daily_pullback,stock_exit,RULE_VERSION
from app.services.unhedged_option_call import (WEEKLY_BOOK,PREMIUM_VERSIONS,POSITION_LIMITS,entry_plan,
    levels as premium_levels,trigger as premium_trigger,alternatives,atm_call,rules as premium_rules)
MODES={}
MODES[WEEKLY_BOOK]='Weekly Leadership Option Buying · Unhedged'
BUYING_BOOKS=('weeklyOptionBuying',WEEKLY_BOOK)
def public_mode(mode):return 'weeklyOptionBuying' if mode==WEEKLY_BOOK else mode
STATE='weekly_leadership_options_v1';LOCK=threading.Lock();LOG=logging.getLogger(__name__)
OPTION_ENTRY_START=time(9,30)
# Option selling books profit once more than this share of the premium is captured.
PROFIT_TARGET_PCT=80.0
# A short put must collect at least this share of its strike, or it is not worth selling.
MIN_SELL_PREMIUM_PCT=0.3


def rules(mode):
    if mode==WEEKLY_BOOK:
        return premium_rules(WEEKLY_BOOK)+['Initial entry retains the completed daily EMA 9/21 pullback and active Weekly Leadership parent checks. A target re-entry does not need another pullback. ₹150 round-trip cost per lot remains included in P&L.',
                'New entries and target re-entries require a current Weekly Cash Leadership/Trend tier. Noise or unavailable/stale rankings pause new buys; existing positions retain their exits.',
                'Parent-position and pre-expiry exits remain active; missing executable quotes leave explicit pending exits. Existing rules are a separate book.']
    if mode in BUYING_BOOKS:
        return ['New entries require a current Weekly Cash Leadership/Trend tier; Noise and missing/stale rankings cannot enter.',
                'New entries: one ATM long CE, tied to an open Weekly Leadership futures position; no short call.',
                'Previous completed daily stock candle touches EMA 9 or EMA 21 and closes above it. Entry in the next exchange session from 09:30 IST.',
                'Stop at the latest unique daily swing low confirmed by two candles on each side, within 60 sessions. Stock target is 1R from the observed stock entry; levels remain frozen.',
                'Fresh exact-contract ask entry and bid exit with full-lot depth. One lot, one entry per leadership lineage and expiry; ₹150 round-trip cost per lot.',
                'Exit on an observed stock stop/target, parent leadership exit, manual request or the session before expiry. Missing executable prices leave a pending exit. Existing spreads keep their stored rules.']
    return ['One unhedged short put per open Weekly Leadership futures position and expiry, below confirmed support. Minimum premium 0.3% of strike; entries from 09:30 IST.',
            'Entry at current bid, exit at current ask, with fresh full-lot depth. More than 80% net premium captured closes the put; fresh qualified same-expiry re-entry is allowed.',
            'Exit with the parent leadership position; rollover on the session before expiry. ₹150 round-trip cost per lot. A short put is unhedged; received premium is not maximum risk.']


def option_entry_allowed(now):
    """Option structures wait for the first 15-minute candle to complete."""
    return is_fo_scanner_entry_allowed(now) and stamp(now).time() >= OPTION_ENTRY_START


def select_legs(mode,contracts,spot,expiry,zones):
    if mode==WEEKLY_BOOK:
        contract=atm_call(contracts,spot,expiry)
        return ([{**contract,'side':'BUY'}],None) if contract else (None,'Exact ATM CE / verified whole-lot size unavailable; no farther strike substituted')
    rows=[c for c in contracts if c['expiry']==expiry and c.get('lot_size')]
    if mode in BUYING_BOOKS:
        calls=[c for c in rows if c['option_type']=='CE']
        if not calls:return None,'Listed ATM call contract unavailable'
        return [{**min(calls,key=lambda c:(abs(c['strike']-spot),c['strike'])),'side':'BUY'}],None
    support=[z for z in zones if z['bottom']<spot and z['top']<spot]
    if not support:return None,'Confirmed support below price unavailable'
    zone=max(support,key=lambda z:z['top'])
    puts=[c for c in rows if c['option_type']=='PE' and c['strike']<zone['bottom']]
    if not puts:return None,'No listed put strike below support'
    return [{**max(puts,key=lambda c:c['strike']),'side':'SELL','support_bottom':zone['bottom'],'support_top':zone['top']}],None


def legacy_call_spread(contracts,spot,expiry):
    """Only rollover of an already-open v1 spread may retain the old structure."""
    calls=sorted([c for c in contracts if c['expiry']==expiry and c.get('lot_size') and c['option_type']=='CE' and c['strike']>spot],key=lambda c:c['strike'])
    if len(calls)<4:return None,'Four listed OTM call strikes unavailable for the existing spread rollover'
    if calls[0]['lot_size']!=calls[3]['lot_size']:return None,'Existing spread rollover legs have different lot sizes'
    return [{**calls[0],'side':'BUY'},{**calls[3],'side':'SELL'}],None


def executable(leg,quotes,now,closing=False,after=None):
    q=quotes.get(leg['instrument_key'],{})
    from app.services.paper_execution import price
    buy=(leg['side']=='BUY') != closing
    return price(q,now,key=leg['instrument_key'],side='ask' if buy else 'bid',quantity=int(leg.get('quantity') or leg['lot_size']),after=after)



def mark(payload,quotes,now):
    result={**payload,'legs':[dict(l) for l in payload['legs']]};available=True;gross=0
    for leg in result['legs']:
        price=executable(leg,quotes,now,closing=True,after=payload.get('entry_quote',{}).get('quoted_at') if payload.get('rule_version') in PREMIUM_VERSIONS else None);q=quotes.get(leg['instrument_key'],{})
        leg['price_stale']=price is None;leg['ltp']=q.get('ltp') if fresh(q,now,DEFAULTS) else None
        if price is None:available=False;leg['pnl_inr']=None;continue
        sign=1 if leg['side']=='BUY' else -1
        leg['exit_mark']=price;leg['pnl_inr']=round((price-leg['entry_price'])*sign*leg['quantity'],2)
        leg['change_pct']=round((leg['ltp']/leg['entry_price']-1)*sign*100,2) if leg['ltp'] is not None else None
        gross+=leg['pnl_inr']
    result['price_stale']=not available
    result['gross_pnl']=round(gross,2) if available else None
    result['net_pnl']=round(gross-result['cost'],2) if available else None
    result['pnl_inr']=result['net_pnl'];result['last_price']=sum((l.get('ltp') or 0)*(1 if l['side']=='BUY' else -1) for l in result['legs']) if available else None
    result['change_pct']=round(result['net_pnl']/result['entry_premium_amount']*100,2) if available and result['entry_premium_amount'] else None
    return result


def event(db,row,state,now):
    key=sha256(f'{row.trade_id}:{state}'.encode()).hexdigest()
    if db.get(TradeEvent,key):return
    db.add(TradeEvent(event_key=key,scanner_id=public_mode(row.scanner_id),trade_key=row.trade_id,symbol=row.symbol,event_type=f'option_{state}',previous_state='open' if state=='closed' else 'watchlist',current_state=state,event_time=now,observed_at=now,side='BULLISH',entry_price=row.payload['entry_price'],price=row.payload.get('exit_price',row.payload['entry_price']),details=row.payload))
    try:
        from app.services.telegram import send_weekly_option_alert
        send_weekly_option_alert(mode=public_mode(row.scanner_id), event_type=state, row=row.payload, stable_key=f"{row.scanner_id}:{row.trade_id}:{state}")
    except Exception:
        LOG.debug('Weekly option Telegram alert failed', exc_info=True)


def close_trade(db,row,quotes,now,reason,history=None):
    """One-lot atomic close, using only the current exact-contract bid/ask."""
    closed={**row.payload,'status':'closed','exit_at':now.isoformat(),'exit_reason':reason,
            'exit_quote_evidence':{l['instrument_key']:dict(quotes.get(l['instrument_key'],{})) for l in row.payload['legs']}}
    closed.pop('pending_exit_reason',None);closed.pop('execution_warning',None)
    closed['legs']=[{**leg,'exit_price':leg['exit_mark'],'exit_at':now.isoformat()} for leg in closed['legs']]
    closed['exit_price']=abs(sum(l['exit_price']*(1 if l['side']=='BUY' else -1) for l in closed['legs']))
    row.payload=closed;row.status='closed';row.exit_at=now
    if row.scanner_id==WEEKLY_BOOK and reason=='PREMIUM_TARGET':
        ledger=history if history is not None else list(db.scalars(select(Trade).where(Trade.scanner_id==WEEKLY_BOOK)))
        _,blocked=entry_plan([r.payload for r in ledger if r.scanner_id==WEEKLY_BOOK],row.symbol,row.expiry,row.trade_id)
        row.payload={**closed,'reentry_status':'limit_reached' if blocked else 'pending'}
    event(db,row,'closed',now)


@paper_cycle(lambda db, parents, snapshots, quotes, now, holidays: 'weeklyOptionBuying')
def advance(db,parents,snapshots,quotes,now,holidays):
    if db.bind.dialect.name=='postgresql':
        db.execute(text("SELECT pg_advisory_xact_lock(hashtext('weekly_leadership_futures'))"))
        db.execute(text("SELECT pg_advisory_xact_lock(hashtext('weekly_leadership_options'))"))
    # Re-read under the parent's lock: a quote fetch may overlap an exit or roll.
    held=list(db.scalars(select(Stint).where(Stint.source=='leadership_trend',Stint.active.is_(True)).execution_options(populate_existing=True)))
    parents=[dict(id=r.id,lineage_id=str((r.entry_snapshot or {}).get('lineage_id') or r.id),symbol=r.symbol_name,seen_at=r.last_seen_at.isoformat()) for r in held if (r.entry_snapshot or {}).get('execution_basis')=='futures']
    rows=list(db.scalars(select(Trade).with_for_update()));live={p['lineage_id']:p for p in parents};watch=[]
    from .option_buying_eligibility import load_ranking,entry_check,annotation
    # A ranking read failure must not abort the ledger transaction or exits.
    ranking=load_ranking(now) if parents else {}
    def candidate(mode,parent,after=None,legacy=False,reset=None):
        from app.services.paper_execution import set_book
        set_book(public_mode(mode))
        if mode in BUYING_BOOKS:
            _,tier_reason=entry_check(ranking,parent['symbol'])
            if tier_reason:return None,tier_reason
        snap=snapshots.get(parent['symbol'],{})
        if snap.get('error'):return None,snap['error']
        q=snap.get('cash_quote',{})
        if not fresh(q,now,DEFAULTS):return None,'Fresh stock quote required'
        setup=None
        if mode in BUYING_BOOKS and not legacy and reset is None:
            setup,reason=daily_pullback(snap.get('daily',[]),previous_session(now.date(),holidays),require_swing=mode!=WEEKLY_BOOK)
            if reason:return None,reason
            if mode!=WEEKLY_BOOK and q['ltp']<=setup['cash_stop']:return None,'Current stock price is at or below the confirmed swing-low stop'
        expiries=sorted({c['expiry'] for c in snap.get('contracts',[]) if date.fromisoformat(c['expiry'])>=now.date() and (not after or c['expiry']>after)})
        expiries=[d for d in expiries if now.date()<previous_session(date.fromisoformat(d),holidays)]
        if reset:expiries=[v for v in expiries if v==reset.expiry.isoformat()]
        if not expiries:return None,'No eligible next monthly expiry'
        expiry=expiries[0]
        entry_number=1
        if mode==WEEKLY_BOOK:
            entry_number,blocked=entry_plan([r.payload for r in rows if r.scanner_id==mode],parent['symbol'],expiry,reset.trade_id if reset else None)
            if blocked:return None,blocked
            if sum(r.scanner_id==mode and r.status=='open' for r in rows)>=POSITION_LIMITS[WEEKLY_BOOK]:return None,f'Maximum {POSITION_LIMITS[WEEKLY_BOOK]} open unhedged positions; waiting for capacity'
        related=[r for r in rows if r.lineage_id==parent['lineage_id'] and r.scanner_id==mode and r.expiry.isoformat()==expiry]
        if reset:
            if reset not in related or reset.status!='closed' or reset.payload.get('exit_reason')!='PREMIUM_TARGET' or reset.payload.get('reentry_status')!='pending' or any(r.status=='open' for r in related):return None,'Target reset already consumed or invalid'
        elif any(r.status=='open' or r.payload.get('exit_reason')!='PROFIT_TARGET_80PCT' for r in related):return None,'Already traded this leadership position and expiry'
        legs,reason=legacy_call_spread(snap.get('contracts',[]),q['ltp'],expiry) if legacy else select_legs(mode,snap.get('contracts',[]),q['ltp'],expiry,snap.get('zones',[]))
        if reason:return None,reason
        for leg in legs:
            price=executable(leg,quotes,now,after=(reset.payload.get('exit_quote_evidence',{}).get(reset.payload['legs'][0]['instrument_key'],{}).get('quoted_at') if reset else None))
            if price is None:return None,'Fresh bid/ask required for every option leg'
            leg.update(entry_price=price,quantity=int(leg['lot_size']),lots=1)
        net=sum(l['entry_price']*(1 if l['side']=='BUY' else -1) for l in legs)
        if mode in BUYING_BOOKS and net<=0:return None,'Invalid call premium'
        if legacy and net>=legs[1]['strike']-legs[0]['strike']:return None,'Invalid existing-spread rollover debit'
        if mode=='weeklyOptionSelling' and -net<legs[0]['strike']*MIN_SELL_PREMIUM_PCT/100:return None,f"Premium {-net:g} below {MIN_SELL_PREMIUM_PCT:g}% of strike {legs[0]['strike']:g}; too little to decay"
        payload=dict(symbol=parent['symbol'],scanner_id=public_mode(mode),ledger_book=mode,book_variant='unhedged' if mode==WEEKLY_BOOK else 'original',lineage_id=parent['lineage_id'],source_stint_id=parent['id'],expiry=expiry,legs=legs,entry_at=now.isoformat(),entry_price=abs(net),entry_premium_amount=abs(net)*legs[0]['quantity'],cost=150*len(legs),lots=1,lot_size=legs[0]['quantity'],quantity=legs[0]['quantity'],side='BULLISH',status='open',structure='Single ATM long CE' if mode in BUYING_BOOKS else 'Unhedged short put',source='Weekly Leadership futures',spot_at_entry=q['ltp'],cost_assumption='₹150 round-trip per lot per leg')
        if mode in BUYING_BOOKS:payload.update(annotation(ranking,parent['symbol']))
        if setup:payload.update(signal_at_entry=setup)
        if mode in BUYING_BOOKS:payload.update(cash_entry=q['ltp'],cash_instrument_key=q.get('instrument_key'),entry_quote=dict(quotes.get(legs[0]['instrument_key'],{})),stock_entry_quote=dict(q))
        if setup and mode=='weeklyOptionBuying':payload.update(rule_version=RULE_VERSION,cash_stop=setup['cash_stop'],cash_target=2*q['ltp']-setup['cash_stop'])
        if mode==WEEKLY_BOOK:payload.update(**premium_levels(abs(net),entry_number),reentry_from=reset.trade_id if reset else None)
        if legacy:payload.update(rule_version='weekly-leadership-call-spread-v1',structure='OTM bull call spread')
        return payload,None
    def insert(payload):
        base=f"{payload['lineage_id']}:{payload.get('ledger_book',payload['scanner_id'])}:{payload['expiry']}";taken={r.trade_id for r in rows};key=sha256(base.encode()).hexdigest();n=1
        while key in taken:n+=1;key=sha256(f'{base}:{n}'.encode()).hexdigest()
        payload['trade_id']=key;payload=mark(payload,quotes,now)
        row=Trade(trade_id=key,lineage_id=payload['lineage_id'],source_stint_id=payload['source_stint_id'],scanner_id=payload.get('ledger_book',payload['scanner_id']),symbol=payload['symbol'],expiry=date.fromisoformat(payload['expiry']),status='open',entry_at=now,payload=payload)
        db.add(row);db.flush();event(db,row,'open',now);rows.append(row)
        return row
    for row in list(rows):
        if row.status!='open':continue
        from app.services.paper_execution import set_book
        set_book(public_mode(row.scanner_id))
        row.payload=mark(row.payload,quotes,now);parent=live.get(row.lineage_id)
        exit_day=previous_session(row.expiry,holidays)
        rollover=parent and (now.date()>exit_day or (now.date()==exit_day and now.time().replace(tzinfo=None)>=time(15,15)))
        target=parent and not rollover and row.scanner_id=='weeklyOptionSelling' and (row.payload.get('change_pct') or 0)>PROFIT_TARGET_PCT
        underlying_reason=stock_exit(row.payload,snapshots.get(row.symbol,{}).get('cash_quote',{}),now)
        premium_reason=premium_trigger(row.payload,quotes.get(row.payload['legs'][0]['instrument_key'],{}),now)
        if premium_reason=='PREMIUM_TARGET' and row.payload['price_stale']:premium_reason=None
        manual=bool(row.payload.get('manual_exit_requested_at'))
        reason='MANUAL_EXIT' if manual else underlying_reason or premium_reason or ('ROLLOVER' if rollover else 'PROFIT_TARGET_80PCT' if target else 'LEADERSHIP_EXIT' if not parent else None)
        reason=row.payload.get('pending_exit_reason') or reason
        if not reason:continue
        if row.payload['price_stale']:
            row.payload={**row.payload,'pending_exit_reason':reason,'execution_warning':'Exit pending: fresh executable option quote and lot depth required'};continue
        replacement=None
        # Legacy spreads retain rollover. New single calls close before expiry;
        # a replacement still needs its own prior-session daily pullback.
        if rollover and not manual and not underlying_reason and row.scanner_id!=WEEKLY_BOOK and row.payload.get('rule_version')!=RULE_VERSION:
            _,tier_block=entry_check(ranking,row.symbol) if row.scanner_id in BUYING_BOOKS else (None,None)
            if tier_block:
                # Deny the new buy, but never hold an old option past its exit
                # merely because its replacement fails the current tier gate.
                row.payload={**row.payload,'rollover_blocked_reason':tier_block}
            else:
                replacement,roll_reason=candidate(row.scanner_id,parent,row.expiry.isoformat(),legacy=row.scanner_id=='weeklyOptionBuying')
                if not replacement:
                    row.payload={**row.payload,'execution_warning':f'Rollover pending: {roll_reason}'};continue
        close_trade(db,row,quotes,now,reason,history=rows)
        if row.scanner_id==WEEKLY_BOOK and not parent and row.payload.get('reentry_status')=='pending':
            row.payload={**row.payload,'reentry_status':'cancelled_parent_exit'}
        if replacement:replacement['rolled_from']=row.trade_id;insert(replacement)
    for parent in parents:
        for mode in MODES:
            if any(r.lineage_id==parent['lineage_id'] and r.scanner_id==mode and r.status=='open' for r in rows):continue
            reset=next((r for r in reversed(rows) if r.scanner_id==WEEKLY_BOOK and mode==WEEKLY_BOOK and r.lineage_id==parent['lineage_id'] and r.status=='closed' and r.payload.get('reentry_status')=='pending'),None)
            if reset and now.date()>=previous_session(reset.expiry,holidays):
                reset.payload={**reset.payload,'reentry_status':'expired','reentry_reason':'Same-expiry entry window ended'}
                continue
            payload,reason=candidate(mode,parent,reset=reset)
            if not option_entry_allowed(now):reason='Option entry window opens at 09:30 IST'
            if not 0 <= (stamp(now)-stamp(parent['seen_at'])).total_seconds() <= 180:reason='Leadership futures monitoring stale'
            item={**(annotation(ranking,parent['symbol']) if mode in BUYING_BOOKS else {}),'symbol':parent['symbol'],'scanner_id':public_mode(mode),'book_variant':'unhedged' if mode==WEEKLY_BOOK else 'original','lineage_id':parent['lineage_id'],'reason':reason or 'Eligible','proposed_legs':(payload or {}).get('legs',[])}
            if not reason and payload:
                try:
                    with db.begin_nested():
                        child=insert(payload)
                        if reset:reset.payload={**reset.payload,'reentry_status':'entered','reentry_trade_id':child.trade_id}
                except IntegrityError:
                    # Same-expiry re-entry needs migration n3o4p5q6r7s8; the exit itself is kept.
                    rows[:]=[r for r in rows if r.trade_id!=payload.get('trade_id')]
                    item['reason']='Re-entry needs the database upgrade (alembic upgrade head)';watch.append(item)
            else:watch.append(item)
    return watch


def load_inputs(now):
    from app.services.upstox_client import UpstoxClient
    from app.services.monthly_options_data import market_calendar,_quotes
    from app.services.futures_dashboard import _derivative_rows,_contract_kind,_strike,_instrument_key,_lot_size,_contract_label
    from app.services.fetcher import get_instrument_key
    from app.services.strategy_primitives import daily
    from app.services.sr_zones import calculate_sr_zones
    client=UpstoxClient()
    if not client.is_authenticated():raise ValueError('Upstox login required for option quotes')
    holidays=market_calendar(client,now)
    with SessionLocal() as db:
        held=list(db.scalars(select(Stint).where(Stint.source=='leadership_trend',Stint.active.is_(True))))
        parents=[dict(id=r.id,lineage_id=str((r.entry_snapshot or {}).get('lineage_id') or r.id),symbol=r.symbol_name,seen_at=r.last_seen_at.isoformat()) for r in held if (r.entry_snapshot or {}).get('execution_basis')=='futures']
        positions=[r.payload for r in db.scalars(select(Trade).where(Trade.status=='open'))]
    from app.services.market_data_store import register_state
    register_state({'open_positions':positions})
    symbols={p['symbol'] for p in parents}|{p['symbol'] for p in positions};keys={s:get_instrument_key(s) for s in symbols};cash=_quotes(client,keys.values());snapshots={};wanted={l['instrument_key'] for p in positions for l in p['legs']}
    for symbol,key in keys.items():
        snap={'cash_quote':cash.get(key,{}),'contracts':[],'zones':[]};snapshots[symbol]=snap
        try:
            bars=daily(key,now,previous_session(now.date(),holidays));spot=snap['cash_quote'].get('ltp')
            snap['daily']=bars
            if not spot:raise ValueError('Underlying quote unavailable')
            snap['zones']=[vars(z) for z in calculate_sr_zones(bars,spot)]
            seen=set()
            for expiry,row in _derivative_rows(symbol,now.date()):
                kind=_contract_kind(row);typ='CE' if 'CE' in kind or 'CALL' in kind else 'PE' if 'PE' in kind or 'PUT' in kind else None
                strike=_strike(row);token=_instrument_key(row)
                if not typ or strike is None or not token or str(row.get('segment'))!='NSE_FO' or (expiry,typ,strike) in seen:continue
                seen.add((expiry,typ,strike));snap['contracts'].append(dict(instrument_key=token,contract=_contract_label(row,symbol,expiry,typ,strike),expiry=expiry.isoformat(),option_type=typ,strike=strike,lot_size=_lot_size(row)))
            for expiry in sorted({c['expiry'] for c in snap['contracts']})[:2]:
                for mode in MODES:
                    legs,_=select_legs(mode,snap['contracts'],spot,expiry,snap['zones'])
                    wanted.update(l['instrument_key'] for l in (legs or []))
                if any(p['symbol']==symbol and p['scanner_id']=='weeklyOptionBuying' and any(l['side']=='SELL' for l in p['legs']) for p in positions):
                    legs,_=legacy_call_spread(snap['contracts'],spot,expiry)
                    wanted.update(l['instrument_key'] for l in (legs or []))
        except Exception as exc:snap['error']=str(exc)
    return parents,snapshots,_quotes(client,wanted),holidays


def run_cycle():
    now=now_ist()
    if not is_market_hours(now) or not LOCK.acquire(False):return
    try:
        parents,snapshots,quotes,holidays=load_inputs(now);now=now_ist()
        if not trading_day(now.date(),holidays):return
        with SessionLocal() as db,db.begin():watch=advance(db,parents,snapshots,quotes,now,holidays)
        set_runtime_state(STATE,{'checked_at':now.isoformat(),'watchlist':watch})
    except Exception as exc:
        LOG.exception('Weekly leadership options failed')
        try:set_runtime_state(STATE,{'checked_at':now.isoformat(),'error':str(exc)})
        except Exception:pass
    finally:LOCK.release()

def worker(stop):
    while not stop.is_set():run_cycle();stop.wait(60)

def payload(mode):
    state=get_runtime_state(STATE,default={}) or {}
    modes=BUYING_BOOKS if mode=='weeklyOptionBuying' else (mode,)
    with SessionLocal() as db:rows=[{**r.payload,'book_variant':'unhedged' if r.scanner_id==WEEKLY_BOOK else 'original'} for r in db.scalars(select(Trade).where(Trade.scanner_id.in_(modes)).order_by(Trade.entry_at.desc()))]
    def book(variant):
        selected=[r for r in rows if r['book_variant']==variant]
        watch=[r for r in state.get('watchlist',[]) if r['scanner_id']==mode and r.get('book_variant','original')==variant]
        opened=[r for r in selected if r['status']=='open']
        return {'status':'ok','health':state,'watchlist':watch,'rows':watch,'holdings':opened,'open_positions':opened,
                'closed_trades':[r for r in selected if r['status']=='closed'],
                'rules':rules(WEEKLY_BOOK if variant=='unhedged' else mode),
                **({'max_open_positions':POSITION_LIMITS[WEEKLY_BOOK]} if variant=='unhedged' else {})}
    original=book('original')
    return alternatives(original,book('unhedged')) if mode=='weeklyOptionBuying' else original

def export(mode):
    data=payload(mode);out=io.StringIO();fields=['trade_id','book_variant','rule_version','entry_number','reentry_from','source_stint_id','lineage_id','symbol','weekly_tier','weekly_score','weekly_ranking_date','weekly_ranking_status','structure','expiry','entry_at','entry_price','premium_stop','premium_target','profit_lock_active','profit_lock_activated_at','exit_at','exit_price','exit_reason','gross_pnl','cost','net_pnl','legs'];w=csv.DictWriter(out,fieldnames=fields);w.writeheader()
    for r in data['holdings']+data['closed_trades']:w.writerow({k:json.dumps(r[k]) if k=='legs' else r.get(k) for k in fields})
    return {'csv':out.getvalue()}


@paper_cycle('weeklyOptionBuying')
def request_manual_exit(trade_id,actor):
    """Persist the request first; quote failure cannot lose it or fabricate a fill."""
    now=now_ist()
    with SessionLocal() as db,db.begin():
        row=db.scalars(select(Trade).where(Trade.trade_id==trade_id,Trade.scanner_id.in_(BUYING_BOOKS)).with_for_update()).one_or_none()
        if row is None:raise ValueError('Weekly Leadership buying position not found')
        if row.status=='closed':return {'status':'closed','trade_id':row.trade_id}
        row.payload={**row.payload,'manual_exit_requested_at':row.payload.get('manual_exit_requested_at') or now.isoformat(),
                     'manual_exit_actor':actor,'pending_exit_reason':'MANUAL_EXIT'}
        keys=[l['instrument_key'] for l in row.payload['legs']]
    if not is_market_hours(now):return {'status':'pending','message':'Manual exit queued for the next exchange session; no price was recorded.'}
    from app.services.monthly_options_data import _quotes,market_calendar
    from app.services.upstox_client import UpstoxClient
    try:
        client=UpstoxClient()
        if not trading_day(now.date(),market_calendar(client,now)):return {'status':'pending','message':'Manual exit queued for the next exchange session.'}
        quotes=_quotes(client,keys)
    except Exception:
        return {'status':'pending','message':'Manual exit saved. Current executable quotes are unavailable; monitoring will retry.'}
    now=now_ist()
    with SessionLocal() as db,db.begin():
        row=db.scalars(select(Trade).where(Trade.trade_id==trade_id).with_for_update()).one()
        if row.status=='closed':return {'status':'closed','trade_id':row.trade_id}
        row.payload=mark(row.payload,quotes,now)
        if not row.payload['price_stale'] and is_market_hours(now):
            close_trade(db,row,quotes,now,'MANUAL_EXIT')
            return {'status':'closed','trade_id':row.trade_id,'exit_price':row.payload['exit_price']}
        row.payload={**row.payload,'execution_warning':'Manual exit pending: fresh executable option bid/ask and lot depth required'}
    return {'status':'pending','message':'Manual exit saved. Waiting for a fresh executable option quote and lot depth.'}
