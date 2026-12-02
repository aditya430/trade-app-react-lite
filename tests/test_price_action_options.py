"""Rule, execution and conservative-replay checks; no profitability assertions."""
import copy
from dataclasses import asdict,replace
from datetime import datetime,timedelta
import pytest

from app.services.option_buying_books import engine as books,price_action as pa
from app.services.option_buying_books.price_action_research import cash_replay,metrics,replay_options

C=books.defaults('price_action');NOW=datetime(2026,11,26,10,0,2,tzinfo=books.IST)


def rows():
    start=NOW.replace(hour=9,minute=15,second=0)-timedelta(days=100)
    return [dict(time=(start+timedelta(days=i)).date().isoformat(),open=100,high=101,low=99,close=100,volume=1000) for i in range(61)]


def test_range_and_mirrored_floor_require_prior_boundaries_not_the_signal_wick():
    b=rows();b[-1].update(open=100,high=104,low=100,close=103)
    r=pa.patterns(b,C)['range_breakout'];assert r['qualified'] and r['side']=='CE' and r['level']==101
    b[-1].update(open=100,high=100,low=96,close=97)
    r=pa.patterns(b,C)['bearish_breakdown'];assert r['qualified'] and r['side']=='PE' and r['level']==99
    b[-1].update(close=99)
    assert not pa.patterns(b,C)['bearish_breakdown']['qualified']


def test_confirmed_pivots_exclude_unconfirmed_tail_and_equal_plateaus():
    b=rows()[:8];b[3]['low']=97;b[-1]['low']=95
    highs,lows=pa.pivots(b,2);assert lows==[(3,97)] and highs==[]
    b[4]['low']=97;assert pa.pivots(b,2)[1]==[]


def test_line_rejects_conflicting_intermediate_low():
    b=rows()[:10]
    for i in range(10):b[i].update(low=95+i,high=110,open=105,close=105)
    assert pa.rising_line(b,[(2,97),(7,102)],.2)
    b[5]['low']=94
    assert pa.rising_line(b,[(2,97),(7,102)],.2) is None


def test_support_bounce_uses_prior_confirmed_zone_and_bullish_reclaim():
    b=rows();b[45]['low']=97;b[49]['low']=97.1
    b[-2].update(high=99.5,low=98,open=99,close=99)
    b[-1].update(open=98,low=97.1,high=101,close=100.5)
    r=pa.patterns(b,C)['support_retest'];assert r['qualified'] and r['cash_stop']<97
    b[-1].update(close=98.5);assert not pa.patterns(b,C)['support_retest']['qualified']


def test_trendline_setup_is_a_third_touch_reclaim_not_a_flat_support_bounce():
    b=rows()
    for r in b:r.update(open=102,high=103,low=101,close=102)
    b[45]['low']=97;b[52]['low']=99
    for i in range(53,60):b[i].update(open=101.7,high=102.2,low=99+(i-52)*.3,close=102)
    b[-1].update(open=101.5,high=104.5,low=101.2,close=103.5)
    found=pa.patterns(b,C)
    assert found['trendline_continuation']['qualified']
    assert not found['support_retest']['qualified']
    assert found['trendline_continuation']['evidence']['line']['first']==b[45]['time']


def test_role_reversal_retests_a_previously_reclaimed_resistance():
    b=rows();b[40].update(high=103)
    for r in b[45:60]:r.update(open=104,high=105,low=103.5,close=104.5)
    b[-1].update(open=104,high=106,low=103.1,close=105.5)
    r=pa.patterns(b,C)['support_retest']
    assert r['qualified'] and r['level']==103 and r['evidence']['support_basis']=='reclaimed prior resistance'


def test_forming_intraday_and_current_daily_are_excluded_and_holidays_checked():
    snap={'daily':rows(),'bars15':[dict(time=NOW.replace(second=0).isoformat(),open=100,high=120,low=99,close=119)]}
    r=pa.evaluate_all('TEST',snap,NOW,C)
    assert len(r)==8 and all(x['status']=='Pending' for x in r)
    assert pa.source_rows(snap,'intraday',NOW)==[]
    snap['daily']=[dict(time='2026-11-26',open=100,high=102,low=98,close=101)]
    assert pa.source_rows(snap,'positional',NOW)==[]


def q(key,now=NOW,ask=10,**change):
    return {'instrument_key':key,'bid':ask-.1,'ask':ask,'ltp':ask,'bid_qty':100,'ask_qty':100,'quoted_at':now.isoformat(),**change}


def setup(symbol='TEST',side='CE',profile='intraday'):
    return {'symbol':symbol,'book':pa.BOOK,'scanner_id':pa.SCANNER,'profile':profile,'setup_key':'range_breakout',
            'setup':pa.SETUPS['range_breakout'],'side':side,'status':'Qualified','checks':{},'reasons':[],
            'signal_time':NOW.replace(hour=9,minute=45,second=0).isoformat(),'signal_completed_at':NOW.replace(second=0).isoformat(),
            'entry_deadline':(NOW+timedelta(minutes=14)).isoformat(),'setup_id':symbol+profile+side,
            'cash_signal_close':100,'trigger':100 if side=='CE' else 100,'cash_stop':98 if side=='CE' else 102,
            'cash_target':104 if side=='CE' else 96,'parameters':asdict(C),'settings_version':'test','version':pa.VERSION}


def snap(symbol='TEST',side='CE',now=NOW):
    token='OPTION:'+symbol+side;cash='CASH:'+symbol
    return {'cash_key':cash,'cash_quote':{'instrument_key':cash,'ltp':100.05 if side=='CE' else 99.95,'quoted_at':now.isoformat()},
            'contracts':[{'instrument_key':token,'contract':symbol+' DEC 100 '+side,'option_type':side,'strike':100,
                          'expiry':'2026-12-29','lot_size':100,'tick_size':.05,'monthly':True}],
            'option_quotes':{token:q(token,now)}}


def run(monkeypatch,state=None,snapshot=None,now=NOW,c=C,side='CE'):
    monkeypatch.setattr(pa,'evaluate_all',lambda symbol,snap,now,c,holidays: [setup(symbol,side)])
    return books.advance('price_action',state or {},{'TEST':snapshot or snap(side=side,now=now)},now,c)


@pytest.mark.parametrize('side',['CE','PE'])
def test_live_entry_and_exit_use_current_ask_bid_frozen_contract_and_setup(monkeypatch,side):
    state=run(monkeypatch,side=side);p,=state['open_positions']
    assert p['entry_price']==10 and p['ltp']==9.9 and p['setup']==pa.SETUPS['range_breakout']
    assert p['profile']=='intraday' and p['cost']>500 and p['net_pnl']<0
    later=NOW+timedelta(seconds=31);s=snap(side=side,now=later);s['cash_quote']['ltp']=97 if side=='CE' else 103
    s['option_quotes'][p['instrument_key']]=q(p['instrument_key'],later,ask=8)
    updated=run(monkeypatch,state,s,later,side=side);closed,=updated['closed_trades']
    assert closed['exit_price']==7.9 and closed['exit_at']==later.isoformat() and closed['exit_reason']=='underlying_stop'
    assert closed['net_pnl']==pytest.approx((7.9-10)*100-closed['cost'])
    assert not updated['open_positions']


@pytest.mark.parametrize('bad',[{'ask_qty':1},{'bid':11},{'instrument_key':'OTHER'}, {'quoted_at':(NOW-timedelta(seconds=16)).isoformat()}, {'quoted_at':(NOW+timedelta(seconds=1)).isoformat()}])
def test_bad_quotes_reject_and_consumption_survives_retry(monkeypatch,bad):
    s=snap();s['option_quotes']['OPTION:TESTCE'].update(bad)
    state=run(monkeypatch,snapshot=s);assert not state['open_positions']
    assert state['setups']['TESTintradayCE']['status']=='Rejected'
    assert not run(monkeypatch,state=state)['open_positions']


def test_missing_exit_quote_preserves_pending_and_never_uses_next_contract(monkeypatch):
    state=run(monkeypatch);p=state['open_positions'][0];later=NOW+timedelta(seconds=31);s=snap(now=later)
    s['cash_quote']['ltp']=97;s['option_quotes']={'OTHER':q('OTHER',later)}
    result=run(monkeypatch,state,s,later)
    assert result['open_positions'][0]['pending_exit_reason']=='underlying_stop' and not result['closed_trades']


def test_quote_must_follow_the_live_underlying_trigger_for_entry_and_exit(monkeypatch):
    s=snap();s['option_quotes']['OPTION:TESTCE']['quoted_at']=(NOW-timedelta(seconds=1)).isoformat()
    assert not run(monkeypatch,snapshot=s)['open_positions']
    state=run(monkeypatch);later=NOW+timedelta(seconds=31);s=snap(now=later);s['cash_quote']['ltp']=97
    s['option_quotes']['OPTION:TESTCE']['quoted_at']=(later-timedelta(seconds=1)).isoformat()
    pending=run(monkeypatch,state,s,later);assert pending['open_positions'][0]['pending_exit_reason']=='underlying_stop'
    recovery=later+timedelta(seconds=2);s=snap(now=recovery)
    result=run(monkeypatch,pending,s,recovery);assert result['closed_trades'][0]['exit_at']==recovery.isoformat()


def test_disabling_a_profile_retires_its_previously_armed_signal(monkeypatch):
    r=setup();r.update(status='Armed',selected_contract=snap()['contracts'][0])
    state={'setups':{r['setup_id']:r}}
    result=run(monkeypatch,state,c=replace(C,pa_intraday=False))
    assert not result['open_positions'] and result['setups'][r['setup_id']]['status']=='Expired'


def test_shared_capacity_blocks_other_setup_profile_and_signal_is_consumed(monkeypatch):
    state=run(monkeypatch);c=replace(C,max_positions=1)
    monkeypatch.setattr(pa,'evaluate_all',lambda s,*args:[setup(s,profile='positional')])
    result=books.advance('price_action',state,{'OTHER':snap('OTHER')},NOW,c)
    assert len(result['open_positions'])==1 and result['setups']['OTHERpositionalCE']['status']=='Rejected'


def test_signal_expiry_intraday_squareoff_and_frozen_settings(monkeypatch):
    state=run(monkeypatch);p=state['open_positions'][0];assert p['parameters']['premium_stop_pct']==30
    later=NOW.replace(hour=15,minute=15);s=snap(now=later)
    result=run(monkeypatch,state,s,later,c=replace(C,premium_stop_pct=80,enabled=False))
    assert result['closed_trades'][0]['exit_reason']=='intraday_square_off'
    assert result['closed_trades'][0]['parameters']['premium_stop_pct']==30


def test_cash_replay_missing_history_is_unavailable_not_zero():
    result=cash_replay({'TEST':rows()[:10]},'positional',C)
    assert result['status']=='unavailable' and result['metrics'] is None


def test_metrics_include_marked_equity_drawdown_after_costs_and_yearwise():
    curve=[{'time':'2025-01-01','equity':1000},{'time':'2025-12-31','equity':900},{'time':'2026-01-02','equity':1100}]
    result=metrics([{'net_pnl':100,'cost':25,'status':'closed'}],curve,1000)
    assert result['return_pct']==pytest.approx(10) and result['max_drawdown_pct']==pytest.approx(-10)
    assert result['costs']==25 and len(result['annual'])==2 and result['cagr_pct']>0


def test_option_replay_empty_archive_does_not_report_zero_returns():
    result=replay_options([])
    assert len(result)==8 and all(r['metrics'] is None and r['status']=='unavailable_no_fills' for r in result)


def test_recorded_option_replay_uses_the_live_rules_and_never_calls_persistence(monkeypatch):
    from app.services.option_buying_books import service
    monkeypatch.setattr(service,'persist',lambda *a:pytest.fail('Research must not write the live ledger'))
    b=rows();day=NOW.date()-timedelta(days=1)
    for r in reversed(b):
        while day.weekday()>=5:day-=timedelta(days=1)
        r['time']=day.isoformat();day-=timedelta(days=1)
    b[-1].update(open=100,high=103,low=100,close=102.8)
    first=snap();first['daily']=b;first['cash_quote']['ltp']=103.25
    later=NOW+timedelta(seconds=30);last=snap(now=later);last['daily']=b;last['cash_quote']['ltp']=97
    last['option_quotes']['OPTION:TESTCE']=q('OPTION:TESTCE',later,ask=8)
    result=replay_options([(NOW,{'TEST':first}),(later,{'TEST':last})],C)
    r=next(x for x in result if x['profile']=='positional' and x['setup_key']=='range_breakout')
    assert r['metrics']['trades']==1 and r['trades'][0]['entry_price']==10 and r['trades'][0]['exit_price']==7.9
    assert r['metrics']['costs']>500 and r['metrics']['cagr_pct'] is None
    assert all(x['metrics'] is None for x in result if x['profile']=='intraday')


def test_replay_journal_deduplicates_candles_but_keeps_each_observed_quote(monkeypatch):
    from app.services.option_buying_books import price_action_replay as journal
    import importlib
    archive=importlib.import_module('app.services.market_archive.capture')
    journal._SEEN.clear();records=[]
    monkeypatch.setattr(archive,'capture',lambda kind,value,**kw:records.append(copy.deepcopy(value)))
    s=snap();s['daily']=rows();s['bars15']=[]
    journal.record({'TEST':s},{'TEST'},NOW,['2026-11-01'])
    journal.record({'TEST':s},{'TEST'},NOW+timedelta(seconds=30),['2026-11-01'])
    assert records[0]['updates']['TEST']['daily'] and not records[1]['updates']
    assert records[1]['quotes']['TEST']['option_quotes']['OPTION:TESTCE']['ask']==10
    assert records[0]['updates']['TEST']['holidays']==['2026-11-01']


def test_bundled_research_identifies_cash_proxy_and_preserves_unavailable_profiles():
    import json,gzip
    from app.services.option_buying_books.price_action_research import BUILTIN
    result=json.loads((BUILTIN/'overview.json').read_text())
    assert result['mode']=='underlying_proxy' and len(result['results'])==9
    assert all(r['metrics'] is None for r in result['results'] if r['profile']=='intraday')
    with gzip.open(BUILTIN/'trades.csv.gz','rt') as f:assert 'execution_basis' in f.readline()


def test_only_one_process_can_hydrate_the_price_action_universe():
    from app.db import CoordinationSessionLocal
    from sqlalchemy import text
    from app.services.option_buying_books.price_action_data import single_input_owner
    calls=[]
    @single_input_owner
    def run(key):calls.append(key);return True
    with CoordinationSessionLocal() as other:
        assert other.scalar(text("SELECT pg_try_advisory_lock(hashtext('price-action-input-owner'))"))
        try:assert run('price_action') is False and not calls
        finally:other.execute(text("SELECT pg_advisory_unlock(hashtext('price-action-input-owner'))"))
    assert run('price_action') and calls==['price_action']


def test_postgres_persists_setup_evidence_and_trade_profile_without_changing_other_books(monkeypatch):
    from app.services.option_buying_books import service
    from app.services import scanner_parameter_settings as parameters
    state=run(monkeypatch);signal=next(iter(state['setups'].values()));signal['source_candles']=rows();signal['source_daily_context']=rows()
    service.persist('price_action',lambda _:state)
    saved=service.read_payload(pa.SCANNER);p=saved['open_positions'][0]
    assert saved['version']==pa.VERSION and p['profile']=='intraday' and p['setup']==pa.SETUPS['range_breakout']
    detail=service.detail(pa.SCANNER,p['trade_id'])
    assert detail['signal_at_entry']['source_candles'] and 'source_candles' not in p['signal_at_entry']
    assert detail['signal_at_entry']['source_daily_context'] and 'source_daily_context' not in p['signal_at_entry']
    assert len(service.ledger_rows(pa.SCANNER))==1


def test_http_permission_research_and_manual_exit_scope(monkeypatch):
    import asyncio,httpx
    from app import api_server
    from app.services import app_auth
    from app.services.option_buying_books import service,price_action_research as research
    state=run(monkeypatch);service.persist('price_action',lambda _:state);p=state['open_positions'][0]
    user={'id':1,'is_admin':False,'scanner_permissions':[pa.SCANNER,'researchAccess']}
    monkeypatch.setattr(app_auth,'verify_token',lambda token:user)
    monkeypatch.setattr(research,'summary',lambda run=None:{'status':'not_run','results':[]})
    monkeypatch.setattr('requests.Session.request',lambda *a,**kw:pytest.fail('Read endpoints must not call the broker'))
    async def requests():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=api_server.app),base_url='http://test') as client:
            base='/api/scanners/price-action-options'
            assert (await client.get(base)).json()['book']=='price_action'
            assert (await client.get(base+'/signals/'+p['trade_id'])).status_code==200
            assert 'intraday' in (await client.get(base+'/export?format=json')).json()['csv']
            assert (await client.get(base+'/research')).status_code==200
            assert (await client.post(base+'/research',json={'start':'2026-01-01','end':'2026-02-01'})).status_code==403
            assert (await client.post(base+'/manual-exit',json={'trade_id':p['trade_id']})).status_code==403
            user['is_admin']=True
            response=await client.post(base+'/manual-exit',json={'trade_id':p['trade_id']})
            assert response.status_code==200 and response.json()['open_positions'][0]['pending_exit_reason']=='manual_exit'
            user.update(is_admin=False,scanner_permissions=[])
            for suffix in ('','/research','/export','/signals/'+p['trade_id']):assert (await client.get(base+suffix)).status_code==403
    asyncio.run(requests())
