"""Completed-session leader strategies. Deterministic, close-based paper models only."""
from copy import deepcopy
from dataclasses import asdict, dataclass, replace
from datetime import date, datetime, time, timedelta
from hashlib import sha256
import json
import math
from zoneinfo import ZoneInfo

IST=ZoneInfo('Asia/Kolkata')
VERSION='leader-daily-v2'
LIVE_VERSION='leader-pullback-ema50-live-v2'
RECLAIM_VERSION='leader-pullback-same-day-reclaim-v3'
BOOKS={'leaderPullback21':('Leader Pullback to 21 EMA','leader-pullback-21')}

@dataclass(frozen=True)
class Settings:
    enabled:bool=True
    kill_switch:bool=False
    initial_capital:float=2500000
    max_positions:int=5
    rs_floor:int=85
    near_high_pct:float=15
    base_sessions:int=20
    base_range_pct:float=10
    volume_multiple:float=1.5
    volume_sessions:int=50
    max_signal_gain_pct:float=12
    fast_sma:int=50
    slow_sma:int=200
    sma_rise_sessions:int=5
    high_sessions:int=252
    pullback_ema:int=21
    touch_sessions:int=3
    touch_tolerance_pct:float=1
    ema_exit_after_sessions:int=3
    hard_stop_pct:float=8
    atr_sessions:int=14
    chandelier_atr:float=3
    max_holding_sessions:int=40
    market_sma:int=50
    market_ema:int=0
    ema_exit_closes:int=1
    quote_max_age_seconds:int=15
    entry_window_seconds:int=60
    same_day_reclaim:bool=False
    estimated_margin_pct:float=30
    margin_budget_pct:float=90
    brokerage_per_lot:float=500
    stt_pct:float=.05
    exchange_pct:float=.00183
    sebi_pct:float=.0001
    stamp_pct:float=.002
    gst_pct:float=18


def defaults(scanner):
    return replace(Settings(),market_ema=50,ema_exit_closes=2,hard_stop_pct=6,same_day_reclaim=True) if scanner=='leaderPullback21' else Settings()


def validate(c):
    for k,v in asdict(c).items():
        if not isinstance(v,(bool,int,float)) or not math.isfinite(v) or v<0:raise ValueError(f'{k} must be finite and nonnegative')
    for k in ('enabled','kill_switch','same_day_reclaim'):
        if type(getattr(c,k)) is not bool:raise ValueError(f'{k} must be true or false')
    for k in ('max_positions','rs_floor','base_sessions','volume_sessions','fast_sma','slow_sma','sma_rise_sessions','high_sessions','pullback_ema','touch_sessions','ema_exit_after_sessions','atr_sessions','max_holding_sessions','market_sma','ema_exit_closes','quote_max_age_seconds','entry_window_seconds'):
        if type(getattr(c,k)) is not int or getattr(c,k)<1:raise ValueError(f'{k} must be a positive integer')
    if type(c.market_ema) is not int or c.market_ema<0 or c.market_ema==1:raise ValueError('Market EMA must be zero (SMA) or at least two')
    if c.entry_window_seconds>300 or c.quote_max_age_seconds>30:raise ValueError('Live entry window is at most 300 seconds; quote age is at most 30 seconds')
    if not 1<=c.rs_floor<=99 or c.fast_sma>=c.slow_sma:raise ValueError('RS must be 1–99; fast average must be shorter than slow average')
    if c.initial_capital<=0 or not 0<c.hard_stop_pct<100 or not 0<c.chandelier_atr:raise ValueError('Capital and stop distances must be positive')
    if not 0<c.estimated_margin_pct<=100 or not 0<c.margin_budget_pct<=100:raise ValueError('Margin percentages must be in (0,100]')
    if c.near_high_pct>=100 or c.touch_tolerance_pct>=100:raise ValueError('High distance and touch tolerance must be below 100%')
    return c


def ident(*parts):return sha256('|'.join(map(str,parts)).encode()).hexdigest()
def close_at(day):return datetime.combine(date.fromisoformat(str(day)),time(15,30),IST)
# Live paper entries finish at 15:15 IST, ahead of the closing-minute rush.
def entry_due(day):return datetime.combine(date.fromisoformat(str(day)),time(15,15),IST)
def next_session(day,holidays=()):
    day=date.fromisoformat(str(day))+timedelta(days=1)
    for _ in range(20):
        if day.weekday()<5 and str(day) not in holidays:return str(day)
        day+=timedelta(days=1)
    raise ValueError('Exchange calendar unavailable')
def previous_session(day,holidays=()):
    day=date.fromisoformat(str(day))-timedelta(days=1)
    for _ in range(20):
        if day.weekday()<5 and str(day) not in holidays:return str(day)
        day-=timedelta(days=1)
    raise ValueError('Exchange calendar unavailable')
def sessions(first,last,holidays=()):
    out=[];day=date.fromisoformat(str(first))
    while str(day)<=str(last):
        if day.weekday()<5 and str(day) not in holidays:out.append(str(day))
        day+=timedelta(days=1)
    return out


def bars(rows,through):
    out={}
    for raw in rows or []:
        try:
            at=str(raw['time']);parsed=datetime.fromisoformat(at.replace('Z','+00:00'))
            day=at if len(at)==10 else str((parsed.replace(tzinfo=IST) if parsed.tzinfo is None else parsed.astimezone(IST)).date())
            date.fromisoformat(day)
            item={k:float(raw[k]) for k in ('open','high','low','close')}
            if day>str(through) or any(not math.isfinite(v) or v<=0 for v in item.values()):continue
            if not item['low']<=min(item['open'],item['close'])<=max(item['open'],item['close'])<=item['high']:continue
            try:volume=float(raw['volume']) if raw.get('volume') is not None else None
            except (TypeError,ValueError):volume=None
            out[day]={'time':day,**item,'volume':volume if volume is not None and math.isfinite(volume) and volume>=0 else None}
        except (ValueError,TypeError,KeyError,OverflowError):continue
    return [out[k] for k in sorted(out)]


def sma(values,n):return sum(values[-n:])/n if len(values)>=n else None
def emas(values,n):
    result=[];value=None
    for i,v in enumerate(values):
        if i==n-1:value=sum(values[:n])/n
        elif i>=n:value+=2/(n+1)*(v-value)
        result.append(value)
    return result

def atr(rows,n):
    if len(rows)<n+1:return None
    trs=[max(r['high']-r['low'],abs(r['high']-rows[i-1]['close']),abs(r['low']-rows[i-1]['close'])) for i,r in enumerate(rows) if i]
    value=sum(trs[:n])/n
    for tr in trs[n:]:value=(value*(n-1)+tr)/n
    return value if value>0 else None


def market_gate(rows,day,c,holidays=(),session_dates=None):
    history=bars(rows,day);values=[r['close'] for r in history]
    length=c.market_ema or c.market_sma
    required=([d for d in session_dates if d<=day] if session_dates is not None else sessions((date.fromisoformat(day)-timedelta(days=length*2)).isoformat(),day,holidays))[-length:]
    available=bool(history) and history[-1]['time']==day and len(required)==length and [r['time'] for r in history[-length:]]==required
    avg=(emas(values,length)[-1] if c.market_ema else sma(values,length)) if available else None
    label=f'EMA{length}' if c.market_ema else f'SMA{length}'
    return {'benchmark':'Nifty 500','session':day,'close':values[-1] if history and history[-1]['time']==day else None,
            'sma':avg if not c.market_ema else None,'ema':avg if c.market_ema else None,'average':avg,'label':label,'available':available,'passed':available and values[-1]>avg,
            'reason':f'Nifty 500 close above {label}' if available and values[-1]>avg else f'Nifty 500 close not above {label}' if available else 'Exact completed Nifty 500 history unavailable'}


def evaluate(scanner,symbol,snapshot,day,rs,gate,c,holidays=(),session_dates=None,*,selection_only=False):
    validate(c);history=bars(snapshot.get('daily',[]),day);checks={}
    def check(key,value,reason):checks[key]={'passed':value,'reason':reason}
    row={'setup_id':ident(scanner,symbol,day,LIVE_VERSION) if scanner=='leaderPullback21' and c.market_ema else ident(scanner,symbol,day),'scanner_id':scanner,'symbol':symbol,'sector':snapshot.get('sector'),
         'side':'LONG','signal_date':day,'scheduled_entry_date':next_session(day,holidays),'version':VERSION,
         'parameters':asdict(c),'settings_version':ident(json.dumps(asdict(c),sort_keys=True)),
         'checks':checks,'status':'Not qualified','reason':'','rs_rating':(rs or {}).get('rating'),'rs_as_of':(rs or {}).get('as_of')}
    needed=max(c.high_sessions,c.slow_sma,c.volume_sessions+1,c.base_sessions+1) if scanner=='tightBaseBreakout' else max(c.high_sessions,c.slow_sma+c.sma_rise_sessions,c.pullback_ema+c.touch_sessions)
    required=([d for d in session_dates if d<=day] if session_dates is not None else sessions((date.fromisoformat(day)-timedelta(days=needed*2)).isoformat(),day,holidays))[-needed:]
    check('history',len(required)==needed and [r['time'] for r in history[-needed:]]==required,'Exact consecutive completed stock sessions required; no stale or compressed history')
    check('rs',bool(rs) and rs.get('as_of')==day and type(rs.get('rating')) in (int,float) and c.rs_floor<=rs['rating']<=99,f'Existing app 1–99 RS rating at least {c.rs_floor} on the signal session')
    check('market',gate.get('passed') is True,gate.get('reason','Market gate unavailable'))
    if not checks['history']['passed']:
        row['reason']='Completed stock history unavailable or has missing sessions';return row
    values=[r['close'] for r in history];last=history[-1];fast=sma(values,c.fast_sma);slow=sma(values,c.slow_sma)
    high=max((r['high'] if scanner=='tightBaseBreakout' else r['close']) for r in history[-c.high_sessions:])
    distance=(1-last['close']/high)*100
    row.update(signal_close=last['close'],sma50=fast,sma200=slow,high_52w=high,from_high_pct=-distance,
               rs_source=(rs or {}).get('source'),rs_model_version=(rs or {}).get('model_version'))
    check('trend',last['close']>fast and last['close']>slow,'Close strictly above both stock SMAs')
    check('near_high',distance<=c.near_high_pct,f'Within {c.near_high_pct}% of the 52-week '+('high' if scanner=='tightBaseBreakout' else 'closing high'))
    if scanner=='tightBaseBreakout':
        base=history[-c.base_sessions-1:-1];hi=max(r['high'] for r in base);lo=min(r['low'] for r in base)
        width=(hi/lo-1)*100;vols=[r['volume'] for r in history[-c.volume_sessions-1:-1]]
        average=sum(vols)/len(vols) if all(v is not None for v in vols) else None
        ratio=last['volume']/average if last['volume'] is not None and average and average>0 else None
        gain=(last['close']/values[-2]-1)*100
        row.update(base_high=hi,base_low=lo,base_range_pct=width,volume_ratio=ratio,signal_gain_pct=gain)
        check('base',width<=c.base_range_pct,f'Prior {c.base_sessions}-session high/low range ≤{c.base_range_pct}%; trigger day excluded')
        check('breakout',last['close']>hi,'Completed close strictly above the prior base high')
        check('volume',ratio is not None and ratio>=c.volume_multiple,f'Volume ≥{c.volume_multiple}× the preceding {c.volume_sessions}-session mean; trigger excluded')
        check('extension',gain<=c.max_signal_gain_pct,f'Signal-day close gain no greater than {c.max_signal_gain_pct}%')
    else:
        line=emas(values,c.pullback_ema);ema=line[-1]
        touches=[history[i]['time'] for i in range(len(history)-c.touch_sessions,len(history)) if line[i] is not None and history[i]['low']<=line[i]*(1+c.touch_tolerance_pct/100) and history[i]['high']>=line[i]*(1-c.touch_tolerance_pct/100)]
        row.update(ema21=ema,touch_dates=touches,prior_high=history[-2]['high'])
        check('rising_averages',fast>sma(values[:-c.sma_rise_sessions],c.fast_sma) and slow>sma(values[:-c.sma_rise_sessions],c.slow_sma),f'Both SMAs rising versus {c.sma_rise_sessions} sessions earlier')
        if not selection_only:check('touch',bool(touches),f'Last {c.touch_sessions} sessions (including signal) traded within {c.touch_tolerance_pct}% of their own EMA')
        if not selection_only:check('reclaim',last['close']>ema and last['close']>history[-2]['high'] and last['close']>values[-2],'Close above EMA, prior day high and prior close')
    passed=all(v['passed'] for v in checks.values());row['status']='Qualified' if passed else 'Not qualified'
    row['reason']='Qualified; waiting for next-session futures close' if passed else '; '.join(v['reason'] for v in checks.values() if not v['passed'])
    if passed:row['source_candles']=history[-needed:]
    return row


def costs(p,exit_price):
    c=Settings(**p['parameters']);q=p['quantity'];entry=p['entry_price']
    brokerage=c.brokerage_per_lot # Exactly one lot, on every contract segment.
    exchange=(entry+exit_price)*q*c.exchange_pct/100;sebi=(entry+exit_price)*q*c.sebi_pct/100
    return round(brokerage+exchange+sebi+exit_price*q*c.stt_pct/100+entry*q*c.stamp_pct/100+(brokerage+exchange+sebi)*c.gst_pct/100,2)


def mark(p,price):
    p.update(ltp=price,last_price=price,gross_pnl=round((price-p['entry_price'])*p['quantity'],2))
    p['cost']=costs(p,price);p['net_pnl']=round(p['gross_pnl']-p['cost'],2);p['pnl_inr']=p['net_pnl']
    p['trade_return_pct']=(price/p['entry_price']-1)*100


def close(state,p,price,day,reason,observed,*,basis='completed_futures_close_model',candle=None):
    mark(p,price);p.update(status='closed',exit_price=price,exit_at=close_at(day).isoformat(),exit_reason=reason,
        exit_observed_at=observed.isoformat(),exit_price_basis=basis,exit_time_precision='session' if 'stop' in basis else 'close',
        exit_source_candle=deepcopy(candle),pending_exit_reason=None,last_processed_session=day)
    if 'stop' in basis:p['fill_window']={'start':f'{day}T09:15:00+05:30','end':f'{day}T15:30:00+05:30'}
    state['equity']=round(state['equity']+p['net_pnl'],2)
    state['open_positions'].remove(p);state['closed_trades'].append(p)
    state['events'].append({'id':ident(p['trade_id'],'closed'),'type':'closed','trade_id':p['trade_id'],'time':p['exit_at']})


def open_position(setup,contract,candle,now,*,root=None,roll=None):
    c=Settings(**setup['parameters']);fill=candle['close'];scanner=setup['scanner_id']
    height=atr(setup.get('entry_future_history',[]),c.atr_sessions)
    if scanner=='tightBaseBreakout' and not height:return None
    raw_stop=fill-c.chandelier_atr*height if scanner=='tightBaseBreakout' else fill*(1-c.hard_stop_pct/100)
    tick=contract['tick_size'];stop=math.floor(raw_stop/tick)*tick
    if stop<=0 or stop>=fill:return None
    p={'trade_id':ident(setup['setup_id'],contract['instrument_key']),'setup_id':setup['setup_id'],'scanner_id':scanner,
       'symbol':setup['symbol'],'sector':setup.get('sector'),'side':'LONG','direction':1,'status':'open',
       'entry_at':close_at(candle['time']).isoformat(),'entry_observed_at':now.isoformat(),'entry_price':fill,
       'root_entry_date':root or candle['time'],'futures_contract':contract['contract'],'contract':deepcopy(contract),
       'futures_instrument_key':contract['instrument_key'],'futures_expiry':contract['expiry'],
       'lot_size':contract['lot_size'],'quantity':contract['lot_size'],'lots':1,
       'stop_price':round(stop,8),'initial_stop':round(stop,8),'highest_close':fill,'atr':height,
       'last_processed_session':candle['time'],'parameters':setup['parameters'],'settings_version':setup['settings_version'],
       'signal_at_entry':{k:deepcopy(v) for k,v in setup.items() if k!='entry_future_history'},'entry_source_candle':deepcopy(candle),
       'version':VERSION,'execution_basis':'completed_futures_close_model','mode':'paper_only',
       'rolled_from':roll,'price_stale':False}
    mark(p,fill);return p


def advance_close_model(state,inputs,now,scanner,c=Settings(),*,holidays=(),calendar_ok=True):
    """Process observed setups prospectively; never discover an old setup and backfill its entry."""
    validate(c);state=deepcopy(state or {})
    for k,v in [('setups',{}),('evaluations',{}),('open_positions',[]),('closed_trades',[]),('events',[]),('equity',c.initial_capital)]:state.setdefault(k,v)
    state.update(checked_at=now.isoformat(),version=VERSION,scanner_id=scanner)
    if not calendar_ok:
        state['last_error']='Exchange calendar unavailable; close-based entries and exits wait for verified sessions';return state
    day=inputs.get('session')
    if not day or close_at(day)>now:return state
    snapshots=inputs.get('stocks',{});future=inputs.get('futures',{});index=inputs.get('index',[])
    # Existing positions advance one complete session at a time. A missing
    # session blocks later events rather than using a newer price under an old date.
    for p in list(state['open_positions']):
        frozen=Settings(**p['parameters']);cash=bars(snapshots.get(p['symbol'],{}).get('daily',[]),day)
        values={r['time']:r for r in bars(future.get(p['futures_instrument_key'],[]),day)}
        for session in sessions(next_session(p['last_processed_session'],holidays),day,holidays):
            checkpoint=deepcopy(p)
            bar=values.get(session);cash_rows=[r for r in cash if r['time']<=session]
            if not bar or not cash_rows or cash_rows[-1]['time']!=session:
                p.update(price_stale=True,pending_data_session=session,pending_exit_reason=p.get('pending_exit_reason') or 'Missing exact completed contract / cash session');break
            p.update(price_stale=False,pending_data_session=None,pending_exit_reason=None)
            held=len(sessions(p['root_entry_date'],session,holidays))-1
            ema=emas([r['close'] for r in cash_rows],frozen.pullback_ema)[-1]
            stop_hit=bar['low']<=p['stop_price']
            reason='protective_stop' if stop_hit else 'admin_kill_switch' if c.kill_switch else 'time_exit' if scanner=='tightBaseBreakout' and held>=frozen.max_holding_sessions else 'ema21_close_exit' if scanner=='leaderPullback21' and held>=frozen.ema_exit_after_sessions and ema is not None and cash_rows[-1]['close']<ema else None
            if reason:
                price=min(bar['open'],p['stop_price']) if stop_hit else bar['close']
                close(state,p,price,session,reason,now,basis='daily_stop_approximation' if stop_hit else 'completed_futures_close_model',candle=bar);break
            mark(p,bar['close']);p.update(last_processed_session=session,holding_sessions=held)
            p['highest_close']=max(p['highest_close'],bar['close'])
            if scanner=='tightBaseBreakout':
                history=[r for r in bars(future.get(p['futures_instrument_key'],[]),session)]
                height=atr(history,frozen.atr_sessions)
                if height:
                    p['atr']=height;p['stop_price']=round(max(p['stop_price'],math.floor((p['highest_close']-frozen.chandelier_atr*height)/p['contract']['tick_size'])*p['contract']['tick_size']),8)
            roll_day=previous_session(p['futures_expiry'],holidays)
            if session>=roll_day:
                successor=next((r for r in snapshots.get(p['symbol'],{}).get('contracts',[]) if r['expiry']>p['futures_expiry'] and r['instrument_key']!=p['futures_instrument_key']),None)
                new_rows=bars(future.get(successor['instrument_key'],[]),session) if successor else []
                new_bar=next((r for r in new_rows if r['time']==session),None)
                if not successor or not new_bar or not valid_contract(successor):
                    p.clear();p.update(checkpoint)
                    p.update(price_stale=True,pending_exit_reason='Rollover pending: exact successor close / contract missing');break
                setup=deepcopy(p['signal_at_entry']);setup.update(setup_id=ident(p['setup_id'],'roll',successor['instrument_key']),entry_contract=deepcopy(successor),entry_future_history=new_rows,status='Entered',reason='Linked current-month rollover')
                new=open_position(setup,successor,new_bar,now,root=p['root_entry_date'],roll=p['trade_id'])
                if new is None:
                    p.clear();p.update(checkpoint);p.update(price_stale=True,pending_exit_reason='Rollover ATR / stop unavailable');break
                old_mark=bar['close'];delta=new_bar['close']-old_mark
                close(state,p,old_mark,session,'rollover',now,candle=bar)
                new['stop_price']=round(max(successor['tick_size'],math.floor((p['stop_price']+delta)/successor['tick_size'])*successor['tick_size']),8)
                new['highest_close']=p['highest_close']+delta
                equity=state['equity']+sum(r['net_pnl'] for r in state['open_positions'])
                margin=sum(r['entry_price']*r['quantity']*r['parameters']['estimated_margin_pct']/100 for r in state['open_positions'])
                if margin+new['entry_price']*new['quantity']*frozen.estimated_margin_pct/100>max(0,equity)*frozen.margin_budget_pct/100:
                    setup.update(status='Rejected',reason='Rollover successor exceeds available estimated margin')
                else:
                    state['open_positions'].append(new);state['events'].append({'id':ident(new['trade_id'],'opened'),'type':'opened','trade_id':new['trade_id'],'time':new['entry_at']})
                state['setups'][setup['setup_id']]=setup;break
    # An armed setup already observed before its entry close may settle when
    # that exact candle is published. Contract identity was frozen on arming.
    pending=sorted((s for s in state['setups'].values() if s['status']=='Armed'),key=lambda s:(s['scheduled_entry_date'],-s['rs_rating'],s['symbol']))
    for setup in pending:
        due=setup['scheduled_entry_date']
        if due>day:continue
        if due<day:setup.update(status='Expired',reason='Next-close data missed its session; no later-session entry');continue
        if not c.enabled or c.kill_switch:setup.update(status='Rejected',reason='New entries disabled');continue
        if any(p['symbol']==setup['symbol'] for p in state['open_positions']):setup.update(status='Rejected',reason='A position is already open for this symbol');continue
        gate=market_gate(index,due,Settings(**setup['parameters']),holidays)
        if not gate['available']:setup['reason']='Waiting for exact entry-session Nifty 500 close';continue
        if not gate['passed']:setup.update(status='Rejected',reason='Entry-session Nifty 500 market gate failed');continue
        contract=setup['entry_contract'];rows=bars(future.get(contract['instrument_key'],[]),due);bar=next((r for r in rows if r['time']==due),None)
        if not bar:setup['reason']='Waiting for the frozen futures contract closing candle';continue
        if len(state['open_positions'])>=c.max_positions:setup.update(status='Rejected',reason='Maximum open positions reached; entry consumed');continue
        setup['entry_future_history']=rows
        p=open_position(setup,contract,bar,now)
        setup.pop('entry_future_history',None)
        if p is None:setup['reason']='Waiting for exact futures ATR / valid stop';continue
        equity=state['equity']+sum(r['net_pnl'] for r in state['open_positions'])
        used=sum(r['entry_price']*r['quantity']*r['parameters']['estimated_margin_pct']/100 for r in state['open_positions'])
        frozen=Settings(**setup['parameters'])
        if used+p['entry_price']*p['quantity']*frozen.estimated_margin_pct/100>max(0,equity)*frozen.margin_budget_pct/100:
            setup.update(status='Rejected',reason='One lot exceeds available estimated margin');continue
        state['open_positions'].append(p);setup.update(status='Entered',reason='One lot at next-session futures close (paper close model)')
        state['events'].append({'id':ident(p['trade_id'],'opened'),'type':'opened','trade_id':p['trade_id'],'time':p['entry_at']})
    # Evaluate only the latest completed session; historical bars warm indicators.
    gate=market_gate(index,day,c,holidays);state['market_gate']=gate
    ratings=inputs.get('ratings',{})
    for symbol,snap in sorted(snapshots.items()):
        row=evaluate(scanner,symbol,snap,day,ratings.get(symbol),gate,c,holidays)
        state['evaluations'][symbol]={k:deepcopy(v) for k,v in row.items() if k!='source_candles'}
        previous=state['setups'].get(row['setup_id'])
        if row['status']!='Qualified' or previous and previous['status']!='Waiting data':continue
        due=row['scheduled_entry_date']
        if now>=close_at(due):row.update(status='Expired',reason='Signal first observed after its next-close entry; no late entry')
        elif not c.enabled or c.kill_switch:row.update(status='Rejected',reason='New paper entries disabled')
        elif any(p['symbol']==symbol for p in state['open_positions']):row.update(status='Rejected',reason='A position is already open for this symbol')
        else:
            contract=next((r for r in snap.get('contracts',[]) if r['expiry']>due),None)
            if not contract or not valid_contract(contract):row.update(status='Waiting data',reason='Current-month contract / lot / tick unavailable; automatic reassessment before entry close')
            else:row.update(status='Armed',entry_contract=deepcopy(contract),armed_at=now.isoformat(),reason='Qualified; frozen contract awaits next-session close')
        state['setups'][row['setup_id']]=row
    state.update(updated_at=now.isoformat(),data_through=day,last_error=None)
    return state


def valid_contract(c):
    try:return bool(c['instrument_key'] and c['contract'] and date.fromisoformat(c['expiry']) and type(c['lot_size']) is int and c['lot_size']>0 and math.isfinite(c['tick_size']) and c['tick_size']>0)
    except (KeyError,ValueError,TypeError):return False


def advance(state,inputs,now,scanner,c=None,*,holidays=(),calendar_ok=True):
    c=c or defaults(scanner)
    from .live_engine import daily,live
    state=daily(state,inputs,now,c,holidays=holidays,calendar_ok=calendar_ok,scanner=scanner)
    return live(state,inputs['quotes'],now,c,holidays=holidays,calendar_ok=calendar_ok) if 'quotes' in inputs else state
