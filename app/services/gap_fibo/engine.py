"""Deterministic decision/lifecycle engine. No database, broker orders or network."""
from __future__ import annotations
import copy, math, json
from dataclasses import dataclass, asdict
from datetime import datetime, time, timedelta
from hashlib import sha256
from app.services.nifty_ema_option_model import IST, _stamp, _finite
from app.services.chart_timeframes import fibonacci_pivots
from app.services.stock_option_intra.engine import choose_contract

SCANNER='gapFiboOptions'
VERSION='gap-fibo-v1'

@dataclass(frozen=True)
class Settings:
    enabled: bool=True
    kill_switch: bool=False
    initial_capital: float=500000
    risk_pct: float=.5
    daily_loss_pct: float=1.5
    max_positions: int=3
    max_entries_per_symbol: int=1
    gap_min_pct: float=.5
    gap_max_pct: float=3
    option_gap_min_pct: float=5
    spread_max_pct: float=2
    quote_age_seconds: int=15
    arm_seconds: int=300
    entry_drift_pct: float=.5
    atr_period: int=14
    atr_buffer: float=.1
    min_rr: float=1.5
    volume_reference_ratio: float=1.5
    cost_per_lot: float=150
    entry_start_minute: int=570
    entry_end_minute: int=870
    square_off_minute: int=915

def ident(*parts):return sha256('|'.join(map(str,parts)).encode()).hexdigest()
def minute(now):return now.hour*60+now.minute
def fresh(q,now,c):
    from app.services.paper_execution import fresh as checked, observation
    observation(q, now)
    return checked(q,now,c.quote_age_seconds,report=True)

def completed(rows,now):return [b for b in rows if _stamp(b['time'])+timedelta(minutes=5)<=now]
def valid_daily(d,expected):
    return bool(d and d.get('date')==expected and all((_finite(d.get(k)) or 0)>0 for k in ('open','high','low','close')) and d['high']>d['low'] and d['low']<=d['close']<=d['high'])
def atr(rows,n,previous_session=None):
    if len(rows)<n+1:return None
    for left,right in zip(rows[-n-1:-1],rows[-n:]):
        a,b=_stamp(left['time']),_stamp(right['time'])
        if a.date()==b.date():
            if b-a!=timedelta(minutes=5):return None
        elif not (a.time()==time(15,25) and b.time()==time(9,15)):return None
        elif previous_session and b.date()==_stamp(rows[-1]['time']).date() and a.date().isoformat()!=previous_session:return None
    ranges=[max(b['high']-b['low'],abs(b['high']-rows[i-1]['close']),abs(b['low']-rows[i-1]['close'])) for i,b in enumerate(rows) if i]
    value=sum(ranges[:n])/n
    for r in ranges[n:]:value=(value*(n-1)+r)/n
    return value
def book(q,now,c):
    bid,ask=_finite(q.get('bid')),_finite(q.get('ask'))
    if not fresh(q,now,c) or bid is None or ask is None or not 0<bid<=ask:return None
    spread=(ask-bid)/((ask+bid)/2)*100
    return {'bid':bid,'ask':ask,'spread_pct':spread,'bid_qty':max(0,int(q.get('bid_qty') or 0)),'ask_qty':max(0,int(q.get('ask_qty') or 0))}
def exit_book(q,now,c):
    bid=_finite(q.get('bid'))
    if not fresh(q,now,c) or bid is None or bid<=0:return None
    return {'bid':bid,'bid_qty':max(0,int(q.get('bid_qty') or 0))}

def alignment(s,side,now):
    bars=completed(s.get('underlying_bars',[]),now);today=[b for b in bars if _stamp(b['time']).date()==now.date()]
    d=s.get('underlying_daily') or {};prev=s.get('previous_session')
    if not valid_daily(d,prev) or not today:return None,None
    p=fibonacci_pivots(d);direction=1 if side=='CE' else -1
    boundary=p['R1' if side=='CE' else 'S1']
    b=today[-1]
    recent=0<=(now-(_stamp(b['time'])+timedelta(minutes=5))).total_seconds()<=300
    if not recent:return None,None
    fib=direction*(b['close']-boundary)>0
    source=s.get('futures_bars',[]) if s.get('kind')=='index' else bars
    vw=[r for r in completed(source,now) if _stamp(r['time']).date()==now.date()]
    v=vw[-1] if vw else {};vwap=_finite(v.get('vwap'))
    vwap_ok=None if vwap is None or _stamp(v['time'])!=_stamp(b['time']) else direction*(v['close']-vwap)>0
    return fib,vwap_ok

def evaluate(symbol,s,now,c=Settings(),*,variant='combined_vwap',retest=False):
    now=_stamp(now);day=now.date().isoformat();checks={};reasons=[]
    row={'symbol':symbol,'kind':s.get('kind','stock'),'status':'Watch','checks':checks,'reasons':reasons,'version':VERSION,'settings':asdict(c),'config_fingerprint':ident(json.dumps(asdict(c),sort_keys=True)),'data_version':s.get('data_version','gap-fibo-data-v1')}
    if s.get('error'):
        reason=s['error'].get('reason','Market data unavailable') if isinstance(s['error'],dict) else str(s['error'])
        checks['source_data']={'passed':False,'reason':reason,'required':True,'points':0}
        return {**row,'status':'Data unavailable','score':0,'reasons':[reason]}
    def gate(key,passed,reason,points=0,hard=True):
        passed_text={
            'previous_underlying':'Exact previous-session underlying OHLC verified',
            'underlying_open':'Completed 09:15–09:20 underlying opening candle verified',
            'underlying_gap':'Underlying directional gap is within the configured range',
            'underlying_direction':'Underlying opening direction establishes the CE/PE context',
            'underlying_quote':'Fresh underlying quote verified',
            'contract':'First strictly OTM current monthly contract, tick and lot quantity verified',
            'option_identity':'History matches the exact selected option contract',
            'previous_option':'Exact option previous-session OHLC verified',
            'option_open':'Exact option 09:15–09:20 opening candle verified',
            'option_gap':'Option premium opening gap meets the minimum',
            'underlying_fibonacci':'Underlying completed close confirms the directional R1/S1 boundary',
            'vwap':'Directional VWAP confirmation passed; indices use their own futures VWAP',
            'option_fibonacci':'Option completed close is above its own R1',
            'confirmation_fresh':'Completed confirmation is inside the armed lifetime',
            'atr':'Completed option ATR history is available',
            'liquidity':'Fresh valid bid/ask, configured spread and whole-lot displayed depth verified',
            'reward_risk':'Option R2 offers at least the configured reward/risk',
            'volume_reference':'Same-time option volume reference passed (ranking only)',
            'oi_reference':'Exact-contract OI is above its previous-session reference (ranking only)',
            'retest':'Recent R1 retest closed bullish inside the three-bar window'}
        checks[key]={'passed':passed,'reason':passed_text.get(key,reason) if passed is True else reason,'required':hard,'points':points if passed is True else 0}
        if hard and passed is not True:reasons.append(reason)
    ub=completed(s.get('underlying_bars',[]),now);today=[b for b in ub if b['time'][:10]==day]
    daily=s.get('underlying_daily') or {};prev=s.get('previous_session')
    gate('previous_underlying',valid_daily(daily,prev),'Exact previous-session underlying OHLC required')
    opening=next((b for b in today if _stamp(b['time']).time()==time(9,15)),None)
    gate('underlying_open',opening is not None,'Complete regular-session 09:15–09:20 underlying candle required')
    if reasons:return {**row,'status':'Data unavailable','score':0}
    gap=(opening['open']/daily['close']-1)*100
    side='CE' if gap>0 else 'PE';row.update(side=side,underlying_gap_pct=gap)
    gate('underlying_direction',gap!=0,'Flat underlying open has no directional CE/PE context')
    use_underlying=variant!='option_only';use_option=variant!='underlying_only';use_vwap=variant=='combined_vwap'
    gate('underlying_gap',c.gap_min_pct<=abs(gap)<=c.gap_max_pct,'Underlying directional gap outside configured range',15,hard=use_underlying)
    uq=s.get('underlying_quote') or {};spot=_finite(uq.get('ltp'))
    gate('underlying_quote',fresh(uq,now,c) and spot is not None and spot>0,'Fresh underlying quote required')
    if variant=='option_only' and s.get('research_side'):side=s['research_side'];row['side']=side
    contract=s.get('selected_contract') or (choose_contract(s.get('contracts',[]),side,spot,now) if spot else None)
    if variant=='option_only' and s.get('research_side'):side=s['research_side'];row['side']=side
    gate('contract',bool(contract and contract.get('option_type')==side and (_finite(contract.get('lot_size')) or 0)>0 and (_finite(contract.get('tick_size')) or 0)>0 and (_finite(contract.get('strike')) or 0)>0 and contract.get('monthly') is True and str(contract.get('expiry',''))[:7]==day[:7] and contract['expiry']>=day),'First OTM monthly contract, tick size and lot quantity required')
    if checks['contract']['passed'] is not True:return {**row,'status':'Data unavailable','score':sum(v['points'] for v in checks.values())}
    row.update(contract=contract.get('contract'),instrument_key=contract['instrument_key'],expiry=contract['expiry'],strike=contract['strike'],lot_size=int(contract['lot_size']),tick_size=contract.get('tick_size'))
    option=(s.get('options') or {}).get(contract['instrument_key'],{});od=option.get('daily') or {};ob=completed(option.get('bars',[]),now)
    gate('option_identity',option.get('instrument_key')==contract['instrument_key'],'Option history must belong to the selected exact contract')
    gate('previous_option',valid_daily(od,prev),'Exact contract previous-session option OHLC required')
    otoday=[b for b in ob if b['time'][:10]==day];op=next((b for b in otoday if _stamp(b['time']).time()==time(9,15)),None)
    gate('option_open',op is not None,'Complete 09:15–09:20 option candle required; later opening trades are not substituted')
    if not op or not valid_daily(od,prev) or not otoday:return {**row,'status':'Data unavailable','score':sum(v['points'] for v in checks.values())}
    ogap=(op['open']/od['close']-1)*100;up=fibonacci_pivots(daily);fp=fibonacci_pivots(od);bar=otoday[-1];end=_stamp(bar['time'])+timedelta(minutes=5)
    futures_completed=completed(s.get('futures_bars',[]),now)
    row['source_candles']={'underlying_open':copy.deepcopy(opening),'option_open':copy.deepcopy(op),'underlying_confirmation':copy.deepcopy(today[-1]),'option_confirmation':copy.deepcopy(bar),'futures_confirmation':copy.deepcopy(futures_completed[-1]) if futures_completed and s.get('kind')=='index' else None}
    for field,value in (('underlying_open_minute',s.get('underlying_open_minute')),('option_open_minute',option.get('opening_minute'))):
        if value is not None:row['source_candles'][field]=copy.deepcopy(value)
    row.update(futures_contract=s.get('futures_contract'),option_gap_pct=ogap,underlying_pivots=up,option_pivots=fp,confirmation_candle=copy.deepcopy(bar),signal_time=end.isoformat(),source_daily={'underlying':daily,'option':od})
    gate('option_gap',ogap>=c.option_gap_min_pct,'Option premium opening gap below minimum',hard=use_option)
    fib,vw=alignment(s,side,now)
    gate('underlying_fibonacci',fib,'Underlying completed close has not confirmed R1/S1 direction (advisory)',0,hard=False)
    gate('vwap',vw,'Underlying VWAP alignment unavailable or not confirmed; indices use their own futures VWAP',15,hard=use_vwap)
    gate('option_fibonacci',bar['close']>fp['R1'],'Option completed close must exceed its own R1',20,hard=use_option)
    gate('confirmation_fresh',0<=(now-end).total_seconds()<c.arm_seconds,'Completed confirmation candle is stale')
    range_atr=atr(ob,int(c.atr_period),prev);gate('atr',range_atr is not None and range_atr>0,'Completed option ATR history unavailable')
    tick=_finite(contract.get('tick_size')) or .05
    stop=math.floor((bar['low']-c.atr_buffer*range_atr)/tick+1e-9)*tick if range_atr else None
    quote=option.get('quote') or {};b=book(quote,now,c)
    gate('liquidity',bool(b and b['spread_pct']<=c.spread_max_pct and min(b['bid_qty'],b['ask_qty'])>=int(contract['lot_size'])),f'Fresh non-crossed option quote, <= {c.spread_max_pct:g}% spread, <= {c.quote_age_seconds}s age and whole-lot bid/ask depth required')
    ask=b['ask'] if b else None
    rr=(fp['R2']-ask)/(ask-stop) if ask and stop and 0<stop<ask else None
    gate('reward_risk',rr is not None and rr>=c.min_rr,'Option R2 offers insufficient reward/risk or stop is invalid',15 if checks['liquidity']['passed'] else 0)
    # Activity is advisory; it never becomes a hidden data gate.
    ratio=_finite(bar.get('volume_ratio_20d'));oi,poi=_finite(quote.get('oi')),_finite(option.get('previous_oi'))
    gate('volume_reference',None if ratio is None else ratio>=c.volume_reference_ratio,'Cumulative same-time option volume versus 20 prior sessions (advisory)',10,False)
    gate('oi_reference',None if oi is None or poi is None else oi>poi,'Exact-contract OI change reference (advisory)',5,False)
    if retest:
        crosses=[i for i,b in enumerate(otoday[:-1]) if b['close']>fp['R1'] and (i==0 or otoday[i-1]['close']<=fp['R1'])]
        start=crosses[-1] if crosses else None
        initial_time=_stamp(otoday[start]['time'])+timedelta(minutes=5) if start is not None else None
        initial_fib,initial_vwap=alignment(s,side,initial_time) if initial_time else (None,None)
        touch=range_atr is not None and abs(bar['low']-fp['R1'])<=.1*range_atr and bar['close']>fp['R1'] and bar['close']>bar['open']
        gate('retest',bool(start is not None and 1<=len(otoday)-1-start<=3 and touch and initial_fib is True and initial_vwap is True),'Research retest needs a confirmed R1 breakout within three subsequent bars, 0.1 ATR touch and renewed bullish close')
    score=sum(v['points'] for v in checks.values())
    row.update(score=score,score_label='Strong' if score>=80 else 'Watchlist' if score>=65 else 'Reject',trigger=bar['high'],stop_price=round(stop,6) if stop else None,target_1=fp['R2'],target_2=fp['R3'],atr=range_atr,rr=rr,spread_pct=b['spread_pct'] if b else None,volume_ratio_20d=ratio,oi_change=oi-poi if oi is not None and poi is not None else None)
    row['signal_key']=ident(VERSION,day,symbol,contract['instrument_key'],end.isoformat(),asdict(c),variant,retest)
    row['score_components']={'underlying_gap':checks['underlying_gap']['points'],'underlying_fibonacci':checks['underlying_fibonacci']['points'],'option_fibonacci':checks['option_fibonacci']['points'],'vwap_trend':checks['vwap']['points'],'volume_oi':checks['volume_reference']['points']+checks['oi_reference']['points'],'liquidity_reward_risk':checks['reward_risk']['points']}
    hard_reject=any(checks[k]['passed'] is not True and checks[k]['required'] for k in ('underlying_direction','underlying_gap','option_gap','option_identity','confirmation_fresh','atr','liquidity','reward_risk'))
    row['status']='Armed' if not reasons else 'Data unavailable' if any(v['passed'] is None and v['required'] for v in checks.values()) else 'Rejected' if hard_reject or score<65 else 'Watch'
    return row

def mark(pos,bid):
    pos['ltp']=bid;pos['change_pct']=(bid/pos['entry_price']-1)*100
    pos['unrealized_pnl']=(bid-pos['entry_price'])*pos['remaining_lots']*pos['lot_size']-pos['remaining_lots']*pos['settings']['cost_per_lot']
    pos['net_pnl']=pos['realized_pnl']+pos['unrealized_pnl'];pos['pnl_inr']=pos['net_pnl']
    pos['gross_pnl']=sum(f.get('gross_pnl',0) for f in pos['fills'])+(bid-pos['entry_price'])*pos['remaining_lots']*pos['lot_size']
    pos['premium_return_pct']=pos['gross_pnl']/(pos['entry_price']*pos['quantity'])*100
    pos['return_pct']=pos['net_pnl']/(pos['entry_price']*pos['quantity'])*100

def close_lots(state,pos,lots,price,reason,now,quote):
    lots=min(lots,pos['remaining_lots'])
    if lots<=0:return
    cost=lots*pos['settings']['cost_per_lot'];gross=(price-pos['entry_price'])*lots*pos['lot_size']
    fill={'id':ident(pos['id'],len(pos['fills']),reason),'trade_id':pos['id'],'kind':'exit','execution_evidence':'candle_approximation' if quote.get('assumed_depth') else 'paper_quote_depth','time':now.isoformat(),'price':price,'lots':lots,'quantity':lots*pos['lot_size'],'reason':reason,'gross_pnl':gross,'cost':cost,'net_pnl':gross-cost,'underlying_price':quote.get('underlying_price'),'quote':copy.deepcopy(quote)}
    pos['fills'].append(fill);pos['remaining_lots']-=lots;pos['realized_pnl']+=gross-cost
    if reason=='target_r2':
        pos['t1_filled_lots']=pos.get('t1_filled_lots',0)+lots
        if pos['t1_filled_lots']>=pos['t1_lots']:pos['stop_price']=pos['entry_price'];pos['t1_complete']=True
    final=pos['remaining_lots']==0
    state['events'].append({'id':fill['id'],'trade_id':pos['id'],'type':'closed' if final else 'partial_closed','time':now.isoformat(),'fill':fill})
    if final:
        pos.update(status='closed',exit_at=now.isoformat(),exit_time=now.isoformat(),exit_price=sum(f['price']*f['lots'] for f in pos['fills'] if f['kind']=='exit')/pos['lots'],exit_reason=reason,unrealized_pnl=0,net_pnl=pos['realized_pnl'],pnl_inr=pos['realized_pnl'],gross_pnl=sum(f.get('gross_pnl',0) for f in pos['fills']),return_pct=pos['realized_pnl']/(pos['entry_price']*pos['quantity'])*100)
        state['open_positions'].remove(pos);state['closed_trades'].append(pos)
    else:mark(pos,price)

def advance(state,snapshots,now,c=Settings(),*,trading_day=True,variant='combined_vwap',retest=False):
    state=copy.deepcopy(state or {});now=_stamp(now);day=now.date().isoformat()
    for key in ('open_positions','closed_trades','events','consumed','traded_sessions'):state.setdefault(key,[])
    state['events']=[];state['decisions']=[]
    realized=sum(p.get('realized_pnl',0) for p in state['closed_trades']+state['open_positions'])
    if (state.get('daily') or {}).get('date')!=day:
        start_open=sum(p.get('unrealized_pnl',0) for p in state['open_positions'])
        state['daily']={'date':day,'start_equity':c.initial_capital+realized+start_open,'start_realized':realized,'start_open_pnl':start_open,'locked':False}
    def refresh_daily_risk():
        value=sum(p.get('realized_pnl',0) for p in state['closed_trades']+state['open_positions'])+sum(p.get('unrealized_pnl',0) for p in state['open_positions'])-state['daily']['start_realized']-state['daily'].get('start_open_pnl',0)
        state['daily']['net_pnl']=value
        if value<=-state['daily']['start_equity']*c.daily_loss_pct/100:
            state['daily']['locked']=True
            for position in state['open_positions']:position['pending_exit_reason']='daily_loss_limit'

    session=trading_day and time(9,15)<=now.time()<time(15,30)
    if not session:return state
    # Mark everything before testing the portfolio-wide loss limit.
    for p in state['open_positions']:
        q=((snapshots.get(p['symbol'],{}).get('options') or {}).get(p['instrument_key']) or {}).get('quote') or {}
        own=Settings(**p['settings']);b=exit_book(q,now,own)
        if b and b['bid_qty']<p['lot_size']:b=None
        p['quote_stale']=not bool(b)
        if b:
            mark(p,b['bid'])
            daily=((snapshots.get(p['symbol'],{}).get('options') or {}).get(p['instrument_key']) or {}).get('daily') or {}
            p['daily_change_pct']=(b['bid']/daily['close']-1)*100 if daily.get('close') else None
    refresh_daily_risk()
    for p in list(state['open_positions']):
        own=Settings(**p['settings']);s=snapshots.get(p['symbol'],{});option=(s.get('options') or {}).get(p['instrument_key'],{});q=option.get('quote') or {};b=exit_book(q,now,own)
        reason=p.get('pending_exit_reason');wanted=p['t1_lots']-p.get('t1_filled_lots',0) if reason=='target_r2' else p['remaining_lots'];fib,vw=alignment(s,p['side'],now)
        if c.kill_switch:reason='admin_kill_switch'
        elif state['daily']['locked']:reason='daily_loss_limit'
        elif minute(now)>=own.square_off_minute or p['entry_at'][:10]<day:reason='intraday_square_off'
        elif vw is False:reason='underlying_invalidation'
        if b:
            # Replay supplies only a completed minute and treats collisions stop-first.
            collision=option.get('replay_range') or {}
            if b['bid']<=p['stop_price'] or (collision.get('low') is not None and collision['low']<=p['stop_price']):reason='premium_stop'
            elif not reason and not p.get('t1_complete') and (b['bid']>=p['target_1'] or collision.get('high',0)>=p['target_1']):reason='target_r2';wanted=p['t1_lots']-p.get('t1_filled_lots',0)
            elif not reason and p.get('t1_complete') and (b['bid']>=p['target_2'] or collision.get('high',0)>=p['target_2']):reason='target_r3'
        if reason:
            if reason!='target_r2':wanted=p['remaining_lots']
            if not b or b['bid_qty']<p['lot_size']:
                p['pending_exit_reason']=reason;continue
            depth_key=ident(q['quoted_at'],b['bid'],b['bid_qty'])
            used=p.get('exit_depth_used',0) if p.get('exit_depth_key')==depth_key else 0
            available=max(0,b['bid_qty']//p['lot_size']-used);filled=min(wanted,available)
            p['exit_depth_key']=depth_key;p['exit_depth_used']=used+filled
            uq=s.get('underlying_quote') or {};exit_quote={**q,'underlying_price':uq.get('ltp') if fresh(uq,now,own) else None,'management_evidence':{'underlying_fibonacci':fib,'vwap':vw,'daily_loss_locked':state['daily']['locked'],'stop':p['stop_price'],'underlying_confirmation':next(iter(reversed(completed(s.get('underlying_bars',[]),now))),None),'futures_confirmation':next(iter(reversed(completed(s.get('futures_bars',[]),now))),None)}}
            fill_price=b['bid']
            if reason=='premium_stop' and option.get('replay_range'):
                collision=option['replay_range'];fill_price=min(fill_price,min(p['stop_price'],collision.get('open',p['stop_price']))*(1-collision.get('bid_discount_pct',0)/100))
            close_lots(state,p,filled,fill_price,reason,now,exit_quote)
            if p['remaining_lots']:
                if filled<wanted:p['pending_exit_reason']=reason
                else:p.pop('pending_exit_reason',None)
    realized=sum(p.get('realized_pnl',0) for p in state['closed_trades']+state['open_positions'])
    refresh_daily_risk()
    capital=c.initial_capital+realized;watch=[];consumed=set(state['consumed']);traded=list(state['traded_sessions'])
    ranked=[(symbol,s,evaluate(symbol,s,now,c,variant=variant,retest=retest)) for symbol,s in snapshots.items() if not any(p['symbol']==symbol for p in state['open_positions'])]
    for symbol,s,current in sorted(ranked,key=lambda item:(-item[2].get('score',0),item[0])):
        if any(p['symbol']==symbol for p in state['open_positions']):continue
        previous=(state.get('armed') or {}).get(symbol)
        if previous and now>=_stamp(previous['signal_time'])+timedelta(seconds=c.arm_seconds):
            expired={**copy.deepcopy(previous),'status':'Expired','reasons':['Armed signal expired after one five-minute candle']}
            consumed.add(previous['signal_key']);state['decisions'].append(expired)
            if current.get('signal_key')==previous['signal_key']:current=expired
            previous=None
        # Preserve an armed contract and candle until expiry, even when a later
        # spot move changes the first-OTM choice.
        row=copy.deepcopy(previous) if previous and previous['settings']==asdict(c) and now<_stamp(previous['signal_time'])+timedelta(seconds=c.arm_seconds) and previous['signal_key'] not in consumed else current
        option=(s.get('options') or {}).get(row.get('instrument_key'),{});q=option.get('quote') or {};b=book(q,now,c)
        if row.get('status')=='Armed' and row.get('signal_key') in consumed:row.update(status='Expired',reasons=['This trigger was already consumed'])
        if row.get('status')=='Armed':
            key=row['signal_key'];spot=_finite((s.get('underlying_quote') or {}).get('ltp'));side=row['side'];still_otm=spot is not None and (row['strike']>spot if side=='CE' else row['strike']<spot)
            if not still_otm:
                row.update(status='Expired',reasons=['Frozen contract is no longer strictly OTM']);consumed.add(key)
            elif _finite(q.get('ltp')) is not None and q['ltp']>row['trigger'] and now>_stamp(row['signal_time']):
                consumed.add(key)
                def reject(reason,status='Rejected'):row.update(status=status,reasons=[reason])
                fib,vw=alignment(s,side,now);uq=s.get('underlying_quote') or {}
                if not c.enabled or c.kill_switch:reject('Paper strategy is disabled or kill switch is active')
                elif state['daily']['locked']:reject('Daily loss limit reached')
                elif any(p.get('quote_stale') for p in state['open_positions']):reject('An existing position has an unavailable bid; portfolio risk cannot be verified')
                elif not c.entry_start_minute<=minute(now)<c.entry_end_minute:reject('Outside the new-entry window')
                elif len(state['open_positions'])>=c.max_positions:reject('Maximum positions already open; trigger consumed, not queued')
                elif traded.count(f'{day}:{symbol}')>=c.max_entries_per_symbol:reject('Session entry limit reached for this underlying')
                elif not fresh(uq,now,c) or (variant=='combined_vwap' and vw is not True):reject('Fresh underlying alignment no longer holds','Invalidated')
                elif not b or _stamp(q['quoted_at'])<=_stamp(row['signal_time']) or b['spread_pct']>c.spread_max_pct:reject('Option quote stale, missing or spread exceeds limit')
                elif b['ask']<=row['trigger']:reject('Executable ask is not above the armed trigger')
                elif b['ask']>row['trigger']*(1+c.entry_drift_pct/100):reject('Option ask exceeded entry-drift tolerance')
                else:
                    ask=b['ask'];risk=ask-row['stop_price'];rr=(row['target_1']-ask)/risk if risk>0 else 0;lot=row['lot_size']
                    reserve=sum((p['entry_price']*p['lot_size']+p['settings']['cost_per_lot'])*p['remaining_lots'] for p in state['open_positions'])
                    risk_per_lot=risk*lot+c.cost_per_lot
                    lots=min(math.floor(capital*c.risk_pct/100/risk_per_lot) if risk_per_lot>0 else 0,math.floor(max(0,capital-reserve)/(ask*lot+c.cost_per_lot)),b['bid_qty']//lot,b['ask_qty']//lot)
                    if risk<=0 or b['bid']<=row['stop_price'] or rr<c.min_rr:reject('Actual quote makes stop or R2 reward/risk unacceptable')
                    elif lots<1:reject('One lot exceeds risk, premium funding or displayed-depth budget')
                    else:
                        trade_id=ident(SCANNER,key);entry={'id':ident(trade_id,'entry'),'trade_id':trade_id,'kind':'entry','execution_evidence':'candle_approximation' if q.get('assumed_depth') else 'paper_quote_depth','time':now.isoformat(),'price':ask,'lots':lots,'quantity':lots*lot,'underlying_price':spot,'quote':copy.deepcopy(q)}
                        p={**copy.deepcopy(row),'id':trade_id,'status':'open','entry_at':now.isoformat(),'entry_time':now.isoformat(),'entry_price':ask,'underlying_entry':spot,'lots':lots,'quantity':lots*lot,'remaining_lots':lots,'realized_pnl':0,'fills':[entry],'settings':asdict(c),'variant':variant,'t1_lots':lots if lots==1 else math.ceil(lots/2),'t1_complete':False,'risk_budget':capital*c.risk_pct/100,'capital_at_entry':capital,'initial_stop':row['stop_price'],'signal_at_entry':copy.deepcopy(row)}
                        mark(p,b['bid']);p['daily_change_pct']=(b['bid']/row['source_daily']['option']['close']-1)*100
                        state['open_positions'].append(p);traded.append(f'{day}:{symbol}');refresh_daily_risk()
                        state['events'].append({'id':entry['id'],'trade_id':trade_id,'type':'opened','time':now.isoformat(),'fill':entry});row['status']='Buy'
        if row.get('signal_key') in consumed and row.get('status')=='Armed':row.update(status='Expired',reasons=['This trigger was already consumed'])
        if row.get('signal_key'):state['decisions'].append(row)
        watch.append(row)
    state['daily']['net_pnl']=sum(p.get('realized_pnl',0) for p in state['closed_trades']+state['open_positions'])+sum(p.get('unrealized_pnl',0) for p in state['open_positions'])-state['daily']['start_realized']-state['daily'].get('start_open_pnl',0)
    state['equity']=state['daily']['start_equity']+state['daily']['net_pnl']
    curve=state.setdefault('equity_curve',[]);bucket=now.replace(minute=now.minute-now.minute%5,second=0,microsecond=0).isoformat()
    point={'time':bucket,'equity':state['equity'],'open_positions':len(state['open_positions']),'premium_exposure':sum(p['entry_price']*p['remaining_lots']*p['lot_size'] for p in state['open_positions'])}
    if curve and curve[-1]['time']==bucket:curve[-1]=point
    else:curve.append(point)
    state.update(watchlist=watch,armed={r['symbol']:r for r in watch if r['status']=='Armed'},consumed=sorted(consumed),traded_sessions=traded,updated_at=now.isoformat(),version=VERSION)
    return state
