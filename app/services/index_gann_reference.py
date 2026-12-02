"""Compact, stored-candle Gann references. No broker, calendar or replay work."""
from datetime import datetime,time,timedelta
from sqlalchemy import select,func
from .analysis_cache import ReadCache
from .market_data_store import IST

CACHE=ReadCache(3,name='index-gann-reference')
KEYS={'NIFTY':'NSE_INDEX|Nifty 50','BANKNIFTY':'NSE_INDEX|Nifty Bank'}


def calculate(rows, expected):
    from .gann_research.calculations import clean_bars,features,VERSION
    if len(rows)<30:return {'status':'unavailable','reason':'At least 30 completed daily candles are required.'}
    frame=clean_bars(rows)
    _,gann,_=features(frame)
    if not gann:return {'status':'unavailable','reason':'No confirmed swing anchor in the stored daily history.'}
    as_of=str(frame.date.iloc[-1])
    return {'status':'ok','support':gann.get('support'),'resistance':gann.get('resistance'),
        'as_of':as_of,'expected_session':str(expected),'stale':as_of<str(expected),
        'anchor':{key:gann['anchor'].get(key) for key in ('date','confirmed_at','kind','price')},
        'calculation_version':VERSION,'basis':'Completed daily candles · confirmed swing anchor'}


def read(symbol, *, now=None,factory=None):
    if symbol not in KEYS:return {'status':'unavailable','reason':'Gann references support Nifty 50 and Bank Nifty.'}
    from .market_archive.reader import session_factory
    from .cash_daily_history import completed_exchange_session
    from .candle_projection import ready
    from app.models import QueryableCandle as Candle
    now=now or datetime.now(IST);end=completed_exchange_session(now,allow_network=False)
    start=datetime.combine(end-timedelta(days=666),time.min,IST)
    through=datetime.combine(end+timedelta(days=1),time.min,IST)
    with (factory or session_factory())() as db:
        if not ready(db):return {'status':'unavailable','reason':'Stored daily candle projection is preparing.'}
        filters=(Candle.instrument_key==KEYS[symbol],Candle.interval=='day',Candle.bar_time>=start,Candle.bar_time<through)
        count,version=db.execute(select(func.count(),func.max(Candle.updated_at)).where(*filters)).one()
        if not count:return {'status':'unavailable','reason':'No completed daily index candles are stored.'}
        def build():
            rows=db.scalars(select(Candle).where(*filters).order_by(Candle.bar_time).limit(700)).all()
            return calculate([{'date':r.bar_time.astimezone(IST).date().isoformat(),
                **{key:float(getattr(r,key)) for key in ('open','high','low','close')},'volume':float(r.volume or 0)} for r in rows],end)
        return CACHE.get((symbol,str(end)),(count,str(version)),build,ttl=60)
