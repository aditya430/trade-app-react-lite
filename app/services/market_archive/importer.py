"""Resumable, bounded legacy imports; source files and paper ledgers are untouched."""
from pathlib import Path
from datetime import datetime,timezone
import gzip
import hashlib
import json
import sqlite3
import time

from .capture import capture,capture_file
from .spool import ROOT

ROOTS=('data','outputs','.candle_cache','.research_cache')
EXTENSIONS={'.json','.jsonl','.ndjson','.csv','.xlsx','.xls','.pdf','.html','.txt','.png','.jpg','.jpeg','.svg','.zip','.gz','.parquet','.feather','.npy','.npz'}
SKIP={'node_modules','__pycache__','.git','dist'}


def registered_artifact(relative):
    """Keep research / reports; don't version incidental caches or screenshots."""
    from .policy import cached
    if not cached()['ready']:return True
    path=Path(relative);lower=relative.lower()
    if path.suffix.lower() in {'.png','.jpg','.jpeg','.svg','.npy','.npz'}:return False
    if any(part.startswith('.') for part in path.parts):return False
    return (lower.startswith('data/research/') or '/observations/' in lower or
            any(word in path.name.lower() for word in ('ledger','report','research','metadata','summary','diagnostic','result')) or
            path.suffix.lower() in {'.csv','.xlsx','.xls','.pdf','.parquet','.feather'})


def import_files(spool,*,root=ROOT,budget_seconds=2,max_bytes=32*1024*1024):
    root=Path(root).resolve();begin=time.monotonic();count=size=0
    # Checkpoints are per file/signature. Interrupted chunks are harmless,
    # because manifest publication is last and payload hashes are idempotent.
    for dirname in ROOTS:
        folder=root/dirname
        if not folder.exists():continue
        for path in folder.rglob('*'):
            if any(part in SKIP for part in path.parts) or path.is_symlink() or not path.is_file() or path.suffix.lower() not in EXTENSIONS:continue
            if not path.resolve().is_relative_to(root):continue
            relative=str(path.relative_to(root));stat=path.stat()
            if not registered_artifact(relative):continue
            if any(word in path.name.lower() for word in ('credential','access_token','api_key','password','.env')):continue
            if spool.cursor('file:'+relative)==[stat.st_size,stat.st_mtime_ns]:continue
            if time.monotonic()-begin>=budget_seconds or size>=max_bytes:
                spool.cursor('legacy_import',{'state':'running','last_file':relative,'updated_at':spool.clock()});return count
            if capture_file(path,relative,spool=spool):count+=1;size+=stat.st_size
    spool.cursor('legacy_import',{'state':'caught_up','updated_at':spool.clock()})
    return count


def import_local_databases(spool,*,root=ROOT,limit=1000):
    """Bounded snapshots of surviving public-market cache tables only."""
    root=Path(root).resolve()
    hot=root/'.market-data.sqlite3'
    if root==ROOT:
        from app.services.market_data_store import STORE
        hot=STORE.path
    sources=[('hot',hot,'candles'),('hot',hot,'quotes'),('broker',root/'.broker-request-budget.sqlite3','history_sessions'),('broker',root/'.broker-request-budget.sqlite3','quote_cache')]
    for label,path,table in sources:
        cursor_name=f'sqlite:{label}:{table}'
        if not path.exists():spool.cursor(cursor_name+':complete',True);continue
        last=spool.cursor(cursor_name) or 0
        db=sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True)
        try:
            target=spool.cursor(cursor_name+':target')
            if target is None:
                target=db.execute(f'SELECT COALESCE(MAX(rowid),0) FROM {table}').fetchone()[0]
                spool.cursor(cursor_name+':target',target)
            rows=db.execute(f'SELECT rowid,* FROM {table} WHERE rowid>? AND rowid<=? ORDER BY rowid LIMIT ?',(last,target,limit)).fetchall()
            for rid,*fields in rows:
                if table=='candles':
                    key,at,source,observed,complete,payload=fields
                    result=capture('legacy_candle',json.loads(payload),source='legacy_hot_store',instrument_key=key,interval='1minute',event_at=at,
                        observed_at=observed,received_at=observed,context={'complete':bool(complete),'original_source':source},event_id=hashlib.sha256((cursor_name+'|'+str(rid)+'|'+payload).encode()).hexdigest(),spool=spool)
                elif table=='history_sessions':
                    _,resource,session,observed,payload=fields
                    provider,expired,key,interval=json.loads(resource)
                    prefix='/expired-instruments' if expired else ''
                    result=capture('rest_response',{'data':{'candles':json.loads(gzip.decompress(payload))}},source='legacy_provider_history',dataset='historical-candle',
                        observed_at=observed,received_at=observed,context={'path':f'{prefix}/historical-candle/{key}/{interval}/{session}/{session}','legacy_import':True},
                        event_id=hashlib.sha256((cursor_name+'|'+resource+'|'+str(observed)).encode()).hexdigest(),spool=spool)
                else:
                    if table=='quotes':key,observed,provider_at,payload=fields
                    else:
                        _,key,observed,payload=fields
                        provider_at=json.loads(payload).get('timestamp')
                    result=capture('quote',json.loads(payload),source='legacy_quote_cache',instrument_key=key,event_at=provider_at,
                        observed_at=provider_at or observed,received_at=observed,context={'legacy_import':True},
                        event_id=hashlib.sha256((cursor_name+'|'+key+'|'+str(observed)).encode()).hexdigest(),spool=spool)
                if not result:raise ValueError('Legacy capture did not reach the durable queue')
                spool.cursor(cursor_name,rid)
            if not rows or len(rows)<limit or rows[-1][0]>=target:spool.cursor(cursor_name+':complete',True)
        except sqlite3.OperationalError as exc:
            # A never-used optional cache has no public-data table to migrate.
            if 'no such table' in str(exc):spool.cursor(cursor_name+':complete',True)
            else:spool.cursor('import_error:'+cursor_name,{'error_type':type(exc).__name__,'updated_at':spool.clock()})
        finally:db.close()


def import_runtime_states(spool, factory, limit=20):
    """One-time baseline; old updated_at is metadata, never a backdated receipt."""
    from sqlalchemy import inspect, select
    from app.models import AppRuntimeState
    from .capture import state_allowed
    checkpoint='runtime_baseline'
    if spool.cursor(checkpoint+':complete'):return
    with factory() as db:
        if not inspect(db.bind).has_table(AppRuntimeState.__tablename__):return
        rows=db.scalars(select(AppRuntimeState).where(AppRuntimeState.key>(spool.cursor(checkpoint) or '')).order_by(AppRuntimeState.key).limit(limit)).all()
        for row in rows:
            if state_allowed(row.key):
                identity=hashlib.sha256(('baseline|'+row.key+'|'+json.dumps(row.payload,sort_keys=True,default=str)).encode()).hexdigest()
                event=capture('app_snapshot',row.payload,dataset=row.key,source='legacy_runtime',context={'legacy_updated_at':row.updated_at.isoformat() if row.updated_at else None,'original_receipt_time_known':False},event_id=identity,spool=spool)
                if not event:raise ValueError('Runtime baseline did not reach the durable queue')
            spool.cursor(checkpoint,row.key)
    if len(rows)<limit:spool.cursor(checkpoint+':complete',True)
