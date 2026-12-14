"""Independent monthly ATM CE book; the existing spread ledger is never rewritten."""
from copy import deepcopy
from datetime import date,time
from . import monthly_options as e
from .unhedged_option_call import atm_call,levels,trigger,MONTHLY_BOOK,POSITION_LIMITS,entry_plan


def candidate(symbol,snap,expiry,now,after=None,entry_number=1):
    spot=e.number(snap.get('spot'))
    result=dict(symbol=symbol,expiry=expiry,spot=spot,status='Pending',legs=[],lots=1,
                book_variant='unhedged',side='LONG CE',eligibility_reason=snap.get('error') or 'Fresh stock and exact option quotes required')
    if not expiry or spot is None or not e.fresh(snap,now) or snap.get('entry_data_valid') is False or snap.get('underlying_quote_valid') is False:return result
    contract=atm_call(snap.get('contracts',[]),spot,expiry)
    if contract is None:return {**result,'eligibility_reason':'Listed ATM CE and exchange lot size unavailable'}
    q=snap.get('quotes',{}).get(contract['instrument_key'],{})
    from .paper_execution import price
    premium=price(q,now,key=contract['instrument_key'],side='ask',quantity=int(contract['lot_size']),after=after)
    if premium is None:return {**result,'eligibility_reason':'Fresh ATM CE ask and full-lot depth unavailable; no substitute strike'}
    leg={**contract,'side':'BUY','entry_price':premium,'quantity':int(contract['lot_size']),
         'ltp':q.get('ltp'),'entry_quote':deepcopy(q),'quoted_at':q['quoted_at']}
    planned=levels(premium,entry_number)
    return {**result,**planned,'status':'Candidate','legs':[leg],'entry_price':premium,
            'lot_size':leg['quantity'],'long_strike':contract['strike'],'max_loss_inr':premium*leg['quantity'],
            'planned_stop_risk_inr':(premium-planned['premium_stop'])*leg['quantity'],
            'eligibility_reason':f"ATM CE ready · entry {entry_number} · stop {planned['parameters']['stop_pct']:g}% / target +{planned['parameters']['target_pct']:g}%"}


def advance(book,snapshots,watchlist,now,holidays,original,*,monitor_only=False,buying_ranking=None):
    book=deepcopy(book or {'open_positions':[],'closed_trades':[],'used':[],'rollovers':{},'events':[]})
    reentries=book.setdefault('reentries',{})
    day=now.date();clock=now.time().replace(tzinfo=None)
    def window_open(expiry):
        closing,_=e.expiry_schedule(expiry,holidays)
        return day<closing or day==closing and clock<e.BUYING_CLOSE_TIME
    expiries_recorded=[p['expiry'] for p in book['open_positions']+book['closed_trades']]
    if expiries_recorded:
        latest=max(expiries_recorded)
        if not window_open(latest):
            _,reopen=e.expiry_schedule(latest,holidays)
            book['next_cycle']={'after_expiry':latest,'reopen_on':reopen.isoformat()}
    active=e.trading_day(day,holidays) and time(9,15)<=clock<time(15,30)
    entry_hours=active and clock<time(15,15)
    for p in list(book['open_positions']):
        snap=snapshots.get(p['symbol'],{});quote=snap.get('quotes',{}).get(p['legs'][0]['instrument_key'],{})
        exit_legs=e._mark(p,snap,now)
        if exit_legs is None:
            from .paper_execution import fresh
            if fresh(quote,now,key=p['legs'][0]['instrument_key']):p['legs'][0]['ltp']=quote.get('ltp')
        close_day,reopen=e.expiry_schedule(p['expiry'],holidays)
        signal=trigger(p,quote,now)
        # Stops persist through missing depth. A profit target is booked only
        # when the complete lot can actually exit at the observed target bid.
        reason=p.get('pending_exit') or ('PREMIUM_STOP' if signal=='PREMIUM_STOP' else signal if exit_legs is not None else None)
        if day>close_day or day==close_day and clock>=e.BUYING_CLOSE_TIME:reason=reason or 'expiry_friday_rollover'
        if reason:
            p['pending_exit']=reason
            p.setdefault('exit_requested_at',now.isoformat())
        if not reason or not active or exit_legs is None:continue
        p.update(status='Closed',exit_at=now.isoformat(),exit_reason=reason,legs=exit_legs,exit_price=p['last_price'])
        p.pop('pending_exit',None)
        book['open_positions'].remove(p);book['closed_trades'].append(p)
        book['events'].append(dict(event='exit',position_id=p['position_id'],at=now.isoformat(),reason=reason))
        _,reset_block=entry_plan(book['open_positions']+book['closed_trades'],p['symbol'],p['expiry'],p['position_id'])
        if reason=='PREMIUM_TARGET' and not reset_block and (monitor_only or p['symbol'] in watchlist):
            # Protection may run before a fresh ranking is available. Retain
            # the target-reset intent; the entry worker checks eligibility.
            reentries[p['symbol']]={'expiry':p['expiry'],'from_position_id':p['position_id'],
                                     'after_quote_at':exit_legs[0]['exit_quoted_at']}
        elif reason=='PREMIUM_TARGET':
            reentries.pop(p['symbol'],None)
            p['reentry_status']='limit_reached' if reset_block else 'cancelled_parent_exit'
        elif reason=='expiry_friday_rollover':
            book['rollovers'][p['symbol']]={'after_expiry':p['expiry'],'reopen_on':reopen.isoformat()}
            book['next_cycle']=dict(book['rollovers'][p['symbol']])
    if monitor_only:return book
    from .option_buying_eligibility import annotation, load_ranking
    buying_ranking = buying_ranking if buying_ranking is not None else load_ranking(now)
    candidates=[]
    for symbol in dict.fromkeys([*watchlist,*reentries,*book['rollovers']]):
        snap=snapshots.get(symbol,{})
        expiries=sorted({c['expiry'] for c in snap.get('contracts',[]) if c['expiry']>day.isoformat()})
        reset=reentries.get(symbol)
        if reset and not window_open(reset['expiry']):
            reentries.pop(symbol,None);reset=None
        # A target reset is consumed when the parent ceases to be eligible.
        if reset and symbol not in watchlist:
            reentries.pop(symbol,None);reset=None
        roll=book['rollovers'].get(symbol) or original.get('rollovers',{}).get(symbol)
        if roll and roll.get('same_expiry') and not window_open(roll['same_expiry']):roll=None
        parent=next((p for p in original.get('open_positions',[]) if p['symbol']==symbol and window_open(p['expiry'])),None)
        cycle=book.get('next_cycle') or original.get('next_cycle')
        expiry=None;schedule=False
        if reset:expiry=reset['expiry'];schedule=True
        elif roll:
            expiry=roll.get('same_expiry') or next((v for v in expiries if v>roll['after_expiry']),None)
            schedule=day.isoformat()>=roll['reopen_on']
        elif parent:
            # Starting the alternate uses a currently active recorded monthly
            # cycle, but buys at today's ask, never the parent's historical fill.
            expiry=parent['expiry'];schedule=True
        elif cycle:
            expiry=next((v for v in expiries if v>cycle['after_expiry']),None)
            schedule=day.isoformat()>=cycle['reopen_on']
        else:
            expiry=next((v for v in expiries if v[:7]==day.isoformat()[:7]),None)
            schedule=day==e.session_on_or_after(day.replace(day=1),holidays)
        entry_number,entry_block=entry_plan(book['open_positions']+book['closed_trades'],symbol,expiry,(reset or {}).get('from_position_id'))
        r=candidate(symbol,snap,expiry,now,(reset or {}).get('after_quote_at'),entry_number or 1)
        r.update(annotation(buying_ranking,symbol))
        if expiry:
            close_day,reopen=e.expiry_schedule(expiry,holidays)
            r.update(scheduled_close=close_day.isoformat(),next_entry_on=reopen.isoformat())
            schedule=schedule and (day<close_day or day==close_day and clock<e.BUYING_CLOSE_TIME)
        identity=f'{symbol}:{expiry}'
        if any(p['symbol']==symbol for p in book['open_positions']):r.update(status='Open',eligibility_reason='Existing unhedged CE is being monitored')
        elif symbol not in watchlist:r.update(status='Pending',eligibility_reason='Not in the current Monthly Momentum watchlist')
        elif entry_block:
            r.update(status='Closed for expiry',eligibility_reason=entry_block)
            reentries.pop(symbol,None)
        elif identity in book['used'] and not reset:r.update(status='Closed for expiry',eligibility_reason='No re-entry after stop or other exit; only a target permits same-expiry re-entry')
        elif not schedule:r.update(status='Pending',eligibility_reason='Outside the eligible monthly entry / expiry cycle')
        elif not entry_hours:r.update(status='Pending',eligibility_reason='Outside entry hours (09:15–15:15 IST)')
        elif len(book['open_positions'])>=POSITION_LIMITS[MONTHLY_BOOK]:r.update(status='Pending',eligibility_reason=f'Maximum {POSITION_LIMITS[MONTHLY_BOOK]} open unhedged positions; waiting for capacity')
        elif r['status']=='Candidate':
            seq=len(book['open_positions'])+len(book['closed_trades'])+1
            p={**deepcopy(r),'position_id':f'{MONTHLY_BOOK}:{symbol}:{expiry}:{seq}','status':'Open',
               'entry_at':now.isoformat(),'pnl_inr':0.,'fees_included':False,
               'entry_reason':'premium_target_reentry' if reset else 'monthly_cycle_entry',
               'reentry_from':(reset or {}).get('from_position_id')}
            book['open_positions'].append(p)
            if identity not in book['used']:book['used'].append(identity)
            book['events'].append(dict(event='entry',position_id=p['position_id'],at=now.isoformat(),reason=p['entry_reason']))
            reentries.pop(symbol,None);book['rollovers'].pop(symbol,None)
            r.update(status='Open',eligibility_reason='Unhedged ATM CE logged at the fresh ask')
        candidates.append(r)
    book['watchlist']=candidates
    return book
