"""Latest compact analytical labels, published by existing RS preparation only.

Terminal reads a single stock/sector projection. It never invokes a ranking,
rotation evaluation, history download or background preparation for these labels.
"""
from datetime import datetime,timezone
import hashlib
import json
import logging
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from app.db import SessionLocal
from app.models import AppRuntimeState

STRENGTH='terminal:rs-display:v1'
ROTATION='terminal:rotation-display:v1'
LOG=logging.getLogger(__name__)


def _save(key,payload):
    from sqlalchemy.dialects.postgresql import insert
    fingerprint=hashlib.sha256(json.dumps(payload,sort_keys=True).encode()).hexdigest()[:24]
    payload={**payload,'version':fingerprint}
    with SessionLocal() as db,db.begin():
        statement=insert(AppRuntimeState).values(key=key,payload=payload,updated_at=datetime.now(timezone.utc))
        db.execute(statement.on_conflict_do_update(index_elements=['key'],set_={'payload':payload,'updated_at':datetime.now(timezone.utc)},
            where=(AppRuntimeState.payload['version'].as_string().is_distinct_from(fingerprint)) &
                  (AppRuntimeState.payload['as_of'].as_string()<=payload['as_of'])))


def publish_strength(snapshot):
    fields=('rating','horizon_ratings','rating_change_1w','change_1w_date','change_1w_source')
    try:
        _save(STRENGTH,{'as_of':snapshot['as_of'],'stocks':{row['symbol']:{key:row.get(key) for key in fields}
            for row in snapshot['rows']}})
    except SQLAlchemyError as exc:LOG.warning('Compact RS display unavailable (%s)',type(exc).__name__)


def publish_rotation(snapshot):
    try:
        _save(ROTATION,{'as_of':snapshot['as_of'],'sectors':{row['name']:{key:row.get(key) for key in ('state','rank','coverage_pct')}
            for row in snapshot['groups'].get('sector',[])},
            'industries':{row['name']:{key:row.get(key) for key in ('state','rank','coverage_pct')}
            for row in snapshot['groups'].get('industry',[])}})
    except SQLAlchemyError as exc:LOG.warning('Compact sector display unavailable (%s)',type(exc).__name__)


STATES=('leading','improving','weakening','lagging','neutral')


def read(db,symbol,sector,rating_as_of,rating,industry=None):
    rows=db.execute(select(AppRuntimeState.key,AppRuntimeState.payload['as_of'].as_string(),
        AppRuntimeState.payload['stocks'][symbol],AppRuntimeState.payload['sectors'][sector],
        AppRuntimeState.payload['industries'][industry or '']).where(
        AppRuntimeState.key.in_([STRENGTH,ROTATION]))).all()
    result={'rs_horizons':{},'rs_change_1w':None,'sector_state':None,'industry_state':None}
    for key,as_of,stock,group,industry_group in rows:
        if key==ROTATION and industry_group:
            result.update(industry_state=industry_group.get('state') if industry_group.get('state') in STATES else None,
                          industry_rank=industry_group.get('rank'))
        if key==STRENGTH and stock and as_of==rating_as_of and stock.get('rating')==rating:
            result.update(rs_horizons=stock.get('horizon_ratings') or {},rs_change_1w=stock.get('rating_change_1w'),
                rs_change_from=stock.get('change_1w_date'),rs_change_source=stock.get('change_1w_source'))
        elif key==ROTATION and group:
            result.update(sector_state=group.get('state') if group.get('state') in ('leading','improving','weakening','lagging','neutral') else None,
                sector_as_of=as_of,sector_rank=group.get('rank'))
    return result
