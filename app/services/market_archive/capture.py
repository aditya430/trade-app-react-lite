"""Durable market capture; shared persistence policy never changes live inputs."""
from datetime import datetime,date
import hashlib
import json
import logging
import math
import mimetypes
import os
from pathlib import Path
import re
import time
from urllib.parse import unquote

from .spool import SPOOL

LOG=logging.getLogger(__name__)
CHUNK=4*1024*1024
_SECRET=re.compile(r'token|secret|password|authorization|api.?key|cookie|credential',re.I)


def enabled():return os.getenv('MARKET_ARCHIVE_ENABLED','1').lower() not in ('0','false','off')


def clean(value):
    if isinstance(value,dict):return {str(k):clean(v) for k,v in value.items() if str(k)=='instrument_token' or not _SECRET.search(str(k))}
    if isinstance(value,(list,tuple)):return [clean(v) for v in value]
    if isinstance(value,float) and not math.isfinite(value):return {'non_finite':str(value)}
    if isinstance(value,(datetime,date)):return value.isoformat()
    return value


def capture(kind,value,*,source='app',dataset='',instrument_key=None,interval=None,event_at=None,observed_at=None,received_at=None,context=None,media='application/json',event_id=None,spool=None):
    if not enabled():return None
    spool=spool or SPOOL
    try:
        raw=value if isinstance(value,bytes) else json.dumps(clean(value),default=str,separators=(',',':'),sort_keys=True,allow_nan=False).encode()
        meta=dict(kind=kind,source=source,dataset=dataset,instrument_key=instrument_key,interval=interval,event_at=event_at,
                  context=clean(context or {}))
        if observed_at is not None:meta['observed_at']=observed_at
        if received_at is not None:meta['received_at']=received_at
        meta=clean(meta)
        if len(raw)>CHUNK:
            parts=[]
            for i in range(0,len(raw),CHUNK):
                part=raw[i:i+CHUNK];sha=hashlib.sha256(part).hexdigest()
                spool.put(dict(kind='payload_part',source=source,dataset=dataset,context={}),part,'application/octet-stream',event_id='part:'+sha)
                parts.append(sha)
            raw=json.dumps({'archive_multipart':1,'parts':parts,'media_type':media,'sha256':hashlib.sha256(raw).hexdigest(),'bytes':len(raw)}).encode();media='application/x-archive-manifest+json'
        return spool.put(meta,raw,media,event_id=event_id)[0]
    except Exception as exc:
        spool.record_failure(f'Capture failed ({type(exc).__name__}); inspect archive storage')
        LOG.exception('Historical archive capture failed; failure is visible in System Health')
        return None


def capture_rest(path,payload,params=None,observed_at=None,received_at=None):
    # Only public market endpoints. Never orders, account/funds, login or feed authorization.
    if not re.match(r'^/(v3/historical-candle/|historical-candle/|expired-instruments/(historical-candle/|expiries|option/|future/)|market-quote/|option/(chain|contract)|market/(holidays|timings)|fundamentals/[^/]+/share-holdings)',path):return
    safe={k:v for k,v in (params or {}).items() if k in ('instrument_key','expiry_date','date','interval','from_date','to_date')}
    from .policy import cached
    policy=cached()
    projection=policy['ready'] and not policy['settings']['diagnostic_capture'] and ('market-quote/' in path or path.startswith('/option/chain'))
    return capture('rest_projection' if projection else 'rest_response',payload,source='upstox_rest',dataset=path.split('/')[1],observed_at=observed_at,received_at=received_at,context={'path':path,'params':safe})


def capture_frame(message):
    if not enabled():return
    received=time.time()
    from app.services.market_data_v3_proto import FeedResponse
    schema=FeedResponse.DESCRIPTOR.file.serialized_pb;sha=hashlib.sha256(schema).hexdigest()
    # Idempotent schema event can be replayed before any frame after a restart.
    if getattr(capture_frame,'schema_written',None)!=(sha,str(SPOOL.path)):
        result=capture('feed_schema',schema,source='upstox_v3',dataset=sha,media='application/x-protobuf-descriptor',event_id='schema:'+sha)
        if result:capture_frame.schema_written=(sha,str(SPOOL.path))
    from .policy import cached
    policy=cached()
    kind='feed_projection' if policy['ready'] and not policy['settings']['diagnostic_capture'] else 'feed_frame'
    # Projection-only packets survive in the outbox until their completed
    # candles / selected quotes commit. They are not kept as PG raw packets.
    return capture(kind,message,source='upstox_v3',dataset='market_feed_v3',media='application/x-protobuf',context={'schema_sha':sha},received_at=received)


def state_allowed(key):
    return not (_SECRET.search(key) or re.search(r'auth|telegram|user|session|delivery_health|live_quotes_cache',key,re.I)) and bool(re.search(r'state|scanner|settings|parameter|momentum|breakout|leadership|nifty|gap_fibo|rejection|trend|option|panchak|strength|divergence|smart_money|mtf|gann|chain_results',key,re.I))


def capture_state(key,payload):
    if not state_allowed(key):return None
    from .policy import cached, meaningful, digest, trade_records
    policy=cached()
    context={}
    if policy['ready']:
        evidence_split=True
        for path,ordinal,record in trade_records(payload):
            identity=record.get('trade_id') or record.get('position_key') or record.get('id') or digest([
                record.get('symbol'),record.get('entry_at'),record.get('joined_at'),record.get('contract'),
                None if any(record.get(k) for k in ('symbol','entry_at','joined_at','contract')) else ordinal])
            _,saved=capture_evidence(key+':'+str(identity),{'state_key':key,'path':path,'record':record},with_status=True)
            evidence_split=evidence_split and saved
        from app.services.market_data_store import IST
        local=datetime.fromtimestamp(SPOOL.clock(),IST)
        signature=[local.date().isoformat(),digest(meaningful(payload))]
        cursor='semantic_state:'+key
        summary_cursor='daily_summary:'+key
        summary=local.hour*60+local.minute>=930 and SPOOL.cursor(summary_cursor)!=str(local.date())
        if SPOOL.cursor(cursor)==signature and not summary:return None
        keep=not evidence_split or any(word in key.lower() for word in ('settings','parameter','audit','research','revaluation','trade_log','trade_history'))
        context={'archive_keep':keep,'archive_routine':not keep,'daily_observed_summary':summary,'archive_evidence_split':evidence_split}
        result=capture('app_snapshot',payload,dataset=key,context=context)
        if result:
            SPOOL.cursor(cursor,signature)
            if summary:SPOOL.cursor(summary_cursor,str(local.date()))
        return result
    return capture('app_snapshot',payload,dataset=key)


def capture_evidence(owner,record,*,with_status=False):
    """After-commit audit delta. Primary ledgers remain independently durable."""
    from .policy import cached,meaningful,digest
    if not enabled() or not cached()['ready']:return (None,False) if with_status else None
    stamp=digest(meaningful(record));cursor='evidence:'+owner
    if SPOOL.cursor(cursor)==stamp:return (None,True) if with_status else None
    result=capture('trade_evidence',record,dataset=owner[:160],event_id='evidence:'+digest([owner,stamp]),context={'archive_keep':True})
    if result:SPOOL.cursor(cursor,stamp)
    return (result,bool(result)) if with_status else result


def capture_file(path,relative,*,spool=None):
    """Stream large artifacts into chunks. The manifest is published last."""
    if not enabled():return False
    spool=spool or SPOOL;path=Path(path);stat=path.stat();cursor='file:'+relative
    signature=[stat.st_size,stat.st_mtime_ns]
    if spool.cursor(cursor)==signature:return False
    parts=[];digest=hashlib.sha256();size=0
    with path.open('rb') as stream:
        while part:=stream.read(CHUNK):
            size+=len(part);digest.update(part);sha=hashlib.sha256(part).hexdigest()
            spool.put(dict(kind='payload_part',source='legacy_file',dataset=relative,context={}),part,'application/octet-stream',event_id='part:'+sha)
            parts.append(sha)
    after=path.stat()
    if [after.st_size,after.st_mtime_ns]!=signature:raise ValueError('Artifact changed while importing; retry without certifying an incomplete file')
    manifest={'archive_multipart':1,'parts':parts,'media_type':mimetypes.guess_type(path.name)[0] or 'application/octet-stream','sha256':digest.hexdigest(),'bytes':size}
    identity=hashlib.sha256((relative+'|'+digest.hexdigest()).encode()).hexdigest()
    result=capture('legacy_file',manifest,source='legacy_file',dataset=relative,context={'file_modified_at':stat.st_mtime,'observation_time_known':False,'relative_path':relative},event_id='file:'+identity,spool=spool)
    if not result:raise ValueError('Archive capture unavailable; file was not marked imported')
    spool.cursor(cursor,signature)
    return True
