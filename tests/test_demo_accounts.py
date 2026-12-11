"""Account-bound Demo coverage. All browser and quote I/O is simulated."""
from contextlib import contextmanager
from copy import deepcopy
from datetime import timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import select

from app.db import SessionLocal
from app.lite_accounts import demo, demo_market as market, service as s, worker as w
from app.lite_accounts.domain import CASH, FUTURES, OPTIONS, plan
from app.lite_accounts.models import Account, Intent, Position
from app.lite_accounts.upstox import DeferredSubmission, Rejected
from tests.test_lite import login

STRATEGIES = set(CASH) | set(FUTURES)


def account(name='A', **config):
    now=s.now()
    obj=s.save({'name':name,'broker':'demo','expected_identity':name,'config':{
        'capital':1000000,'daily_loss_limit':10000,'max_positions':20,
        'strategies':{sid:{'enabled':True,'mode':'automatic','amount':1000,'lots':1,'max_positions':2} for sid in STRATEGIES},
        **config}},'test')
    with SessionLocal.begin() as db:
        a=db.get(Account,obj['id']);a.armed=True;a.verified_identity=a.expected_identity
        a.config={**a.config,'strategies':{sid:{**cfg,'enabled_at':(now-timedelta(seconds=30)).isoformat()} for sid,cfg in a.config['strategies'].items()}}
    with SessionLocal() as db:return db.get(Account,obj['id'])


def source(sid, now, symbol='TEST'):
    row=dict(position_id='signal-'+sid,symbol=symbol,entry_at=now.isoformat(),entry_price=100.,side='LONG')
    if sid in FUTURES:
        row.update(futures_instrument_key='NSE_FO|'+symbol,futures_expiry=(now+timedelta(days=20)).date().isoformat(),lot_size=20)
    else:row['instrument_key']='NSE_EQ|'+symbol
    return row


def resolve(p):return {**p,'tick_size':.05,'product':'D','lot_size':p.get('lot_size') or 1}


def position(a,sid='cash',now=None,**updates):
    now=now or s.now();payload=resolve(plan(sid,source(sid,now),a.config['strategies'][sid]));payload.update(updates)
    obj=Position(id=uuid4().hex,account_id=a.id,scanner_id=sid,source_id=payload['source_id'],status='pending_entry',payload=payload)
    with SessionLocal.begin() as db:db.add(obj);db.flush();db.expunge(obj)
    return obj


@pytest.fixture
def browser(monkeypatch):
    env=SimpleNamespace(books={},receipts={},clicks=[],price=100.,timeout=False)
    # Existing transport tests supply source rows directly. Dedicated source
    # tests exercise the real saved-view recheck against PostgreSQL.
    monkeypatch.setattr(w,'verify_demo_source',lambda *a:None)
    @contextmanager
    def session(a):yield SimpleNamespace(account=a.id)
    monkeypatch.setattr(demo,'session',session)
    monkeypatch.setattr(demo,'execute',lambda fn,*args:fn(*args))
    monkeypatch.setattr(market,'read_positions',lambda page:deepcopy(env.books.get(page.account,{})))
    monkeypatch.setattr(market,'discover',lambda page,p:market.instrument(p))
    from app.services import demo_browser as b
    monkeypatch.setattr(b,'read_trade_receipts',lambda page:list(env.receipts.get(page.account,[])))
    monkeypatch.setattr(b,'_prepare_ticket',lambda page,**kw:env.price)
    def submit(page,*,contract,market,transaction_type,quantity,**kw):
        key=(market,contract);held=env.books.setdefault(page.account,{})
        held[key]=held.get(key,0)+(quantity if transaction_type=='BUY' else -quantity)
        row=dict(order_id=str(len(env.clicks)+1),futures_contract=contract,market=market,
            transaction_type=transaction_type,quantity=quantity,fill_price=env.price,executed_at=s.now().isoformat())
        env.clicks.append((page.account,row));env.receipts.setdefault(page.account,[]).append(row)
        if env.timeout:raise TimeoutError('Receipt response timed out after submission')
        return row
    monkeypatch.setattr(b,'_submit_and_match',submit)
    monkeypatch.setattr(w,'quotes',lambda keys:{key:dict(instrument_key=key,bid=env.price,ask=env.price,
        bid_qty=100000,ask_qty=100000,quoted_at=(s.now()-timedelta(seconds=1)).isoformat()) for key in keys})
    monkeypatch.setattr(w,'resolve',resolve)
    return env


def test_demo_catalogue_exposes_all_selected_cash_futures_and_no_options(client):
    login(client)
    rows=client.get('/api/admin/trading-accounts').json()['strategies']
    assert {r['id'] for r in rows if r['demo']}==STRATEGIES
    assert {r['segment'] for r in rows if r['demo']}=={'cash','futures'}
    a=account()
    for sid in OPTIONS:
        with pytest.raises(ValueError,match='unavailable'):s.save({'config':{'strategies':{sid:{'enabled':True}}}},'test',a.id)


@pytest.mark.parametrize('sid',sorted(STRATEGIES))
def test_each_demo_strategy_enters_and_exits_its_original_instrument(browser,sid):
    a=account();now=s.now();p=position(a,sid,now);adapter=demo.Demo(a)
    qty=20 if sid in FUTURES else 10
    intent=w.reserve(a,p,'BUY',qty,100.)
    w.submit(adapter,intent);w.reconcile(a,adapter)
    with SessionLocal() as db:
        current=db.get(Position,p.id)
        assert current.status=='open' and current.payload['entry_quantity']==qty
        assert current.payload['entry_price']==100
        assert current.payload['source']==p.payload['source']
        assert current.payload['instrument_key']==p.payload['instrument_key']
    expected_market='NSE' if sid in FUTURES else 'EQUITY'
    assert browser.clicks[0][1]['market']==expected_market
    browser.price=105.
    closed={**p.payload['source'],'exit_reason':'ORIGINAL_STRATEGY_EXIT'}
    src={sid:{'open':[],'closed':[closed],'watch':[],'updated_at':now.isoformat()}}
    w.run_account(a,src,w.quotes({p.payload['instrument_key']}),adapter,s.now())
    with SessionLocal() as db:
        current=db.get(Position,p.id)
        assert current.status=='closed' and current.payload['exit_quantity']==qty
        assert current.payload['exit_reason']=='SOURCE_ORIGINAL_STRATEGY_EXIT'
        assert current.payload['estimated_net_pnl']==qty*5-150
    assert len(browser.clicks)==2 and browser.clicks[-1][1]['transaction_type']=='SELL'
    assert not any(browser.books[a.id].values())


def test_all_seven_can_share_cash_symbols_and_futures_contracts_without_duplicate_workers(browser):
    a=account(prevent_duplicate_stocks=False);now=s.now();rows={sid:source(sid,now) for sid in STRATEGIES}
    src={sid:{'open':[row],'closed':[],'watch':[],'updated_at':now.isoformat()} for sid,row in rows.items()}
    keys={resolve(plan(sid,row,a.config['strategies'][sid]))['instrument_key'] for sid,row in rows.items()}
    w.run_account(a,src,w.quotes(keys),demo.Demo(a),now)
    with SessionLocal() as db:
        positions=list(db.scalars(select(Position).where(Position.account_id==a.id)))
        assert len(positions)==7 and all(p.status=='open' for p in positions)
        assert {p.scanner_id for p in positions}==STRATEGIES
    assert len(browser.clicks)==7
    assert browser.books[a.id][('EQUITY','TEST')]==40
    future=next(key for key in browser.books[a.id] if key[0]=='NSE')
    assert browser.books[a.id][future]==60
    # Closing only one Cash strategy preserves its three sibling allocations.
    src['cash']['closed']=src['cash']['open'];src['cash']['open']=[]
    w.run_account(a,src,w.quotes(keys),demo.Demo(a),s.now())
    assert browser.books[a.id][('EQUITY','TEST')]==30
    with SessionLocal() as db:
        positions=list(db.scalars(select(Position).where(Position.account_id==a.id)))
        assert sum(p.status=='open' for p in positions)==6


def test_demo_accounts_have_independent_sizing_caps_and_paused_exit_books(browser):
    a=account('A',max_positions=1,capital=1000)
    b=account('B',max_positions=3,capital=10000)
    with SessionLocal.begin() as db:
        value=db.get(Account,b.id);value.config={**value.config,'strategies':{sid:{**cfg,'amount':2000} for sid,cfg in value.config['strategies'].items()}}
    with SessionLocal() as db:b=db.get(Account,b.id)
    now=s.now();src={sid:{'open':[source(sid,now)],'closed':[],'watch':[],'updated_at':now.isoformat()} for sid in ('cash','cashv2')}
    quotes=w.quotes({'NSE_EQ|TEST'})
    for value in (a,b):w.run_account(value,src,quotes,demo.Demo(value),now)
    assert browser.books[a.id][('EQUITY','TEST')]==10
    assert browser.books[b.id][('EQUITY','TEST')]==40
    with SessionLocal() as db:
        aa=list(db.scalars(select(Position).where(Position.account_id==a.id)))
        bb=list(db.scalars(select(Position).where(Position.account_id==b.id)))
        assert sorted(p.status for p in aa)==['open','pending_entry']
        assert all(p.status=='open' for p in bb)
        assert any('position limit' in p.payload.get('entry_wait','') for p in aa)
    with SessionLocal.begin() as db:db.get(Account,a.id).armed=False
    with SessionLocal() as db:a=db.get(Account,a.id)
    sid=next(p.scanner_id for p in aa if p.status=='open')
    src[sid]['closed']=src[sid]['open'];src[sid]['open']=[]
    w.run_account(a,src,quotes,demo.Demo(a),s.now())
    assert browser.books[a.id][('EQUITY','TEST')]==0
    assert browser.books[b.id][('EQUITY','TEST')]==40


def test_pending_and_unknown_orders_reserve_only_their_own_account_capital(browser):
    a=account('A',capital=1500);b=account('B',capital=1500)
    p=position(a);pending=w.reserve(a,p,'BUY',10,100)
    with SessionLocal.begin() as db:db.get(Intent,pending.id).status='unknown'
    other=position(a,'cashv2');now=s.now();q=w.quotes({'NSE_EQ|TEST'})['NSE_EQ|TEST']
    with SessionLocal() as db:positions=list(db.scalars(select(Position)))
    with pytest.raises(ValueError,match='capital allocation'):w.risk(a,other,positions,q,now)
    independent=position(b)
    assert w.risk(b,independent,positions,q,s.now())==10
    with pytest.raises(ValueError,match='belong to this account'):w.reserve(b,p,'BUY',10,100)


def test_unknown_demo_submission_reconciles_after_restart_without_second_click(browser):
    a=account();p=position(a);intent=w.reserve(a,p,'BUY',10,100)
    browser.timeout=True
    w.submit(demo.Demo(a),intent)
    with SessionLocal() as db:assert db.get(Intent,intent.id).status=='unknown'
    # A fresh adapter has no memory of the order, only durable receipt bounds.
    w.reconcile(a,demo.Demo(a));w.reconcile(a,demo.Demo(a))
    with SessionLocal() as db:
        assert db.get(Position,p.id).payload['entry_quantity']==10
        assert db.get(Intent,intent.id).status=='complete'
    assert len(browser.clicks)==1


def test_demo_mismatched_manual_holding_is_deferred_without_a_click(browser):
    a=account();p=position(a);intent=w.reserve(a,p,'BUY',10,100)
    browser.books[a.id]={('EQUITY','TEST'):1}
    w.submit(demo.Demo(a),intent)
    with SessionLocal() as db:
        i=db.get(Intent,intent.id);assert i.status=='cancelled' and i.payload['deferred']
        assert db.get(Position,p.id).status=='pending_entry'
    assert not browser.clicks
    assert w.reserve(a,p,'BUY',10,100) is None  # bounded retry, not polling the browser continuously


def test_demo_pause_while_ticket_is_preparing_prevents_submission(browser):
    a=account();p=position(a);intent=w.reserve(a,p,'BUY',10,100)
    with SessionLocal.begin() as db:db.get(Account,a.id).armed=False
    w.submit(demo.Demo(a),intent)
    assert not browser.clicks
    with SessionLocal() as db:assert db.get(Intent,intent.id).payload['deferred']


def test_dispatch_refreshes_shared_quotes_after_slow_reconciliation(browser,monkeypatch):
    a=account();initial=s.now();time=[initial]
    monkeypatch.setattr(s,'now',lambda:time[0])
    src={'cash':{'open':[source('cash',initial)],'closed':[],'watch':[],'updated_at':initial.isoformat()}}
    stale=w.quotes({'NSE_EQ|TEST'})
    reconcile=w.reconcile;executable=w.executable;checked=[]
    def delayed_reconcile(*args):
        time[0]=initial+timedelta(seconds=10)
        reconcile(*args)
    def check_quote(payload,quote,now,*args):
        checked.append((quote['quoted_at'],now))
        return executable(payload,quote,now,*args)
    monkeypatch.setattr(w,'reconcile',delayed_reconcile)
    monkeypatch.setattr(w,'executable',check_quote)
    w.run_account(a,src,stale,demo.Demo(a),initial,clock=s.now)
    assert len(browser.clicks)==1
    assert checked and checked[0][1]==time[0]
    from app.lite_accounts.domain import stamp
    assert (time[0]-stamp(checked[0][0])).total_seconds()==1


def test_demo_receipt_cannot_be_consumed_by_another_account(browser):
    a=account('A');b=account('B');p=position(a);i=w.reserve(a,p,'BUY',10,100)
    w.submit(demo.Demo(a),i)
    adapter=demo.Demo(b)
    adapter._receipts={'1':browser.receipts[a.id][0]}
    with pytest.raises(ValueError,match='not reserved'):adapter.order('1')


@pytest.mark.parametrize('sid',sorted(FUTURES))
def test_futures_plan_uses_its_actual_futures_price_field(sid):
    now=s.now();row=source(sid,now)
    assert plan(sid,row,s.STRATEGY_DEFAULT)['reference_price']==100
    row['futures_entry_price']=110
    assert plan(sid,row,s.STRATEGY_DEFAULT)['reference_price']==110


def test_demo_instrument_identity_never_substitutes_cash_and_futures():
    now=s.now()
    cash=resolve(plan('cash',source('cash',now),s.STRATEGY_DEFAULT))
    future=resolve(plan('weeklyMomentum12m',source('weeklyMomentum12m',now),s.STRATEGY_DEFAULT))
    assert market.instrument(cash)==('EQUITY','TEST')
    assert market.instrument(future)[0]=='NSE'
    with pytest.raises(Rejected):market.instrument({**cash,'instrument_key':'NSE_FO|TEST'})
    with pytest.raises(Rejected):market.instrument({**future,'instrument_key':'NSE_EQ|TEST'})
