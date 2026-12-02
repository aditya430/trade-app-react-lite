"""Transactional evidence holds, shared by old ledgers and new ORM writes."""
from datetime import datetime, timedelta, timezone
import json
import logging

from sqlalchemy import delete, event, inspect, select, text
from sqlalchemy.orm import Session
from app.models import ArchiveProtection as Hold, ArchiveSample
from . import policy

LOG = logging.getLogger(__name__)
LOCK = 'market-archive-retention-v1'
_INSTALLED = False
REFERENCE_FIELDS = {'archive_event_id', 'source_event_id', 'source_event_ids', 'source_ids', 'archive_event_ids', 'original_event_id'}
TIME_FIELDS = {'entry_at', 'exit_at', 'joined_at', 'exited_at', 'fill_at', 'signal_at', 'started_at',
               'finished_at', 'start_date', 'end_date', 'from_date', 'to_date', 't1_hit_at', 'observed_at'}


def lock(db, *, shared=False, wait=True):
    """Writers share the evidence barrier; cleanup takes it exclusively."""
    if db.bind.dialect.name == 'postgresql':
        function = 'pg_advisory_xact_lock' if wait else 'pg_try_advisory_xact_lock'
        if shared:
            function += '_shared'
        result = db.scalar(text(f'SELECT {function}(hashtext(:key))'), {'key': LOCK})
        return True if wait else bool(result)
    return True


def evidence_table(name):
    return name == 'app_runtime_state' or (not name.startswith(('archive_', 'market_archive_')) and
           any(word in name for word in ('trade', 'stint', '_leg', '_fill', 'research_run', 'backtest_run',
                                          'signal', 'setup', 'history_task')))


def sources():
    from app.models import Base
    return sorted((t for t in Base.metadata.sorted_tables if evidence_table(t.name)), key=lambda t: t.name)


def at(value):
    try:
        if len(str(value))==10:
            from app.services.market_data_store import IST
            return datetime.fromisoformat(str(value)).replace(tzinfo=IST).astimezone(timezone.utc)
        t = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
        return (t.replace(tzinfo=timezone.utc) if t.tzinfo is None else t).astimezone(timezone.utc)
    except (ValueError, TypeError):
        return None


def references(value):
    ids, keys, dates = set(), set(), set()
    def walk(node):
        if isinstance(node, (list, tuple)):
            for item in node: walk(item)
        elif isinstance(node, dict):
            for k, v in node.items():
                if k in REFERENCE_FIELDS:
                    ids.update(str(x) for x in (v if isinstance(v, list) else [v]) if isinstance(x, str) and x)
                if isinstance(k, str) and k.startswith(('NSE_', 'BSE_', 'MCX_')): keys.add(k)
                if (k.endswith('instrument_key') or k in ('cash_key', 'instrument_token')) and isinstance(v, str): keys.add(v)
                if k in TIME_FIELDS and (t := at(v)): dates.add(t)
                walk(v)
    walk(value)
    return ids, {k for k in keys if k.startswith(('NSE_', 'BSE_', 'MCX_'))}, sorted(dates)


def protect(db, owner, value):
    """Evidence IDs and execution windows. Source rows themselves are never pruned."""
    from .writer import bulk
    if owner.startswith('app_runtime_state:'):
        key = value.get('key', '') if isinstance(value, dict) else ''
        from .capture import state_allowed
        if not state_allowed(key): return
    # Download progress is durable metadata, not an execution/research hold on
    # every raw response ever downloaded. Re-inventory also releases old holds.
    ids, keys, dates = (set(), set(), []) if owner.startswith('market_history_tasks:') else references(value)
    # A research date range without explicit instruments protects all quotes
    # in that interval. Unknown evidence is kept conservatively, never guessed.
    research = any(w in owner.lower() for w in ('research', 'backtest', 'revaluation'))
    windows = []
    if dates:
        for key in sorted(keys) or [None]:
            if research:
                windows.append((key, dates[0]-timedelta(seconds=30), dates[-1]+timedelta(days=1)))
            else:
                from app.services.market_data_store import IST
                windows.extend((key,t-timedelta(seconds=30),t+timedelta(days=1) if t.astimezone(IST).time().isoformat()=='00:00:00' else t+timedelta(seconds=30)) for t in dates)
    stamp = policy.digest([sorted(ids), [(k, str(a), str(b)) for k,a,b in windows]])
    identity = policy.digest(['protection', owner]); saved = db.get(ArchiveSample, identity)
    if saved and saved.digest == stamp: return
    db.execute(delete(Hold).where(Hold.owner == owner))
    rows = [dict(id=policy.digest([owner, x]), owner=owner, event_id=x, instrument_key=None,
                 start_at=None, end_at=None, reason='Referenced evidence', expires_at=None) for x in sorted(ids)]
    rows += [dict(id=policy.digest([owner, k, str(a), str(b)]), owner=owner, event_id=None,
                  instrument_key=k, start_at=a, end_at=b, reason='Research input window' if research else 'Recorded execution window',
                  expires_at=None) for k,a,b in windows]
    bulk(db, Hold.__table__, rows, 'id')
    if saved:
        db.execute(ArchiveSample.__table__.update().where(ArchiveSample.key == identity).values(digest=stamp, observed_at=datetime.now(timezone.utc)))
    else:
        bulk(db, ArchiveSample.__table__, [dict(key=identity, digest=stamp, observed_at=datetime.now(timezone.utc))], 'key')


def install():
    global _INSTALLED
    if _INSTALLED: return
    _INSTALLED = True

    @event.listens_for(Session, 'before_flush')
    def before_flush(db, context, instances):
        if not policy.cached()['ready']: return
        from .capture import state_allowed
        rows = [r for r in list(db.new)+list(db.dirty)
                if hasattr(r, '__table__') and evidence_table(r.__table__.name)
                and (r.__table__.name != 'app_runtime_state' or state_allowed(r.key))]
        if not rows: return
        # Lock also serializes new research holds with a cleanup batch.
        if not inspect(db.connection()).has_table(Hold.__tablename__): return
        lock(db, shared=True); db.info['archive_evidence_rows'] = rows

    @event.listens_for(Session, 'after_flush')
    def after_flush(db, context):
        for row in db.info.pop('archive_evidence_rows', []):
            table = row.__table__; data = {c.name: getattr(row, c.name) for c in table.columns}
            ident = ':'.join(str(data[c.name]) for c in table.primary_key)
            protect(db, f'{table.name}:{ident}'[:240], data)
            if table.name!='app_runtime_state':
                db.info.setdefault('archive_committed_evidence',{})[f'{table.name}:{ident}']=data
            status=str(data.get('status') or '').lower()
            if status in ('open','armed','t1_hit'):
                db.info.setdefault('archive_active_keys',set()).update(references(data)[1])

    @event.listens_for(Session, 'after_commit')
    def after_commit(db):
        from .capture import capture_evidence
        for owner,value in db.info.pop('archive_committed_evidence',{}).items():
            try:capture_evidence(owner,value)
            except Exception:LOG.warning('Evidence archive capture deferred; source ledger is retained')
        keys=db.info.pop('archive_active_keys',set())
        if keys:
            try:
                from app.services.market_data_store import STORE
                STORE.demand(keys,'archive_execution',priority=180,ttl=300)
            except Exception:LOG.warning('Execution archive demand will retry on the next ledger update')

    @event.listens_for(Session, 'after_rollback')
    def after_rollback(db):
        db.info.pop('archive_active_keys',None);db.info.pop('archive_evidence_rows',None);db.info.pop('archive_committed_evidence',None)
