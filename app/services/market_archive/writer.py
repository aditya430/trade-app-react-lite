"""Idempotent PostgreSQL export and indexed projections of immutable originals."""
from datetime import datetime,timedelta,timezone
import calendar
import gzip
import hashlib
import json
import math
import re
from urllib.parse import unquote

from sqlalchemy import select,update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from app.models import MarketArchivePayload as Payload,MarketArchiveEvent as Event,MarketArchiveStats as Stats
from app.services.market_data_store import epoch,IST
from .spool import packed
from .capture import clean


def stamp(value):
    at=epoch(value)
    return datetime.fromtimestamp(at,timezone.utc) if at is not None else None


def identity(*parts):return hashlib.sha256('|'.join(map(str,parts)).encode()).hexdigest()


def derived(parent,kind,body,*,instrument=None,interval=None,event_at=None,complete=None,quality='original',stable=None,context=None):
    raw=json.dumps(clean(body),default=str,sort_keys=True,separators=(',',':'),allow_nan=False).encode()
    value=packed(raw,'application/json')
    key=stable or identity(parent['event_id'],kind,instrument,interval,event_at)
    meta={**parent['meta'],'kind':kind,'instrument_key':instrument,'interval':interval,'event_at':event_at,
        'complete':complete,'quality':quality,'payload_media_type':'application/json','context':{**(context or {}),'original_event_id':parent['event_id']}}
    return {'event_id':key,'meta':meta,'payload':value}


def candle(parent,key,interval,row,source):
    try:
        at=epoch(row[0]);o,h,l,c=map(float,row[1:5])
        if at is None or not all(math.isfinite(v) for v in (o,h,l,c)) or not 0<l<=min(o,c)<=max(o,c)<=h:return None
        observed=epoch(parent['meta'].get('event_at')) if source=='stream' else epoch(parent['meta']['observed_at'])
        minute=re.fullmatch(r'(\d+)minute',interval);hour=re.fullmatch(r'(\d+)hour(?:ly)?',interval)
        local=datetime.fromtimestamp(at,IST)
        if minute or hour:
            end=at+int((minute or hour)[1])*(60 if minute else 3600)
            if str(key).startswith(('NSE_','BSE_')) and 555<=local.hour*60+local.minute<930:
                end=min(end,local.replace(hour=15,minute=30,second=0,microsecond=0).timestamp())
        elif interval in ('day','daily'):end=local.replace(hour=15,minute=30,second=0,microsecond=0).timestamp()
        elif interval in ('week','weekly'):end=(local+timedelta(days=4-local.weekday())).replace(hour=15,minute=30,second=0,microsecond=0).timestamp()
        elif interval in ('month','monthly'):end=local.replace(day=calendar.monthrange(local.year,local.month)[1],hour=15,minute=30,second=0,microsecond=0).timestamp()
        else:return None
        complete=bool(observed is not None and observed>=end)
        # Live OI belongs to the quote's observation time, not an earlier I1 bar.
        body=list(row) if source=='rest' else [*row[:6],None]
        digest=identity('candle',source,key,interval,at,complete,json.dumps(clean(body),sort_keys=True))
        return derived(parent,'candle',body,instrument=key,interval=interval,event_at=at,complete=complete,
            quality='provider_history' if source=='rest' else 'provider_ohlc',stable=digest,context={'historical_oi':source=='rest' and len(row)>6 and row[6] is not None})
    except (ValueError,TypeError,IndexError,OverflowError):return None


def projections(record,raw,lookup):
    kind=record['meta']['kind'];context=record['meta'].get('context') or {}
    if kind in ('feed_frame','feed_projection'):
        from google.protobuf import descriptor_pool,message_factory
        from app.services.upstox_websocket import _normalize_feed
        schema=lookup(context['schema_sha'])
        pool=descriptor_pool.DescriptorPool();file=pool.AddSerializedFile(schema)
        cls=message_factory.GetMessageClass(file.message_types_by_name['FeedResponse'])
        response=cls();response.ParseFromString(raw)
        parent={**record,'meta':{**record['meta'],'event_at':int(response.currentTs or 0),'observed_at':int(response.currentTs or 0) or record['meta']['observed_at']}}
        for key,feed in response.feeds.items():
            normalized=_normalize_feed(feed)
            quote_body={k:v for k,v in normalized.items() if k!='ohlc'}
            yield derived(parent,'quote',quote_body,instrument=key,event_at=int(response.currentTs or 0),quality='observed_quote',context={'schema_sha':context['schema_sha']})
            for bar in normalized.get('ohlc') or []:
                if str(bar.get('interval','')).lower() not in ('i1','1minute','1m'):continue
                row=[bar.get('ts'),bar.get('open'),bar.get('high'),bar.get('low'),bar.get('close'),bar.get('volume'),None]
                value=candle(parent,key,'1minute',row,'stream')
                if value:yield value
    elif kind=='instrument_master':
        try:values=json.loads(gzip.decompress(raw))
        except (OSError,ValueError):values=json.loads(raw)
        for item in values if isinstance(values,list) else []:
            if not isinstance(item,dict) or not item.get('instrument_key'):continue
            key=item['instrument_key'];value=derived(record,'instrument',item,instrument=key,
                quality='recorded_master',stable=identity('instrument',record['payload']['sha256'],key),context={'master_event_id':record['event_id']})
            value['meta']['dataset']=record['payload']['sha256']
            yield value
    elif kind=='legacy_candle':
        row=json.loads(raw);context=record['meta'].get('context') or {}
        value=candle(record,record['meta']['instrument_key'],'1minute',row,'rest' if context.get('original_source')=='rest' else 'stream')
        if value:
            value['meta']['complete']=bool(context.get('complete'))
            value['meta']['quality']='legacy_observation'
            yield value
    elif kind in ('rest_response','rest_projection'):
        body=json.loads(raw);data=body.get('data');path=context.get('path','');params=context.get('params') or {}
        from app.services.candle_requests import parse_request
        request=parse_request(path)
        if request and isinstance(data,dict):
            key,interval=request['key'],request['interval']
            for row in data.get('candles') or []:
                value=candle(record,key,interval,row,'rest')
                if value:yield value
        elif 'market-quote/' in path and isinstance(data,dict):
            for key,node in data.items():
                if isinstance(node,dict):yield derived(record,'quote',node,instrument=node.get('instrument_token') or key,event_at=node.get('timestamp'),quality='observed_quote')
        elif path.startswith('/option/chain'):
            yield derived(record,'option_chain',body,instrument=params.get('instrument_key'),event_at=None,context={'expiry_date':params.get('expiry_date')})


def history_metadata(record, raw):
    """Inventory old response batches once, using valid completed bars only."""
    from app.services.candle_requests import parse_request
    request = parse_request((record['meta'].get('context') or {}).get('path', ''))
    if not request:return {}
    body = json.loads(raw)
    data = body.get('data') if isinstance(body, dict) else None
    latest = None
    for row in (data.get('candles') or []) if isinstance(data, dict) else []:
        value = candle(record, request['key'], request['interval'], row, 'rest')
        if value and value['meta']['complete']:
            at = stamp(value['meta']['event_at'])
            latest = max(latest, at) if latest else at
    return {'archive_candle_interval': request['interval'], 'archive_candle_end_at': latest.isoformat()} if latest else {}


def bulk(db,table,rows,key):
    if not rows:return []
    insert=pg_insert if db.bind.dialect.name=='postgresql' else sqlite_insert
    result=[]
    for i in range(0,len(rows),256):
        statement=insert(table).values(rows[i:i+256]).on_conflict_do_nothing(index_elements=[key]).returning(table.c[key])
        result.extend(db.execute(statement).scalars())
    return result


def event_row(record):
    meta=record['meta']
    return dict(event_id=record['event_id'],kind=meta['kind'],source=meta.get('source','app'),dataset=str(meta.get('dataset',''))[:160],
        instrument_key=meta.get('instrument_key'),interval=meta.get('interval'),event_at=stamp(meta.get('event_at')),
        observed_at=stamp(meta.get('observed_at')) or stamp(meta['received_at']),received_at=stamp(meta['received_at']),complete=meta.get('complete'),quality=meta.get('quality','original'),
        payload_sha=record['payload']['sha256'],context={**(meta.get('context') or {}),'payload_media_type':meta.get('payload_media_type',record['payload']['media_type'])})


def link_payload(db,sha,media,raw,context):
    """Strong links survive raw-event retention (including file manifests)."""
    from app.models import ArchivePayloadDependency as Dependency
    children=[]
    if media.endswith('json'):
        value=json.loads(raw)
        if isinstance(value,dict) and value.get('archive_multipart')==1:children=list(value['parts'])
    if context.get('schema_sha'):children.append(context['schema_sha'])
    insert=pg_insert if db.bind.dialect.name=='postgresql' else sqlite_insert
    for child in set(children):
        if child!=sha:db.execute(insert(Dependency).values(parent_sha=sha,child_sha=child).on_conflict_do_nothing())


def write_batch(db,rows):
    """One transaction, bounded insert buffers; ACK follows commit.

    Large master snapshots are projected a few hundred rows at a time rather
    than accumulating hundreds of thousands of compressed records in memory.
    """
    from . import policy
    from .protection import lock, protect
    from app.models import ArchivePayloadDependency as Dependency
    selective=policy.ready(db)
    settings=policy.read(db)['settings'] if selective else {}
    # Shared: concurrent evidence writers proceed; only cleanup is exclusive.
    if selective:lock(db,shared=True)
    db.info.pop('archive_sampled',None)
    originals={r['payload']['sha256']:r['payload'] for r in rows}
    issues=[];totals={'events':0,'payloads':0,'raw_bytes':0,'stored_bytes':0}
    now=datetime.now(timezone.utc)
    detailed=set()
    if selective:
        try:
            from app.services.market_data_store import STORE
            with STORE.connect() as hot:
                detailed={r[0] for r in hot.execute('SELECT DISTINCT instrument FROM demands WHERE priority>=150 AND expires>?',(STORE.clock(),))}
        except Exception:pass
    def keep(record):
        if not selective:return True
        meta=record['meta'];kind=meta['kind'];ctx=meta.setdefault('context',{})
        if kind in ('feed_projection','rest_projection'):return False
        if kind=='candle' and meta.get('complete') is False:return False
        observed=stamp(meta.get('observed_at')) or stamp(meta['received_at'])
        if kind=='quote' and not ctx.get('archive_keep'):
            body=json.loads(gzip.decompress(record['payload']['data']))
            if isinstance(body,dict) and isinstance(body.get('depth'),dict):
                body['depth']={k:v[:1] if isinstance(v,list) else v for k,v in body['depth'].items()}
                from .spool import packed
                record['payload']=packed(json.dumps(body,sort_keys=True,separators=(',',':'),allow_nan=False).encode(),'application/json')
            ctx['archive_detail']=bool(ctx.get('archive_detail') or meta.get('instrument_key') in detailed)
            # Opening snapshots have real observation times; no current OI is
            # copied into an earlier candle. Exact provider OI bars stay intact.
            local=observed.astimezone(IST)
            opening=(local.hour,local.minute) in ((9,19),(9,20))
            if opening and policy.sampled(db,['opening',meta.get('instrument_key'),str(local.date()),local.minute],observed,record['payload']['sha256'],seconds=60):
                ctx['archive_opening']=True
            elif not policy.sampled(db,['quote',meta.get('instrument_key')],observed,record['payload']['sha256'],seconds=0 if ctx['archive_detail'] else settings['sample_minutes']*60):return False
        elif kind=='option_chain':
            if not policy.sampled(db,['chain',meta.get('instrument_key'),ctx.get('expiry_date')],observed,record['payload']['sha256'],settings['sample_minutes']*60):return False
        elif kind=='app_snapshot' and ctx.get('archive_routine'):
            if not policy.sampled(db,['snapshot',meta.get('dataset')],observed,record['payload']['sha256'],settings['sample_minutes']*60):return False
        return True
    def save(records):
        records=[r for r in records if keep(r)]
        if not records:return set()
        payloads={r['payload']['sha256']:r['payload'] for r in records}
        inserted=bulk(db,Payload.__table__,[{**p,'stored_bytes':len(p['data']),'created_at':now} for p in payloads.values()],'sha256')
        events=bulk(db,Event.__table__,[event_row(r) for r in records],'event_id')
        totals['events']+=len(events);totals['payloads']+=len(inserted)
        totals['raw_bytes']+=sum(payloads[sha]['raw_bytes'] for sha in inserted)
        totals['stored_bytes']+=sum(len(payloads[sha]['data']) for sha in inserted)
        if selective:
            for record in records:
                if record['event_id'] not in events:continue
                event=Event(**event_row(record));policy.annotate(db,event,settings)
                raw=gzip.decompress(record['payload']['data'])
                link_payload(db,event.payload_sha,record['payload']['media_type'],raw,event.context)
                if event.kind in ('trade_evidence','decision_evidence') or event.kind=='app_snapshot' and event.context.get('archive_keep'):
                    protect(db,'archive:'+event.event_id,{} if event.dataset.startswith('market_history_tasks:') else json.loads(raw))
        from app.services.candle_projection import capture_records
        capture_records(db,[record for record in records if record['event_id'] in events], now=now)
        return set(events)
    new_originals=save(rows)
    def lookup(sha):
        value=originals.get(sha)
        if value:return gzip.decompress(value['data'])
        found=db.get(Payload,sha)
        if not found:raise LookupError('An archived payload part/schema is unavailable')
        return gzip.decompress(found.data)
    buffer=[]
    for record in rows:
        if record['event_id'] not in new_originals and record['meta']['kind'] not in ('feed_projection','rest_projection'):continue
        try:
            latest_candle = None
            candle_interval = None
            raw=gzip.decompress(record['payload']['data'])
            if record['payload']['media_type']=='application/x-archive-manifest+json':
                manifest=json.loads(raw);raw=b''.join(lookup(sha) for sha in manifest['parts'])
                if len(raw)!=manifest['bytes'] or hashlib.sha256(raw).hexdigest()!=manifest['sha256']:
                    raise ValueError('Multipart original checksum mismatch')
            for projected in projections(record,raw,lookup):
                if projected['meta']['kind'] == 'candle' and projected['meta'].get('complete'):
                    at = stamp(projected['meta']['event_at'])
                    latest_candle = max(latest_candle, at) if latest_candle else at
                    candle_interval = projected['meta']['interval']
                buffer.append(projected)
                if len(buffer)>=256:save(buffer);buffer.clear()
            if selective and record['meta']['kind']=='rest_response':
                row=db.get(Event,record['event_id'])
                if row:
                    ctx={**row.context,'archive_projected':True};row.context=ctx
                    if latest_candle:
                        ctx.update(archive_candle_interval=candle_interval, archive_candle_end_at=latest_candle.isoformat())
                    policy.annotate(db,row,settings)
            if selective and record['meta']['kind']=='feed_frame':
                row=db.get(Event,record['event_id'])
                if row:row.context={**row.context,'archive_projection_verified':True}
        except Exception as exc:
            # Retain originals even if a future feed schema needs a new projection.
            issue={'event_id':record['event_id'],'error':type(exc).__name__}
            issues.append(issue);buffer.append(derived(record,'projection_error',issue,quality='parse_failed'))
            if selective and record['event_id'] in new_originals:
                from app.models import ArchiveRetention
                original=db.get(Event,record['event_id'])
                if original:
                    original.context={**original.context,'archive_keep':True,'archive_projection_failed':True}
                    db.execute(ArchiveRetention.__table__.delete().where(ArchiveRetention.event_id==original.event_id))
            # Failed originals must remain recoverable even with diagnostics off.
            if selective and record['meta']['kind'] in ('feed_projection','rest_projection'):
                record['meta']['kind']='feed_frame' if record['meta']['kind']=='feed_projection' else 'rest_response';record['meta'].setdefault('context',{})['archive_keep']=True
                save([record])
    if buffer:save(buffer)
    bulk(db,Stats.__table__,[dict(name='total',events=0,payloads=0,raw_bytes=0,stored_bytes=0,updated_at=now)],'name')
    db.execute(update(Stats).where(Stats.name=='total').values(**{key:getattr(Stats,key)+value for key,value in totals.items()},updated_at=now))
    return {'events':totals['events'],'payloads':totals['payloads'],'projection_issues':issues}


def export_batch(rows,session_factory):
    from app.db import database_workload
    with database_workload('archive'),session_factory() as db, db.begin():
        return write_batch(db, rows)
