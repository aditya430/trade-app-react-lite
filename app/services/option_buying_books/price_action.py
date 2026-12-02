"""Four explicit research approximations of the supplied price-action examples.

Zones use only pivots confirmed BEFORE the signal candle. Live paper fills use
current exact-contract BBO; the historical research module never writes here.
"""
import copy
import json
import math
from dataclasses import asdict
from datetime import timedelta

from .engine import (Settings, stamp, ident, atr, cost, contract_for, trading_sessions,
                     expiry_exit_day, previous_session)
from app.services.paper_execution import fresh, price, positive

BOOK='price_action'
SCANNER='priceActionOptions'
VERSION='price-action-four-setups-v1'
SETUPS={'range_breakout':'Range Breakout','support_retest':'Support Bounce / Retest',
        'trendline_continuation':'Trendline Continuation','bearish_breakdown':'Bearish Breakdown / Rejection'}
SWITCHES=dict(zip(SETUPS,('pa_range','pa_support','pa_trendline','pa_breakdown')))


def clean(rows):
    result={}
    for r in rows or []:
        try:
            values=[float(r[k]) for k in ('open','high','low','close')]
            o,h,l,c=values
            if not all(math.isfinite(v) and v>0 for v in values) or not l<=min(o,c)<=max(o,c)<=h:continue
            stamp(r['time'])
            result[r['time']]={**r,**dict(zip(('open','high','low','close'),values))}
        except (KeyError,ValueError,TypeError,OverflowError):continue
    return sorted(result.values(),key=lambda r:stamp(r['time']))


def pivots(rows,span):
    """Strict swings; index i is known only after i+span has completed."""
    highs=[];lows=[]
    for i in range(span,len(rows)-span):
        others=rows[i-span:i]+rows[i+1:i+span+1]
        if all(rows[i]['high']>b['high'] for b in others):highs.append((i,rows[i]['high']))
        if all(rows[i]['low']<b['low'] for b in others):lows.append((i,rows[i]['low']))
    return highs,lows


def rising_line(prior,lows,tolerance):
    # Test recent confirmed pairs. A line crossing intervening lows is invalid.
    for a in range(len(lows)-2,-1,-1):
        i,y=lows[a];j,z=lows[-1]
        if j<=i or z<=y:continue
        slope=(z-y)/(j-i)
        if all(b['low']>=y+slope*(k-i)-tolerance for k,b in enumerate(prior) if k>=i):
            return {'first':prior[i]['time'],'second':prior[j]['time'],'first_price':y,'second_price':z,
                    'slope':slope,'projected':y+slope*(len(prior)-i)}
    return None


def patterns(rows,c,context=()):
    """Same scalar definitions in live and historical replay; no entry fills."""
    rows=clean(rows)[-c.pa_lookback-1:]
    pending={key:{'qualified':False,'reason':f'{c.pa_lookback+1} completed candles required'} for key in SETUPS}
    if len(rows)<c.pa_lookback+1:return pending
    prior,b=rows[:-1],rows[-1];prev=prior[-1]
    a=atr(prior,c.atr_days)
    if not a:return pending
    tol=a*c.pa_zone_atr;buffer=a*c.pa_break_atr
    highs,lows=pivots(prior,c.pa_pivot_span)
    context=clean(context)[-c.pa_lookback:]
    ch,cl=pivots(context,c.pa_pivot_span) if len(context)>2*c.pa_pivot_span else ([],[])
    resistances=sorted(set(y for _,y in highs+ch))
    supports=sorted(set(y for _,y in lows+cl))
    base=prior[-c.pa_range_bars:];top=max(r['high'] for r in base);bottom=min(r['low'] for r in base)
    width=(top/bottom-1)*100
    high_touches=sum(r['high']>=top-tol for r in base)
    line=rising_line(prior,lows,tol)
    reclaimed=[y for y in resistances if prev['close']>y+tol]
    near_support=max((y for y in supports+reclaimed if y<=prev['close']+tol and b['low']<=y+tol and b['low']>=y-tol-buffer),default=None)
    broken=max((y for y in supports if b['close']<y-buffer and
                (prev['close']>=y-buffer or y-tol<=b['high']<=y+tol)),default=None)
    def result(key,ok,level,stop,reason,**evidence):
        side='PE' if key=='bearish_breakdown' else 'CE';d=1 if side=='CE' else -1
        risk=(b['close']-stop)*d
        targets=[y for y in (resistances if d==1 else supports) if (y-b['close'])*d>buffer]
        target=(min(targets) if d==1 else max(targets)) if targets else b['close']+d*risk*c.target_r
        pending[key]={'qualified':bool(ok and risk>0 and stop>0 and target>0),'reason':reason,'side':side,'level':level,
                      'cash_stop':stop,'cash_target':target,'atr':a,'trigger':b['high']+buffer if d==1 else b['low']-buffer,
                      'target_basis':'next confirmed opposing swing' if targets else f'{c.target_r:g}R fallback',
                      'source_candle':b,'evidence':evidence}
    result('range_breakout',width<=c.pa_range_max_pct and high_touches>=2 and b['close']>top+buffer and prev['close']<=top+buffer,
           top,b['low']-buffer,'Close beyond a bounded base with at least two resistance touches',
           base_high=top,base_low=bottom,base_width_pct=width,touches=high_touches)
    result('support_retest',near_support is not None and b['close']>near_support+tol and b['close']>prev['high'] and b['close']>b['open'],
           near_support,(near_support-tol-buffer) if near_support else b['low']-buffer,
           'Test confirmed support / reclaimed prior resistance, recover above it and close above the previous high',
           zone_tolerance=tol,support_basis='reclaimed prior resistance' if near_support in reclaimed else 'confirmed swing low')
    projected=line['projected'] if line else None
    result('trendline_continuation',line is not None and projected-tol-buffer<=b['low']<=projected+tol and b['close']>prev['high'] and b['close']>b['open'],
           projected,(min(b['low'],projected)-buffer) if projected else b['low']-buffer,
           'Hold an unbroken rising line from confirmed swings and reclaim the prior candle high',line=line)
    # A local floor breakdown OR rejection below a confirmed broken support.
    floor_break=b['close']<bottom-buffer and prev['close']>=bottom-buffer
    line_break=line is not None and b['close']<projected-buffer and prev['close']>=projected-line['slope']-buffer
    level=bottom if floor_break else projected if line_break else broken
    result('bearish_breakdown',b['close']<b['open'] and (floor_break or line_break or broken is not None),
           level,max(b['high'],level or b['high'])+buffer,
           'Bearish close through a local floor / valid trendline, or reject a broken support',
           variant='floor breakdown' if floor_break else 'trendline breakdown' if line_break else 'support rejection',line=line if line_break else None)
    return pending


def source_rows(snap,profile,now):
    if profile=='positional':return [b for b in clean(snap.get('daily')) if stamp(b['time']).date()<now.date()]
    return [b for b in clean(snap.get('bars15')) if stamp(b['time'])+timedelta(minutes=15)<=now
            and stamp(b['time']).second==0 and stamp(b['time']).microsecond==0
            and 555<=stamp(b['time']).hour*60+stamp(b['time']).minute<=915
            and (stamp(b['time']).hour*60+stamp(b['time']).minute-555)%15==0]


def evaluate_all(symbol,snap,now,c,holidays=()):
    now=stamp(now);output=[]
    for profile,enabled in [('intraday',c.pa_intraday),('positional',c.pa_positional)]:
        if not enabled:continue
        bars=source_rows(snap,profile,now)
        context=[b for b in clean(snap.get('daily')) if bars and stamp(b['time']).date()<stamp(bars[-1]['time']).date()]
        found=patterns(bars,c,context if profile=='intraday' else ())
        for key,label in SETUPS.items():
            r=found[key];checks={};reasons=[]
            def gate(name,ok,reason):
                checks[name]={'passed':bool(ok),'reason':reason}
                if not ok:reasons.append(reason)
            gate('history',len(bars)>=c.pa_lookback+1,snap.get('error') or 'Completed stored history is required; no historical download in this worker')
            if profile=='intraday':
                gate('daily_context',len(context)>=c.pa_lookback,'Earlier completed daily context is required for intraday zone/target selection')
                tail=bars[-c.pa_lookback-1:];continuous=True
                for before,after in zip(tail,tail[1:]):
                    x,y=stamp(before['time']),stamp(after['time'])
                    if x.date()==y.date():continuous &= y-x==timedelta(minutes=15)
                    else:continuous &= previous_session(y.date(),holidays)==x.date() and (x.hour,x.minute)==(15,15) and (y.hour,y.minute)==(9,15)
                gate('continuous_history',continuous,'Completed intraday swing history must not contain missing exchange buckets')
            gate('setup_enabled',getattr(c,SWITCHES[key]),label+' is enabled')
            gate('pattern',r['qualified'],r['reason'])
            at=bars[-1]['time'] if bars else None
            end=(stamp(at)+timedelta(minutes=15)) if at and profile=='intraday' else stamp(at).replace(hour=15,minute=30) if at else None
            if profile=='intraday':
                gate('latest_completed',end is not None and end.date()==now.date() and 0<=(now-end).total_seconds()<=c.signal_age_seconds,
                     'Only a fresh completed 15-minute candle may arm an intraday signal')
            else:
                gate('latest_completed',bool(at and stamp(at).date()==previous_session(now.date(),holidays)),
                     'Positional signal must be the previous completed exchange session; enter prospectively next session')
            side=r.get('side','PE' if key=='bearish_breakdown' else 'CE')
            gate('direction',c.long_enabled if side=='CE' else c.short_enabled,'Single '+side+' buying enabled')
            parameters=asdict(c)
            row={'symbol':symbol,'book':BOOK,'scanner_id':SCANNER,'version':VERSION,'profile':profile,
                 'setup_key':key,'setup':label,'side':side,'signal_time':at,'signal_completed_at':end.isoformat() if end else None,
                 'evaluated_at':now.isoformat(),'status':'Qualified' if all(x['passed'] for x in checks.values()) else 'Pending',
                 'checks':checks,'reasons':reasons,'cash_key':snap.get('cash_key'),'cash_signal_close':bars[-1]['close'] if bars else None,
                 'cash_stop':r.get('cash_stop'),'cash_target':r.get('cash_target'),'trigger':r.get('trigger'),
                 'level':r.get('level'),'atr':r.get('atr'),'target_basis':r.get('target_basis'),'pattern_evidence':r.get('evidence'),
                 'parameters':parameters,'settings_version':ident(json.dumps(parameters,sort_keys=True)),
                 'setup_id':ident(VERSION,symbol,profile,key,at),
                 'entry_deadline':(end+timedelta(minutes=15)).isoformat() if end and profile=='intraday' else now.replace(hour=c.entry_end_minute//60,minute=c.entry_end_minute%60,second=0,microsecond=0).isoformat()}
            if row['status']=='Qualified':
                row['source_candles']=copy.deepcopy(bars[-c.pa_lookback-1:])
                row['source_daily_context']=copy.deepcopy(context[-c.pa_lookback-1:])
            else:row.pop('parameters',None)
            output.append(row)
    return output


def mark(p,q,now,c,initial=False):
    bid=price(q,now,key=p['instrument_key'],side='bid',quantity=p['quantity'],max_age=c.quote_max_age_seconds,
              after=q.get('quoted_at') if initial else p['entry_at'])
    p['quote_stale']=p['price_stale']=bid is None
    if bid is not None:
        gross=(bid-p['entry_price'])*p['quantity'];fees=cost(p['entry_price'],bid,p['quantity'],p['lots'],c)
        p.update(ltp=bid,last_price=bid,executable_bid=bid,quote_at=q['quoted_at'],gross_pnl=gross,cost=fees,
                 net_pnl=gross-fees,pnl_inr=gross-fees,trade_return_pct=(bid/p['entry_price']-1)*100,
                 return_pct=(gross-fees)/(p['entry_price']*p['quantity'])*100,daily_change_pct=q.get('daily_change_pct'))
    return bid


def advance(state,snapshots,now,c,*,trading_day=True,holidays=()):
    now=stamp(now);state=copy.deepcopy(state or {})
    for k,v in [('setups',{}),('evaluations',{}),('open_positions',[]),('closed_trades',[]),('events',[])]:state.setdefault(k,v)
    clock=now.hour*60+now.minute
    if not trading_day or now.weekday()>=5 or now.date().isoformat() in holidays or not 555<=clock<930:return state
    for p in list(state['open_positions']):
        pc=Settings(**p['parameters']);snap=snapshots.get(p['symbol'],{});q=snap.get('option_quotes',{}).get(p['instrument_key'],{})
        if p['expiry'][:10]<now.date().isoformat():
            p.update(pending_exit_reason='expired_contract_reconciliation_required',price_stale=True,reconciliation_required=True);continue
        bid=mark(p,q,now,pc);cash=snap.get('cash_quote',{});d=1 if p['side']=='CE' else -1
        spot=cash.get('ltp') if fresh(cash,now,pc.quote_max_age_seconds,key=p.get('cash_key')) and stamp(cash['quoted_at'])>=stamp(p['entry_at']) else None
        reason=p.get('pending_exit_reason')
        candle_exit_after=None
        if reason=='manual_exit' and not p.get('pending_exit_after'):p['pending_exit_after']=p.get('manual_exit_requested_at') or now.isoformat()
        if c.kill_switch:reason=reason or 'admin_kill_switch'
        if bid is not None and bid<=p['premium_stop']:reason=reason or 'premium_protective_stop'
        if spot is not None:
            p['underlying_ltp']=spot
            if (spot-p['cash_stop'])*d<=0:reason=reason or 'underlying_stop'
            elif (spot-p['cash_target'])*d>=0:reason=reason or 'underlying_target'
        if p['profile']=='intraday' and (p['entry_at'][:10]<now.date().isoformat() or clock>=pc.flat_minute):reason=reason or 'intraday_square_off'
        if now.date()>=expiry_exit_day(stamp(p['expiry']).date(),pc.exit_before_expiry_sessions,holidays):reason=reason or 'pre_expiry_exit_no_rollover'
        if trading_sessions(stamp(p['entry_at']).date(),now.date(),holidays)>=pc.max_holding_sessions:reason=reason or 'maximum_holding_sessions'
        # Only wholly post-entry completed candles can prove a missed touch.
        for b in source_rows(snap,p['profile'],now):
            if stamp(b['time'])<stamp(p['entry_at']) or b['time']<=p.get('processed_bar',''):continue
            if not reason:
                if (b['low']<=p['cash_stop'] if d==1 else b['high']>=p['cash_stop']):reason='underlying_stop'
                elif (b['high']>=p['cash_target'] if d==1 else b['low']<=p['cash_target']):reason='underlying_target'
                if reason:
                    candle_exit_after=((stamp(b['time'])+timedelta(minutes=15)) if p['profile']=='intraday' else stamp(b['time']).replace(hour=15,minute=30)).isoformat()
                    p['exit_signal']={'basis':'completed post-entry candle','candle':copy.deepcopy(b),
                                      'observed_at':now.isoformat(),'note':'Intrabar touch time is unknown; execution uses a current bid after completion'}
            p['processed_bar']=b['time']
        if reason:
            if not p.get('pending_exit_reason'):
                after=candle_exit_after or (cash.get('quoted_at') if reason in ('underlying_stop','underlying_target') and spot is not None else
                       q.get('quoted_at') if reason=='premium_protective_stop' else
                       p.get('manual_exit_requested_at') if reason=='manual_exit' else
                       now.replace(hour=pc.flat_minute//60,minute=pc.flat_minute%60,second=0,microsecond=0).isoformat() if reason=='intraday_square_off' and p['entry_at'][:10]==now.date().isoformat() else
                       now.replace(hour=9,minute=15,second=0,microsecond=0).isoformat())
                p['pending_exit_after']=after or now.isoformat()
            p['pending_exit_reason']=reason
            bid=price(q,now,key=p['instrument_key'],side='bid',quantity=p['quantity'],
                      max_age=pc.quote_max_age_seconds,after=p.get('pending_exit_after') or p['entry_at'])
            if bid is not None:
                p.update(status='closed',exit_at=now.isoformat(),exit_time=now.isoformat(),exit_price=bid,
                         exit_reason=reason,pending_exit_reason=None,exit_quote=copy.deepcopy(q),underlying_exit=spot)
                state['open_positions'].remove(p);state['closed_trades'].append(p)
                state['events'].append({'id':ident(p['trade_id'],'closed'),'trade_id':p['trade_id'],'type':'closed','time':now.isoformat()})
    decisions={}
    for symbol,snap in sorted(snapshots.items()):
        for row in evaluate_all(symbol,snap,now,c,holidays):
            previous=state['setups'].get(row['setup_id'])
            if previous:row=previous
            elif row['status']=='Qualified':state['setups'][row['setup_id']]=row
            decisions[f"{symbol}:{row['profile']}:{row['setup_key']}"]=row
    # Armed setup survives the next candle evaluation, until its own deadline.
    for row in state['setups'].values():
        if row['status'] not in ('Qualified','Armed'):continue
        if not getattr(c,'pa_'+row['profile']) or not getattr(c,SWITCHES[row['setup_key']]) or not (c.long_enabled if row['side']=='CE' else c.short_enabled):
            row.update(status='Expired',reasons=['Setup, profile or direction disabled; armed entry retired']);continue
        if now>=stamp(row['entry_deadline']):row.update(status='Expired',reasons=['Trigger expired; no delayed fill']);continue
        snap=snapshots.get(row['symbol'],{});pc=Settings(**row['parameters']);cash=snap.get('cash_quote',{})
        if not c.enabled or c.kill_switch or not pc.entry_start_minute<=clock<pc.entry_end_minute:continue
        if not fresh(cash,now,pc.quote_max_age_seconds,key=snap.get('cash_key')):continue
        if stamp(cash['quoted_at'])<stamp(row['signal_completed_at']):continue
        spot=cash['ltp'];d=1 if row['side']=='CE' else -1
        if row.get('selected_contract') is None:
            contract=contract_for(snap.get('contracts',[]),row['side'],spot,now,pc,BOOK)
            if not contract:row['reasons']=['Exact monthly ATM option contract is preparing'];continue
            row.update(selected_contract=copy.deepcopy(contract),status='Armed',reasons=['Awaiting a subsequent underlying break of the confirmation candle'])
        if (spot-row['trigger'])*d<=0:continue
        row['consumed_at']=now.isoformat()
        def reject(key,message):
            row.update(status='Rejected',reasons=[message]);row['checks'][key]={'passed':False,'reason':message}
        if any(p['symbol']==row['symbol'] for p in state['open_positions']):reject('duplicate','One position per symbol across both profiles; trigger consumed');continue
        if len(state['open_positions'])>=c.max_positions:reject('capacity','Five/shared configured positions full; trigger consumed rather than queued');continue
        today=[p for p in state['open_positions']+state['closed_trades'] if p['entry_at'][:10]==now.date().isoformat()]
        if len(today)>=c.max_entries_per_day or any(p['symbol']==row['symbol'] for p in today):reject('daily_limit','Session entry limit reached; trigger consumed');continue
        if any(p.get('quote_stale') or p.get('pending_exit_reason') for p in state['open_positions']):reject('marks','Open-position equity or exit is unavailable');continue
        if abs(spot/row['trigger']-1)*100>pc.entry_drift_pct:reject('drift','Current price is beyond permitted trigger drift');continue
        contract=row['selected_contract'];qty=int(contract['lot_size'])*pc.lots;q=snap.get('option_quotes',{}).get(contract['instrument_key'],{})
        ask=price(q,now,key=contract['instrument_key'],side='ask',quantity=qty,max_age=pc.quote_max_age_seconds,
                  spread_pct=pc.spread_max_pct,after=max(stamp(row['signal_completed_at']),stamp(cash['quoted_at'])))
        if ask is None:reject('execution','Fresh exact-contract ask/bid, spread and displayed whole-lot depth required');continue
        if now.date()>=expiry_exit_day(stamp(contract['expiry']).date(),pc.exit_before_expiry_sessions,holidays):reject('expiry','Too close to expiry; no rollover');continue
        if (spot-row['cash_stop'])*d<=0 or (row['cash_target']-spot)*d<=0:reject('levels','Current price has already passed a frozen stop or target');continue
        premium_stop=math.floor(ask*(1-pc.premium_stop_pct/100)/contract['tick_size'])*contract['tick_size']
        fees=cost(ask,premium_stop,qty,pc.lots,pc);planned=(ask-premium_stop)*qty+fees
        realized=sum(p['net_pnl'] for p in state['closed_trades']);equity=c.initial_capital+realized+sum(p.get('net_pnl',0) for p in state['open_positions'])
        funding=c.initial_capital+realized-sum(p['entry_price']*p['quantity']+p.get('cost',0) for p in state['open_positions'])
        if premium_stop<=0 or planned>max(0,equity)*pc.risk_pct/100:reject('risk','One/configured lot exceeds planned premium risk including costs');continue
        if ask*qty+cost(ask,ask,qty,pc.lots,pc)>funding:reject('funding','Premium funding unavailable');continue
        row['checks']['execution']={'passed':True,'reason':'Fresh matching option quote, depth, costed risk, premium funding and shared capacity verified'}
        identity=ident(row['setup_id'],contract['instrument_key'])
        p={'id':identity,'trade_id':identity,'setup_id':row['setup_id'],'scanner_id':SCANNER,'book':BOOK,'symbol':row['symbol'],
           'setup':row['setup'],'setup_key':row['setup_key'],'profile':row['profile'],'side':row['side'],'entry_type':'LONG','status':'open',
           'entry_at':now.isoformat(),'entry_time':now.isoformat(),'entry_price':ask,'premium_stop':premium_stop,'stop_price':premium_stop,
           'cash_entry':spot,'cash_stop':row['cash_stop'],'cash_target':row['cash_target'],'initial_cash_risk':(spot-row['cash_stop'])*d,
           **{k:contract[k] for k in ('contract','instrument_key','strike','expiry','lot_size')},'lots':pc.lots,'quantity':qty,
           'parameters':row['parameters'],'settings_version':row['settings_version'],'version':VERSION,'signal_at_entry':copy.deepcopy(row),
           'entry_quote':copy.deepcopy(q),'execution_basis':'observed current exact option ask/bid','cash_key':snap.get('cash_key'),
           'planned_risk':planned,'capital_at_entry':equity}
        mark(p,q,now,pc,initial=True);state['open_positions'].append(p);row.update(status='Entered',reasons=['Current executable option ask recorded'])
        state['events'].append({'id':ident(identity,'opened'),'trade_id':identity,'type':'opened','time':now.isoformat()})
    state['evaluations']=decisions
    cutoff=now-timedelta(days=7)
    state['setups']={k:r for k,r in state['setups'].items() if r['status'] in ('Qualified','Armed') or stamp(r['signal_completed_at'])>=cutoff}
    state.update(updated_at=now.isoformat(),version=VERSION,book=BOOK,
                 equity=c.initial_capital+sum(p['net_pnl'] for p in state['closed_trades'])+sum(p.get('net_pnl',0) for p in state['open_positions']))
    return state
