"""Deterministic trend lifecycle. No network calls or broker order submission."""
import copy
import hashlib
import json
import math
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta

from app.services.sr_rejection.engine import IST, atr, book, stamp

SCANNER = 'dailyTrendFutures'
VERSION = 'daily-trend-v1'


@dataclass(frozen=True)
class Settings:
    enabled: bool = True
    kill_switch: bool = False
    initial_capital: float = 2500000
    risk_pct: float = .5
    max_positions: int = 5
    max_per_sector: int = 2
    breakout_days: int = 55
    exit_days: int = 20
    ema_days: int = 200
    atr_days: int = 14
    stop_atr: float = 2
    min_price: float = 100
    entry_start_minute: int = 555
    entry_end_minute: int = 560
    rollover_minute: int = 915
    quote_max_age_seconds: int = 30
    spread_max_pct: float = .2
    estimated_margin_pct: float = 20
    margin_budget_pct: float = 60
    brokerage_per_lot: float = 500
    stt_pct: float = .05
    exchange_pct: float = .00183
    sebi_pct: float = .0001
    stamp_pct: float = .002
    gst_pct: float = 18
    long_enabled: bool = True
    short_enabled: bool = True


def validate(c):
    for k, v in asdict(c).items():
        if not isinstance(v, (bool, int, float)) or not math.isfinite(v): raise ValueError(f'{k} must be finite')
        if not isinstance(v, bool) and v < 0: raise ValueError(f'{k} cannot be negative')
    for k in ('max_positions','max_per_sector','breakout_days','exit_days','ema_days','atr_days','entry_start_minute','entry_end_minute','rollover_minute','quote_max_age_seconds'):
        if type(getattr(c,k)) is not int or getattr(c,k)<1: raise ValueError(f'{k} must be a positive integer')
    if not 555<=c.entry_start_minute<c.entry_end_minute<=600: raise ValueError('Entries must be within 09:15–10:00 IST')
    if not 555<=c.rollover_minute<930: raise ValueError('Rollover time must be inside the regular session')
    if not 0<c.risk_pct<=2 or not 0<c.stop_atr or c.initial_capital<=0: raise ValueError('Positive capital/ATR and risk up to 2% required')
    if not 0<c.estimated_margin_pct<=100 or not 0<c.margin_budget_pct<=100: raise ValueError('Margin percentages must be in (0,100]')
    if c.max_per_sector>c.max_positions: raise ValueError('Sector limit cannot exceed portfolio capacity')
    return c


def ident(*parts):
    return hashlib.sha256('|'.join(map(str,parts)).encode()).hexdigest()


def previous_session(day, holidays):
    day -= timedelta(days=1)
    for _ in range(20):
        if day.weekday()<5 and day.isoformat() not in holidays: return day
        day -= timedelta(days=1)
    raise ValueError('Exchange calendar unavailable')


def daily_bars(rows, before):
    result={}
    for r in rows:
        try:
            day=str(r['time'])[:10]
            datetime.fromisoformat(day)
            values={k:float(r[k]) for k in ('open','high','low','close')}
            if day>=before.isoformat() or any(not math.isfinite(v) or v<=0 for v in values.values()): continue
            if not values['low']<=min(values['open'],values['close'])<=max(values['open'],values['close'])<=values['high']:continue
            volume=float(r.get('volume') or 0)
            result[day]={'time':day,**values,'volume':volume if math.isfinite(volume) else 0}
        except (KeyError,ValueError,TypeError):continue
    return [result[d] for d in sorted(result)]


def signal(symbol,snap,now,c,holidays):
    bars=daily_bars(snap.get('daily',[]),now.date())
    checks={}
    def check(name,value,reason):checks[name]={'passed':bool(value),'reason':reason}
    check('history',len(bars)>=max(c.ema_days+1,c.breakout_days+1,c.atr_days+1,c.exit_days+1),'Sufficient completed cash OHLC for EMA, channels and ATR')
    check('fresh_session',bool(bars) and bars[-1]['time']==previous_session(now.date(),holidays).isoformat(),'Latest daily candle must be the preceding completed exchange session')
    check('sector',bool(snap.get('sector')) and snap['sector'].lower() not in ('unknown','unclassified'),'Verified sector required for concentration limit')
    if not all(v['passed'] for v in checks.values()):return None,checks
    last=bars[-1];values=[b['close'] for b in bars]
    ema=sum(values[:c.ema_days])/c.ema_days
    for v in values[c.ema_days:]:ema+=2/(c.ema_days+1)*(v-ema)
    high=max(b['high'] for b in bars[-c.breakout_days-1:-1]);low=min(b['low'] for b in bars[-c.breakout_days-1:-1])
    direction=1 if last['close']>high and last['close']>ema else -1 if last['close']<low and last['close']<ema else 0
    check('price',last['close']>c.min_price,'Signal close above minimum price')
    check('breakout',direction!=0,'Daily close strictly beyond the prior channel and on the same side of EMA')
    check('direction',c.long_enabled if direction==1 else c.short_enabled if direction==-1 else False,'Trade direction enabled')
    if not all(v['passed'] for v in checks.values()):return None,checks
    height=atr(bars,c.atr_days)
    if not height:return None,{**checks,'atr':{'passed':False,'reason':'Positive daily ATR required'}}
    params=asdict(c)
    return {'setup_id':ident(SCANNER,symbol,last['time'],direction),'symbol':symbol,'sector':snap['sector'],
        'side':'LONG' if direction==1 else 'SHORT','direction':direction,'signal_date':last['time'],
        'signal_close':last['close'],'breakout_level':high if direction==1 else low,'ema':ema,'atr':height,
        'score':abs(last['close']-(high if direction==1 else low))/height,'checks':checks,
        'source_candles':bars,'signal_basis':'cash_daily','timeframe':'daily','version':VERSION,
        'parameters':params,'settings_version':ident(json.dumps(params,sort_keys=True)),
        'status':'Watching','reason':'Qualified completed daily breakout; next-session futures entry only'},checks


def costs(entry,exit,quantity,lots,c):
    """Round-trip brokerage PLUS statutory charges; sell-side STT is directional."""
    buy,sell=entry,exit
    # Caller swaps prices for a short: sell entry, buy exit.
    exchange=(buy+sell)*quantity*c.exchange_pct/100
    sebi=(buy+sell)*quantity*c.sebi_pct/100
    brokerage=lots*c.brokerage_per_lot
    return brokerage+exchange+sebi+sell*quantity*c.stt_pct/100+buy*quantity*c.stamp_pct/100+(brokerage+exchange+sebi)*c.gst_pct/100


def trade_cost(p,exit):
    c=Settings(**p['parameters'])
    return costs(p['entry_price'],exit,p['quantity'],p['lots'],c) if p['direction']==1 else costs(exit,p['entry_price'],p['quantity'],p['lots'],c)


def close(state,p,price,now,reason):
    p.update(status='closed',exit_at=now.isoformat(),exit_price=price,exit_reason=reason,ltp=price,last_price=price,pending_exit_reason=None)
    p['gross_pnl']=(price-p['entry_price'])*p['direction']*p['quantity'];p['cost']=trade_cost(p,price)
    p['net_pnl']=p['gross_pnl']-p['cost'];p['pnl_inr']=p['net_pnl'];p['trade_return_pct']=(price/p['entry_price']-1)*100*p['direction']
    state['open_positions'].remove(p);state['closed_trades'].append(p)
    state['events'].append({'id':ident(p['trade_id'],'closed'),'type':'closed','trade_id':p['trade_id'],'time':now.isoformat()})


def mark(p,q,now):
    c=Settings(**p['parameters']);price=book(q,now,c,p['quantity'],p['direction'],False)
    p['price_stale']=price is None
    if price is not None:
        p.update(ltp=q.get('ltp',price),last_price=q.get('ltp',price),executable_price=price,daily_change_pct=q.get('daily_change_pct'))
        p['gross_pnl']=(price-p['entry_price'])*p['direction']*p['quantity'];p['cost']=trade_cost(p,price)
        p['net_pnl']=p['gross_pnl']-p['cost'];p['pnl_inr']=p['net_pnl'];p['trade_return_pct']=(price/p['entry_price']-1)*100*p['direction']
    return price


def position(setup,contract,fill,lots,stop,now,**extra):
    p={'trade_id':ident(setup['setup_id'],contract['instrument_key']), 'setup_id':setup['setup_id'],
       'symbol':setup['symbol'],'sector':setup['sector'],'side':setup['side'],'direction':setup['direction'],
       'status':'open','entry_at':now.isoformat(),'entry_price':fill,'stop_price':stop,'initial_stop':stop,
       'lots':lots,'lot_size':contract['lot_size'],'quantity':lots*contract['lot_size'],'contract':contract,
       'futures_contract':contract['contract'],'futures_instrument_key':contract['instrument_key'],'futures_expiry':contract['expiry'],
       'parameters':setup['parameters'],'settings_version':setup['settings_version'],'version':VERSION,
       'signal_at_entry':copy.deepcopy(setup),'signal_basis':'cash_daily','timeframe':'daily','execution_basis':'futures',**extra}
    return p


def advance(state,snapshots,now,c=Settings(),*,holidays=(),trading_day=True):
    validate(c);state=copy.deepcopy(state or {})
    for k,v in [('setups',{}),('open_positions',[]),('closed_trades',[]),('events',[]),('evaluations',{})]:state.setdefault(k,v)
    clock=now.hour*60+now.minute
    if not 540<=clock<930:return state
    if clock<555:
        # Daily watchlist warms from 09:00. Execution remains regular-session only.
        if trading_day:
            for symbol,snap in snapshots.items():
                setup,checks=signal(symbol,snap,now,c,holidays)
                state['evaluations'][symbol]={'symbol':symbol,'checks':checks,'status':'Qualified' if setup else 'Not qualified'}
                if setup:state['setups'].setdefault(setup['setup_id'],setup)
        state['updated_at']=now.isoformat()
        return state
    # Exits and rollover remain active when new entries are disabled.
    for p in list(state['open_positions']):
        snap=snapshots.get(p['symbol'],{});frozen=Settings(**p['parameters']);q=snap.get('quotes',{}).get(p['futures_instrument_key'],{})
        price=mark(p,q,now);bars=daily_bars(snap.get('daily',[]),now.date())
        fresh_daily=trading_day and bool(bars) and bars[-1]['time']==previous_session(now.date(),holidays).isoformat()
        channel_exit=False
        if fresh_daily and len(bars)>frozen.exit_days:
            channel=min(b['low'] for b in bars[-frozen.exit_days-1:-1]) if p['direction']==1 else max(b['high'] for b in bars[-frozen.exit_days-1:-1])
            channel_exit=bars[-1]['close']<channel if p['direction']==1 else bars[-1]['close']>channel
            p.update(exit_channel_cash=channel,exit_channel_date=bars[-1]['time'])
        observed=book(q,now,frozen,0,p['direction'],False)
        reason='admin_kill_switch' if c.kill_switch else 'protective_stop' if observed is not None and (observed-p['stop_price'])*p['direction']<=0 else 'daily_channel_exit' if channel_exit else p.get('pending_exit_reason')
        if reason:
            if price is None:p['pending_exit_reason']=reason
            else:close(state,p,price,now,reason)
            continue
        if not trading_day:continue
        expiry=datetime.fromisoformat(p['futures_expiry']).date();roll_day=previous_session(expiry,holidays)
        if now.date()>expiry:p['pending_exit_reason']='expired_contract_quote_required';continue
        if now.date()<roll_day or now.date()==roll_day and clock<frozen.rollover_minute:continue
        next_contract=next((r for r in snap.get('contracts',[]) if r['expiry']>p['futures_expiry']),None)
        if not next_contract or price is None:p['rollover_status']='Pending · executable quotes for both contracts required';continue
        lots=p['quantity']//next_contract['lot_size'];quantity=lots*next_contract['lot_size']
        if lots<1:
            close(state,p,price,now,'rollover_lot_size_incompatible')
            continue
        nq=snap.get('quotes',{}).get(next_contract['instrument_key'],{})
        new=book(nq,now,frozen,quantity,p['direction'],True) if lots else None
        if new is None:p['rollover_status']='Pending · next contract whole-lot depth/quote unavailable';continue
        setup=copy.deepcopy(p['signal_at_entry']);setup.update(setup_id=ident(p['setup_id'],'roll',next_contract['instrument_key']),status='Entered',reason='Rollover of continuing daily trend',rolled_from=p['trade_id'])
        raw_stop=p['stop_price']+new-price;tick=float(next_contract.get('tick_size') or 0)
        if not math.isfinite(tick) or tick<=0:p['rollover_status']='Pending · verified next-contract tick required';continue
        translated=round((math.floor(raw_stop/tick) if p['direction']==1 else math.ceil(raw_stop/tick))*tick,8)
        close(state,p,price,now,'rollover');state['setups'][setup['setup_id']]=setup
        newp=position(setup,next_contract,new,lots,translated,now,rolled_from=p['trade_id'],root_trade_id=p.get('root_trade_id',p['trade_id']))
        mark(newp,nq,now);state['open_positions'].append(newp)
        state['events'].append({'id':ident(newp['trade_id'],'opened'),'type':'opened','trade_id':newp['trade_id'],'time':now.isoformat()})
    # Mark all existing risk before deriving the next entry budget.
    equity=c.initial_capital+sum(p['net_pnl'] for p in state['closed_trades'])+sum(p.get('net_pnl',0) for p in state['open_positions'])
    state['equity']=equity;state['initial_capital']=c.initial_capital
    if not trading_day:
        state['updated_at']=now.isoformat()
        return state
    held={p['symbol'] for p in state['open_positions']};qualified=[]
    for symbol,snap in snapshots.items():
        setup,checks=signal(symbol,snap,now,c,holidays);state['evaluations'][symbol]={'symbol':symbol,'checks':checks,'status':'Qualified' if setup else 'Not qualified'}
        if not setup:continue
        existing=state['setups'].setdefault(setup['setup_id'],setup)
        if existing['status']=='Watching':qualified.append((existing,snap))
    # Stable, ATR-normalized breakout ranking resolves same-session contention.
    qualified.sort(key=lambda pair:(-pair[0]['score'],pair[0]['symbol']))
    for setup,snap in qualified:
        frozen=Settings(**setup['parameters'])
        def block(reason,status='Rejected'):
            setup.update(status=status,reason=reason)
        if clock>=frozen.entry_end_minute:block('Next-session entry window missed; no delayed fill','Expired');continue
        if clock<frozen.entry_start_minute:continue
        if not c.enabled or c.kill_switch:continue
        if setup['symbol'] in held:block('One position per symbol; trigger consumed');continue
        if len(state['open_positions'])>=c.max_positions:block('Portfolio capacity full; trigger consumed, never queued');continue
        if sum(p['sector']==setup['sector'] for p in state['open_positions'])>=c.max_per_sector:block('Sector capacity full; trigger consumed');continue
        if any(p.get('price_stale') or p.get('pending_exit_reason') for p in state['open_positions']):setup['reason']='Existing position marks/exit unavailable; equity risk cannot be verified';continue
        contracts=snap.get('contracts',[])
        contract=next((r for r in contracts if now.date()<previous_session(datetime.fromisoformat(r['expiry']).date(),holidays) or now.date()==previous_session(datetime.fromisoformat(r['expiry']).date(),holidays) and clock<frozen.rollover_minute),None)
        if not contract:setup['reason']='Tradable monthly contract unavailable';continue
        q=snap.get('quotes',{}).get(contract['instrument_key'],{});lot=contract['lot_size']
        fill=book(q,now,frozen,lot,setup['direction'],True)
        if fill is None:setup['reason']='Fresh two-sided quote, spread and whole-lot depth required';continue
        cash=snap.get('cash_quote',{});cash_value=cash.get('ltp')
        try:cash_fresh=0<cash_value and 0<=(now-stamp(cash['quoted_at'])).total_seconds()<=frozen.quote_max_age_seconds
        except (ValueError,TypeError,KeyError):cash_fresh=False
        if not cash_fresh:setup['reason']='Fresh cash quote required to verify breakout and freeze basis';continue
        if (cash_value-setup['breakout_level'])*setup['direction']<=0:block('Opening price no longer beyond breakout boundary');continue
        tick=float(contract.get('tick_size') or 0)
        if not math.isfinite(tick) or tick<=0:setup['reason']='Verified futures tick size required';continue
        distance=frozen.stop_atr*setup['atr'];raw_stop=fill-distance*setup['direction']
        stop=round((math.floor(raw_stop/tick) if setup['direction']==1 else math.ceil(raw_stop/tick))*tick,8)
        distance=abs(fill-stop)
        if stop<=0:block('Invalid translated protective stop');continue
        per_lot=distance*lot+(costs(fill,stop,lot,1,frozen) if setup['direction']==1 else costs(stop,fill,lot,1,frozen))
        budget=max(0,equity)*frozen.risk_pct/100;lots=math.floor(budget/per_lot)
        used=sum(p['entry_price']*p['quantity']*Settings(**p['parameters']).estimated_margin_pct/100 for p in state['open_positions'])
        available=max(0,equity*c.margin_budget_pct/100-used)
        lots=min(lots,math.floor(available/(fill*lot*frozen.estimated_margin_pct/100)))
        if lots<1:block('One lot exceeds planned-risk or estimated-margin budget');continue
        fill=book(q,now,frozen,lots*lot,setup['direction'],True)
        if fill is None:setup['reason']='Insufficient displayed depth for risk-sized whole lots';continue
        p=position(setup,contract,fill,lots,stop,now,cash_at_entry=cash_value,basis_at_entry=fill-cash_value,planned_risk=per_lot*lots,capital_at_entry=equity)
        mark(p,q,now);state['open_positions'].append(p);held.add(setup['symbol'])
        setup.update(status='Entered',reason='Observed futures quote filled within the next-session window')
        state['events'].append({'id':ident(p['trade_id'],'opened'),'type':'opened','trade_id':p['trade_id'],'time':now.isoformat()})
    for setup in state['setups'].values():
        if setup['status']=='Watching' and setup['signal_date']<previous_session(now.date(),holidays).isoformat():setup.update(status='Expired',reason='Signal belongs to an earlier session')
    state['equity']=c.initial_capital+sum(p['net_pnl'] for p in state['closed_trades'])+sum(p.get('net_pnl',0) for p in state['open_positions'])
    state['updated_at']=now.isoformat()
    return state
