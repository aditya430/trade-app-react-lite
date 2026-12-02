"""Bounded recovery of index display data from existing PostgreSQL observations.

This never polls a provider, runs strategies, or feeds execution gates.
"""
from datetime import datetime,timedelta,timezone
import json
from sqlalchemy import select,func
from app.models import MarketArchiveEvent as Event,MarketArchivePayload as Payload,QueryableCandle as Candle
from .analysis_cache import ReadCache
from .index_display_snapshots import canonical,overview_fields,usable
from .market_data_store import IST

CACHE=ReadCache(3,name='index-display-recovery')
KEYS={'NIFTY':'NSE_INDEX|Nifty 50','BANKNIFTY':'NSE_INDEX|Nifty Bank','SENSEX':'BSE_INDEX|SENSEX'}


def read(symbol, *, factory=None,now=None):
    from .market_archive.reader import session_factory,payload_bytes
    from .candle_projection import ready
    symbol=canonical(symbol)
    if symbol not in KEYS:return {}
    now=now or datetime.now(IST);key=KEYS[symbol]
    with (factory or session_factory())() as db:
        # At most three own-index chains, each bounded to 2 MB. Skip multipart
        # application snapshots; recovering a view must not decode whole books.
        events=db.execute(select(Event,Payload.raw_bytes).join(Payload,Payload.sha256==Event.payload_sha).where(
            Event.kind=='option_chain',Event.instrument_key==key,Event.observed_at<=now,Event.received_at<=now,
            Payload.raw_bytes<=2*1024*1024).order_by(Event.received_at.desc(),Event.event_id.desc()).limit(3)).all()
        candles_ready=ready(db)
        filters=(Candle.instrument_key==key,Candle.interval=='5minute',Candle.bar_time>=now-timedelta(days=35),
            Candle.bar_time<=now-timedelta(minutes=5))
        daily_filters=(Candle.instrument_key==key,Candle.interval=='day',Candle.bar_time>=now-timedelta(days=666),
            Candle.bar_time<datetime.combine(now.astimezone(IST).date(),datetime.min.time(),IST))
        intraday_version=db.execute(select(func.count(),func.max(Candle.updated_at)).where(*filters)).one() if candles_ready else (0,None)
        interval='5minute';bar_minutes=5
        if candles_ready and intraday_version[0]<150:
            minute_filters=(Candle.instrument_key==key,Candle.interval=='1minute',Candle.bar_time>=now-timedelta(days=35),
                Candle.bar_time<=now-timedelta(minutes=1))
            minute_version=db.execute(select(func.count(),func.max(Candle.updated_at)).where(*minute_filters)).one()
            if minute_version[0]>=750 or not intraday_version[0] and minute_version[0]:
                filters=minute_filters;intraday_version=minute_version;interval='1minute';bar_minutes=1
        daily_version=db.execute(select(func.count(),func.max(Candle.updated_at)).where(*daily_filters)).one() if candles_ready else (0,None)
        version=(tuple((row.event_id,row.payload_sha) for row,size in events),interval,tuple(intraday_version),tuple(daily_version))

        def build():
            from .fetcher import _extract_option_chain_rows,build_chain_overview,_build_technical_summary,_reset_aggregation_cache,_aggregate_candles
            overview={};chain_at=None
            for event,size in events:
                try:
                    raw,media=payload_bytes(event.payload_sha,db)
                    if not media.endswith('json'):continue
                    rows=_extract_option_chain_rows(json.loads(raw))
                    if not rows:continue
                    candidate=overview_fields(build_chain_overview(rows))
                    if not usable(candidate):continue
                    overview=candidate;at=event.observed_at;chain_at=(at if at.tzinfo else at.replace(tzinfo=timezone.utc)).astimezone(timezone.utc).isoformat();break
                except (LookupError,ValueError,TypeError):continue
            technicals_at=None
            if intraday_version[0]:
                # Newest data wins even if a saved history exceeds the bound.
                intraday=list(reversed(db.scalars(select(Candle).where(*filters).order_by(Candle.bar_time.desc()).limit(3000 if interval=='5minute' else 9000)).all()))
                daily=list(reversed(db.scalars(select(Candle).where(*daily_filters).order_by(Candle.bar_time.desc()).limit(450)).all()))
                def bar(row):return {'ts':row.bar_time,**{field:float(getattr(row,field)) for field in ('open','high','low','close')},
                    'volume':float(row.volume or 0),'oi':float(row.oi or 0)}
                intraday_bars=[bar(row) for row in intraday];daily_bars=[bar(row) for row in daily]
                _reset_aggregation_cache()
                try:
                    primary_count=len(_aggregate_candles(intraday_bars,30))
                    tech=_build_technical_summary(overview,intraday_bars,daily_bars)
                finally:_reset_aggregation_cache()
                # Keep execution's calculator untouched, but do not display its
                # short-history fallback as a fully warmed moving average.
                for period in (9,21,50):
                    if primary_count<period:tech[f'ema_{period}']=None
                if len(daily)<100 and primary_count<100:tech['ema_100']=None
                if len(daily)<200:tech['ema_200']=None
                if primary_count<50:tech.update(trend_score=None,trend_label=None)
                latest_day=intraday[-1].bar_time.astimezone(IST).date()
                if any(not row.volume or row.volume<0 for row in intraday if row.bar_time.astimezone(IST).date()==latest_day):
                    tech['vwap']=None
                overview['technicals']=tech
                if usable({'technicals':tech}):
                    technicals_at=(intraday[-1].bar_time+timedelta(minutes=bar_minutes)).isoformat()
                    overview['technicals_observed_at']=technicals_at
            if not usable(overview):return {}
            return {'symbol':symbol,'chain_overview':overview_fields(overview),'captured_at':chain_at or technicals_at,
                'chain_observed_at':chain_at,'recovered':True}
        # Cache only the three compact recovered projections, never raw candles.
        return CACHE.get(symbol,version,build,ttl=300)
