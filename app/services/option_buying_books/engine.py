"""Deterministic prospective paper lifecycle; all option positions are long premium."""
import copy
import json
import math
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timedelta, time

from app.services.daily_trend.engine import IST, daily_bars, ident, previous_session, stamp
from app.services.sr_rejection.engine import atr, book as executable
from app.services.nifty_ema_option_model import Settings as EmaSettings, ema, evaluate_signal
from app.services.stock_option_intra.engine import Settings as StockSettings, evaluate as stock_signal

VERSION = 'option-buying-books-v1'
BOOKS = {'price_action': ('priceActionOptions','Price Action Options'), 'nifty_supertrend': ('niftySupertrend','NIFTY Supertrend')}


@dataclass(frozen=True)
class Settings:
    enabled: bool = True
    kill_switch: bool = False
    initial_capital: float = 500000
    risk_pct: float = 1
    lots: int = 1
    max_positions: int = 3
    max_entries_per_day: int = 3
    entry_start_minute: int = 570
    entry_end_minute: int = 630
    flat_minute: int = 915
    quote_max_age_seconds: int = 30
    spread_max_pct: float = 2
    signal_age_seconds: int = 90
    entry_drift_pct: float = .15
    premium_stop_pct: float = 30
    min_expiry_days: int = 30
    max_expiry_days: int = 60
    exit_before_expiry_sessions: int = 5
    max_holding_sessions: int = 10
    breakout_days: int = 20
    fast_ema_days: int = 50
    slow_ema_days: int = 200
    exit_ema_days: int = 20
    atr_days: int = 14
    stop_atr: float = 2
    min_price: float = 100
    oi_min_pct: float = 5
    oi_high_confidence_pct: float = 7
    opening_extension_pct: float = 4
    volume_filter: bool = False
    volume_min_ratio: float = 1.5
    target_r: float = 2
    opening_range_bars: int = 3
    breakout_lookback: int = 12
    strong_body_fraction: float = .5
    close_location_fraction: float = .7
    max_index_stop_pct: float = .45
    brokerage_per_lot: float = 500
    stt_pct: float = .15
    exchange_pct: float = .03553
    sebi_pct: float = .0001
    stamp_pct: float = .003
    gst_pct: float = 18
    long_enabled: bool = True
    short_enabled: bool = True
    supertrend_length: int = 10
    supertrend_factor: float = 3
    rsi_period: int = 14
    rsi_ce_min: float = 70
    rsi_pe_max: float = 30
    bb_length: int = 20
    bb_deviation: float = 2
    warmup_bars: int = 150
    premium_pct_of_spot: float = 1
    pa_intraday: bool = True
    pa_positional: bool = True
    pa_range: bool = True
    pa_support: bool = True
    pa_trendline: bool = True
    pa_breakdown: bool = True
    pa_lookback: int = 60
    pa_range_bars: int = 20
    pa_pivot_span: int = 2
    pa_zone_atr: float = .25
    pa_break_atr: float = .1
    pa_range_max_pct: float = 10


def defaults(key):
    if key not in BOOKS: raise ValueError('Unknown option buying book')
    if key == 'price_action':
        return replace(Settings(),max_positions=5,max_entries_per_day=5,entry_end_minute=870,
                       min_expiry_days=7,max_expiry_days=45,exit_before_expiry_sessions=1,
                       max_holding_sessions=5,quote_max_age_seconds=15)
    if key == 'nifty_supertrend':
        return replace(Settings(),max_positions=1,max_entries_per_day=20,entry_end_minute=870,
                       quote_max_age_seconds=15,min_expiry_days=1,max_expiry_days=14)
    if key == 'ema_refinement':
        return replace(Settings(), max_positions=1, max_entries_per_day=2, entry_end_minute=885,
                       premium_stop_pct=25, min_expiry_days=7, max_expiry_days=45)
    if key == 'stock_intraday':
        return replace(Settings(), max_positions=5, max_entries_per_day=5, entry_end_minute=885,
                       min_expiry_days=0, max_expiry_days=35)
    return Settings()


def validate(c):
    for key, value in asdict(c).items():
        if not isinstance(value, (int, float, bool)) or not math.isfinite(value) or value < 0:
            raise ValueError(f'{key} must be finite and nonnegative')
        if type(getattr(Settings(), key)) is int and (type(value) is not int):
            raise ValueError(f'{key} must be an integer')
        if type(getattr(Settings(), key)) is bool and type(value) is not bool:
            raise ValueError(f'{key} must be a boolean')
    for key in ('lots', 'max_positions', 'max_entries_per_day', 'quote_max_age_seconds', 'signal_age_seconds',
                'max_holding_sessions', 'breakout_days', 'fast_ema_days', 'slow_ema_days', 'exit_ema_days',
                'atr_days', 'opening_range_bars', 'breakout_lookback'):
        if getattr(c, key) < 1: raise ValueError(f'{key} must be positive')
    if c.initial_capital <= 0 or not 0 < c.risk_pct <= 2: raise ValueError('Positive capital and risk up to 2% required')
    if not 0 < c.premium_stop_pct < 100 or c.stop_atr <= 0: raise ValueError('Positive protective stops required')
    if not 570 <= c.entry_start_minute < c.entry_end_minute < c.flat_minute <= 925:
        raise ValueError('Entry and square-off times must be ordered within the regular session')
    if c.min_expiry_days > c.max_expiry_days: raise ValueError('Expiry range is reversed')
    if c.fast_ema_days >= c.slow_ema_days: raise ValueError('Fast EMA length must be below slow EMA length')
    if c.oi_high_confidence_pct < c.oi_min_pct: raise ValueError('High-confidence OI must be at least the minimum OI')
    if min(c.supertrend_length,c.rsi_period,c.bb_length)<2 or c.warmup_bars<max(c.supertrend_length,c.rsi_period+1,c.bb_length):
        raise ValueError('Indicator lengths must be at least two and covered by the warmup')
    if not 0<=c.rsi_pe_max<c.rsi_ce_min<=100 or min(c.supertrend_factor,c.bb_deviation,c.premium_pct_of_spot)<=0:
        raise ValueError('Ordered RSI thresholds and positive Supertrend, Bollinger and premium settings required')
    if not 0 < c.strong_body_fraction <= 1 or not 0 < c.close_location_fraction <= 1:
        raise ValueError('Candle fractions must be in (0,1]')
    if c.pa_pivot_span < 1 or c.pa_range_bars < 5 or c.pa_lookback < max(c.pa_range_bars+1,2*c.pa_pivot_span+3):
        raise ValueError('Price-action lookback must cover the base and confirmed pivots')
    if min(c.pa_zone_atr,c.pa_break_atr,c.pa_range_max_pct)<=0:
        raise ValueError('Price-action tolerances must be positive')
    return c


def cost(entry, exit, qty, lots, c):
    exchange = (entry + exit) * qty * c.exchange_pct / 100
    sebi = (entry + exit) * qty * c.sebi_pct / 100
    brokerage = lots * c.brokerage_per_lot
    return (brokerage + exchange + sebi + exit * qty * c.stt_pct / 100
            + entry * qty * c.stamp_pct / 100 + (brokerage + exchange + sebi) * c.gst_pct / 100)


def fresh(q, now, c):
    from app.services.paper_execution import fresh as checked, observation
    observation(q,now)
    return checked(q,now,c.quote_max_age_seconds,report=True)


def contract_for(rows, side, spot, now, c, key):
    usable = []
    for row in rows:
        try:
            dte = (datetime.fromisoformat(row['expiry'][:10]).date() - now.date()).days
            if (row['option_type'] != side or not row.get('monthly') or not row.get('instrument_key')
                    or int(row['lot_size']) <= 0 or not 0 < float(row['tick_size']) or not 0 < float(row['strike'])
                    or not c.min_expiry_days <= dte <= c.max_expiry_days): continue
            if key == 'stock_intraday' and (row['expiry'][:7] != now.date().isoformat()[:7]
                    or not (row['strike'] > spot if side == 'CE' else row['strike'] < spot)): continue
            usable.append(row)
        except (ValueError, TypeError, KeyError): continue
    if not usable: return None
    expiry = min(r['expiry'] for r in usable)
    # Closest listed strike; equal distances favour ITM. Never invent delta values.
    return min((r for r in usable if r['expiry'] == expiry), key=lambda r:
               (abs(r['strike'] - spot), r['strike'] > spot if side == 'CE' else r['strike'] < spot))


def completed_15m(rows, now):
    slots = {}
    for r in rows:
        t = stamp(r['time'])
        if t + timedelta(minutes=5) > now or not 555 <= t.hour*60+t.minute < 930: continue
        start = t.replace(minute=(t.minute//15)*15, second=0, microsecond=0)
        slots.setdefault(start, {})[t] = r
    result = []
    for start, items in sorted(slots.items()):
        times = [start+timedelta(minutes=5*i) for i in range(3)]
        if start+timedelta(minutes=15) > now or not all(t in items for t in times): continue
        bars = [items[t] for t in times]
        result.append({'time':start.isoformat(), 'open':bars[0]['open'], 'high':max(b['high'] for b in bars),
                       'low':min(b['low'] for b in bars), 'close':bars[-1]['close'], 'volume':sum(b.get('volume',0) for b in bars)})
    return result


def evaluate(key, symbol, snap, now, c, holidays=()):
    if key=='nifty_supertrend':
        from .nifty_supertrend import evaluate as supertrend_signal
        return supertrend_signal(symbol,snap,now,c,holidays)
    row = {'symbol':symbol, 'book':key, 'scanner_id':BOOKS[key][0], 'status':'Pending', 'checks':{}, 'reasons':[],
           'version':VERSION, 'evaluated_at':now.isoformat()}
    def gate(name, passed, reason):
        row['checks'][name] = {'passed':passed, 'reason':reason}
        if passed is not True: row['reasons'].append(reason)
    if key == 'ema_refinement':
        ec = EmaSettings(opening_range_bars=c.opening_range_bars, breakout_lookback=c.breakout_lookback,
                         strong_body_fraction=c.strong_body_fraction, close_location_fraction=c.close_location_fraction,
                         max_index_stop_pct=c.max_index_stop_pct, max_signal_age_seconds=c.signal_age_seconds,
                         entry_start=time(c.entry_start_minute//60,c.entry_start_minute%60),
                         entry_end=time(c.entry_end_minute//60,c.entry_end_minute%60))
        signal = evaluate_signal(snap.get('bars',[]),now,ec)
        side = signal.get('side')
        row.update(side=side, baseline_signal=signal)
        gate('five_minute_signal',signal.get('status')=='candidate','Completed 5-minute close, EMA alignment and breakout/next-candle pullback must qualify')
        row['checks']['baseline_details'] = {'passed':signal.get('status')=='candidate','reason':'; '.join(signal.get('reasons',[])) or 'Base signal passed', 'details':signal.get('checks',{})}
        context = completed_15m(snap.get('bars',[]),now)
        fast = ema([r['close'] for r in context],9); slow = ema([r['close'] for r in context],21)
        f,s = fast[-1] if fast else None,slow[-1] if slow else None
        latest = context[-1] if context else {}
        aligned = f is not None and s is not None and ((latest['close']>f>s) if side=='CE' else (latest['close']<f<s) if side=='PE' else False)
        age = (now-stamp(latest['time'])-timedelta(minutes=15)).total_seconds() if latest else math.inf
        gate('completed_15m_context',aligned and 0<=age<900+c.signal_age_seconds,'Completed 15-minute close and EMA 9/21 must agree with the 5-minute direction')
        row.update(ema9=signal.get('ema9'),ema21=signal.get('ema21'),context_ema9=f,context_ema21=s,
                   context_time=latest.get('time'),signal_time=signal.get('bar_time'),cash_signal_close=signal.get('index_close'),
                   cash_stop=signal.get('index_stop'),cash_target=None,setup=signal.get('setup'))
    elif key == 'stock_intraday':
        sc = StockSettings(oi_min_pct=c.oi_min_pct,oi_high_confidence_pct=c.oi_high_confidence_pct,
            opening_extension_pct=c.opening_extension_pct,volume_filter=c.volume_filter,volume_min_ratio=c.volume_min_ratio,
            target_r=c.target_r,signal_age_seconds=c.signal_age_seconds)
        signal = stock_signal(symbol,snap,now,sc)
        row.update({k:v for k,v in signal.items() if k not in ('version','status')})
        gate('baseline_signal',signal['status']=='Qualified','Existing exact 09:20 OI, directional sector and completed 5-minute breakout/VWAP rules')
        if not c.volume_filter and 'volume' in row['checks']:row['checks']['volume']['required']=False
        row.update(cash_target=None,setup=signal.get('entry_mode'))
    else:
        bars = daily_bars(snap.get('daily',[]),now.date())
        required = max(c.slow_ema_days+1,c.breakout_days+1,c.atr_days+1)
        gate('history',len(bars)>=required,snap.get('error') or 'Completed daily history for channels, EMAs and ATR required')
        gate('fresh_session',bool(bars) and bars[-1]['time']==previous_session(now.date(),holidays).isoformat(),'Last daily candle must be the preceding completed exchange session')
        if not all(v['passed'] for v in row['checks'].values()): return row
        close = bars[-1]['close']; values=[b['close'] for b in bars]
        fast=ema(values,c.fast_ema_days)[-1];slow=ema(values,c.slow_ema_days)[-1]
        high=max(b['high'] for b in bars[-c.breakout_days-1:-1]);low=min(b['low'] for b in bars[-c.breakout_days-1:-1])
        side='CE' if close>high and close>fast>slow else 'PE' if close<low and close<fast<slow else None
        gate('price',close>c.min_price if key=='stock_swing' else True,'Stock must be above the minimum signal price')
        gate('daily_breakout',side is not None,'Daily close beyond prior 20-session channel and aligned EMA-50/200 trend')
        height=atr(bars,c.atr_days)
        gate('atr',height is not None and height>0,'Positive completed daily ATR required')
        row.update(side=side,signal_time=bars[-1]['time'],cash_signal_close=close,breakout_level=high if side=='CE' else low,
                   cash_stop=close-height*c.stop_atr*(1 if side=='CE' else -1) if side and height else None,cash_target=None,
                   fast_ema=fast,slow_ema=slow,atr=height,source_candles=bars[-required:],setup='Daily trend breakout')
    side=row.get('side')
    gate('direction',c.long_enabled if side=='CE' else c.short_enabled if side=='PE' else False,'CE buying enabled' if side=='CE' else 'PE buying enabled' if side=='PE' else 'No qualifying direction')
    # Disabled optional volume is informative, not a blocking check.
    blocking=[v for name,v in row['checks'].items() if not (name=='volume' and not c.volume_filter)]
    if blocking and all(v['passed'] is True for v in blocking):
        row.update(status='Qualified',reasons=[])
        if key in ('ema_refinement','stock_intraday'):row['source_candles']=copy.deepcopy(snap.get('bars',[]))
        row['setup_id']=ident(key,symbol,row['signal_time'],side,row.get('setup'))
        row['parameters']=asdict(c);row['settings_version']=ident(json.dumps(row['parameters'],sort_keys=True))
    elif key=='ema_refinement':
        row['reasons'].extend(r for r in signal.get('reasons',[]) if r not in row['reasons'])
    return row


def trading_sessions(start, end, holidays):
    n=0; day=start
    while day<end:
        day+=timedelta(days=1)
        if day.weekday()<5 and day.isoformat() not in holidays:n+=1
    return n


def expiry_exit_day(expiry, count, holidays):
    for _ in range(count):expiry=previous_session(expiry,holidays)
    return expiry


def mark(p, q, now):
    c=Settings(**p['parameters']); bid=executable(q,now,c,p['quantity'],1,False)
    p['quote_stale']=bid is None;p['price_stale']=bid is None
    if bid is not None:
        p.update(ltp=q.get('ltp',bid),last_price=q.get('ltp',bid),executable_bid=bid,daily_change_pct=q.get('daily_change_pct'),quote_at=q.get('quoted_at'))
        p['gross_pnl']=(bid-p['entry_price'])*p['quantity'];p['cost']=cost(p['entry_price'],bid,p['quantity'],p['lots'],c)
        p['net_pnl']=p['gross_pnl']-p['cost'];p['pnl_inr']=p['net_pnl']
        p['trade_return_pct']=(p['ltp']/p['entry_price']-1)*100
        p['executable_return_pct']=(bid/p['entry_price']-1)*100
        p['return_pct']=p['net_pnl']/(p['entry_price']*p['quantity'])*100
        p['change_pct']=p['trade_return_pct']
    return bid


def close(state,p,price,now,reason):
    p.update(status='closed',exit_at=now.isoformat(),exit_time=now.isoformat(),exit_price=price,exit_reason=reason,pending_exit_reason=None)
    mark(p,{'bid':price,'ask':price,'ltp':price,'bid_qty':p['quantity'],'ask_qty':p['quantity'],'quoted_at':now.isoformat()},now)
    state['open_positions'].remove(p);state['closed_trades'].append(p)
    state['events'].append({'id':ident(p['trade_id'],'closed'),'trade_id':p['trade_id'],'type':'closed','time':now.isoformat()})


def advance(key,state,snapshots,now,c=None,*,trading_day=True,holidays=()):
    if key not in BOOKS:raise ValueError('Unknown book')
    if key=='price_action':
        from .price_action import advance as price_action_advance
        return price_action_advance(state,snapshots,now,validate(c or defaults(key)),trading_day=trading_day,holidays=holidays)
    if key=='nifty_supertrend':
        from .nifty_supertrend import advance as supertrend_advance
        return supertrend_advance(state,snapshots,now,validate(c or defaults(key)),trading_day=trading_day,holidays=holidays)
    c=validate(c or defaults(key));now=stamp(now);state=copy.deepcopy(state or {})
    for k,v in [('setups',{}),('evaluations',{}),('open_positions',[]),('closed_trades',[]),('events',[])]:state.setdefault(k,v)
    clock=now.hour*60+now.minute;intraday=key in ('ema_refinement','stock_intraday')
    if not 555<=clock<930:return state
    for p in list(state['open_positions']):
        snap=snapshots.get(p['symbol'],{});pc=Settings(**p['parameters']);q=snap.get('option_quotes',{}).get(p['instrument_key'],{})
        bid=mark(p,q,now); observed=executable(q,now,pc,0,1,False);direction=1 if p['side']=='CE' else -1
        reason=p.get('pending_exit_reason');cash=snap.get('cash_quote',{});spot=cash.get('ltp') if fresh(cash,now,pc) else None
        if c.kill_switch:reason=reason or 'admin_kill_switch'
        if now.date()>=datetime.fromisoformat(p['expiry']).date():reason=reason or 'contract_expiry_exit'
        if observed is not None and observed<=p['premium_stop']:reason=reason or 'premium_protective_stop'
        if spot is not None:
            p['underlying_ltp']=spot
            if (spot-p['cash_stop'])*direction<=0:reason=reason or 'underlying_protective_stop'
            if p.get('cash_target') and (spot-p['cash_target'])*direction>=0:reason=reason or 'underlying_target_2r'
        if intraday:
            bars=[r for r in snap.get('bars',[]) if stamp(r['time'])>=stamp(p['entry_at']) and stamp(r['time'])+timedelta(minutes=5)<=now]
            allbars=[r for r in snap.get('bars',[]) if stamp(r['time'])+timedelta(minutes=5)<=now]
            ema21=ema([r['close'] for r in allbars],21)
            for r in bars:
                t=r['time']
                if p.get('processed_bar') and t<=p['processed_bar']:continue
                if (r['low']<=p['cash_stop'] if direction==1 else r['high']>=p['cash_stop']):reason=reason or 'underlying_protective_stop'
                elif p.get('cash_target') and (r['high']>=p['cash_target'] if direction==1 else r['low']<=p['cash_target']):reason=reason or 'underlying_target_2r'
                if key=='ema_refinement':
                    idx=next(i for i,b in enumerate(allbars) if b['time']==t);line=ema21[idx]
                    if line is not None and (r['close']-line)*direction<0:reason=reason or 'completed_ema21_close_exit'
                    prior=allbars[max(0,idx-3):idx]
                    if (r['close']-p['cash_entry'])*direction>=p['initial_cash_risk'] and prior:
                        trail=min(b['low'] for b in prior) if direction==1 else max(b['high'] for b in prior)
                        p['cash_stop']=max(p['cash_stop'],trail) if direction==1 else min(p['cash_stop'],trail)
                p['processed_bar']=t
            if p['entry_at'][:10]<now.date().isoformat() or clock>=pc.flat_minute:reason=reason or 'intraday_square_off'
        else:
            bars=daily_bars(snap.get('daily',[]),now.date())
            if bars and bars[-1]['time']==previous_session(now.date(),holidays).isoformat() and bars[-1]['time']>=p['entry_at'][:10]:
                line=ema([r['close'] for r in bars],pc.exit_ema_days)[-1]
                if line is not None and (bars[-1]['close']-line)*direction<0:reason=reason or 'completed_daily_ema_exit'
                if (bars[-1]['low']<=p['cash_stop'] if direction==1 else bars[-1]['high']>=p['cash_stop']):reason=reason or 'underlying_protective_stop'
            if trading_day and trading_sessions(stamp(p['entry_at']).date(),now.date(),holidays)>=pc.max_holding_sessions:reason=reason or 'maximum_holding_sessions'
            if trading_day and now.date()>=expiry_exit_day(datetime.fromisoformat(p['expiry']).date(),pc.exit_before_expiry_sessions,holidays):reason=reason or 'pre_expiry_exit_no_rollover'
        if reason:
            p['pending_exit_reason']=reason
            if bid is not None:
                p['underlying_exit']=spot
                close(state,p,bid,now,reason)
    state['equity']=c.initial_capital+sum(p['net_pnl'] for p in state['closed_trades'])+sum(p.get('net_pnl',0) for p in state['open_positions'])
    if not trading_day or now.weekday()>=5:
        state['updated_at']=now.isoformat();return state
    evaluations={};qualified=[]
    for symbol,snap in sorted(snapshots.items()):
        row=evaluate(key,symbol,snap,now,c,holidays);evaluations[symbol]=row
        if row['status']=='Qualified':
            existing=state['setups'].get(row['setup_id'])
            if existing:row=existing;evaluations[symbol]=row
            else:state['setups'][row['setup_id']]=row
            if row['status']=='Qualified':qualified.append((row,snap))
    state['evaluations']=evaluations
    qualified.sort(key=lambda pair:(-float(pair[0].get('oi_change_pct') or 0),pair[0]['symbol']))
    for row,snap in qualified:
        pc=Settings(**row['parameters'])
        def reject(name,reason,status='Rejected'):
            row.update(status=status,reasons=[reason]);row['checks'][name]={'passed':False,'reason':reason}
        if clock>=pc.entry_end_minute:reject('entry_window','Entry window missed; signal is never queued','Expired');continue
        if clock<pc.entry_start_minute or not c.enabled or c.kill_switch:continue
        row['consumed_at']=now.isoformat()
        if any(p['symbol']==row['symbol'] for p in state['open_positions']):reject('duplicate','One position per symbol in this book; signal consumed');continue
        if key!='ema_refinement' and any(p['symbol']==row['symbol'] and p['entry_at'][:10]==now.date().isoformat() for p in state['open_positions']+state['closed_trades']):reject('daily_limit','One entry per symbol per session; signal consumed');continue
        if len(state['open_positions'])>=c.max_positions:reject('capacity','Book capacity full; signal consumed, never queued');continue
        if sum(p['entry_at'][:10]==now.date().isoformat() for p in state['open_positions']+state['closed_trades'])>=c.max_entries_per_day:reject('daily_limit','Daily book entry limit reached; signal consumed');continue
        if any(p.get('price_stale') or p.get('pending_exit_reason') for p in state['open_positions']):reject('equity','Existing marks/exit unavailable; risk cannot be verified');continue
        cash=snap.get('cash_quote',{});spot=cash.get('ltp')
        if not fresh(cash,now,pc):reject('cash_quote','Fresh underlying quote required');continue
        direction=1 if row['side']=='CE' else -1
        if intraday and abs(spot/row['cash_signal_close']-1)*100>pc.entry_drift_pct:reject('drift','Underlying exceeds allowed signal-close drift');continue
        if not intraday and (spot-row['breakout_level'])*direction<=0:reject('breakout','Underlying no longer beyond daily breakout');continue
        contract=contract_for(snap.get('contracts',[]),row['side'],spot,now,pc,key)
        if not contract:reject('contract','Exact monthly contract, expiry window, strike, tick and lot size required');continue
        row['selected_contract']=copy.deepcopy(contract)
        q=snap.get('option_quotes',{}).get(contract['instrument_key'],{});qty=int(contract['lot_size'])*pc.lots
        ask=executable(q,now,pc,qty,1,True)
        if ask is None:reject('option_quote','Fresh two-sided option quote, permitted spread and whole-lot depth required');continue
        if not intraday and now.date()>=expiry_exit_day(datetime.fromisoformat(contract['expiry']).date(),pc.exit_before_expiry_sessions,holidays):reject('expiry','Too close to expiry for positional buying');continue
        stop=spot-pc.stop_atr*row['atr']*direction if not intraday else row['cash_stop']
        risk=(spot-stop)*direction
        if risk<=0 or stop<=0:reject('stop','Initial underlying stop is invalid');continue
        premium_stop=math.floor(ask*(1-pc.premium_stop_pct/100)/contract['tick_size'])*contract['tick_size']
        planned=(ask-premium_stop)*qty+cost(ask,premium_stop,qty,pc.lots,pc)
        equity=c.initial_capital+sum(p['net_pnl'] for p in state['closed_trades'])+sum(p.get('net_pnl',0) for p in state['open_positions'])
        funding=c.initial_capital+sum(p['net_pnl'] for p in state['closed_trades'])-sum(p['entry_price']*p['quantity']+p.get('cost',0) for p in state['open_positions'])
        if premium_stop<=0 or planned>max(0,equity)*pc.risk_pct/100:reject('planned_risk','Configured whole lots exceed the planned-loss budget including costs');continue
        if ask*qty+cost(ask,ask,qty,pc.lots,pc)>funding:reject('premium_funding','Insufficient funded premium capital');continue
        identity=ident(row['setup_id'],contract['instrument_key']);p={
            'id':identity,'trade_id':identity,'setup_id':row['setup_id'],'scanner_id':BOOKS[key][0],'book':key,
            'symbol':row['symbol'],'side':row['side'],'entry_type':'LONG','status':'open','entry_at':now.isoformat(),'entry_time':now.isoformat(),
            'entry_price':ask,'premium_stop':premium_stop,'stop_price':premium_stop,'cash_entry':spot,'cash_stop':stop,
            'cash_target':spot+direction*risk*pc.target_r if key=='stock_intraday' else None,'initial_cash_risk':risk,
            'contract':contract['contract'],'instrument_key':contract['instrument_key'],'strike':contract['strike'],'expiry':contract['expiry'],
            'lot_size':contract['lot_size'],'lots':pc.lots,'quantity':qty,'planned_risk':planned,'capital_at_entry':equity,
            'parameters':row['parameters'],'settings_version':row['settings_version'],'version':VERSION,
            'signal_at_entry':copy.deepcopy(row),'entry_quote':copy.deepcopy(q),'execution_basis':'observed option ask/bid',
            'cash_key':snap.get('cash_key'),'contract_selection':'current monthly first OTM' if key=='stock_intraday' else 'nearest monthly strike; equal-distance tie favours ITM'}
        mark(p,q,now);state['open_positions'].append(p);row.update(status='Entered',reasons=['Actual option ask recorded; single long option only'])
        row['checks']['execution']={'passed':True,'reason':'Quote, depth, risk, funding and capacity passed'}
        state['events'].append({'id':ident(identity,'opened'),'trade_id':identity,'type':'opened','time':now.isoformat()})
    state['equity']=c.initial_capital+sum(p['net_pnl'] for p in state['closed_trades'])+sum(p.get('net_pnl',0) for p in state['open_positions'])
    state.update(updated_at=now.isoformat(),version=VERSION,book=key)
    return state
