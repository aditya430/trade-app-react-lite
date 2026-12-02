"""One shared spot candle stream; no new historical download loop or UI I/O."""
from datetime import datetime,timedelta

from .nifty_supertrend import SPOT_KEY,evaluate
from .engine import IST,previous_session,stamp


def source(now,holidays):
    from app.db import SessionLocal
    from app.services.candle_projection import read
    from app.services.price_analysis import aggregate
    from app.services.market_data_store import STORE
    STORE.demand([SPOT_KEY],consumer='nifty-supertrend',priority=110)
    first=(now-timedelta(days=14)).replace(hour=0,minute=0,second=0,microsecond=0)
    # Retained complete 5m bars work after raw-minute retention. Current complete
    # minutes from the shared stream bridge the archive writer's short delay.
    # 5m-only: stored 1-minute rows are no longer read; only today's live 1m
    # stream is aggregated in memory into complete 5m bars.
    rows=read(SPOT_KEY,['5minute','5minute_complete'],first,now,factory=SessionLocal,limit=10000)
    rows += [('1minute',row) for row in STORE.candles(SPOT_KEY,now.date(),complete=True)]
    bars=[{**b,'time':b['ts'].isoformat()} for b in aggregate(rows,5,now)]
    for b in bars:b.pop('ts',None)
    prior=previous_session(now.date(),holidays)
    begin=datetime.combine(prior,datetime.min.time(),IST)
    daily=read(SPOT_KEY,['day'],begin,begin+timedelta(days=1),factory=SessionLocal,limit=5)
    previous=None
    if daily:
        row=max(daily,key=lambda item:stamp(item[1][0]))[1]
        previous={'date':prior.isoformat(),'time':row[0],'open':row[1],'high':row[2],'low':row[3],'close':row[4]}
    return {'cash_key':SPOT_KEY,'bars':bars,'previous_daily':previous,
            'source':'shared_completed_postgres_and_stream','error':None if bars and previous else 'Completed NIFTY spot candles / previous-session OHLC are preparing; no substitute data'}


def load_inputs(state,now,c):
    from app.services.upstox_client import UpstoxClient
    from app.services.monthly_options_data import _quotes,market_calendar
    from app.services.market_data_store import register_state
    from .data import contracts
    register_state(state)
    client=UpstoxClient()
    if not client.is_authenticated():raise ValueError('Connect Upstox for exact NIFTY option quotes')
    holidays=market_calendar(client,now)
    trading=now.weekday()<5 and now.date().isoformat() not in holidays
    if not trading:return {},False,holidays
    snap=source(now,holidays);held=state.get('open_positions',[])
    client.execution_quote_requirements={p['instrument_key']:{'side':'sell','quantity':p['quantity']}
        for p in held if p['expiry'][:10]>=now.date().isoformat()}
    cash=_quotes(client,[SPOT_KEY]);snap['cash_quote']=cash.get(SPOT_KEY,{})
    snap['contracts']=[];wanted=set(client.execution_quote_requirements)
    row=evaluate('NIFTY',snap,now,c,holidays);clock=now.hour*60+now.minute
    consumed=(state.get('setups',{}).get(row.get('setup_id')) or {}).get('consumed_at')
    # No chain-wide polling when flat signals do not qualify, while a position
    # is already held, after consumption, or outside the entry window.
    if c.enabled and not c.kill_switch and not held and not consumed and c.entry_start_minute<=clock<c.entry_end_minute and row['status']=='Qualified':
        listed=[r for r in contracts('NIFTY',str(now.date()),False) if r['expiry'][:10]>now.date().isoformat() and r['option_type']==row['side']]
        if listed:
            expiry=min(r['expiry'] for r in listed)
            snap['contracts']=[r for r in listed if r['expiry']==expiry]
            for r in snap['contracts']:
                wanted.add(r['instrument_key'])
                client.execution_quote_requirements[r['instrument_key']]={'side':'buy','quantity':int(r['lot_size'])*c.lots}
    snap['option_quotes']=_quotes(client,wanted)
    return {'NIFTY':snap},True,holidays


def held_only(state,now):
    from app.services.upstox_client import UpstoxClient
    from app.services.monthly_options_data import _quotes
    held=state.get('open_positions',[])
    if not held:return {}
    client=UpstoxClient();client.market_stream_priority=120
    client.execution_quote_requirements={p['instrument_key']:{'side':'sell','quantity':p['quantity']}
        for p in held if p['expiry'][:10]>=now.date().isoformat()}
    keys=[SPOT_KEY,*client.execution_quote_requirements]
    latest=_quotes(client,keys)
    return {'NIFTY':{'cash_key':SPOT_KEY,'cash_quote':latest.get(SPOT_KEY,{}),'option_quotes':latest,
        'bars':[],'error':'Signal history unavailable; stored stop, current-price and square-off protection remain active'}}
