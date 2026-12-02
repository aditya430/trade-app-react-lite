from dataclasses import asdict, replace
from datetime import datetime, timedelta, date
import copy
import csv
import hashlib
import io
import json
import zipfile

import pandas as pd
import pytest

from app.services.weekly_momentum.engine import IST, Settings, advance, prepare, next_session, review_date

NOW=datetime(2026,11,16,9,16,tzinfo=IST)
C=Settings()


def quote(price=200,now=NOW):
    return dict(ltp=price,bid=price-.01,ask=price+.01,bid_qty=10000,ask_qty=10000,quoted_at=now.isoformat(),daily_change_pct=1.5)


def fixture(count=5,now=NOW):
    rows=[];inputs={}
    for i in range(count):
        s=f'S{i}';rows.append(dict(symbol=s,side='LONG',signal_date='2026-11-13',rank=i+1,return_12m_pct=100-i,
          signal_close=200,ema50=190,ema200=150,high_distance_pct=0,status='Watching',checks={'trend':{'passed':True,'reason':'Close>EMA50>EMA200'}}))
        contracts=[dict(instrument_key=s,contract=s+' NOV FUT',lot_size=100,tick_size=.01,expiry='2026-11-24'),
                   dict(instrument_key=s+'NEXT',contract=s+' DEC FUT',lot_size=150,tick_size=.01,expiry='2026-12-29')]
        inputs[s]={'contracts':contracts,'quotes':{s:quote(now=now),s+'NEXT':quote(201,now)}}
    gate=dict(available=True,entry_passed=True,exit_passed=False,price=1000,ema=990,breadth_pct=60)
    return inputs,dict(review_date='2026-11-13',execution_date='2026-11-16',ranking=rows,evaluations=rows,market_gate=gate,ranking_available=True)


def test_weekly_entry_one_lot_no_risk_sizing_and_restart_consumption():
    inputs,review=fixture();state=advance({},inputs,review,NOW,C)
    assert len(state['open_positions'])==5
    assert all(p['lots']==1 and p['quantity']==100 for p in state['open_positions'])
    assert all(p['market_benchmark']=='Nifty 500' for p in state['open_positions'])
    assert state['open_positions'][0]['entry_price']==inputs['S0']['quotes']['S0']['ask']
    assert all(p['net_pnl']==p['gross_pnl']-p['cost'] and p['cost']>500 for p in state['open_positions'])
    state=advance(json.loads(json.dumps(state)),inputs,review,NOW+timedelta(seconds=1),replace(C,initial_capital=10000000))
    assert len(state['open_positions'])==5 and len(state['events'])==5
    # A consumed weekly identity cannot be reopened after a manual removal or new settings.
    state['open_positions'].clear()
    assert not advance(state,inputs,review,NOW+timedelta(seconds=2),replace(C,min_price=21))['open_positions']


@pytest.mark.parametrize('change',['stale','spread','depth','margin','gate','unavailable','ranking','late','after_hours','holiday','disabled'])
def test_entry_guards(change):
    inputs,review=fixture(1);config=C;now=NOW;trading=True
    if change=='stale':inputs['S0']['quotes']['S0']['quoted_at']=(NOW-timedelta(seconds=31)).isoformat()
    if change=='spread':inputs['S0']['quotes']['S0']['ask']=210
    if change=='depth':inputs['S0']['quotes']['S0']['ask_qty']=1
    if change=='margin':config=replace(C,initial_capital=100)
    if change=='gate':review['market_gate']['entry_passed']=False
    if change=='unavailable':review['market_gate']['available']=False
    if change=='ranking':review['ranking_available']=False
    if change=='late':now=NOW.replace(minute=20)
    if change=='after_hours':now=NOW.replace(hour=18)
    if change=='holiday':trading=False
    if change=='disabled':config=replace(C,enabled=False)
    assert not advance({},inputs,review,now,config,trading_day=trading)['open_positions']


def test_capacity_block_is_consumed_not_queued():
    inputs,review=fixture(6);state=advance({},inputs,review,NOW,replace(C,max_positions=6))
    # A sixth top candidate with a frozen five-slot state cannot enter later.
    state['open_positions']=state['open_positions'][:5];state['setups'].pop(next(k for k,v in state['setups'].items() if v['symbol']=='S5'))
    state=advance(state,inputs,review,NOW+timedelta(seconds=1),C)
    # Rank6 is outside this profile's top5 and has no queued admission.
    state['open_positions'].pop()
    assert len(advance(state,inputs,review,NOW+timedelta(seconds=2),C)['open_positions'])==4


def test_rank_exit_pending_real_quote_and_no_new_midweek_admission():
    inputs,review=fixture(1);state=advance({},inputs,review,NOW,C)
    later=NOW+timedelta(days=7);new_inputs,new_review=fixture(1,now=later)
    new_review.update(review_date='2026-11-20',execution_date='2026-11-23',ranking=[])
    new_inputs['S0']['quotes']['S0']={}
    waiting=advance(state,new_inputs,new_review,later,C)
    assert waiting['open_positions'][0]['pending_exit_reason']=='outside_weekly_top5'
    new_inputs['S0']['quotes']['S0']=quote(210,later)
    closed=advance(waiting,new_inputs,new_review,later+timedelta(seconds=1),C)
    assert closed['closed_trades'][0]['exit_price']==209.99
    assert closed['closed_trades'][0]['net_pnl']>0
    assert not closed['open_positions']
    # No next-day entry of a previously missed weekly rank.
    assert not advance({},fixture(now=NOW+timedelta(days=1))[0],review,NOW+timedelta(days=1),C)['open_positions']


def test_market_exit_retains_frozen_costs_and_pending_reason():
    inputs,review=fixture(1);state=advance({},inputs,review,NOW,C)
    review['market_gate']['exit_passed']=True;inputs['S0']['quotes']['S0']['bid_qty']=0
    pending=advance(state,inputs,review,NOW+timedelta(seconds=1),replace(C,enabled=False,brokerage_per_lot=999))
    assert pending['open_positions'][0]['pending_exit_reason']=='market_regime_exit'
    inputs['S0']['quotes']['S0']=quote(180)
    closed=advance(pending,inputs,review,NOW+timedelta(seconds=2),replace(C,enabled=False,brokerage_per_lot=999))
    p=closed['closed_trades'][0]
    assert p['parameters']['brokerage_per_lot']==500 and p['net_pnl']<0
    assert len(closed['events'])==2


def test_held_market_exit_thresholds_are_not_replaced_by_admin_edits():
    inputs,review=fixture(1);state=advance({},inputs,review,NOW,C)
    p=state['open_positions'][0]
    review['market_gate']['exit_passed']=True
    review['position_gates']={p['settings_version']:{'exit_passed':False}}
    retained=advance(state,inputs,review,NOW+timedelta(seconds=1),replace(C,exit_closes=1))
    assert len(retained['open_positions'])==1 and not retained['closed_trades']


def test_missing_cash_history_does_not_suppress_held_futures_exit_quotes(monkeypatch):
    from types import SimpleNamespace
    from app.services.weekly_momentum import data as adapter
    from app.services import cash_daily_history,monthly_options_data,upstox_client
    from app.services.daily_trend import data as shared
    inputs,review=fixture(1);state=advance({},inputs,review,NOW,C)
    monkeypatch.setattr(upstox_client,'UpstoxClient',lambda:SimpleNamespace(is_authenticated=lambda:True))
    monkeypatch.setattr(monthly_options_data,'market_calendar',lambda *a:set())
    monkeypatch.setattr(cash_daily_history,'load_daily_history',lambda:{})
    monkeypatch.setattr(cash_daily_history,'request_daily_history_refresh',lambda **k:(_ for _ in ()).throw(ValueError('Unavailable')))
    monkeypatch.setattr(adapter.reference_history,'load',lambda *a:{})
    monkeypatch.setattr(adapter.reference_history,'request_refresh',lambda *a:{'status':'waiting','message':'History warming'})
    monkeypatch.setattr(shared,'catalogue',lambda day:{'S0':{'contracts':inputs['S0']['contracts']}})
    monkeypatch.setattr(shared,'quotes',lambda client,keys:{'S0':quote(210)})
    adapter._PREPARED.clear();adapter._REFRESH_AFTER=0
    actual,missing,trading,holidays=adapter.load_inputs(state,NOW,C)
    assert actual['S0']['quotes']['S0']['bid']==209.99
    assert missing['data_errors'] and not missing.get('ranking_available')
    closed=advance(state,actual,missing,NOW,replace(C,kill_switch=True),holidays=holidays,trading_day=trading)
    assert closed['closed_trades'][0]['exit_reason']=='admin_kill_switch'


def test_legacy_held_gate_uses750_while_new_paper_default_uses500(monkeypatch):
    from types import SimpleNamespace
    from app.services.weekly_momentum import data as adapter
    from app.services import cash_daily_history,monthly_options_data,upstox_client
    from app.services.daily_trend import data as shared
    inputs,report=fixture(1);state=advance({},inputs,report,NOW,C)
    p=state['open_positions'][0];p['parameters'].pop('market_nifty500');p['settings_version']='legacy-v1'
    p.pop('market_benchmark')
    monkeypatch.setattr(upstox_client,'UpstoxClient',lambda:SimpleNamespace(is_authenticated=lambda:True))
    monkeypatch.setattr(monthly_options_data,'market_calendar',lambda *a:set())
    monkeypatch.setattr(cash_daily_history,'load_daily_history',lambda:{})
    monkeypatch.setattr(shared,'catalogue',lambda day:{'S0':{'contracts':inputs['S0']['contracts']}})
    monkeypatch.setattr(shared,'quotes',lambda client,keys:{'S0':quote(210)})
    monkeypatch.setattr(adapter.reference_history,'load',lambda selected:{'updated_at':str(selected)})
    monkeypatch.setattr(adapter.reference_history,'request_refresh',lambda *a:{'status':'complete','message':'Ready'})
    calls=[]
    def prepare(histories,index,universe,now,config,*args,**kwargs):
        calls.append(config.market_nifty500)
        result=copy.deepcopy(report);result['market_gate']['exit_passed']=config.market_nifty500
        return result
    monkeypatch.setattr(adapter,'prepare',prepare);adapter._PREPARED.clear()
    observed,review,trading,holidays=adapter.load_inputs(state,NOW,C)
    assert calls==[True,False] and not review['position_gates']['legacy-v1']['exit_passed']
    result=advance(state,observed,review,NOW,C,trading_day=trading,holidays=holidays)
    assert len(result['open_positions'])==1 and not result['closed_trades']


def test_roll_is_one_new_lot_linked_and_deduplicated():
    inputs,review=fixture(1);state=advance({},inputs,review,NOW,C);p=state['open_positions'][0]
    later=datetime(2026,11,23,15,15,tzinfo=IST);inputs,review=fixture(1,now=later)
    review.update(review_date='2026-11-20',execution_date='2026-11-23')
    rolled=advance(state,inputs,review,later,C)
    assert rolled['closed_trades'][0]['exit_reason']=='rollover'
    assert rolled['open_positions'][0]['quantity']==150 and rolled['open_positions'][0]['lots']==1
    assert rolled['open_positions'][0]['rolled_from']==p['trade_id']
    assert len(advance(rolled,inputs,review,later+timedelta(seconds=1),C)['closed_trades'])==1
    assert len(rolled['events'])==3


def test_calendar_week_boundary_handles_friday_holiday():
    holidays=['2026-11-13']
    assert review_date(NOW,holidays)==date(2026,11,12)
    assert next_session(date(2026,11,12),holidays)==NOW.date()


def test_prepare_matches_research_trailing_eligibility_and_no_future_leak():
    days=pd.bdate_range(end='2026-11-13',periods=400).strftime('%Y-%m-%d').tolist()
    histories={f'S{j}':[[d,100*(1+(j+1)*.00001)**i] for i,d in enumerate(days)] for j in range(110)}
    ix=[[d,1000+i] for i,d in enumerate(days)]
    result=prepare(histories,ix,list(histories),NOW,C)
    assert result['market_gate']['entry_passed'] and result['market_gate']['breadth_pct']==100
    assert result['ranking'][0]['symbol']=='S109'
    for row in result['ranking'][:5]:
        values=pd.Series([p for _,p in histories[row['symbol']]])
        assert row['return_12m_pct']==pytest.approx((values.iloc[-1]/values.iloc[-253]-1)*100)
        assert row['ema50']==pytest.approx(values.ewm(span=50,adjust=False).mean().iloc[-1])
        assert len(row['source_closes'])==253
    changed=copy.deepcopy(histories)
    for rows in changed.values():rows.append(['2026-11-16',1])
    assert prepare(changed,ix+[['2026-11-16',1]],list(histories),NOW,C)==result
    changed=copy.deepcopy(histories);changed['S109'].pop(-10)
    assert all(r['symbol']!='S109' for r in prepare(changed,ix,list(histories),NOW,C)['ranking'])


def test_three_close_gate_requires_three_completed_observations():
    days=pd.bdate_range(end='2026-11-13',periods=400).strftime('%Y-%m-%d').tolist()
    histories={f'S{j}':[[d,100+i] for i,d in enumerate(days)] for j in range(110)}
    for weak,expected in [(2,False),(3,True)]:
        ix=[[d,1000+i if i<400-weak else 100] for i,d in enumerate(days)]
        result=prepare(histories,ix,list(histories),NOW,C)
        assert result['market_gate']['exit_passed']==expected
    with pytest.raises(ValueError):prepare(histories,ix[:-1],list(histories),NOW,C)


def test_persistence_separate_tables_events_and_export(tmp_path,monkeypatch):
    from sqlalchemy import create_engine,select
    from sqlalchemy.orm import sessionmaker
    from app import db
    from app.models import Base,AppRuntimeState,WeeklyMomentumSetup,WeeklyMomentumTrade,TradeEvent
    from app.services.weekly_momentum import service
    engine=create_engine('sqlite:///'+str(tmp_path/'weekly.sqlite'))
    Base.metadata.create_all(engine,tables=[AppRuntimeState.__table__,WeeklyMomentumSetup.__table__,WeeklyMomentumTrade.__table__,TradeEvent.__table__])
    factory=sessionmaker(bind=engine);monkeypatch.setattr(db,'SessionLocal',factory);monkeypatch.setattr(service,'settings',lambda:C)
    inputs,review=fixture(1)
    service.persist(lambda state:advance(state,inputs,review,NOW,C))
    service.persist(lambda state:advance(state,inputs,review,NOW+timedelta(seconds=1),C))
    review['market_gate']['exit_passed']=True
    service.persist(lambda state:advance(state,inputs,review,NOW+timedelta(seconds=2),C))
    with factory() as session:
        assert len(session.scalars(select(WeeklyMomentumTrade)).all())==1
        assert len(session.scalars(select(TradeEvent)).all())==2
        assert {e.scanner_id for e in session.scalars(select(TradeEvent))}=={'weeklyMomentum12m'}
    ledger=service.ledger_rows();assert len(ledger)==1 and ledger[0]['exit_reason']=='market_regime_exit'
    assert 'net_pnl' in service.csv_text(ledger)
    assert not service.read_payload()['open_positions']




def test_shipped_research_ledger_reconciles_and_never_imports_paper_state():
    from app.services.weekly_momentum import research
    meta=research.metadata()
    for key,run in meta['runs'].items():
        path=research.attachment(key)
        assert hashlib.sha256(path.read_bytes()).hexdigest()==run['sha256']
        with zipfile.ZipFile(path) as z:
            positions=list(csv.DictReader(io.TextIOWrapper(z.open('positions.csv'))))
            orders=list(csv.DictReader(io.TextIOWrapper(z.open('orders.csv'))))
            assert len(positions)==run['metrics']['trades']
            assert sum(float(p['net_pnl']) for p in positions)==pytest.approx(run['metrics']['net_pnl'],abs=.01)
            assert sum(float(p['fees']) for p in orders)==pytest.approx(run['metrics']['total_cost'],abs=.01)
            assert all(int(p['lots'])==1 for p in orders if p['side']=='BUY')
        assert sum(r['pnl'] for r in run['annual'])==pytest.approx(run['metrics']['net_pnl'],abs=.01)
    assert meta['runs']['cash_10y']['start']=='2016-11-17'
    assert meta['runs']['futures_validation']['start']=='2024-07-08'
    with pytest.raises(ValueError):research.attachment('../../secret')
