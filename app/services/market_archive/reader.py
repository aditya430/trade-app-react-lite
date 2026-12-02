"""Historical reads with explicit availability/as-of bounds and original downloads."""
from datetime import datetime,timezone
import gzip
import hashlib
import json
from sqlalchemy import select,desc,or_,inspect
from app.models import MarketArchivePayload as Payload,MarketArchiveEvent as Event,MarketArchiveStats as Stats
from .writer import stamp


def session_factory():
    from app.db import SessionLocal
    return SessionLocal


def event_summary(row):
    def text(value):return (value if value.tzinfo else value.replace(tzinfo=timezone.utc)).astimezone(timezone.utc).isoformat() if value else None
    return dict(event_id=row.event_id,kind=row.kind,source=row.source,dataset=row.dataset,instrument_key=row.instrument_key,interval=row.interval,
        event_at=text(row.event_at),observed_at=text(row.observed_at),received_at=text(row.received_at),complete=row.complete,quality=row.quality,
        payload_sha=row.payload_sha,context=row.context)


def when(value):
    result=stamp(value)
    if value is not None and result is None:raise ValueError('Use an ISO timestamp with timezone or a Unix timestamp')
    return result


def search(*,kind=None,instrument_key=None,dataset=None,start=None,end=None,as_of=None,before=None,limit=100,factory=None):
    if not 1<=limit<=500:raise ValueError('Limit must be between 1 and 500')
    query=select(Event)
    if kind:query=query.where(Event.kind==kind)
    else:query=query.where(~Event.kind.in_(['payload_part','feed_schema']))
    if instrument_key:query=query.where(Event.instrument_key==instrument_key)
    if dataset:query=query.where(Event.dataset==dataset)
    if start:query=query.where(Event.received_at>=when(start))
    if end:query=query.where(Event.received_at<when(end))
    if as_of:query=query.where(Event.received_at<=when(as_of),Event.observed_at<=when(as_of))
    if before:
        try:at,event_id=json.loads(before);at=when(at)
        except (ValueError,TypeError):raise ValueError('Invalid archive page cursor')
        query=query.where(or_(Event.received_at<at,(Event.received_at==at)&(Event.event_id<event_id)))
    with (factory or session_factory())() as db:
        rows=db.scalars(query.order_by(Event.received_at.desc(),Event.event_id.desc()).limit(limit+1)).all()
        visible=rows[:limit];cursor=json.dumps([(visible[-1].received_at if visible[-1].received_at.tzinfo else visible[-1].received_at.replace(tzinfo=timezone.utc)).isoformat(),visible[-1].event_id]) if len(rows)>limit else None
        return {'events':[event_summary(r) for r in visible],'next_cursor':cursor,'time_basis':'received_at','as_of':as_of}


def payload_bytes(sha,db):
    row=db.get(Payload,sha)
    if row is None:raise LookupError('Archive payload unavailable; an unprotected original may have expired under retention')
    raw=gzip.decompress(row.data)
    if hashlib.sha256(raw).hexdigest()!=sha:raise ValueError('Archive payload checksum mismatch')
    return raw,row.media_type


def original(event_id,factory=None):
    with (factory or session_factory())() as db:
        row=db.get(Event,event_id)
        if row is None:raise LookupError('Archive observation unavailable; it may not have been recorded or may have expired under retention')
        data,media=payload_bytes(row.payload_sha,db)
        media=(row.context or {}).get('payload_media_type') or media
        manifest=None
        if media.endswith('json'):
            value=json.loads(data)
            if isinstance(value,dict) and value.get('archive_multipart')==1:manifest=value
        return event_summary(row),data,media,manifest


def download(event_id,factory=None):
    """Bounded memory: yield one checked original part at a time."""
    factory=factory or session_factory()
    summary,data,media,manifest=original(event_id,factory)
    if not manifest:
        yield data;return
    digest=hashlib.sha256();size=0
    with factory() as db:
        for sha in manifest['parts']:
            part,_=payload_bytes(sha,db);digest.update(part);size+=len(part);yield part
    if digest.hexdigest()!=manifest['sha256'] or size!=manifest['bytes']:raise ValueError('Archived original checksum mismatch')


def details(event_id,factory=None):
    summary,data,media,manifest=original(event_id,factory)
    if manifest:return {**summary,'media_type':manifest['media_type'],'original_bytes':manifest['bytes'],'multipart':True,'payload':manifest}
    return {**summary,'media_type':media,'original_bytes':len(data),'payload':json.loads(data) if media.endswith('json') else None,
            'binary':not media.endswith('json')}


def candles(instrument_key,interval,start,end,*,as_of=None,limit=10000,factory=None):
    if not 1<=limit<=50000:raise ValueError('Candle limit must be between 1 and 50000')
    first,last=when(start),when(end)
    if first is None or last is None or first>=last:raise ValueError('Provide an increasing, timezone-aware candle range')
    query=select(Event).where(Event.kind=='candle',Event.instrument_key==instrument_key,Event.interval==interval,Event.event_at>=first,Event.event_at<last,Event.complete.is_(True))
    if as_of:query=query.where(Event.received_at<=when(as_of),Event.observed_at<=when(as_of))
    with (factory or session_factory())() as db:
        # Select one recorded version per bar in SQL, so a noisy minute cannot
        # hide the rest of a requested date range behind a row limit.
        from sqlalchemy import func
        ranked=query.add_columns(func.row_number().over(partition_by=Event.event_at,
            order_by=(Event.observed_at.desc(),Event.received_at.desc(),Event.event_id.desc())).label('version')).subquery()
        ids=select(ranked.c.event_id).where(ranked.c.version==1)
        rows=db.scalars(select(Event).where(Event.event_id.in_(ids)).order_by(Event.event_at).limit(limit+1)).all()
        result=[]
        for row in rows[:limit]:
            raw,_=payload_bytes(row.payload_sha,db)
            result.append({'candle':json.loads(raw),'provenance':event_summary(row)})
    return {'instrument_key':instrument_key,'interval':interval,'candles':result,'truncated':len(rows)>limit,
        'as_of':as_of,'coverage':'observations_only','note':'Only actually recorded complete candles are returned. Gaps are not filled. Stream candles do not establish historical OI or tradable depth.'}


def instrument(instrument_key,as_of,*,factory=None):
    cutoff=when(as_of)
    if cutoff is None:raise ValueError('Instrument lookup requires an as-of timestamp')
    with (factory or session_factory())() as db:
        row=db.scalars(select(Event).where(Event.kind=='instrument_master',Event.received_at<=cutoff,Event.observed_at<=cutoff).order_by(Event.received_at.desc()).limit(1)).first()
        if row is None:return {'instrument_key':instrument_key,'status':'unavailable','reason':'No instrument-master snapshot recorded by this time'}
        identity=row.event_id
    with (factory or session_factory())() as db:
        master=db.get(Event,identity)
        version=db.scalars(select(Event).where(Event.kind=='instrument',Event.instrument_key==instrument_key,Event.dataset==master.payload_sha).limit(1)).first()
        found=json.loads(payload_bytes(version.payload_sha,db)[0]) if version else None
    return {'instrument_key':instrument_key,'status':'recorded' if found else 'unavailable','details':found,'snapshot_event_id':identity,
            'note':'Contract details come from the recorded master snapshot; historical lot sizes are not inferred from today.'}



def database_status(factory=None):
    try:
        with (factory or session_factory())() as db:
            if not inspect(db.bind).has_table(Event.__tablename__):return {'ready':False,'state':'migration_required','migration':'t9u0v1w2x3y4'}
            total=db.get(Stats,'total')
            return {'ready':True,'state':'ready','events':total.events if total else 0,'payloads':total.payloads if total else 0,
                'stored_bytes':total.stored_bytes if total else 0,'raw_bytes':total.raw_bytes if total else 0,'last_export_at':total.updated_at.isoformat() if total else None}
    except Exception as exc:return {'ready':False,'state':'unavailable','error_type':type(exc).__name__}
