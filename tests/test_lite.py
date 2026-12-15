from copy import deepcopy
from datetime import timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import select
from app.db import SessionLocal
from app.lite_access import RESEARCH,SCREENERS
from app.lite_accounts import service as s,worker as w
from app.lite_accounts.models import Account,Position,Intent,Fill
from app.lite_accounts.domain import plan,executable,after_fill,mark_and_reason
from app.lite_accounts.upstox import UnknownSubmission,Rejected,Upstox


def account(name='A',broker='upstox'):
    value=s.save(dict(name=name,broker=broker,expected_identity=name,config=dict(static_ip_verified=True,
        strategies={'cash':dict(enabled=True,mode='automatic')} if broker=='upstox' else {'futuresMomentum':dict(enabled=True)})), 'test')
    with SessionLocal.begin() as db:
        a=db.get(Account,value['id']);a.verified_identity=name;a.armed=True
    with SessionLocal() as db:return db.get(Account,value['id'])


def position(a,sid='cash',source='one',status='pending_entry',**overrides):
    now=s.now();setting={**s.STRATEGY_DEFAULT,'enabled':True,'mode':'automatic'}
    row=dict(symbol='TEST',entry_price=100.,entry_at=now.isoformat(),instrument_key='NSE_EQ|TEST',entry_quote={})
    p=plan(sid,row,setting) if sid=='cash' else dict(scanner_id=sid,source=row,symbol='TEST',option=True,future=False,direction=1,
        instrument_key='NSE_FO|TEST',expiry=(now+timedelta(days=20)).date().isoformat(),lot_size=10,reference_price=100.,sizing=setting,
        entry_quantity=0,exit_quantity=0,entry_value=0.,exit_value=0.,tick_size=.05,product='D')
    p.update(tick_size=.05,product='D',**overrides)
    obj=Position(id=str(uuid4()),account_id=a.id,scanner_id=sid,source_id=source,status=status,payload=p)
    with SessionLocal.begin() as db:db.add(obj);db.flush();db.expunge(obj)
    return obj


def intent(a,p,exit=False,quantity=10):
    return w.reserve(a,p,'SELL' if exit else 'BUY',quantity,100.,'PREMIUM_TARGET' if exit else None)


def fill(i,qty=10,price=100,tid='f1',status='complete'):
    return w.record_fills(i,[dict(order_id='o1',status=status,filled_quantity=qty)],
        [dict(order_id='o1',trade_id=tid,transaction_type=i.side,quantity=qty,average_price=price)],['o1'])


def login(client,role='admin',research=False):
    from app.services.app_auth import create_user,issue_token
    name=role+uuid4().hex[:8]
    user=create_user(name,'test-password',role=role,scanner_permissions=list(RESEARCH|SCREENERS)+(['researchAccess'] if research else []))
    client.headers['Authorization']='Bearer '+issue_token(user)
    return user


def test_catalogue_and_jobs():
    from app.services.strategy_catalog import STRATEGIES
    assert {r['id'] for r in STRATEGIES if r['positions']}==RESEARCH
    assert len(RESEARCH)==12
    assert {r['id'] for r in STRATEGIES if not r['positions']}==SCREENERS
    from app.services.terminal_catalog import allowed,MOMENTUM_MEMBERS
    assert {r['id'] for r in allowed({'is_admin':True})}=={'vcp','momentumLeaders','leaderPullback21','emaScanner','flagPole','high52Breakout','athBreakout'}
    assert len(MOMENTUM_MEMBERS)==7
    from app.lite_runtime import jobs
    names={j.name for j in jobs()}
    assert len(names)==18
    assert 'demo-telegram' in names
    assert not any('ml' in n or 'inside-bar' in n or 'index-paper' in n for n in names)
    from app.services.option_buying_books.engine import BOOKS
    from app.services.monthly_options import SCANNERS,BOOK_KEYS,ENTRY_BOOK_KEYS,RETIRED_BOOK_KEYS
    from app.services.unhedged_option_call import MONTHLY_BOOK,WEEKLY_BOOK
    from app.services.weekly_leadership_options import MODES
    assert set(BOOKS)=={'price_action','nifty_supertrend'}
    assert not SCANNERS and ENTRY_BOOK_KEYS==(MONTHLY_BOOK,)
    assert RETIRED_BOOK_KEYS==('monthlyOptionBuying',) and set(BOOK_KEYS)=={MONTHLY_BOOK,'monthlyOptionBuying'}
    assert set(MODES)=={WEEKLY_BOOK}
    from app.services.market_archive.requirements import validate
    assert validate()==len(RESEARCH|SCREENERS)


def test_owner_connection_loss_stops_process_before_more_jobs():
    from app.lite_runtime import guard_owner
    class Stop:
        def wait(self,seconds):return False
    class LostOwner:
        def exec_driver_sql(self,sql):raise ConnectionError('session lost')
    stopped=[]
    guard_owner(LostOwner(),Stop(),fatal=stopped.append)
    assert stopped==[1]


def test_access_boundaries(client):
    login(client,'user')
    for path in ('/api/scanners/cash','/api/backtests/cash','/api/strategies/cash/positions',
                 '/api/admin/trading-accounts','/api/admin/users','/api/paper-execution/attention'):
        assert client.get(path).status_code==403,path
    assert client.get('/api/screeners/terminal/sources').status_code==200
    assert client.get('/api/index-detail/NIFTY').status_code==200
    for slug in ('inside-bar-rsi-rvol','daily-trend-futures','gap-fibo','fno-leadership','index-pnf'):
        assert client.get('/api/scanners/'+slug).status_code==404
    login(client,'user',research=True)
    assert client.get('/api/scanners/cash').status_code==200
    assert client.get('/api/backtests/cash').status_code==200
    assert client.post('/api/scanners/weekly-leadership-option-buying/manual-exit',json={}).status_code==403
    assert client.get('/api/admin/trading-accounts').status_code==403
    login(client)
    assert client.get('/api/admin/trading-accounts').status_code==200
    assert client.get('/api/dashboard/summary').status_code==404
    paths=client.get('/openapi.json').json()['paths']
    assert not any('/demo-auto' in p or '/smart-money' in p or '/telegram-trading' in p for p in paths)


def test_terminal_never_evaluates_or_downloads(client,monkeypatch):
    login(client,'user')
    def forbidden(*a,**kw):raise AssertionError('Terminal caused computation or broker HTTP')
    from app.services import pnf_cash_vcp,monthly_options_data
    from app.services.upstox_client import UpstoxClient
    monkeypatch.setattr(pnf_cash_vcp,'run_vcp_cycle',forbidden)
    monkeypatch.setattr(monthly_options_data,'run_cycle',forbidden)
    monkeypatch.setattr(UpstoxClient,'get_historical_candles',forbidden)
    monkeypatch.setattr(UpstoxClient,'get_market_quotes',forbidden)
    r=client.get('/api/screeners/terminal/board?group=cash')
    assert r.status_code==200
    token=r.json()['version']
    assert client.get('/api/screeners/terminal/board?group=cash&version='+token).json()['status']=='unchanged'


def test_credentials_are_encrypted_and_never_returned():
    a=account()
    value=s.save(dict(credentials={'access_token':'private-token'}),'test',a.id)
    assert 'private-token' not in str(value)
    with SessionLocal() as db:
        row=db.get(Account,a.id)
        assert 'private-token' not in row.credentials
        assert s.unlock(row)['access_token']=='private-token'


def test_three_account_limit_and_pause_keeps_book():
    active=[account(str(i)) for i in range(3)]
    fourth=account('4')
    with SessionLocal.begin() as db:db.get(Account,fourth.id).armed=False
    with pytest.raises(ValueError,match='three active'):s.arm(fourth.id,True,'test')
    p=position(active[0],status='open',entry_quantity=10,entry_value=1000.)
    assert not s.arm(active[0].id,False,'test')['armed']
    with SessionLocal() as db:assert db.get(Position,p.id).status=='open'


def test_duplicate_fill_is_idempotent_and_account_isolated():
    a,b=account('A'),account('B')
    pa,pb=position(a),position(b)
    ia,ib=intent(a,pa),intent(b,pb)
    fill(ia);fill(ia);fill(ib,price=103)
    with SessionLocal() as db:
        assert db.get(Position,pa.id).payload['entry_price']==100
        assert db.get(Position,pb.id).payload['entry_price']==103
        assert len(list(db.scalars(select(Fill))))==2


def test_partial_fill_cancel_and_actual_pnl():
    a=account();p=position(a);i=intent(a,p)
    fill(i,4,101,status='open')
    with SessionLocal() as db:
        row=db.get(Position,p.id);assert row.payload['entry_quantity']==4
        assert row.status=='entering'
    # Terminal cancellation retains only the genuinely filled four units.
    fill(i,4,101,status='cancelled')
    with SessionLocal() as db:p=db.get(Position,p.id);assert p.status=='open'
    out=intent(a,p,exit=True,quantity=4);fill(out,4,110,tid='exit')
    with SessionLocal() as db:
        p=db.get(Position,p.id)
        assert p.status=='closed' and p.payload['gross_pnl']==36


def test_unknown_submission_never_retries():
    a=account();p=position(a);i=intent(a,p)
    class Adapter:
        calls=0
        def submit(self,intent):self.calls+=1;raise UnknownSubmission('timeout')
        def find(self,tag):return []
    adapter=Adapter();w.submit(adapter,i);w.submit(adapter,i)
    w.reconcile(a,adapter)
    with SessionLocal() as db:assert db.get(Intent,i.id).status=='unknown'
    assert adapter.calls==1
    assert w.reserve(a,p,'BUY',10,100) is None


def test_authenticated_fill_required_before_complete():
    a=account();p=position(a);i=intent(a,p)
    w.record_fills(i,[dict(order_id='o1',status='complete',filled_quantity=10)],[],['o1'])
    with SessionLocal() as db:
        assert db.get(Intent,i.id).status=='accepted'
        assert db.get(Position,p.id).payload['entry_quantity']==0


def test_option_levels_use_actual_fill_and_profit_lock_never_resets():
    a=account();p=position(a,'monthlyOptionBuying')
    source=deepcopy(p.payload['source']);source.update(entry_number=1,parameters={'max_entries_per_stock_expiry':2})
    with SessionLocal.begin() as db:
        row=db.get(Position,p.id);row.payload={**row.payload,'source':source}
    i=intent(a,p);fill(i,10,120)
    with SessionLocal() as db:
        row=db.get(Position,p.id);value=deepcopy(row.payload)
    assert value['premium_stop']==60 and value['premium_target']==240
    from datetime import datetime
    from zoneinfo import ZoneInfo
    clock=datetime(2026,12,2,10,0,tzinfo=ZoneInfo('Asia/Kolkata'))
    q=dict(instrument_key=value['instrument_key'],bid=217,ask=218,quoted_at=clock.isoformat(),bid_qty=100,ask_qty=100)
    mark_and_reason(value,q,None,clock)
    assert value['premium_stop']==156
    with SessionLocal.begin() as db:db.get(Position,p.id).payload=value
    fill(i,10,120)
    with SessionLocal() as db:assert db.get(Position,p.id).payload['premium_stop']==156


def test_future_plan_keeps_contract_and_direction():
    p=plan('weeklyMomentum12m',dict(symbol='TEST',entry_price=100,futures_entry_price=110,
        futures_instrument_key='NSE_FO|123',futures_expiry='2026-12-31',lot_size=20,side='SHORT'),s.STRATEGY_DEFAULT)
    assert p['future'] and p['direction']==-1
    assert p['instrument_key']=='NSE_FO|123' and p['reference_price']==110


def test_broker_http_disabled_in_tests():
    a=account()
    adapter=Upstox(a)
    try:
        with pytest.raises(ValueError,match='disabled'):adapter.identity()
    finally:adapter.close()


def test_scheduler_does_not_queue_duplicate_work():
    from threading import Event
    from app.lite_scheduler import Scheduler,Job
    release=Event();started=[]
    def work():started.append(1);release.wait(2)
    scheduler=Scheduler([Job('risk',work,1,'risk'),Job('prep',work,1)],clock=lambda:0)
    try:
        scheduler.tick();scheduler.tick();assert len(started)<=2
        assert all(j.future is not None for j in scheduler.jobs)
    finally:release.set();scheduler.close()


def test_admin_pause_wins_over_loaded_worker_snapshot():
    a=account();p=position(a)
    s.arm(a.id,False,'test')
    assert w.reserve(a,p,'BUY',10,100) is None


def test_wrong_account_or_instrument_fill_is_rejected():
    a=account();p=position(a);i=intent(a,p)
    with pytest.raises(ValueError,match='instrument differs'):
        w.record_fills(i,[dict(order_id='o1',status='complete',filled_quantity=10,instrument_token='NSE_EQ|WRONG')],[],['o1'])
    with SessionLocal() as db:assert db.get(Position,p.id).payload['entry_quantity']==0


def test_wrong_ucc_cannot_verify(client,monkeypatch):
    login(client)
    a=account()
    monkeypatch.setattr(Upstox,'identity',lambda self: (_ for _ in ()).throw(ValueError('Connected UCC does not match this account')))
    r=client.post('/api/admin/trading-accounts/'+a.id+'/verify',json={})
    assert r.status_code==400


def test_oauth_is_account_bound_and_single_use(client,monkeypatch):
    login(client)
    a=account()
    s.save(dict(credentials={'client_id':'key','client_secret':'secret','redirect_uri':'https://example.test/api/integrations/upstox/callback'}),'test',a.id)
    url=client.post('/api/admin/trading-accounts/'+a.id+'/oauth',json={}).json()['url']
    from urllib.parse import urlsplit,parse_qs
    state=parse_qs(urlsplit(url).query)['state'][0]
    from app.lite_accounts import api
    monkeypatch.setattr(api,'exchange',lambda credentials,code:'new-private-token')
    monkeypatch.setattr(Upstox,'identity',lambda self:self.account.expected_identity)
    path='/api/integrations/upstox/callback?state='+state+'&code=example'
    assert client.get(path).status_code==200
    assert client.get(path).status_code==400
    with SessionLocal() as db:
        row=db.get(Account,a.id)
        assert row.verified_identity==a.expected_identity and not row.armed
        assert s.unlock(row)['access_token']=='new-private-token'


def test_duplicate_broker_identity_and_invalid_settings_are_blocked():
    a=account()
    with pytest.raises(ValueError,match='already configured'):account()
    with pytest.raises(ValueError):s.save({'config':{'strategies':[]}},'test',a.id)
    with pytest.raises(ValueError):s.save({'config':{'max_positions':2.5}},'test',a.id)
    demo=account('DEMO','demo')
    with pytest.raises(ValueError,match='unavailable'):s.save({'config':{'strategies':{'monthlyOptionBuying':{'enabled':True}}}},'test',demo.id)


def test_target_reentry_is_per_account_and_allows_no_third(monkeypatch):
    from datetime import datetime
    from zoneinfo import ZoneInfo
    now=datetime(2026,12,2,10,0,tzinfo=ZoneInfo('Asia/Kolkata'))
    accounts=[account('A'),account('B')]
    for a in accounts:
        with SessionLocal.begin() as db:
            row=db.get(Account,a.id);row.config={**row.config,'strategies':{'monthlyOptionBuying':{**s.STRATEGY_DEFAULT,'enabled':True,'mode':'automatic','enabled_at':(now-timedelta(minutes=3)).isoformat()}}}
    with SessionLocal() as db:accounts=[db.get(Account,a.id) for a in accounts]
    first=position(accounts[0],'monthlyOptionBuying',status='closed',entry_number=1,entry_quantity=10,entry_value=1000.,entry_price=100.,exit_quantity=10,exit_value=2000.,exit_reason='PREMIUM_TARGET',closed_at=(now-timedelta(seconds=5)).isoformat(),expiry='2026-12-29')
    # An account that never filled the source cannot inherit a second entry.
    contract=dict(instrument_key='NSE_FO|NEW',strike=1500,option_type='CE',lot_size=10,expiry='2026-12-29')
    q=dict(instrument_key=contract['instrument_key'],bid=99,ask=100,quoted_at=now.isoformat())
    monkeypatch.setattr(w,'resolve',lambda p:{**p,'tick_size':.05,'product':'D'})
    source={'monthlyOptionBuying':dict(updated_at=now.isoformat(),open=[{'symbol':'TEST','position_id':'one'}],closed=[],watch=[])}
    for a in accounts:w.target_reentries(a,source,now,selector=lambda *_:(contract,q,100.))
    w.target_reentries(accounts[0],source,now,selector=lambda *_:(contract,q,100.))
    with SessionLocal() as db:
        aa=list(db.scalars(select(Position).where(Position.account_id==accounts[0].id)))
        bb=list(db.scalars(select(Position).where(Position.account_id==accounts[1].id)))
        assert len(aa)==2 and not bb
        second=next(p for p in aa if p.id!=first.id)
        assert second.payload['entry_number']==2
        payload=deepcopy(second.payload);payload['entry_quantity']=10;payload['entry_value']=1200
        after_fill(payload)
        assert payload['premium_stop']==84 and payload['premium_target']==180
    with SessionLocal.begin() as db:
        p=db.get(Position,second.id);p.status='closed';p.payload={**payload,'exit_reason':'PREMIUM_TARGET','closed_at':now.isoformat()}
    w.target_reentries(accounts[0],source,now,selector=lambda *_:(contract,q,100.))
    with SessionLocal() as db:assert len(list(db.scalars(select(Position).where(Position.account_id==accounts[0].id))))==2


def test_three_accounts_run_one_shared_signal_with_isolated_broker_outcomes(monkeypatch):
    now=s.now();accounts=[account(str(i)) for i in range(3)]
    for a in accounts:
        a.config=deepcopy(a.config);a.config['strategies']['cash']['enabled_at']=(now-timedelta(seconds=5)).isoformat()
        with SessionLocal.begin() as db:db.get(Account,a.id).config=a.config
    with SessionLocal() as db:accounts=[db.get(Account,a.id) for a in accounts]
    row=dict(position_id='shared',symbol='TEST',instrument_key='NSE_EQ|TEST',entry_price=100,entry_at=now.isoformat())
    src={'cash':dict(updated_at=now.isoformat(),open=[row],closed=[],watch=[])}
    q={'NSE_EQ|TEST':dict(instrument_key='NSE_EQ|TEST',bid=99.99,ask=100.,bid_qty=100000,ask_qty=100000,quoted_at=now.isoformat())}
    monkeypatch.setattr(w,'resolve',lambda p:{**p,'tick_size':.01,'lot_size':1,'product':'D'})
    class Adapter:
        def __init__(self,n):self.n=n;self.sent=[]
        def submit(self,i):
            self.sent.append(i)
            if self.n==2:raise Rejected('rejected')
            return ['order'+str(self.n)]
        def find(self,tag):return []
        def order(self,oid):return {'order_id':oid,'status':'complete' if self.n==0 else 'open','filled_quantity':250 if self.n==0 else 100}
        def trades(self,oid):return [dict(order_id=oid,trade_id='fill',quantity=250 if self.n==0 else 100,average_price=100.+self.n,transaction_type='BUY')]
    adapters=[Adapter(n) for n in range(3)]
    for a,adapter in zip(accounts,adapters):w.run_account(a,src,q,adapter,now)
    for a,adapter in zip(accounts,adapters):w.run_account(a,src,q,adapter,now)
    with SessionLocal() as db:
        positions=[db.scalar(select(Position).where(Position.account_id==a.id)) for a in accounts]
        assert positions[0].payload['entry_quantity']==250
        assert positions[1].payload['entry_quantity']==100
        assert positions[2].payload['entry_quantity']==0
        assert [p.status for p in positions]==['open','entering','rejected']
    assert all(len(a.sent)==1 for a in adapters)


def test_rs_pages_do_not_download_catalogue_or_benchmarks(client,monkeypatch):
    login(client,'user')
    from app.services import instrument_master,cash_daily_history
    import requests
    def forbidden(*a,**kw):raise AssertionError('RS page initiated network or strict instrument download')
    monkeypatch.setattr(requests.Session,'request',forbidden)
    monkeypatch.setattr(instrument_master,'get_master_rows_strict',forbidden)
    monkeypatch.setattr(cash_daily_history,'load_daily_history',lambda:{})
    for suffix in ('','/strength-ranking','/overview','/group-performance','/rotation','/today'):
        response=client.get('/api/scanners/relative-strength'+suffix)
        assert response.status_code in (200,503),(suffix,response.status_code,response.text)


def test_rs_daily_inputs_use_corrected_stored_bar_without_network(monkeypatch):
    from datetime import datetime,date,timezone
    from app.lite_market import saved_daily_candles
    from app.models import QueryableCandle
    from app.services import candle_cache
    key='NSE_INDEX|LITE_RS_'+uuid4().hex
    observed=datetime.now(timezone.utc)
    row=QueryableCandle(instrument_key=key,interval='day',bar_time=datetime(2026,12,1,tzinfo=timezone.utc),
        open=100,high=120,low=99,close=115,volume=None,origin='upstox',source_event_id=uuid4().hex,
        observed_at=observed,received_at=observed,fingerprint=uuid4().hex)
    monkeypatch.setattr(candle_cache,'get_cached_candle_payload',lambda *a:{'data':{'candles':[['2026-12-01T00:00:00+00:00',100,110,99,105,None]]}})
    with SessionLocal.begin() as db:db.add(row)
    try:
        result=saved_daily_candles(key,date(2026,12,1),date(2026,12,1))
        assert len(result)==1 and result[0]['close']==115
        assert saved_daily_candles(key,date(2026,11,1),date(2026,11,30))==[]
    finally:
        from sqlalchemy import delete
        with SessionLocal.begin() as db:db.execute(delete(QueryableCandle).where(QueryableCandle.instrument_key==key))


def test_rs_benchmarks_prepare_once_per_completed_session(monkeypatch):
    from app import lite_market as market
    from app.services import candle_cache,upstox_client
    class Client:
        def is_authenticated(self):return True
    monkeypatch.setattr(upstox_client,'UpstoxClient',Client)
    monkeypatch.setattr(market,'_BENCHMARK_SESSION',{})
    calls=[]
    def read(client,key,interval,first,last):
        calls.append(key)
        return {'data':{'candles':[[last+'T00:00:00+05:30',100,101,99,100,1]]}}
    monkeypatch.setattr(candle_cache,'get_historical_candles_cached',read)
    market.prepare_rs_benchmarks();count=len(calls)
    assert count>=5 and len(set(calls))==count
    market.prepare_rs_benchmarks();assert len(calls)==count


def test_live_futures_mark_and_close_use_the_same_lot_cost_basis():
    now=s.now()
    p=dict(scanner_id='futuresMomentum',source={},option=False,future=True,direction=1,instrument_key='NSE_FO|TEST',
        entry_quantity=30,exit_quantity=0,entry_value=3000,exit_value=0,
        sizing={'lots':3,'cost_per_roundtrip':150})
    mark_and_reason(p,{'instrument_key':'NSE_FO|TEST','bid':110,'ask':111,'quoted_at':now.isoformat()},None,now)
    assert p['gross_pnl']==300 and p['estimated_net_pnl']==-150


def test_live_intraday_cutoff_uses_exchange_time_even_with_utc_clock():
    from datetime import datetime,timezone
    p=dict(scanner_id='niftyEmaOtm',source={'parameters':{'flat_minute':920}},option=True,future=False,
        direction=1,entry_quantity=10,exit_quantity=0,instrument_key='NSE_FO|TEST')
    assert mark_and_reason(p,{},None,datetime(2026,12,2,9,49,tzinfo=timezone.utc)) is None
    assert mark_and_reason(p,{},None,datetime(2026,12,2,9,50,tzinfo=timezone.utc))=='INTRADAY_SQUARE_OFF'
