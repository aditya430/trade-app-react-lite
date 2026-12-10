"""Compact stock research labels reuse saved RS/rotation, with no evaluation."""
from datetime import datetime, timezone

import pytest
from sqlalchemy import delete, event

from app.db import SessionLocal
from app.models import AppRuntimeState
from app.services import terminal_display_snapshot as display


@pytest.fixture(autouse=True)
def isolated_display(clean_accounts):
    with SessionLocal.begin() as db:
        db.execute(delete(AppRuntimeState).where(AppRuntimeState.key.in_([display.STRENGTH, display.ROTATION])))
    yield
    with SessionLocal.begin() as db:
        db.execute(delete(AppRuntimeState).where(AppRuntimeState.key.in_([display.STRENGTH, display.ROTATION])))


def rotation():
    return {'as_of':'2026-12-09','groups':{
        'sector':[{'name':'Industrials','state':'improving','rank':4,'coverage_pct':98,'diagnostics':['not projected']}],
        'industry':[{'name':'Auto Components','state':'leading','rank':2,'coverage_pct':97,'diagnostics':['not projected']}],
    }}


def test_sector_industry_and_rs_are_read_in_one_bounded_projection():
    display.publish_rotation(rotation())
    display.publish_strength({'as_of':'2026-12-09','rows':[{'symbol':'TEST','rating':91,
        'horizon_ratings':{'1m':92,'3m':96,'6m':85,'12m':88},'rating_change_1w':4,
        'change_1w_date':'2026-12-02','change_1w_source':'saved snapshot'}]})
    queries=[]
    def record(conn,cursor,statement,parameters,context,executemany):
        if statement.lstrip().upper().startswith('SELECT'):queries.append(statement)
    with SessionLocal() as db:
        bind=db.get_bind()
        event.listen(bind,'before_cursor_execute',record)
        try:
            result=display.read(db,'TEST','Industrials','2026-12-09',91,'Auto Components')
        finally:
            event.remove(bind,'before_cursor_execute',record)
    assert len(queries)==1
    assert result['sector_state']=='improving' and result['sector_rank']==4
    assert result['industry_state']=='leading' and result['industry_rank']==2
    assert result['rs_horizons']['3m']==96 and result['rs_change_1w']==4
    with SessionLocal() as db:
        saved=db.get(AppRuntimeState,display.ROTATION).payload
    assert saved['industries']['Auto Components']=={'state':'leading','rank':2,'coverage_pct':97}
    assert 'diagnostics' not in str(saved)


def test_legacy_projection_missing_industry_and_invalid_states_stay_unavailable():
    display._save(display.ROTATION,{'as_of':'2026-12-09','sectors':{'Industrials':{'state':'improving','rank':4}}})
    with SessionLocal() as db:
        result=display.read(db,'TEST','Industrials',None,None,'Auto Components')
    assert result['sector_state']=='improving' and result['industry_state'] is None
    assert result['rs_horizons']=={} and result['rs_change_1w'] is None
    snapshot=rotation();snapshot['groups']['industry'][0]['state']='unknown-state'
    display.publish_rotation(snapshot)
    with SessionLocal() as db:
        assert display.read(db,'TEST','Industrials',None,None,'Auto Components')['industry_state'] is None


def test_rating_mismatch_does_not_mix_rs_snapshots_with_independent_rotation():
    display.publish_rotation(rotation())
    display.publish_strength({'as_of':'2026-12-08','rows':[{'symbol':'TEST','rating':90,'horizon_ratings':{'3m':95},'rating_change_1w':2}]})
    with SessionLocal() as db:
        result=display.read(db,'TEST','Industrials','2026-12-09',91,'Auto Components')
    assert result['rs_horizons']=={} and result['rs_change_1w'] is None
    assert result['industry_state']=='leading'


def test_unchanged_snapshot_does_not_rewrite_and_older_snapshot_does_not_replace_it():
    display.publish_rotation(rotation())
    fixed=datetime(2026,12,9,tzinfo=timezone.utc)
    with SessionLocal.begin() as db:
        db.get(AppRuntimeState,display.ROTATION).updated_at=fixed
    display.publish_rotation(rotation())
    older=rotation();older['as_of']='2026-12-08';older['groups']['industry'][0]['state']='lagging'
    display.publish_rotation(older)
    with SessionLocal() as db:
        saved=db.get(AppRuntimeState,display.ROTATION)
        assert saved.updated_at==fixed
        assert saved.payload['industries']['Auto Components']['state']=='leading'
