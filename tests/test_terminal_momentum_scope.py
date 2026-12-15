"""All weekly Leadership/Trend stocks plus RS > 85; compact saved-data pages."""
from datetime import datetime,timezone
from copy import deepcopy
import pytest
from app.db import SessionLocal
from app.models import StrategyReadModel,AppRuntimeState
from app.services import screener_terminal as terminal,terminal_rankings,terminal_boards

USER={'id':97531,'is_admin':False,'scanner_permissions':['cash','momentum15']}
KEY='terminal:momentum_scope_test'
RSKEY=terminal.RS_PREFIX+'2026-12-11'
AT=datetime(2026,12,11,18,tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def prepared(monkeypatch):
    import requests
    monkeypatch.setattr(requests.sessions.Session,'request',lambda *a,**kw:pytest.fail('Terminal must not contact a provider'))
    leaders=[f'L{i:03}' for i in range(1,31)]
    symbols=leaders+['HIGH_NOISE','LOW_NOISE','RS_ONLY','LOW_UNRANKED','MONTHLY_ONLY','MONTHLY_RS','INVALID']
    monkeypatch.setattr(terminal_boards,'constituents',lambda universe:(tuple(symbols),'scope_test'))
    fno=set(leaders[::2]+['RS_ONLY'])
    monkeypatch.setattr(terminal_boards,'market_members',lambda items,market:(tuple(s for s in items if market=='all' or (s in fno if market=='fno' else s not in fno)),'scope_'+market))
    monkeypatch.setattr(terminal,'passive_instruments',lambda:({},{},{}))
    monkeypatch.setattr(terminal_rankings,'cash_keys',lambda members:{'cash':KEY} if 'cash' in members else {})
    ranking=[{'symbol':s,'rank':i+1,'score':.21345678901234567 if i==0 else .2,'rs_rating':60} for i,s in enumerate(leaders)]
    ranking += [{'symbol':'HIGH_NOISE','rank':31,'score':0,'rs_rating':86},
        {'symbol':'LOW_NOISE','rank':32,'score':0,'rs_rating':99},
        {'symbol':'INVALID','rank':33,'score':'bad','rs_rating':88}]
    ratings={s:60 for s in leaders}|{'HIGH_NOISE':86,'LOW_NOISE':85,'RS_ONLY':96,'LOW_UNRANKED':85,'MONTHLY_ONLY':84,'MONTHLY_RS':90,'INVALID':88,'OUTSIDE':99}
    with SessionLocal() as db,db.begin():
        db.query(StrategyReadModel).filter(StrategyReadModel.strategy_id.in_(['cash','momentum15'])).delete()
        db.query(AppRuntimeState).filter(AppRuntimeState.key.in_([KEY,RSKEY])).delete()
        db.add(StrategyReadModel(strategy_id='cash',source_at=AT,updated_at=AT,versions={},summary={},metadata_json={},open_rows=[{'symbol':'PRIVATE','pnl':999999}],closed_rows=[],watchlist_rows=[]))
        db.add(StrategyReadModel(strategy_id='momentum15',source_at=AT,updated_at=AT,versions={},summary={},metadata_json={},open_rows=[],closed_rows=[],watchlist_rows=[{'symbol':s,'score':999} for s in ('MONTHLY_ONLY','MONTHLY_RS')]))
        db.add(AppRuntimeState(key=KEY,payload={'generated_reports':{'2026-12-11':{'date':'2026-12-11','stocks':ranking}}}))
        db.add(AppRuntimeState(key=RSKEY,updated_at=AT,payload={'as_of':'2026-12-11','ratings':ratings}))
    yield
    with SessionLocal() as db,db.begin():
        db.query(StrategyReadModel).filter(StrategyReadModel.strategy_id.in_(['cash','momentum15'])).delete()
        db.query(AppRuntimeState).filter(AppRuntimeState.key.in_([KEY,RSKEY])).delete()


def card(**kw):
    return terminal.board(USER,'cash',source='momentumLeaders',**kw)['cards'][0]


def test_full_eligible_list_and_membership_are_not_limited_to_top_25():
    first=card();second=card(offsets={'momentumLeaders':20})
    assert first['total']==second['total']==34
    assert len(first['rows'])==20 and len(second['rows'])==14
    assert first['has_more'] and not second['has_more']
    assert len(first['members'])==len(second['members'])==34
    assert not set(r['symbol'] for r in first['rows'])&set(r['symbol'] for r in second['rows'])
    all_rows=card(sizes={'momentumLeaders':'all'})
    assert len(all_rows['rows'])==34 and not all_rows['has_more']
    assert card(offsets={'momentumLeaders':100})['rows']==[]
    assert 'fixed_limit' not in first['source']
    assert 'PRIVATE' not in str(all_rows) and '999999' not in str(all_rows)


@pytest.mark.parametrize('tier,count',[('all',34),('leadership',20),('trend',10),('noise',1),('unranked',3)])
def test_tier_filter_applies_before_count_and_pagination(tier,count):
    row=card(momentum_tier=tier,sizes={'momentumLeaders':'all'})
    assert row['total']==len(row['rows'])==count
    if tier!='all':assert all((r['tier'] or 'unranked').lower()==tier for r in row['rows'])
    assert row['filters']['tier']==tier


def test_strict_rs_threshold_and_unranked_stocks_without_strategy_watchlists():
    rows={r['symbol']:r for r in card(sizes={'momentumLeaders':'all'})['rows']}
    assert rows['RS_ONLY']['rs_rating']==96 and rows['RS_ONLY']['tier'] is None and rows['RS_ONLY']['origins']==[]
    assert rows['HIGH_NOISE']['tier']=='Noise' and rows['HIGH_NOISE']['score']==0
    assert rows['INVALID']['tier'] is None and rows['INVALID']['score'] is None
    assert 'LOW_NOISE' not in rows and 'LOW_UNRANKED' not in rows and 'MONTHLY_ONLY' not in rows and 'OUTSIDE' not in rows
    assert rows['MONTHLY_RS']['score'] is None  # Monthly score is not a weekly ranking.
    assert card(rs_above=85)['total']==4
    assert card(market='fno')['total']==16
    assert card(market='cash')['total']==18
    assert card(query='L00')['total']==9


def test_combined_pages_hydrate_only_the_selected_symbols_and_keep_total_membership():
    first=terminal.board(USER,'cash',source='momentumLeaders',combined=True)
    second=terminal.board(USER,'cash',source='momentumLeaders',combined=True,match_offset=20)
    assert first['matches']['total']==second['matches']['total']==34
    assert len(first['cards'][0]['rows'])==20 and len(second['cards'][0]['rows'])==14
    assert len(first['cards'][0]['members'])==34
    assert [r['symbol'] for r in first['cards'][0]['rows']]==first['matches']['symbols']
    assert not set(first['matches']['symbols'])&set(second['matches']['symbols'])
    detail=terminal.board(USER,'cash',source='momentumLeaders',detail_symbols=['RS_ONLY'])
    assert [r['symbol'] for r in detail['cards'][0]['rows']]==['RS_ONLY']


def test_versions_permissions_and_research_are_preserved():
    first=terminal.board(USER,'cash',source='momentumLeaders')
    assert terminal.board(USER,'cash',source='momentumLeaders',version=first['version'])['status']=='unchanged'
    filtered=terminal.board(USER,'cash',source='momentumLeaders',momentum_tier='trend',version=first['version'])
    assert filtered['version']!=first['version'] and filtered['cards'][0]['total']==10
    with pytest.raises(ValueError):card(momentum_tier='bad')
    denied={**USER,'scanner_permissions':[]}
    if not any(s['id']=='momentumLeaders' for s in terminal.allowed_sources(denied)):
        with pytest.raises(PermissionError):terminal.board(denied,'cash',source='momentumLeaders')
    with SessionLocal() as db:
        before=deepcopy(db.get(StrategyReadModel,'cash').open_rows)
    card(sizes={'momentumLeaders':'all'})
    with SessionLocal() as db:assert db.get(StrategyReadModel,'cash').open_rows==before


@pytest.mark.parametrize('selection,count,canonical',[
    ('leadership,trend',30,'leadership,trend'),('trend,leadership,trend',30,'leadership,trend'),
    ('noise,unranked',4,'noise,unranked'),('leadership,noise',21,'leadership,noise'),
    ('unranked,trend,leadership,noise,choppy',34,'all')])
def test_multiple_tiers_use_union_before_paging_and_canonical_cache_identity(selection,count,canonical):
    value=terminal.board(USER,'cash',source='momentumLeaders',momentum_tier=selection,sizes={'momentumLeaders':'all'})
    assert value['cards'][0]['total']==len(value['cards'][0]['rows'])==count
    assert value['cards'][0]['filters']['tier']==canonical
    assert terminal.board(USER,'cash',source='momentumLeaders',momentum_tier=canonical,sizes={'momentumLeaders':'all'},version=value['version'])['status']=='unchanged'
    assert card(momentum_tier='leadership,trend',rs_above=85)['total']==0


@pytest.mark.parametrize('selection',['all,trend','trend,','bad,leadership',True,[], 'x'*81])
def test_invalid_tier_combinations_are_rejected(selection):
    with pytest.raises(ValueError):card(momentum_tier=selection)


def test_focused_page_returns_other_permitted_counts_without_hydrating_rows(monkeypatch):
    user={**USER,'scanner_permissions':[*USER['scanner_permissions'],'vcp']}
    with SessionLocal.begin() as db:
        db.query(StrategyReadModel).filter_by(strategy_id='vcp').delete()
        db.add(StrategyReadModel(strategy_id='vcp',source_at=AT,updated_at=AT,versions={'watchlist_rows':'one'},
            summary={},metadata_json={},open_rows=[],closed_rows=[],
            watchlist_rows=[{'Symbol':'RS_ONLY'},{'Symbol':'HIGH_NOISE'}]))
    original=terminal.card_pages;calls=[]
    def pages(*args,**kwargs):
        calls.append((args[1],args[7] if len(args)>7 else None,kwargs.get('row_symbols')))
        return original(*args,**kwargs)
    monkeypatch.setattr(terminal,'card_pages',pages)
    try:
        value=terminal.board(user,'cash',source='momentumLeaders')
        assert value['counts']['momentumLeaders']==34 and value['counts']['vcp']==2
        assert set(value['counts'])=={d['id'] for d in terminal_boards.allowed(user)}
        assert [c['source']['id'] for c in value['cards']]==['momentumLeaders']
        assert any('vcp' in ids and fields==[] and row_symbols==[] for ids,fields,row_symbols in calls)
        focused=terminal.board(user,'cash',source='vcp',rs_above=90)
        assert focused['counts']['momentumLeaders']==1 and focused['counts']['vcp']==1
        assert terminal.board(user,'cash',source='vcp',rs_above=90,version=focused['version'])['status']=='unchanged'
        with SessionLocal.begin() as db:
            row=db.get(StrategyReadModel,'vcp');row.watchlist_rows=[];row.versions={'watchlist_rows':'two'}
        changed=terminal.board(user,'cash',source='momentumLeaders',version=value['version'])
        assert changed['status']=='ok' and changed['counts']['vcp']==0
        assert 'vcp' not in terminal.board(USER,'cash',source='momentumLeaders')['counts']
    finally:
        with SessionLocal.begin() as db:db.query(StrategyReadModel).filter_by(strategy_id='vcp').delete()


def test_choppy_filter_uses_the_saved_score_and_existing_rs_gate_before_paging():
    with SessionLocal.begin() as db:
        record=db.get(AppRuntimeState,KEY);saved=deepcopy(record.payload)
        next(r for r in saved['generated_reports']['2026-12-11']['stocks'] if r['symbol']=='LOW_NOISE')['score']=.10
        record.payload=saved
        record=db.get(AppRuntimeState,RSKEY);saved=deepcopy(record.payload)
        saved['ratings']['LOW_NOISE']=86;record.payload=saved
    value=card(momentum_tier='choppy',sizes={'momentumLeaders':'all'})
    assert value['total']==1 and value['rows'][0]['symbol']=='LOW_NOISE'
    assert value['rows'][0]['tier']=='Choppy' and value['rows'][0]['score']==.10
    assert card(momentum_tier='noise')['total']==1
    mixed=card(momentum_tier='noise,choppy')
    assert mixed['total']==2 and mixed['filters']['tier']=='choppy,noise'
    assert card(momentum_tier='choppy',rs_above=90)['total']==0
