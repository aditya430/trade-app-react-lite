from __future__ import annotations
from dataclasses import dataclass, asdict
from datetime import datetime, time, timedelta
from hashlib import sha256
import copy
from app.services.nifty_ema_option_model import IST, _stamp, _finite

VERSION='stock-option-intra-v1'
SCANNER='stockOptionIntraBuy'

@dataclass(frozen=True)
class Settings:
    oi_min_pct: float=5.0
    oi_high_confidence_pct: float=7.0
    opening_extension_pct: float=4.0
    volume_filter: bool=False
    volume_min_ratio: float=1.5
    max_positions: int=5
    target_r: float=2.0
    quote_age_seconds: int=90
    signal_age_seconds: int=90
    entry_drift_pct: float=.15
    cost_per_lot: float=150.0
    slippage_pct: float=.5


def fresh(q, now, c):
    from app.services.paper_execution import fresh as checked, observation
    observation(q,now)
    return checked(q,now,c.quote_age_seconds,report=True)


def choose_contract(contracts,side,spot,now):
    day=_stamp(now).date()
    usable=[c for c in contracts if c.get('option_type')==side and c.get('instrument_key') and int(c.get('lot_size') or 0)>0
            and str(c.get('expiry',''))[:7]==day.isoformat()[:7] and str(c['expiry'])>=day.isoformat()
            and (c['strike']>spot if side=='CE' else c['strike']<spot)]
    if not usable:return None
    expiry=max(c['expiry'] for c in usable) # Monthly, never silently select next month.
    return min((c for c in usable if c['expiry']==expiry),key=lambda c:abs(c['strike']-spot))


def volume_ratios(bars,bar):
    # Compare like-for-like cumulative volume at the same session time, not a
    # morning numerator against a full-day denominator.
    if 'volume_ratio_5d' in bar and 'volume_ratio_20d' in bar:
        return {key:bar[key] for key in ('volume_ratio_5d','volume_ratio_20d')}
    cutoff=_stamp(bar['time']).time();today=_stamp(bar['time']).date()
    days={}
    for b in bars:
        stamp=_stamp(b['time'])
        if stamp.date()<=today and stamp.time()<=cutoff:
            days.setdefault(stamp.date(),[]).append(b)
    expected=int((datetime.combine(today,cutoff)-datetime.combine(today,time(9,15))).total_seconds()/300)+1
    totals={d:sum(float(b.get('volume') or 0) for b in rows) for d,rows in days.items() if len(rows)==expected and all(b.get('volume',0)>0 for b in rows)}
    numerator=totals.get(today)
    history=sorted(d for d in days if d<today)
    result={}
    for n in (5,20):
        prior=history[-n:]
        avg=sum(totals.get(d,0) for d in prior)/n if len(prior)==n and all(d in totals for d in prior) else None
        result[f'volume_ratio_{n}d']=numerator/avg if numerator is not None and avg and avg>0 else None
    return result


def evaluate(symbol,snap,now,settings=Settings()):
    now=_stamp(now);day=now.date().isoformat()
    bars=[b for b in snap.get('bars',[]) if _stamp(b['time'])+timedelta(minutes=5)<=now]
    today=[b for b in bars if b['time'][:10]==day]
    row={'symbol':symbol,'status':'Pending','side':None,'reasons':[],'checks':{},'version':VERSION}
    def gate(name,passed,reason):
        row['checks'][name]={'passed':passed,'reason':reason}
        if passed is not True:row['reasons'].append(reason)
    first=next((b for b in today if _stamp(b['time']).time()==time(9,15)),None)
    if first is None:
        gate('opening_candle',None,snap.get('error') or 'Waiting for a complete 09:15–09:20 stock candle');return row
    row.update(first_high=first['high'],first_low=first['low'],opening_candle=copy.deepcopy(first))
    prev=snap.get('previous_daily') or {}
    gate('previous_session',bool(prev.get('high') and prev.get('low') and prev.get('close')),'Previous-session OHLC available' if prev.get('high') and prev.get('low') and prev.get('close') else 'Previous-session OHLC unavailable')
    oi,base=_finite(snap.get('oi_0920')),_finite(snap.get('previous_oi'))
    change=(oi/base-1)*100 if oi is not None and base is not None and oi>0 and base>0 else None
    oi_time=snap.get('oi_time')
    exact_oi=bool(oi_time and _stamp(oi_time).date()==now.date() and _stamp(oi_time).time()==time(9,20))
    same_contract=bool(snap.get('oi_contract') and snap['oi_contract']==snap.get('previous_oi_contract'))
    gate('oi_contract',same_contract,'OI observations use the same futures contract' if same_contract else 'Same-contract OI identity unavailable or mismatched')
    gate('oi',None if change is None or not exact_oi else change+1e-9>=settings.oi_min_pct,'09:20 same-contract futures OI must rise at least '+str(settings.oi_min_pct)+'% versus prior session close')
    fp,fp0=_finite(snap.get('future_0920_close')),_finite(snap.get('previous_future_close'))
    side='CE' if fp is not None and fp0 is not None and fp>fp0 else 'PE' if fp is not None and fp0 is not None and fp<fp0 else None
    row.update(previous_oi=base,oi_0920=oi,oi_contract=snap.get('oi_contract'),previous_future_close=fp0,future_0920_close=fp,previous_session=snap.get('previous_session'),previous_daily=copy.deepcopy(prev),side=side,oi_change_pct=change,oi_confidence='High' if change is not None and exact_oi and same_contract and change+1e-9>=settings.oi_high_confidence_pct else 'Standard' if change is not None and exact_oi and same_contract and change+1e-9>=settings.oi_min_pct else 'Unqualified',oi_time=oi_time)
    gate('buildup',side is not None,f'{side}: futures price changed directionally at 09:20' if side else 'Rising futures OI needs a directional futures price move at 09:20')
    bar=today[-1];end=_stamp(bar['time'])+timedelta(minutes=5)
    row['signal_time']=end.isoformat()
    move=(bar['close']/first['open']-1)*100
    row.update(opening_bias=side,current_move_from_open_pct=move,
        direction_reason=f"09:20 futures bias: {side or 'undetermined'}; latest completed stock move from the opening price: {move:+.2f}%. The bias alone is not a qualified entry.")
    gate('session',now.weekday()<5 and time(9,30)<=now.time()<time(14,45),'New entries run from 09:30 to 14:45 IST')
    gate('fresh_candle',0<=(now-end).total_seconds()<=settings.signal_age_seconds,'Latest completed 5-minute confirmation is stale')
    if not side or not prev.get('close'):return row
    direction=1 if side=='CE' else -1
    sector=snap.get('sector_context') or {};sector_change=_finite(sector.get('return_pct'));benchmark=_finite(sector.get('benchmark_return_pct'))
    sector_pass=fresh({'quoted_at':sector.get('as_of')},now,settings) and sector_change is not None and benchmark is not None and sector.get('count',0)>=3 and direction*sector_change>0 and direction*(sector_change-benchmark)>0
    gate('sector',sector_pass,'Sector needs at least 3 current constituents and directional outperformance versus Nifty 50')
    row.update(sector=sector.get('name'),sector_return_pct=sector_change)
    opening=[b for b in today if _stamp(b['time']).time()<time(9,30)]
    extended=max(direction*(b['high' if side=='CE' else 'low']/prev['close']-1)*100 for b in opening)>=settings.opening_extension_pct
    row['entry_mode']='VWAP pullback' if extended else 'Opening / previous-day breakout'
    levels=[first['high'],prev['high']] if side=='CE' else [first['low'],prev['low']]
    prior=today[-2] if len(today)>1 else None
    crossed=[level for level in levels if prior and direction*(bar['close']-level)>0 and direction*(prior['close']-level)<=0]
    cross=bool(crossed)
    vwap=_finite(bar.get('vwap'))
    if extended:
        cross=_stamp(bar['time']).time()>=time(9,30) and vwap is not None and bar['low']<=vwap<=bar['high'] and direction*(bar['close']-vwap)>0 and direction*(bar['close']-bar['open'])>0
    gate('trigger',cross,'Opening move extended: wait for a fresh directional VWAP pullback close' if extended else 'Waiting for a new completed close beyond first-candle high/low or PDH/PDL')
    row.update(volume_ratios(bars,bar))
    if settings.volume_filter:
        gate('volume',all(row[k] is not None and row[k]>=settings.volume_min_ratio for k in ('volume_ratio_5d','volume_ratio_20d')),'Same-time cumulative volume must beat both 5- and 20-session averages')
    else:row['checks']['volume']={'passed':None,'reason':'Optional volume filter disabled; ratios are displayed when data is complete'}
    row.update(confirmation_candle=copy.deepcopy(bar),crossed_boundaries=crossed if not extended else [],cash_signal_close=bar['close'],cash_stop=first['low'] if side=='CE' else first['high'],vwap=vwap,
               signal_key=f'{day}:{symbol}:{side}:{end.isoformat()}')
    if not row['reasons']:row['status']='Qualified'
    for name,check in row['checks'].items():
        if check['passed'] is True:
            check['reason']={'oi':f'09:20 OI +{change:.2f}% meets {settings.oi_min_pct:g}% minimum' if change is not None else 'OI unavailable',
                'session':'Within the 09:30–14:45 IST entry window','fresh_candle':'Completed confirmation candle is fresh',
                'sector':'Sector is moving in the trade direction and outperforming Nifty 50',
                'trigger':f'Fresh completed 5-minute {row["entry_mode"]} confirmed',
                'volume':'Same-time volume meets both historical averages'}.get(name,check['reason'])
    return row


def advance(state,snapshots,now,settings=Settings(),*,research=False):
    from app.services.paper_execution import price
    state=copy.deepcopy(state or {});state.pop('last_error',None);now=_stamp(now)
    for key in ('open_positions','closed_trades','events'):state.setdefault(key,[])
    consumed=set(state.get('consumed',[]));used=set(state.get('traded_days',[]));watch=[]
    for pos in list(state['open_positions']):
        snap=snapshots.get(pos['symbol'],{});q=(snap.get('option_quotes') or {}).get(pos['instrument_key'],{})
        from app.services.paper_execution import price
        bid=price(q,now,key=pos['instrument_key'],side='bid',quantity=0 if research else pos['quantity']);valid=bid is not None
        if valid:
            gross=(bid-pos['entry_price'])*pos['quantity'];pos.update(ltp=bid,last_price=bid,gross_pnl=gross,net_pnl=gross-pos['cost'],pnl_inr=gross-pos['cost'],change_pct=(bid/pos['entry_price']-1)*100)
        pos['quote_stale']=not valid
        reason=pos.get('pending_exit_reason')
        direction=1 if pos['side']=='CE' else -1
        for b in snap.get('minutes',[]):
            stamp=_stamp(b['time'])
            if not (_stamp(pos['entry_time'])<=stamp and stamp+timedelta(minutes=1)<=now):continue
            if pos.get('processed_minute') and stamp<=_stamp(pos['processed_minute']):continue
            stop=b['low']<=pos['cash_stop'] if direction==1 else b['high']>=pos['cash_stop']
            target=b['high']>=pos['cash_target'] if direction==1 else b['low']<=pos['cash_target']
            if stop or target:
                reason=reason or ('cash_stop' if stop else 'cash_target_2r') # conservative if ambiguous
                pos.setdefault('exit_trigger_time',(stamp+timedelta(minutes=1)).isoformat())
            pos['processed_minute']=stamp.isoformat()
        cash=snap.get('cash_quote') or {};spot=_finite(cash.get('ltp'))
        if spot is not None and fresh(cash,now,settings):
            if direction*(spot-pos['cash_stop'])<=0:reason=reason or 'cash_stop'
            elif direction*(spot-pos['cash_target'])>=0:reason=reason or 'cash_target_2r'
        if pos['entry_time'][:10]<now.date().isoformat() or now.time()>=time(15,15):reason=reason or 'session_flat'
        if reason:
            pos.setdefault('exit_trigger_time',now.isoformat())
            pos['pending_exit_reason']=reason
            if valid:
                pos.update(cash_exit=spot if spot is not None and fresh(cash,now,settings) else None,status='closed',exit_time=now.isoformat(),exit_at=now.isoformat(),exit_price=bid,exit_reason=reason,exit_quote=copy.deepcopy(q))
                state['open_positions'].remove(pos);state['closed_trades'].append(pos)
                state['events'].append({'id':pos['id']+':exit','trade_id':pos['id'],'type':'exit','time':now.isoformat()})
    for symbol,snap in sorted(snapshots.items(), key=lambda item: (-(float(item[1].get('oi_0920') or 0)/float(item[1].get('previous_oi') or 1)-1),item[0])):
        signal=evaluate(symbol,snap,now,settings);watch.append(signal)
        if signal['status']!='Qualified':continue
        key=signal['signal_key'];day_key=f'{now.date()}:{symbol}'
        if key in consumed or day_key in used:signal.update(status='Consumed',reasons=['This signal/day has already been used']);continue
        consumed.add(key)
        if len(state['open_positions'])>=settings.max_positions:signal.update(status='Capacity full',reasons=['Signal not queued: maximum positions already open']);continue
        cash=snap.get('cash_quote') or {};spot=_finite(cash.get('ltp'))
        if spot is None or not fresh(cash,now,settings):signal.update(status='Blocked',reasons=['Fresh cash execution reference unavailable']);continue
        if abs(spot/signal['cash_signal_close']-1)*100>settings.entry_drift_pct:signal.update(status='Blocked',reasons=['Price moved beyond allowed confirmation drift']);continue
        direction=1 if signal['side']=='CE' else -1;risk=direction*(spot-signal['cash_stop'])
        contract=choose_contract(snap.get('contracts',[]),signal['side'],spot,now)
        if risk<=0 or not contract:signal.update(status='Blocked',reasons=['Invalid cash stop or no current-month first-OTM contract/lot size']);continue
        q=(snap.get('option_quotes') or {}).get(contract['instrument_key'],{});ask=_finite(q.get('ask'));bid=_finite(q.get('bid'))
        ask=price(q,now,key=contract['instrument_key'],side='ask',quantity=0 if research else int(contract['lot_size']))
        if ask is None or bid is None or bid<=0:signal.update(status='Blocked',reasons=['Fresh non-crossed option bid/ask unavailable']);continue
        quantity=int(contract['lot_size']);identity=sha256((VERSION+key).encode()).hexdigest()[:24]
        pos={'id':identity,'symbol':symbol,'side':signal['side'],'entry_type':'LONG','status':'open','entry_time':now.isoformat(),'entry_at':now.isoformat(),
             'entry_quote':copy.deepcopy(q),'entry_price':ask,'ltp':bid,'last_price':bid,'instrument_key':contract['instrument_key'],'contract':contract.get('contract'),
             'strike':contract['strike'],'expiry':contract['expiry'],'lot_size':quantity,'quantity':quantity,'lots':1,
             'cash_entry':spot,'cash_stop':signal['cash_stop'],'cash_target':spot+direction*risk*settings.target_r,
             'stop_price':signal['cash_stop'],'target_price':spot+direction*risk*settings.target_r,
             'cost':settings.cost_per_lot,'gross_pnl':(bid-ask)*quantity,'net_pnl':(bid-ask)*quantity-settings.cost_per_lot,
             'pnl_inr':(bid-ask)*quantity-settings.cost_per_lot,'change_pct':(bid/ask-1)*100,'quote_stale':False,
             'signal_at_entry':signal,'parameters':asdict(settings),'version':VERSION,'execution_basis':q.get('basis','fresh option ask/bid')}
        state['open_positions'].append(pos);used.add(day_key);signal['status']='Paper opened'
        state['events'].append({'id':identity+':entry','trade_id':identity,'type':'entry','time':now.isoformat()})
    state.update(watchlist=watch,consumed=sorted(consumed)[-20000:],traded_days=sorted(used)[-10000:],updated_at=now.isoformat(),version=VERSION)
    return state
