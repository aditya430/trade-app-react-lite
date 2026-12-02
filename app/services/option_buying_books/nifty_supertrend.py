"""NIFTY spot confluence; long weekly options with observed paper fills only."""
import copy
import json
import math
from dataclasses import asdict
from datetime import timedelta
from statistics import pstdev

from .engine import IST,Settings,stamp,ident,cost,previous_session
from app.services.paper_execution import price,fresh,positive
from app.services.chart_timeframes import floor_pivots

VERSION='nifty-supertrend-5m-v1'
BOOK='nifty_supertrend'
SCANNER='niftySupertrend'
SPOT_KEY='NSE_INDEX|Nifty 50'


def rma(values,length):
    result=[None]*len(values)
    if len(values)<length:return result
    value=sum(values[:length])/length;result[length-1]=value
    for i in range(length,len(values)):
        value=(value*(length-1)+values[i])/length;result[i]=value
    return result


def indicators(rows,c):
    """Wilder ATR/RSI, TradingView Supertrend bands and population SD bands."""
    if not rows:return []
    closes=[b['close'] for b in rows]
    tr=[max(b['high']-b['low'],abs(b['high']-closes[i-1]),abs(b['low']-closes[i-1]))
        if i else b['high']-b['low'] for i,b in enumerate(rows)]
    atr=rma(tr,c.supertrend_length)
    gains=rma([max(closes[i]-closes[i-1],0) for i in range(1,len(rows))],c.rsi_period)
    losses=rma([max(closes[i-1]-closes[i],0) for i in range(1,len(rows))],c.rsi_period)
    output=[];upper=lower=last_line=None;trend=-1
    for i,b in enumerate(rows):
        line=None
        if atr[i] is not None:
            mid=(b['high']+b['low'])/2
            u,l=mid+c.supertrend_factor*atr[i],mid-c.supertrend_factor*atr[i]
            old_upper=upper
            upper=u if upper is None or u<upper or closes[i-1]>upper else upper
            lower=l if lower is None or l>lower or closes[i-1]<lower else lower
            if last_line is None:trend=-1
            elif last_line==old_upper:trend=1 if b['close']>upper else -1
            else:trend=-1 if b['close']<lower else 1
            line=lower if trend==1 else upper;last_line=line
        rsi=None
        if i and gains[i-1] is not None:
            rsi=100. if losses[i-1]==0 else 100.-100./(1.+gains[i-1]/losses[i-1])
        basis=top=bottom=None
        if i+1>=c.bb_length:
            values=closes[i+1-c.bb_length:i+1];basis=sum(values)/c.bb_length;sd=pstdev(values)
            top,bottom=basis+c.bb_deviation*sd,basis-c.bb_deviation*sd
        output.append({**b,'supertrend':line,'supertrend_direction':trend if line is not None else None,
                       'atr':atr[i],'rsi':rsi,'bb_basis':basis,'bb_upper':top,'bb_lower':bottom})
    return output


def completed(rows,now):
    found={}
    for row in rows or []:
        try:
            at=stamp(row['time']);values=[float(row[k]) for k in ('open','high','low','close')]
            minute=at.hour*60+at.minute
            if (at.second or at.microsecond or at.weekday()>=5 or not 555<=minute<930 or (minute-555)%5
                or at+timedelta(minutes=5)>now or not all(math.isfinite(v) and v>0 for v in values)):continue
            o,h,l,cl=values
            if not l<=min(o,cl)<=max(o,cl)<=h:continue
            found[at]={**row,'time':at.isoformat(),'open':o,'high':h,'low':l,'close':cl}
        except (KeyError,TypeError,ValueError,OverflowError):continue
    return [found[t] for t in sorted(found)]


def contiguous(rows,holidays):
    for a,b in zip(rows,rows[1:]):
        before,after=stamp(a['time']),stamp(b['time'])
        if before.date()==after.date():
            if after-before!=timedelta(minutes=5):return False
        elif (previous_session(after.date(),holidays)!=before.date()
              or (before.hour,before.minute)!=(15,25) or (after.hour,after.minute)!=(9,15)):return False
    return True


def evaluate(symbol,snap,now,c,holidays=()):
    now=stamp(now)
    row=dict(symbol=symbol,book=BOOK,scanner_id=SCANNER,status='Pending',checks={},reasons=[],
             evaluated_at=now.isoformat(),version=VERSION,setup='Supertrend + RSI + R1/S1 + Bollinger')
    def gate(name,ok,reason):
        row['checks'][name]={'passed':bool(ok),'reason':reason}
        if not ok:row['reasons'].append(reason)
    bars=completed(snap.get('bars',[]),now)
    gate('instrument',symbol=='NIFTY' and snap.get('cash_key')==SPOT_KEY,'Signals require NIFTY spot; futures and option candles cannot substitute')
    gate('history',len(bars)>=c.warmup_bars,snap.get('error') or f'{c.warmup_bars} completed five-minute bars required for indicator warmup')
    gate('continuous_history',contiguous(bars[-c.warmup_bars:],holidays),'Warmup must contain consecutive exchange five-minute candles; gaps are not filled')
    if not bars or len(bars)<c.warmup_bars:return row
    latest=indicators(bars,c)[-1];end=stamp(latest['time'])+timedelta(minutes=5)
    age=(now-end).total_seconds()
    expected=now.replace(hour=9,minute=15,second=0,microsecond=0)+timedelta(minutes=((now.hour*60+now.minute-555)//5)*5)
    gate('completed_signal',end.date()==now.date() and end==expected and 0<=age<=c.signal_age_seconds,
         'Only the latest completed five-minute candle may signal; forming and late candles are excluded')
    prior=snap.get('previous_daily') or {};previous=previous_session(now.date(),holidays).isoformat();pivots={}
    valid_day=str(prior.get('date') or prior.get('time') or '')[:10]==previous
    try:
        h,l,cl=[float(prior[k]) for k in ('high','low','close')]
        if not all(math.isfinite(v) and v>0 for v in (h,l,cl)) or not l<=cl<=h:raise ValueError('Invalid prior OHLC')
        pivots=floor_pivots(dict(high=h,low=l,close=cl))
    except (KeyError,TypeError,ValueError):valid_day=False
    gate('prior_session_pivots',valid_day,f'Standard daily pivots require the completed NIFTY spot session {previous}')
    side='CE' if latest['supertrend_direction']==1 else 'PE' if latest['supertrend_direction']==-1 else None
    up=side=='CE';close=latest['close'];st=latest['supertrend'];rsi=latest['rsi']
    gate('supertrend',side is not None and st is not None and (close>st if up else close<st),
         f'Completed close must be {"above green" if up else "below red"} Supertrend({c.supertrend_length}, {c.supertrend_factor:g})')
    gate('rsi',rsi is not None and (rsi>c.rsi_ce_min if up else rsi<c.rsi_pe_max),
         f'RSI({c.rsi_period}) must be strictly {"above "+str(c.rsi_ce_min) if up else "below "+str(c.rsi_pe_max)}')
    gate('pivot_close',valid_day and (close>pivots.get('R1',math.inf) if up else close<pivots.get('S1',-math.inf)),
         f'Completed candle must close {"above previous-session R1" if up else "below previous-session S1"}')
    band=latest['bb_upper'] if up else latest['bb_lower']
    gate('bollinger_close',band is not None and (close>band if up else close<band),
         f'Completed close must be outside the {"upper" if up else "lower"} Bollinger({c.bb_length}, {c.bb_deviation:g} SD) band')
    gate('direction',c.long_enabled if up else c.short_enabled if side else False,'CE buying enabled' if up else 'PE buying enabled')
    row.update(side=side,signal_time=latest['time'],signal_completed_at=end.isoformat(),cash_signal_close=close,
        cash_stop=st,cash_target=None,supertrend=st,rsi=rsi,bb_upper=latest['bb_upper'],bb_lower=latest['bb_lower'],
        pivots=pivots,previous_daily=copy.deepcopy(prior),premium_reference=close*c.premium_pct_of_spot/100)
    if all(v['passed'] for v in row['checks'].values()):
        parameters=asdict(c)
        row.update(status='Qualified',parameters=parameters,settings_version=ident(json.dumps(parameters,sort_keys=True)),
                   setup_id=ident(VERSION,symbol,latest['time'],side),source_candles=copy.deepcopy(bars))
    return row


def select_contract(contracts,quotes,side,spot,now,c):
    """Nearest listed expiry after today; closest observed ask, before depth gating."""
    valid=[]
    for contract in contracts or []:
        try:
            expiry=stamp(contract['expiry']).date()
            if (contract['option_type']!=side or expiry<=now.date() or not contract.get('instrument_key')
                or positive(contract.get('strike')) is None or positive(contract.get('tick_size')) is None
                or positive(contract.get('lot_size')) is None or int(contract['lot_size'])!=float(contract['lot_size'])):continue
            valid.append(contract)
        except (KeyError,ValueError,TypeError):continue
    if not valid:return None
    expiry=min(r['expiry'] for r in valid)
    priced=[r for r in valid if r['expiry']==expiry and positive(quotes.get(r['instrument_key'],{}).get('ask')) is not None]
    target=spot*c.premium_pct_of_spot/100
    return min(priced,key=lambda r:(abs(float(quotes[r['instrument_key']]['ask'])-target),float(r['strike']),r['instrument_key']),default=None)


def chart_studies(rows,daily,c,holidays=()):
    by_day={str(b['time'])[:10]:b for b in daily}
    result=indicators(rows,c)
    for bar in result:
        day=previous_session(stamp(bar['time']).date(),holidays).isoformat()
        previous=by_day.get(day);levels=floor_pivots(previous) if previous else {}
        bar.update(R1=levels.get('R1'),S1=levels.get('S1'),pivot_session=day)
    return {'rows':result,'parameters':asdict(c),'source':'NIFTY spot display candles; trading signals stay on completed 5m'}


def mark(p,q,now,c,*,initial=False):
    # The accepted entry snapshot can value the new position immediately.
    # Subsequent exits still require an observation at/after the actual entry.
    after=q.get('quoted_at') if initial else p['entry_at']
    bid=price(q,now,key=p['instrument_key'],side='bid',quantity=p['quantity'],max_age=c.quote_max_age_seconds,after=after)
    p['price_stale']=p['quote_stale']=bid is None
    if bid is not None:
        gross=(bid-p['entry_price'])*p['quantity'];fees=cost(p['entry_price'],bid,p['quantity'],p['lots'],c)
        p.update(ltp=q.get('ltp') or bid,last_price=q.get('ltp') or bid,executable_bid=bid,quote_at=q['quoted_at'],
            gross_pnl=gross,cost=fees,net_pnl=gross-fees,pnl_inr=gross-fees,
            trade_return_pct=(bid/p['entry_price']-1)*100,return_pct=(gross-fees)/(p['entry_price']*p['quantity'])*100,
            daily_change_pct=q.get('daily_change_pct'))
    return bid


def advance(state,snapshots,now,c,*,trading_day=True,holidays=()):
    now=stamp(now);state=copy.deepcopy(state or {})
    for name,value in [('setups',{}),('evaluations',{}),('open_positions',[]),('closed_trades',[]),('events',[])]:state.setdefault(name,value)
    clock=now.hour*60+now.minute
    if not 555<=clock<930 or now.weekday()>=5 or now.date().isoformat() in holidays:return state
    for setup in state['setups'].values():
        if setup.get('status') in ('Qualified','Armed') and (now-stamp(setup['signal_completed_at'])).total_seconds()>setup['parameters']['signal_age_seconds']:
            setup.update(status='Expired',consumed_at=now.isoformat(),reasons=['Completed-candle entry deadline elapsed; no delayed fill'])
    for p in list(state['open_positions']):
        pc=Settings(**p['parameters']);snap=snapshots.get('NIFTY',{});q=snap.get('option_quotes',{}).get(p['instrument_key'],{})
        if p['expiry'][:10]<now.date().isoformat():
            p.update(pending_exit_reason='expired_contract_reconciliation_required',reconciliation_required=True,price_stale=True,quote_stale=True);continue
        bid=mark(p,q,now,pc);cash=snap.get('cash_quote',{});spot=cash.get('ltp') if fresh(cash,now,pc.quote_max_age_seconds,key=SPOT_KEY) else None
        direction=1 if p['side']=='CE' else -1;reason=p.get('pending_exit_reason')
        def request_exit(value,basis,**evidence):
            if reason:return reason
            p['exit_signal']={'reason':value,'basis':basis,'observed_at':now.isoformat(),'stop':p['cash_stop'],**evidence}
            return value
        if c.kill_switch:reason=request_exit('admin_kill_switch','admin_switch')
        if p['entry_at'][:10]<now.date().isoformat() or clock>=pc.flat_minute:
            reason=request_exit('intraday_square_off','session_clock')
        # Observe the stored stop before incorporating a newly completed bar.
        if spot is not None and (spot-p['cash_stop'])*direction<=0:
            reason=request_exit('supertrend_stop','current_spot_quote',quote=copy.deepcopy(cash))
        completed_bars=completed(snap.get('bars',[]),now)
        valid=len(completed_bars)>=pc.warmup_bars and contiguous(completed_bars[-pc.warmup_bars:],holidays)
        bars=indicators(completed_bars,pc) if valid else []
        p['signal_history_available']=valid
        for b in bars:
            if b['time']<=p.get('processed_bar',p['signal_at_entry']['signal_time']):continue
            if stamp(b['time'])+timedelta(minutes=5)<=stamp(p['entry_at']):continue
            # A completed post-entry candle can prove a missed stop touch.
            # Its intrabar touch time and option fill are never reconstructed.
            crossed=(b['low']<=p['cash_stop'] if direction==1 else b['high']>=p['cash_stop'])
            if stamp(b['time'])>=stamp(p['entry_at']) and crossed:
                reason=request_exit('supertrend_stop','completed_post_entry_candle',candle=copy.deepcopy(b),
                    trigger_time_basis='Intrabar touch time unavailable; exit uses the current observed bid')
            elif b['supertrend_direction'] is not None and b['supertrend_direction']!=direction:
                reason=request_exit('supertrend_red' if direction==1 else 'supertrend_green','completed_supertrend_flip',candle=copy.deepcopy(b))
            elif b['supertrend'] is not None and not reason:
                old=p['cash_stop'];p['cash_stop']=max(old,b['supertrend']) if direction==1 else min(old,b['supertrend'])
            p['processed_bar']=b['time']
        if spot is not None:
            p['underlying_ltp']=spot
            if (spot-p['cash_stop'])*direction<=0:
                reason=request_exit('supertrend_stop','current_spot_quote',quote=copy.deepcopy(cash))
        if reason:
            p['pending_exit_reason']=reason;p.setdefault('exit_requested_at',now.isoformat())
            if bid is not None:
                p.update(status='closed',exit_at=now.isoformat(),exit_time=now.isoformat(),exit_price=bid,
                    exit_quote=copy.deepcopy(q),exit_reason=reason,pending_exit_reason=None,underlying_exit=spot)
                state['open_positions'].remove(p);state['closed_trades'].append(p)
                state['events'].append(dict(id=ident(p['trade_id'],'closed'),trade_id=p['trade_id'],type='closed',time=now.isoformat()))
    snap=snapshots.get('NIFTY',{'cash_key':SPOT_KEY});row=evaluate('NIFTY',snap,now,c,holidays)
    state['evaluations']={'NIFTY':row}
    if row['status']=='Qualified' and trading_day and c.enabled and not c.kill_switch and c.entry_start_minute<=clock<c.entry_end_minute:
        existing=state['setups'].get(row['setup_id'])
        if existing:row=existing;state['evaluations']['NIFTY']=row
        else:state['setups'][row['setup_id']]=row
        if not row.get('consumed_at'):
            pc=Settings(**row['parameters'])
            def reject(name,reason):
                row.update(status='Rejected',consumed_at=now.isoformat(),reasons=[reason]);row['checks'][name]={'passed':False,'reason':reason}
            def wait(name,reason):
                row.update(status='Armed',reasons=[reason]);row['checks'][name]={'passed':False,'reason':reason}
            if state['open_positions']:reject('capacity','One open NIFTY position; this completed-candle signal is consumed')
            elif sum(p['entry_at'][:10]==now.date().isoformat() for p in state['closed_trades'])>=c.max_entries_per_day:
                reject('daily_limit','Configured daily entry limit reached; signal consumed')
            else:
                cash=snap.get('cash_quote',{});spot=positive(cash.get('ltp'))
                if not fresh(cash,now,pc.quote_max_age_seconds,key=SPOT_KEY) or spot is None:wait('cash_quote','Fresh exact NIFTY spot observation required before the signal deadline')
                elif (spot-row['cash_stop'])*(1 if row['side']=='CE' else -1)<=0:reject('stop','Current NIFTY price has already breached the signal Supertrend stop')
                else:
                    contract=select_contract(snap.get('contracts',[]),snap.get('option_quotes',{}),row['side'],spot,now,pc)
                    if not contract:wait('contract','Nearest listed expiry after today and a quoted CE/PE premium are required before the signal deadline')
                    else:
                        row['selected_contract']=copy.deepcopy(contract);key=contract['instrument_key'];q=snap.get('option_quotes',{}).get(key,{})
                        qty=int(contract['lot_size'])*pc.lots
                        ask=price(q,now,key=key,side='ask',quantity=qty,max_age=pc.quote_max_age_seconds,spread_pct=pc.spread_max_pct,after=row['signal_completed_at'])
                        funding=c.initial_capital+sum(p['net_pnl'] for p in state['closed_trades'])
                        if ask is None:wait('option_quote','Selected premium requires a fresh uncrossed ask, permitted spread and full-lot depth before the deadline; no farther contract is substituted')
                        elif ask*qty+cost(ask,ask,qty,pc.lots,pc)>funding:reject('funding','Funded capital cannot cover the option premium and estimated costs')
                        else:
                            identity=ident(row['setup_id'],key)
                            row.update(status='Entered',consumed_at=now.isoformat(),selected_premium=ask,
                                premium_reference=spot*pc.premium_pct_of_spot/100,
                                reasons=['All completed-candle gates passed; current exact option ask recorded'])
                            for name,reason in [('cash_quote','Current exact NIFTY spot quote verified'),
                                ('contract','Nearest listed non-expiry-day weekly contract selected by observed ask distance'),
                                ('option_quote','Fresh ask after signal completion, spread and whole-lot depth verified'),
                                ('funding','Premium and estimated costs fit the independent funded capital'),
                                ('execution','Exact contract, current quotes, capacity and funding passed')]:
                                row['checks'][name]={'passed':True,'reason':reason}
                            p=dict(id=identity,trade_id=identity,setup_id=row['setup_id'],scanner_id=SCANNER,book=BOOK,symbol='NIFTY',side=row['side'],
                                entry_type='LONG',status='open',entry_at=now.isoformat(),entry_time=now.isoformat(),entry_price=ask,
                                instrument_key=key,contract=contract['contract'],strike=contract['strike'],expiry=contract['expiry'],
                                lot_size=contract['lot_size'],lots=pc.lots,quantity=qty,cash_entry=spot,cash_key=SPOT_KEY,cash_stop=row['cash_stop'],
                                initial_cash_stop=row['cash_stop'],cash_target=None,premium_stop=None,stop_price=None,
                                premium_reference=spot*pc.premium_pct_of_spot/100,premium_distance=ask-spot*pc.premium_pct_of_spot/100,
                                parameters=copy.deepcopy(row['parameters']),settings_version=row['settings_version'],version=VERSION,
                                signal_at_entry=copy.deepcopy(row),entry_quote=copy.deepcopy(q),processed_bar=row['signal_time'],
                                execution_basis='observed option ask/bid',contract_selection='nearest listed weekly expiry after today; closest observed ask to configured NIFTY spot percentage')
                            mark(p,q,now,pc,initial=True);state['open_positions'].append(p)
                            state['events'].append(dict(id=ident(identity,'opened'),trade_id=identity,type='opened',time=now.isoformat()))
    state.update(updated_at=now.isoformat(),version=VERSION,book=BOOK,
        equity=c.initial_capital+sum(p['net_pnl'] for p in state['closed_trades'])+sum(p.get('net_pnl',0) for p in state['open_positions']))
    return state
