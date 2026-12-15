"""Momentum Leaders reuses the saved weekly ranking, never scores another model."""
import pytest
from sqlalchemy import event
from app.db import SessionLocal, background_engine
from app.models import StrategyReadModel, AppRuntimeState
from app.services.terminal_boards import weekly_ranking, momentum_page, merged_stock


def origin(identity,score,rank=1,at='2026-12-11'):
    return {'source_id':identity,'source_at':at,'value':{'symbol':'TIERTEST','score':score,'rank':rank}}


@pytest.mark.parametrize('score,rank,tier',[(0.15,20,'Leadership'),(0.15,21,'Trend'),(0.1499,1,'Choppy'),(0,1,'Noise'),(-1,1,'Noise'),(0.3,None,'Trend')])
def test_same_weekly_tier_thresholds(score,rank,tier):
    value=weekly_ranking([origin('cash',score,rank)])
    assert value=={'tier':tier,'score':score,'score_as_of':'2026-12-11','score_source':'cash'}


def test_only_common_weekly_scores_and_freshest_permitted_snapshot_are_used():
    rows=[origin('cash',0.2,22),origin('fnoLeadership',0.3,2),origin('cashv2',999,1,at='2026-12-14'),origin('futuresMomentum',888,1)]
    assert weekly_ranking(rows)['score']==0.2  # Weekly Cash wins a same-session tie.
    rows[1]['source_at']='2026-12-12'
    assert weekly_ranking(rows)['score']==0.3
    assert weekly_ranking(rows[2:])['score'] is None
    for bad in (None,True,'bad',float('nan'),float('inf')):
        assert weekly_ranking([origin('cash',bad)])['score'] is None


def test_page_projects_full_weekly_ranking_without_books_or_extra_queries(monkeypatch):
    from app.services import terminal_rankings
    key='terminal-weekly-tier_test'
    monkeypatch.setattr(terminal_rankings,'cash_keys',lambda members:{'cash':key} if 'cash' in members else {})
    with SessionLocal() as db,db.begin():
        for identity in ('cash','cashv2','momentum15'):
            db.query(StrategyReadModel).filter_by(strategy_id=identity).delete()
            db.add(StrategyReadModel(strategy_id=identity,versions={},summary={},metadata_json={},
                open_rows=[{'symbol':'PRIVATE','pnl':999999}],closed_rows=[],
                watchlist_rows=[{'symbol':'TIERTEST','score':777,'rank':1,'rs_rating':90}]))
        db.add(AppRuntimeState(key=key,payload={'generated_reports':{'2026-12-11':{'date':'2026-12-11','stocks':[
            {'symbol':'TIERTEST','score':0.2,'rank':23,'rs_rating':90,'entry_price':999999},
            {'symbol':'TIEROTHER','score':0,'rank':99,'rs_rating':86}]}}}))
    sql=[]
    def capture(conn,cursor,statement,params,context,many):sql.append(statement)
    try:
        event.listen(background_engine,'before_cursor_execute',capture)
        try:
            with SessionLocal() as db:
                total,raw=momentum_page(db,['cash','cashv2','momentum15'],'',0,25,{},['TIERTEST','TIEROTHER'])
        finally:event.remove(background_engine,'before_cursor_execute',capture)
        assert total==2 and [r['symbol'] for r in raw]==['TIERTEST','TIEROTHER']
        assert len(sql)==1 and 'open_rows' not in sql[0] and 'closed_rows' not in sql[0]
        rows=[merged_stock(r,{},None) for r in raw]
        assert [(r['tier'],r['score']) for r in rows]==[('Trend',0.2),('Noise',0)]
        assert '999999' not in str(rows) and all('score' not in o and 'rank' not in o for r in rows for o in r['origins'])
        assert next(o for o in raw[0]['origins'] if o['source_id']=='cashv2')['value'].get('score') is None
        with SessionLocal() as db:
            _,restricted=momentum_page(db,['momentum15'],'',0,25,{},['TIERTEST'])
        assert merged_stock(restricted[0],{},None)['score'] is None
    finally:
        with SessionLocal() as db,db.begin():
            db.query(StrategyReadModel).filter(StrategyReadModel.strategy_id.in_(['cash','cashv2','momentum15'])).delete()
            db.query(AppRuntimeState).filter_by(key=key).delete()
