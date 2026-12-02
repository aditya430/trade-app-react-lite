"""Archive-first display history. Never starts a year-long broker download.

Bulk payload joins avoid one database round trip per candle. A small bounded
cache holds the older prefix; the recent tail is read on each chart refresh.
This is deliberately separate from strict strategy/replay candle readers.
"""
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, time as day_time, timedelta
import gzip
import hashlib
import json
import math
import threading
import time
from contextvars import ContextVar
from urllib.parse import unquote

from sqlalchemy import select, func, text, or_
from app.models import MarketArchiveEvent as Event, MarketArchivePayload as Payload
from .market_data_store import IST, epoch

_CACHE = OrderedDict()
_LOCK = threading.Lock()
_WARMERS = ThreadPoolExecutor(max_workers=1, thread_name_prefix='chart-archive')
_RECENT_WORKERS = ThreadPoolExecutor(max_workers=2, thread_name_prefix='chart-recent')
_RECENT = OrderedDict()
_RECENT_PENDING = set()
_RECENT_RETRY = {}
_PENDING = {}
_RETRY = {}
_MINUTES = {'1minute': 1, '5minute': 5, '15minute': 15, '30minute': 30, '1hourly': 60, '4hourly':240}
DISPLAY_PAGE = ContextVar('chart_display_page', default=None)


def paged_payload(key, interval, first, last, *, client, factory, now, page):
    """Bounded indexed display read. No archive decompression or broker fetch."""
    from app.models import QueryableCandle as Candle, PerformanceBuildState as Build
    from .candle_projection import ready, as_row, utc, BACKFILL
    sizes={'5m':5,'15m':15,'30m':30,'1h':60,'4h':240}
    names={5:'5minute',15:'15minute',30:'30minute',60:'1hourly',240:'4hourly'}
    size=sizes.get(page.get('tf')) if interval in _MINUTES and page.get('coarse') else None
    native=names.get(size,interval)
    limit=min(5000,max(250,int(page.get('limit') or 4500)))
    end=min(utc(page.get('before')) if page.get('before') else utc(now)+timedelta(seconds=1),
            utc(datetime.combine(date.fromisoformat(str(last)[:10])+timedelta(days=1),day_time.min,IST)))
    start=datetime.combine(now.date()-timedelta(days=365) if interval in _MINUTES else date.fromisoformat(str(first)[:10]),day_time.min,IST)
    intervals=[native,native+'_complete'] if interval in _MINUTES else ['day'] if interval in ('week','month') else [interval]
    with factory() as db:
        if not ready(db):return {'status':'success','data':{'candles':[]},'_chart_history':{'pending':False,'coverage':'migration_required','has_older':False}}
        # Rollups win a duplicate native timestamp. LIMIT applies after deduplication.
        query=select(Candle).where(Candle.instrument_key==key,Candle.interval.in_(intervals),Candle.bar_time>=start,Candle.bar_time<end)
        if db.bind.dialect.name=='postgresql':
            query=query.distinct(Candle.bar_time).order_by(Candle.bar_time.desc(),Candle.origin.desc())
        else:query=query.order_by(Candle.bar_time.desc(),Candle.origin.desc())
        found=db.scalars(query.limit(limit+1)).all()
        periods=[]
        if interval in ('week','month'):
            periods=db.scalars(select(Candle).where(Candle.instrument_key==key,Candle.interval==interval,
                Candle.bar_time>=start,Candle.bar_time<end).order_by(Candle.bar_time.desc()).limit(limit+1)).all()
        fallback,source_cursor,source_more=[],None,False
        target_minutes=size or _MINUTES.get(interval)
        if target_minutes and target_minutes>1:
            finer=[name for name,step in _MINUTES.items() if step<target_minutes]
            finer += [name+'_complete' for name in finer]
            raw_query=select(Candle).where(Candle.instrument_key==key,Candle.interval.in_(finer),
                Candle.bar_time>=start,Candle.bar_time<end)
            if found:
                newest=max(utc(row.bar_time) for row in found)
                oldest=min(utc(row.bar_time) for row in found[:limit])
                missing=[Candle.bar_time>=newest+timedelta(minutes=target_minutes)]
                if len(found)<=limit:missing.append(Candle.bar_time<oldest)
                raw_query=raw_query.where(or_(*missing))
            # A partial rollup since deployment must not hide the retained
            # finer prefix or tail. Read at most 5,001 numeric source rows.
            minute_limit=min(5000,limit*target_minutes)
            raw=db.scalars(raw_query.order_by(Candle.bar_time.desc(),Candle.origin.desc()).limit(minute_limit+1)).all()
            selected={}
            for row in raw[:minute_limit]:
                identity=(row.interval.removesuffix('_complete'),row.bar_time)
                if identity not in selected or row.origin=='rollup':selected[identity]=row
            fallback=[(kind,as_row(row)) for (kind,_),row in selected.items()]
            source_more=len(raw)>minute_limit
            if source_more:
                at=min(utc(row.bar_time) for row in raw[:minute_limit]).astimezone(IST)
                offset=at.hour*60+at.minute-555
                # Overlap the oldest source bucket on the next page so a page
                # boundary never discards a partially read complete bucket.
                source_cursor=min(at.replace(hour=15,minute=30,second=0,microsecond=0),
                    at.replace(hour=9,minute=15,second=0,microsecond=0)+timedelta(minutes=(offset//target_minutes+1)*target_minutes))
        build=db.get(Build,BACKFILL) if not found else None
        pending=not found and not periods and (not build or build.payload.get('state')!='complete')
        bars={epoch(as_row(row)[0]):as_row(row) for row in reversed(found[:limit])}
        has_older=len(found)>limit or len(periods)>limit or source_more
    if fallback:
        derived=_aggregate_saved(fallback,target_minutes,now)
        for row in derived:bars.setdefault(epoch(row[0]),row)
        has_older=has_older or len(bars)>limit
        if bars:pending=False
    if interval in ('week','month'):
        # Daily history is compact; form complete calendar periods consistently.
        daily=[as_row(row) for row in reversed(found[:limit]) if row.interval=='day']
        bars={epoch(row[0]):row for row in _periods(daily,interval)}
        for row in periods[:limit]:
            body=_periods([as_row(row)],interval)[0];bars[epoch(body[0])]=body
    warning=None
    if client is not None and not page.get('before'):
        from .market_candles import history
        # Shared memory/PG stream tail only. The fallback deliberately cannot
        # download history, and yesterday's or another contract's quote is excluded.
        try:
            live=history(client,key,'1minute',now.date(),now.date(),lambda *_:{'data':{'candles':[]}})
        except Exception as exc:
            # A failed live overlay must never erase completed database bars.
            from .operations_monitor import error
            error('chart:'+key,type(exc).__name__,str(exc))
            live={'data':{'candles':[]}}
            warning='Saved chart · live update pending'
        if live.get('_chart_warning'):
            from app.services.operations_monitor import error
            error('chart:'+key,'History pending',live['_chart_warning'])
            warning='Stored chart update pending'
        minutes=sorted(live.get('data',{}).get('candles',[]),key=lambda row:epoch(row[0]))
        minutes=[row for row in minutes if datetime.fromtimestamp(epoch(row[0]),IST).date()==now.date()]
        if interval in _MINUTES:
            for row in _aggregate(minutes,size or _MINUTES[interval],now,forming=bool(getattr(client,'_market_data_include_forming',False))):
                if epoch(row[0]) not in bars:bars[epoch(row[0])]=row
        elif minutes and interval in ('day','week','month'):
            today=[datetime.combine(now.date(),day_time(9,15),IST).isoformat(),minutes[0][1],max(row[2] for row in minutes),min(row[3] for row in minutes),minutes[-1][4],sum(row[5] or 0 for row in minutes),None]
            if interval=='day':bars.setdefault(epoch(today[0]),today)
            else:
                by_day={datetime.fromtimestamp(epoch(row[0]),IST).date():row for row in daily}
                by_day.setdefault(now.date(),today)
                bars={epoch(row[0]):row for row in _periods([row for _,row in sorted(by_day.items())],interval)}
    candles=[row for _,row in sorted(bars.items())][-limit:]
    cursors=([candles[0][0]] if candles else [])+([source_cursor.isoformat()] if source_cursor else [])
    info={'requested_from':start.date().isoformat(),'available_from':candles[0][0] if candles else None,
          'available_through':candles[-1][0] if candles else None,'candles':len(candles),'pending':pending,
          'coverage':'recorded_only','instrument_key':key,'has_older':has_older,
          'next_before':max(cursors,key=epoch) if has_older and cursors else None}
    if interval in _MINUTES:info['bar_minutes']=size or _MINUTES[interval]
    return {'status':'success','data':{'candles':candles},'_chart_history':info,'_chart_warning':warning,'_market_data_source':'postgres_queryable_shared_live'}


def page_info(histories):
    histories=list(histories)
    cursors=[h.get('next_before') for h in histories if h.get('has_older') and h.get('next_before')]
    return {'pending':any(h.get('pending') for h in histories),'has_older':bool(cursors),
            'next_before':max(cursors,key=epoch) if cursors else None,
            'retry_after_seconds':max((h.get('retry_after_seconds') or 0 for h in histories),default=0)}


def _read(key, intervals, first, last, factory, timeout_ms=None):
    """Latest recorded complete version per interval and timestamp, in one query."""
    ranked = select(Event.event_id, func.row_number().over(
        partition_by=(Event.interval, Event.event_at),
        order_by=(Event.observed_at.desc(), Event.received_at.desc(), Event.event_id.desc()),
    ).label('version')).where(Event.kind == 'candle', Event.instrument_key == key,
        Event.interval.in_(intervals), Event.event_at >= first, Event.event_at < last,
        Event.complete.is_(True)).subquery()
    query = select(Event.interval, Event.payload_sha, Payload.data).join(
        ranked, ranked.c.event_id == Event.event_id).join(Payload, Payload.sha256 == Event.payload_sha).where(
        ranked.c.version == 1).order_by(Event.event_at.desc()).limit(220000)
    out = []
    with factory() as db:
        if timeout_ms and db.bind.dialect.name == 'postgresql':
            db.execute(text(f"SET LOCAL statement_timeout = '{int(timeout_ms)}ms'"))
        for interval, sha, compressed in db.execute(query):
            raw = gzip.decompress(compressed)
            if hashlib.sha256(raw).hexdigest() != sha:
                raise ValueError('Archive candle checksum mismatch')
            candle = json.loads(raw)
            if isinstance(candle, list) and len(candle) >= 6:
                # Stream originals use epoch milliseconds, REST usually ISO.
                # Keep originals untouched and expose one IST display format.
                candle[0] = datetime.fromtimestamp(epoch(candle[0]), IST).isoformat()
                out.append((interval, candle))
    return out


def _periods(rows, interval):
    groups = {}
    for row in rows:
        at = datetime.fromtimestamp(epoch(row[0]), IST)
        key = at.date() - timedelta(days=at.weekday()) if interval == 'week' else at.date().replace(day=1)
        groups.setdefault(key, []).append(row)
    return [[datetime.combine(key, day_time(9, 15), IST).isoformat(), parts[0][1],
             max(p[2] for p in parts), min(p[3] for p in parts), parts[-1][4],
             sum(p[5] or 0 for p in parts), None] for key, parts in sorted(groups.items())]


def _prepare(cache_key, key, intervals, start, end, tail, factory):
    """No year-long database read on a chart's initial response path."""
    with _LOCK:
        if cache_key in _PENDING or len(_PENDING) >= 4 or _RETRY.get(cache_key, 0) > time.monotonic():return
        _PENDING[cache_key] = True
    def work():
        try:
            from app.db import database_workload
            with database_workload('archive'):
                rows = _read(key, intervals, start, end, factory, timeout_ms=30000)
            older = [(i, r) for i, r in rows if epoch(r[0]) < tail.timestamp()]
            with _LOCK:
                _CACHE[cache_key] = (time.monotonic(), older)
                while len(_CACHE) > 8:_CACHE.popitem(last=False)
                _RETRY.pop(cache_key, None)
        except Exception as exc:
            from .operations_monitor import error
            error('chart:'+key,type(exc).__name__,str(exc))
            with _LOCK:_RETRY[cache_key] = time.monotonic()+60
        finally:
            with _LOCK:_PENDING.pop(cache_key, None)
    _WARMERS.submit(work)


def _display_rows(cache_key,key,intervals,start,end,tail,factory):
    """Never wait for a database connection/query on the HTTP chart path."""
    with _LOCK:
        recent=_RECENT.get(cache_key);older=_CACHE.get(cache_key)
        if recent:_RECENT.move_to_end(cache_key)
        if (not recent or time.monotonic()-recent[0]>5) and cache_key not in _RECENT_PENDING and len(_RECENT_PENDING)<4 and _RECENT_RETRY.get(cache_key,0)<=time.monotonic():
            _RECENT_PENDING.add(cache_key);submit=True
        else:submit=False
    if submit:
        def read_recent():
            try:
                recent_intervals=tuple(dict.fromkeys((*intervals,'1minute')))
                from app.db import database_workload
                with database_workload('archive'):
                    rows=_read(key,recent_intervals,max(start,end-timedelta(days=7)),end,factory,timeout_ms=3000)
                with _LOCK:
                    _RECENT[cache_key]=(time.monotonic(),rows)
                    while len(_RECENT)>32:_RECENT.popitem(last=False)
                    _RECENT_RETRY.pop(cache_key,None)
                if not older or time.monotonic()-older[0]>300:_prepare(cache_key,key,intervals,start,end,tail,factory)
            except Exception as exc:
                from .operations_monitor import error
                error('chart:'+key,type(exc).__name__,str(exc))
                with _LOCK:_RECENT_RETRY[cache_key]=time.monotonic()+60
            finally:
                with _LOCK:_RECENT_PENDING.discard(cache_key)
        _RECENT_WORKERS.submit(read_recent)
    rows=(older[1] if older else [])+(recent[1] if recent else [])
    # A temporary database failure is not proof that older history is empty.
    # Keep the preparation retryable; the response supplies its retry delay.
    return rows,not older


def _aggregate(rows, minutes, now, forming=False):
    if minutes == 1:
        return rows
    groups = {}
    for row in rows:
        at = datetime.fromtimestamp(epoch(row[0]), IST)
        offset = at.hour*60+at.minute-555
        if at.second or not 0 <= offset < 375:
            continue
        start = at.replace(hour=9, minute=15)+timedelta(minutes=offset//minutes*minutes)
        groups.setdefault(start, {})[int(at.timestamp())] = row
    out = []
    for start, parts in sorted(groups.items()):
        finish = min(start+timedelta(minutes=minutes), start.replace(hour=15, minute=30))
        if finish > now:
            if not forming or start > now:
                continue
            # Only the currently forming bucket may use an observed prefix.
            finish = min(finish, now.replace(second=0, microsecond=0)+timedelta(minutes=1))
        expected = range(int(start.timestamp()), int(finish.timestamp()), 60)
        if any(at not in parts for at in expected):
            continue
        bars = [parts[at] for at in expected]
        if bars:
            out.append([start.isoformat(), bars[0][1], max(r[2] for r in bars), min(r[3] for r in bars),
                        bars[-1][4], sum(r[5] or 0 for r in bars), None])
    return out


def _saved_cache_rows(key, intervals, now, *, forming=False):
    """Read existing exact-key caches only; never initiate a broker download."""
    from .candle_cache import get_cached_candle_snapshot
    result=[]
    for interval in intervals:
        try:
            snapshot=get_cached_candle_snapshot(key,interval)
            raw=(snapshot.get('payload') or {}).get('data',{}).get('candles',[])
            observed=epoch(snapshot.get('observed_at'))
            latest=max((epoch(row[0]) for row in raw if isinstance(row,list) and row and epoch(row[0]) is not None),default=None)
            for row in raw:
                try:
                    at=epoch(row[0]);values=[float(value) for value in row[1:5]]
                    if at is None or at>now.timestamp() or len(values)!=4 or not all(math.isfinite(value) and value>0 for value in values):continue
                    o,h,l,c=values
                    if not l<=min(o,c)<=max(o,c)<=h:continue
                    if interval in _MINUTES:
                        # A stale forming cache bar cannot mature with wall time.
                        complete=(observed is None and at!=latest) or (observed is not None and at+_MINUTES[interval]*60<=min(observed,now.timestamp()))
                        current=forming and at<=now.timestamp()<at+_MINUTES[interval]*60
                        if not complete and not current:continue
                    stamp=datetime.fromtimestamp(at,IST).isoformat()
                    result.append((interval,[stamp,*values,float(row[5] or 0) if len(row)>5 else 0,None]))
                except (TypeError,ValueError,IndexError,OverflowError):continue
        except (OSError,ValueError,TypeError):continue
    return result


def _aggregate_saved(rows, minutes, now, forming=False):
    """Compose retained 5/15/30-minute bars without inventing finer candles."""
    groups={}
    for interval,row in rows:
        step=_MINUTES.get(interval)
        if not step or step>minutes:continue
        at=datetime.fromtimestamp(epoch(row[0]),IST)
        offset=at.hour*60+at.minute-555
        if at.second or not 0<=offset<375 or offset%step:continue
        start=at.replace(hour=9,minute=15)+timedelta(minutes=offset//minutes*minutes)
        finish=min(at+timedelta(minutes=step),at.replace(hour=15,minute=30))
        groups.setdefault(start,{}).setdefault(at,[]).append((finish,row))
    result=[]
    for start,parts in sorted(groups.items()):
        finish=min(start+timedelta(minutes=minutes),start.replace(hour=15,minute=30))
        if finish>now:
            if not forming or start>now:continue
            finish=min(finish,now.replace(second=0,microsecond=0)+timedelta(minutes=1))
        paths={finish:None}
        for at in sorted(parts,reverse=True):
            for end,row in sorted(parts[at],key=lambda part:part[0]):
                if end<=finish and end in paths:
                    paths[at]=(end,row);break
        selected=[];at=start
        if at not in paths:continue
        while at<finish:
            at,row=paths[at];selected.append(row)
        if selected:
            result.append([start.isoformat(),selected[0][1],max(row[2] for row in selected),min(row[3] for row in selected),
                           selected[-1][4],sum(row[5] or 0 for row in selected),None])
    return result


def chart_payload(key, interval, first, last, *, client=None, factory=None, now=None):
    """Return real stored history plus the shared live tail, or None for fallback.

    Intraday history covers up to one year. Existing longer daily warmups remain
    available. Exact instrument keys are never spliced across contracts.
    """
    from .market_archive.reader import session_factory
    from .market_candles import history
    key = unquote(str(key))
    now = now or datetime.now(IST)
    end_day = min(date.fromisoformat(str(last)[:10]), now.date())
    display=DISPLAY_PAGE.get()
    if display and display.get('years') in (1,3,5,10) and interval not in _MINUTES:
        first=(end_day-timedelta(days=366*display['years'])).isoformat()
    requested = date.fromisoformat(str(first)[:10])
    start_day = end_day - timedelta(days=365)
    if interval not in _MINUTES:
        start_day = min(start_day, requested)
    start = datetime.combine(start_day, day_time.min, IST)
    end = datetime.combine(end_day + timedelta(days=1), day_time.min, IST)
    archive_end = end
    factory_override = factory is not None
    factory = factory or session_factory()
    page=DISPLAY_PAGE.get()
    primary=None
    if page is not None:
        try:
            primary=paged_payload(key,interval,first,last,client=client,factory=factory,now=now,page=page)
            info=primary.setdefault('_chart_history',{})
            if not primary.get('data',{}).get('candles'):
                if info.get('coverage')=='recorded_only':info['coverage']='projection_empty'
                from .operations_monitor import error
                error('chart:'+key,'Saved-history fallback',f"Queryable chart history: {info.get('coverage') or 'unavailable'}; checking the exact instrument's existing cache/archive")
        except Exception as exc:
            from .operations_monitor import error
            error('chart:'+key,type(exc).__name__,str(exc))
            primary={'_chart_history':{'coverage':'read_model_unavailable'}}
        # A non-empty read model may still cover only its deployment date
        # onward. It must never hide earlier archive/cache observations.
        if interval in _MINUTES and page.get('coarse'):
            interval={'5m':'5minute','15m':'15minute','30m':'30minute','1h':'1hourly','4h':'4hourly'}.get(page.get('tf'),interval)
        if page.get('before'):end=min(end,datetime.fromtimestamp(epoch(page['before']),IST))
    tail = max(start, archive_end - timedelta(days=3))
    finer=[name for name,size in _MINUTES.items() if size<_MINUTES[interval]] if interval in _MINUTES else ['day'] if interval in ('week','month') else []
    intervals = tuple(dict.fromkeys([interval,*finer]))
    # Older pages share the same prepared archive prefix as the latest page;
    # scrolling must not queue a second year-long read for every cursor.
    cache_key = (key, intervals, start.isoformat(), archive_end.isoformat())
    pending = False
    try:
        with _LOCK:
            cached = None if factory_override else _CACHE.get(cache_key)
            if cached:
                _CACHE.move_to_end(cache_key)
        if factory_override and page is None:rows = _read(key, intervals, start, archive_end, factory)
        else:rows,pending=_display_rows(cache_key,key,intervals,start,archive_end,tail,factory)
    except Exception:
        rows = []  # Archive outage must not break a bounded existing chart read.
        if not factory_override:
            _prepare(cache_key, key, intervals, start, archive_end, tail, factory)
            pending = _RETRY.get(cache_key, 0) <= time.monotonic()
    if page is not None:
        saved=_saved_cache_rows(key,intervals,now,forming=bool(client and getattr(client,'_market_data_include_forming',False)))
        # Archive evidence wins an equal cached timestamp; originals stay intact.
        rows=list({(kind,epoch(row[0])):(kind,row) for kind,row in [*saved,*rows]}.values())
        # Indexed completed candles are the newest prepared versions. Keep
        # them immediately while the older immutable archive warms separately.
        projected=[(interval,row) for row in (primary or {}).get('data',{}).get('candles',[])]
        rows=list({(kind,epoch(row[0])):(kind,row) for kind,row in [*rows,*projected]}.values())
    native = {epoch(r[0]): r for i, r in rows if i == interval}
    minutes = {epoch(r[0]): r for i, r in rows if i == '1minute'}
    if factory_override and page is None and interval in ('day', 'week', 'month') and end_day == now.date():
        try:
            current = datetime.combine(end_day, day_time.min, IST)
            minutes.update({epoch(r[0]): r for _, r in _read(key, ['1minute'], current, end, factory, timeout_ms=None if factory_override else 3000)})
        except Exception:
            pass
    warning = None
    if client is not None and not (page and page.get('before')) and end_day == now.date() and interval in (*_MINUTES, 'day', 'week', 'month'):
        try:
            live = history(client, key, '1minute', end_day, end_day,
                           lambda *_: {'data': {'candles': []}})
            minutes.update({epoch(r[0]): r for r in live.get('data', {}).get('candles', [])})
            warning = live.get('_chart_warning')
        except Exception:
            pass
    minute_rows = [r for _, r in sorted(minutes.items())]
    if interval in _MINUTES:
        # Complete source minutes only; never paint over missing historical bars.
        observed=list({(kind,epoch(row[0])):(kind,row) for kind,row in [*rows,*[('1minute',row) for row in minute_rows]]}.values())
        derived = _aggregate_saved(observed, _MINUTES[interval], now,
                                   forming=bool(client and getattr(client, '_market_data_include_forming', False)))
        result = dict(native)
        result.update({epoch(r[0]): r for r in derived})
        if _MINUTES[interval] == 1:
            result.update(minutes)
    elif interval in ('week', 'month'):
        daily = sorted({epoch(r[0]): r for i, r in rows if i == 'day'}.values(), key=lambda r: epoch(r[0]))
        today = [r for r in minute_rows if datetime.fromtimestamp(epoch(r[0]), IST).date() == end_day]
        if today and end_day == now.date() and not any(datetime.fromtimestamp(epoch(r[0]), IST).date() == end_day for r in daily):
            daily.append([datetime.combine(end_day, day_time(9, 15), IST).isoformat(), today[0][1],
                max(r[2] for r in today), min(r[3] for r in today), today[-1][4], sum(r[5] or 0 for r in today), None])
        result = {epoch(r[0]): r for r in _periods(daily, interval)}
        # Official period stamps may name Tuesday after a Monday holiday.
        # Normalize by period so native and daily-derived bars never duplicate.
        for row in native.values():
            normalized = _periods([row], interval)[0]
            result[epoch(normalized[0])] = normalized
    else:
        by_day = {datetime.fromtimestamp(at, IST).date(): row for at, row in native.items()}
        # Today's provisional daily candle comes from observed minute data only.
        today = [r for r in minute_rows if datetime.fromtimestamp(epoch(r[0]), IST).date() == end_day]
        if today and end_day == now.date():
            at = datetime.combine(end_day, day_time(9, 15), IST)
            # A complete official candle wins over a partial archived tail.
            if end_day not in by_day:
                by_day[end_day] = [at.isoformat(), today[0][1], max(r[2] for r in today),
                    min(r[3] for r in today), today[-1][4], sum(r[5] or 0 for r in today), None]
        result = {epoch(row[0]): row for row in by_day.values()}
    if page is not None:
        # Legacy finer bars may predate a corrected numeric/native candle.
        # The newest projected version must win after resampling as well.
        result.update({epoch(row[0]):row for _,row in projected})
    candles = [r for at, r in sorted(result.items()) if start.timestamp() <= at < end.timestamp()]
    history_info = {'requested_from': start_day.isoformat(),
        'available_from': candles[0][0] if candles else None,
        'available_through': candles[-1][0] if candles else None, 'candles': len(candles),
        'coverage': 'recorded_only', 'instrument_key': key, 'pending': pending}
    if page is not None:
        limit=min(5000,max(250,int(page.get('limit') or 4500)))
        projected_info=(primary or {}).get('_chart_history',{})
        has_older=len(candles)>limit or bool(projected_info.get('has_older'))
        source_cursor=projected_info.get('next_before') if len(candles)<=limit and projected_info.get('has_older') else None
        candles=candles[-limit:]
        cursors=([candles[0][0]] if candles else [])+([source_cursor] if source_cursor else [])
        history_info.update(coverage='saved_history',primary_coverage=(primary or {}).get('_chart_history',{}).get('coverage'),
            available_from=candles[0][0] if candles else None,available_through=candles[-1][0] if candles else None,
            candles=len(candles),has_older=has_older,next_before=max(cursors,key=epoch) if has_older and cursors else None)
        if pending:
            history_info['retry_after_seconds']=max(0,math.ceil(max(_RETRY.get(cache_key,0),_RECENT_RETRY.get(cache_key,0))-time.monotonic()))
        if interval in _MINUTES:history_info['bar_minutes']=_MINUTES[interval]
        warning=warning or (primary or {}).get('_chart_warning')
        if not candles:warning='Stored candles are preparing' if pending else 'Chart history is unavailable; see Admin → Upstox accounts.'
    if not candles and not pending and page is None:
        return None
    return {'status': 'success', 'data': {'candles': candles}, '_market_data_source': 'postgres_archive_shared_live',
            '_chart_warning': warning, '_chart_history': history_info}


def chart_client():
    from .upstox_client import UpstoxClient
    client = UpstoxClient()
    client._market_data_chart = True
    client._market_data_include_forming = True
    client.history_resolution_seconds = 60
    return client
