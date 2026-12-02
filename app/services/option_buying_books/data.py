"""Read-only shared market adapters. History is warmed outside snapshot requests."""
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from functools import lru_cache

from .engine import IST, contract_for, evaluate, previous_session
from app.services.daily_trend.data import quotes, history, catalogue as stock_catalogue, _DAILY

_ATTEMPTS = {}


@lru_cache(maxsize=800)
def contracts(symbol, day, monthly_only=True):
    from app.services.futures_dashboard import _derivative_rows, _contract_kind, _instrument_key, _lot_size, _strike, _contract_label
    rows = [(expiry,row) for expiry,row in _derivative_rows(symbol,datetime.fromisoformat(day).date())
            if row.get('segment')=='NSE_FO']
    monthly = {expiry for expiry, row in rows if 'FUT' in _contract_kind(row)}
    result = []
    for expiry, row in rows:
        kind = _contract_kind(row); side = 'CE' if 'CE' in kind else 'PE' if 'PE' in kind else None
        if not side or monthly_only and expiry not in monthly: continue
        result.append({'instrument_key':_instrument_key(row), 'contract':_contract_label(row,symbol,expiry,side,_strike(row)),
                       'option_type':side, 'strike':_strike(row), 'lot_size':_lot_size(row), 'expiry':expiry.isoformat(),
                       'tick_size':float(row.get('tick_size') or 0)/100, 'monthly':expiry in monthly})
    return result


def key_for(symbol):
    if symbol == 'NIFTY':return 'NSE_INDEX|Nifty 50'
    if symbol == 'BANKNIFTY':return 'NSE_INDEX|Nifty Bank'
    from app.services.fetcher import get_instrument_key
    return get_instrument_key(symbol)


def load_inputs(key, state, now, c):
    if key=='price_action':
        from .price_action_data import load_inputs as price_action_inputs
        return price_action_inputs(state,now,c)
    if key=='nifty_supertrend':
        from .nifty_supertrend_data import load_inputs as supertrend_inputs
        return supertrend_inputs(state,now,c)
    from app.services.market_data_store import register_state
    register_state(state)
    from app.services.upstox_client import UpstoxClient
    from app.services.monthly_options_data import market_calendar
    client=UpstoxClient();client.history_resolution_seconds=300
    if not client.is_authenticated():raise ValueError('Connect Upstox for exact option contracts, candles and executable quotes')
    try:holidays=market_calendar(client,now)
    except Exception as exc:raise ValueError('Exchange calendar unavailable; new entries paused') from exc
    trading=now.weekday()<5 and now.date().isoformat() not in holidays
    held=state.get('open_positions',[])
    if now.weekday()>=5 or now.date().isoformat() in holidays:return {},False,holidays
    inputs={}
    if key=='ema_refinement':
        from app.services.nifty_ema_option_service import _market_input
        bars,_,error=_market_input(now)
        inputs={'NIFTY':{'cash_key':key_for('NIFTY'),'bars':bars,'error':error}}
    elif key=='stock_intraday':
        from app.services.stock_option_intra.data import load_inputs as baseline
        from app.services.stock_option_intra.engine import Settings as BaselineSettings
        if now.hour*60+now.minute>=560:
            inputs=baseline(state,now,BaselineSettings(oi_min_pct=c.oi_min_pct,oi_high_confidence_pct=c.oi_high_confidence_pct,
                opening_extension_pct=c.opening_extension_pct,volume_filter=c.volume_filter,volume_min_ratio=c.volume_min_ratio))
            inputs={s:{**snap,'cash_key':key_for(s)} for s,snap in inputs.items()}
    else:
        prev=previous_session(now.date(),holidays)
        meta={s:{'cash_key':key_for(s)} for s in ('NIFTY','BANKNIFTY')} if key=='index_swing' else dict(stock_catalogue(str(now.date())))
        for p in held:meta.setdefault(p['symbol'],{'cash_key':p.get('cash_key') or key_for(p['symbol'])})
        def one(item):
            symbol,m=item;result={'cash_key':m['cash_key'],'daily':[]}
            try:
                # Every symbol may reuse completed PostgreSQL/disk history.
                # The live reader never starts a download or spends backfill
                # allowance, even on the first cycle after a restart.
                result['daily']=history(client,m['cash_key'],prev,allow_download=False)
            except Exception as exc:
                from app.services.stock_option_intra.research_data import live_failure
                result['error']=str(exc) if isinstance(exc,ValueError) and (str(exc).startswith('PostgreSQL daily history warming') or str(exc)=='Waiting for latest completed cash OHLC') else live_failure(exc,stage='Stock Swing completed cash OHLC')
                if getattr(exc,'detail',None):result['error_detail']=exc.detail
            return symbol,result
        with ThreadPoolExecutor(max_workers=2,thread_name_prefix='option-swing-history') as pool:inputs=dict(pool.map(one,sorted(meta.items())))
    for p in held:inputs.setdefault(p['symbol'],{'cash_key':p.get('cash_key'),'bars':[],'daily':[]})
    # Fetch current underlying quotes AFTER backfills. Only qualified contracts
    # and held exact contracts need premium BBO, avoiding full-chain quote polls.
    cash=quotes(client,[s.get('cash_key') for s in inputs.values()])
    observed=datetime.now(IST);wanted={p['instrument_key'] for p in held}
    for symbol,snap in inputs.items():
        snap['cash_quote']=cash.get(snap.get('cash_key'),{})
        snap['contracts']=[]
        if not trading:continue
        row=evaluate(key,symbol,snap,observed,c,holidays)
        if row['status']!='Qualified':continue
        try:
            snap['contracts']=contracts(symbol,str(now.date()))
            contract=contract_for(snap['contracts'],row['side'],snap['cash_quote'].get('ltp',0),observed,c,key)
            if contract:wanted.add(contract['instrument_key'])
        except Exception:snap['error']='Monthly option catalog unavailable; no substitute contract used'
    premiums=quotes(client,wanted)
    for snap in inputs.values():snap['option_quotes']=premiums
    return inputs,trading,holidays


def held_only(state, now):
    """Input failure must not disable a held option's premium or time exit."""
    if state.get('book')=='nifty_supertrend':
        from .nifty_supertrend_data import held_only as supertrend_held
        return supertrend_held(state,now)
    from app.services.upstox_client import UpstoxClient
    client=UpstoxClient();held=state.get('open_positions',[])
    latest=quotes(client,[p['instrument_key'] for p in held]+[p.get('cash_key') for p in held]) if held else {}
    return {p['symbol']:{'cash_key':p.get('cash_key'),'cash_quote':latest.get(p.get('cash_key'),{}),
        'option_quotes':{p['instrument_key']:latest.get(p['instrument_key'],{})},'error':'Signal inputs unavailable; new entries paused'} for p in held}


def prepare_swing_history(key,now,*,allow_download=True,recovery=None):
    """Bounded overnight cash history only; no quotes, evaluations or fills."""
    from app.services.upstox_client import UpstoxClient
    from app.services.monthly_options_data import market_calendar
    from app.services.market_archive.history_download import window
    from app.services.broker_request_control import HISTORY_BACKFILL
    from app.services.stock_option_intra.research_data import live_failure,rate_limit_state
    if key not in {'index_swing','stock_swing'}:raise ValueError('Only positional books prepare daily history')
    client=UpstoxClient();client.budget_family=HISTORY_BACKFILL
    if not client.is_authenticated():return {'state':'waiting_login','error':'Connect Upstox to resume automatic cash-history preparation.'}
    holidays=market_calendar(client,now);_,previous=window(now,holidays)
    meta={s:{'cash_key':key_for(s)} for s in ('NIFTY','BANKNIFTY')} if key=='index_swing' else dict(stock_catalogue(str(now.date())))
    # Hydrate the entire local universe before choosing a bounded download
    # batch. An in-memory cold start is not evidence that PostgreSQL is empty.
    for symbol,m in sorted(meta.items()):
        if (m['cash_key'],str(previous)) in _DAILY:continue
        try:history(client,m['cash_key'],previous,allow_download=False)
        except ValueError as exc:
            if not str(exc).startswith('PostgreSQL daily history warming'):raise
    cold=[s for s,m in meta.items() if (m['cash_key'],str(previous)) not in _DAILY]
    cold.sort(key=lambda s:(_ATTEMPTS.get((meta[s]['cash_key'],str(previous)),0),s))
    errors=[];limit=recovery if not allow_download else None
    # One worker shares this cache with Daily Trend and live option readers.
    # A systemic denial stops this batch immediately, rather than all stocks.
    for symbol in cold[:12] if allow_download else []:
        instrument=meta[symbol]['cash_key'];_ATTEMPTS[(instrument,str(previous))]=time.monotonic()
        try:history(client,instrument,previous)
        except Exception as exc:
            errors.append({'symbol':symbol,'instrument_key':instrument,'reason':live_failure(exc,stage='Positional cash history')})
            limit=rate_limit_state(exc,now)
            if limit or getattr(exc,'fatal',False):break
    complete=sum((m['cash_key'],str(previous)) in _DAILY for m in meta.values())
    if complete==len(meta):limit=None
    return {'state':'prepared' if complete==len(meta) else 'provider_cooldown' if limit and limit['source']=='provider_cooldown' else 'waiting_budget' if limit else 'waiting_provider' if errors else 'catching_up',
        'checked_at':now.isoformat(),'reference_session':str(previous),'completed':complete,'total':len(meta),'pending':len(meta)-complete,
        'issues':errors[:5],'rate_limit':limit,'retry_at':limit['retry_at'] if limit else None,
        'error':None if not limit else (errors[-1]['reason'] if errors else 'Historical downloads are waiting for shared request capacity. Stored daily candles remain readable and live quote monitoring continues.')}
