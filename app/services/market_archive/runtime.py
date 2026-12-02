"""Single background PostgreSQL exporter; local capture survives DB outages."""
import logging
import threading
import time
from uuid import uuid4
from .capture import enabled
from .spool import SPOOL
from .writer import export_batch
from .reader import database_status,session_factory

LOG=logging.getLogger(__name__)
_LOCK=threading.Lock();_THREAD=None;_STOP=None;_MAINTENANCE=None


def live_capture_hours():
    from app.services.market_data_runtime import capture_hours
    return capture_hours()


def run(stop,*,spool=SPOOL,factory=None,legacy=False,market_open=None):
    factory=factory or session_factory();owner=uuid4().hex;backoff=2;last_import=0
    status=None;status_at=0
    market_open=market_open or live_capture_hours
    try:
        while not stop.is_set():
            if not spool.lease(owner,ttl=300):stop.wait(2);continue
            try:
                # Export commits are authoritative. Rechecking schema/stats on
                # every 100-ms batch only adds DB reads and connection churn.
                if not status or not status.get('ready') or time.monotonic()-status_at>=15:
                    status=database_status(factory);status_at=time.monotonic()
                if not status['ready']:
                    spool.cursor('export',{'state':status['state'],'checked_at':spool.clock(),'migration':status.get('migration')});stop.wait(10);continue
                rows=spool.claim(owner)
                if rows:
                    result=export_batch(rows,factory)
                    # A crash between commit and ACK is safe: event IDs/payload
                    # hashes make the next delivery idempotent.
                    spool.ack(owner,rows)
                    prior=spool.cursor('export') or {}
                    spool.cursor('export',{'state':'running','checked_at':spool.clock(),'last_batch_events':result['events'],
                        'projection_issues':prior.get('projection_issues',0)+len(result['projection_issues'])})
                backoff=2
                if legacy:
                    prior_import=spool.cursor('legacy_import') or {}
                    if market_open():
                        # Keep committing the live outbox above. Large legacy
                        # imports compete for the same disk and database and
                        # must not delay live-frame capture during the session.
                        if prior_import.get('state') not in ('caught_up','paused_market_hours'):
                            spool.cursor('legacy_import',{**prior_import,'state':'paused_market_hours','updated_at':spool.clock(),
                                'reason':'Historical file import resumes after market hours; live observations continue archiving.'})
                    elif time.monotonic()-last_import>(300 if prior_import.get('state')=='caught_up' else 15) and spool.status()['queued_events']<2000:
                        from .importer import import_files,import_local_databases,import_runtime_states
                        import_local_databases(spool);import_runtime_states(spool,factory);import_files(spool);last_import=time.monotonic()
                stop.wait(.1 if rows else 5)
            except Exception as exc:
                status=None
                LOG.warning('Historical archive export deferred (%s)',type(exc).__name__)
                spool.retry(owner);spool.cursor('export',{'state':'retrying','error_type':type(exc).__name__,'checked_at':spool.clock()})
                stop.wait(backoff);backoff=min(60,backoff*2)
    finally:spool.retry(owner);spool.release(owner)


def start_archive_worker():
    global _THREAD,_STOP,_MAINTENANCE
    if not enabled():return None
    from .history_download import start_worker
    start_worker()
    from . import policy,maintenance
    policy.refresh(session_factory());maintenance.protection.install()
    with _LOCK:
        if _THREAD and _THREAD.is_alive():return _THREAD
        _STOP=threading.Event();_THREAD=threading.Thread(target=run,args=(_STOP,),name='permanent-market-archive',daemon=True)
        _MAINTENANCE=threading.Thread(target=maintenance.run,args=(_STOP,),name='archive-maintenance',daemon=True)
        _THREAD.start();_MAINTENANCE.start();return _THREAD


def stop_archive_worker():
    from .history_download import stop_worker
    stop_worker()
    if _STOP:_STOP.set()
    if _THREAD:_THREAD.join(timeout=3)
    if _MAINTENANCE:_MAINTENANCE.join(timeout=3)


def status():
    capture=SPOOL.status();oldest=capture.get('oldest_pending_at');
    from app.services.market_data_store import epoch
    capture['oldest_pending_seconds']=max(0,time.time()-epoch(oldest)) if epoch(oldest) is not None else 0
    capture['lagging']=capture['oldest_pending_seconds']>120
    from .policy import cached
    from .policy import RETENTION_NOTE
    return {'enabled':enabled(),'database':database_status(),'capture':capture,'retention':RETENTION_NOTE,
        'selective_policy':cached(),
        'coverage':'Received/subscribed/downloaded data only. Unseen ticks, missing historical depth and overwritten old quotes are not reconstructed.'}
