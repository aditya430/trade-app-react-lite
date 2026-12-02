"""Durable RS changes and account-specific read receipts. No trading side effects."""
from hashlib import sha256
from sqlalchemy import literal, func, select
from sqlalchemy.orm import aliased
from app.db import SessionLocal
from app.models import AppRuntimeState
from app.services.notification_retention import RETENTION, NOTE, window, metadata, utc

EVENT_PREFIX='rs_event_v1:'
READ_PREFIX='rs_read_v1:'


def digest(value):return sha256(str(value).encode()).hexdigest()


def _insert(db, rows):
    if not rows:return
    if db.bind.dialect.name=='postgresql':
        from sqlalchemy.dialects.postgresql import insert
    elif db.bind.dialect.name=='sqlite':
        from sqlalchemy.dialects.sqlite import insert
    else:raise ValueError('RS alert history requires PostgreSQL or SQLite.')
    db.execute(insert(AppRuntimeState).values(rows).on_conflict_do_nothing(index_elements=['key']))


def record(snapshot, *, now=None):
    now,_=window(now)
    rows=[]
    for alert in snapshot.get('changes',snapshot.get('alerts',[])):
        event={**alert,'detected_at':now.isoformat(),'previous_date':alert.get('previous_date',snapshot.get('previous_date')),
               'period_start':alert.get('period_start',snapshot.get('period_start')),
               'window_label':alert.get('window_label',snapshot.get('window_label')),
               'universe_label':alert.get('universe_label',snapshot.get('universe_label')),
               'benchmark':alert.get('benchmark','Nifty 50')}
        rows.append({'key':EVENT_PREFIX+digest(alert['id']),'payload':event,'updated_at':now})
    with SessionLocal() as db:
        _insert(db,rows);db.commit()


def active_alerts(alerts, *, now=None):
    """Use the original persisted detection time, never the latest poll time."""
    now,cutoff=window(now)
    keys={EVENT_PREFIX+digest(alert['id']) for alert in alerts}
    if not keys:return []
    with SessionLocal() as db:
        found=dict(db.execute(select(AppRuntimeState.key,AppRuntimeState.updated_at).where(
            AppRuntimeState.key.in_(keys),AppRuntimeState.updated_at>cutoff,AppRuntimeState.updated_at<=now)).all())
    return [{**alert,'detected_at':utc(found[EVENT_PREFIX+digest(alert['id'])]).isoformat(),
             'expires_at':(utc(found[EVENT_PREFIX+digest(alert['id'])])+RETENTION).isoformat()}
            for alert in alerts if EVENT_PREFIX+digest(alert['id']) in found]


def list_events(user_id, limit=100, offset=0, *, now=None):
    now,cutoff=window(now)
    prefix=READ_PREFIX+digest(user_id)[:24]+':'
    with SessionLocal() as db:
        receipt=aliased(AppRuntimeState)
        query=db.query(AppRuntimeState,receipt.key).outerjoin(receipt,receipt.key==literal(prefix)+func.substr(AppRuntimeState.key,len(EVENT_PREFIX)+1)).filter(AppRuntimeState.key.startswith(EVENT_PREFIX),AppRuntimeState.updated_at>cutoff,AppRuntimeState.updated_at<=now)
        total=query.count();unread=query.filter(receipt.key.is_(None)).count()
        found=query.order_by(AppRuntimeState.updated_at.desc(),AppRuntimeState.key).offset(offset).limit(limit).all()
        first=db.scalar(select(func.min(AppRuntimeState.updated_at)).where(AppRuntimeState.key.startswith(EVENT_PREFIX),AppRuntimeState.updated_at>cutoff,AppRuntimeState.updated_at<=now))
        return {'events':[{**row.payload,'read':seen is not None,'detected_at':utc(row.updated_at).isoformat(),'expires_at':(utc(row.updated_at)+RETENTION).isoformat()} for row,seen in found], 'total':total,'unread_count':unread,
                'next_offset':offset+len(found) if offset+len(found)<total else None,
                'note':NOTE,**metadata(now,first)}


def mark_read(user_id, ids, *, now=None):
    if not isinstance(ids,list) or len(ids)>500 or any(not isinstance(i,str) or len(i)>300 for i in ids):raise ValueError('Provide up to 500 valid alert IDs.')
    keys={EVENT_PREFIX+digest(i) for i in ids}
    prefix=READ_PREFIX+digest(user_id)[:24]+':'
    now,cutoff=window(now)
    with SessionLocal() as db:
        existing=db.query(AppRuntimeState.key).filter(AppRuntimeState.key.in_(keys),AppRuntimeState.updated_at>cutoff,AppRuntimeState.updated_at<=now).all()
        _insert(db,[{'key':prefix+key[len(EVENT_PREFIX):],'payload':{'read_at':now.isoformat()},'updated_at':now} for (key,) in existing])
        db.commit()
    return {'marked':len(existing)}
