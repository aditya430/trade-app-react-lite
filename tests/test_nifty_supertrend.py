"""Synthetic rule/execution checks. These are not a profitability backtest."""
import copy
from dataclasses import asdict,replace
from datetime import datetime,timedelta
from types import SimpleNamespace

import pytest
from app.services.option_buying_books import engine as books,nifty_supertrend as st

NOW=datetime(2026,11,26,10,0,2,tzinfo=st.IST)
C=books.defaults(st.BOOK)


def quote(key,ask,now=NOW,qty=1000):
    return dict(instrument_key=key,ask=ask,bid=ask-.5,ltp=ask-.2,ask_qty=qty,bid_qty=qty,quoted_at=now.isoformat())


def bars(direction=1,now=NOW,count=180):
    times=[];day=now.date()-timedelta(days=7)
    while day<=now.date():
        if day.weekday()<5:
            first=now.replace(year=day.year,month=day.month,day=day.day,hour=9,minute=15,second=0,microsecond=0)
            times.extend(first+timedelta(minutes=5*i) for i in range(75) if first+timedelta(minutes=5*(i+1))<=now)
        day+=timedelta(days=1)
    result=[]
    for i,at in enumerate(times[-count:]):
        close=25000+direction*(.2*i+(100 if i==count-1 else 0));open=close-direction*.1
        result.append(dict(time=at.isoformat(),open=open,high=max(open,close)+1,low=min(open,close)-1,close=close,volume=0))
    return result


def snapshot(direction=1,now=NOW):
    source=bars(direction,now);side='CE' if direction==1 else 'PE';contracts=[];quotes={}
    for expiry in ['2026-11-26','2026-11-27','2026-12-01']:
        for strike,premium in [(24900,240),(25000,250),(25100,260)]:
            key=f'NSE_FO|{expiry}-{side}-{strike}'
            contracts.append(dict(instrument_key=key,contract=f'NIFTY {expiry} {strike} {side}',strike=strike,
                option_type=side,expiry=expiry,lot_size=65,tick_size=.05,monthly=False))
            quotes[key]=quote(key,premium if expiry=='2026-11-27' else source[-1]['close']/100,now)
    return dict(cash_key=st.SPOT_KEY,bars=source,
        previous_daily=dict(date='2026-11-25',open=25000,high=25020,low=24980,close=25000),
        cash_quote=dict(instrument_key=st.SPOT_KEY,ltp=source[-1]['close'],quoted_at=now.isoformat()),
        contracts=contracts,option_quotes=quotes)


def advance(state=None,snap=None,now=NOW,c=C,**kw):
    return books.advance(st.BOOK,state or {},{'NIFTY':snap or snapshot(now=now)},now,c,**kw)


def test_supertrend_wilder_seeding_flips_rsi_and_population_bollinger_reference():
    c=replace(C,supertrend_length=2,supertrend_factor=1,rsi_period=2,bb_length=2,warmup_bars=3)
    source=[dict(open=o,high=h,low=l,close=cl,time=str(i)) for i,(o,h,l,cl) in enumerate([(10,11,9,10),(10,12,10,11),(11,16,11,15),(15,15,8,9)])]
    result=st.indicators(source,c)
    assert [b['supertrend'] for b in result]==[None,13,10,16.75]
    assert [b['supertrend_direction'] for b in result]==[None,-1,1,-1]
    assert result[-1]['atr']==5.25 and result[-1]['rsi']==pytest.approx(29.411764705882348)
    assert (result[-1]['bb_basis'],result[-1]['bb_upper'],result[-1]['bb_lower'])==(12,18,6)


@pytest.mark.parametrize('direction',[1,-1])
def test_both_directions_use_all_four_gates_and_actual_weekly_ask(direction):
    snap=snapshot(direction);row=st.evaluate('NIFTY',snap,NOW,C)
    assert row['status']=='Qualified',row['reasons']
    assert row['side']==('CE' if direction==1 else 'PE')
    state=advance(snap=snap);p,=state['open_positions']
    assert p['expiry']=='2026-11-27' and p['strike']==25000 and p['entry_price']==250
    assert p['quantity']==65 and p['lots']==1 and p['cash_stop']==row['supertrend']
    assert p['premium_stop'] is None and p['cash_target'] is None
    assert p['version']==st.VERSION and p['entry_quote']['quoted_at']==NOW.isoformat()
    assert p['net_pnl']==p['gross_pnl']-p['cost'] and p['cost']>500
    assert p['signal_at_entry']['source_candles'] and p['settings_version']
    assert len(advance(state,snap,NOW+timedelta(seconds=1))['open_positions'])==1


@pytest.mark.parametrize('direction',[1,-1])
def test_rsi_equality_and_pivot_equality_do_not_qualify(direction):
    snap=snapshot(direction)
    c=replace(C,rsi_ce_min=100) if direction==1 else replace(C,rsi_pe_max=0)
    row=st.evaluate('NIFTY',snap,NOW,c);assert not row['checks']['rsi']['passed']
    value=snap['bars'][-1]['close'];snap['previous_daily'].update(high=value,low=value,close=value)
    row=st.evaluate('NIFTY',snap,NOW,C);assert not row['checks']['pivot_close']['passed']


def test_forming_candle_cannot_create_or_reverse_a_signal_and_gaps_block_entries():
    snap=snapshot();baseline=st.evaluate('NIFTY',snap,NOW,C)
    snap['bars'].append(dict(time=NOW.replace(second=0).isoformat(),open=25000,high=26000,low=20000,close=20000))
    assert st.evaluate('NIFTY',snap,NOW,C)['setup_id']==baseline['setup_id']
    snap['bars'].pop(-5)
    row=st.evaluate('NIFTY',snap,NOW,C)
    assert row['status']=='Pending' and not row['checks']['continuous_history']['passed']


@pytest.mark.parametrize('change',[{'cash_key':'NSE_FO|NIFTY'}, {'previous_daily':{}}, {'bars':[]}])
def test_wrong_source_and_missing_prior_session_never_get_substituted(change):
    snap=snapshot();snap.update(change)
    assert not advance(snap=snap)['open_positions']


@pytest.mark.parametrize('change',[
    {'quoted_at':(NOW-timedelta(seconds=16)).isoformat()}, {'quoted_at':(NOW+timedelta(seconds=1)).isoformat()},
    {'quoted_at':(NOW-timedelta(seconds=3)).isoformat()}, # predates candle completion
    {'ask_qty':1}, {'bid':300}, {'instrument_key':'NSE_FO|OTHER'},
])
def test_bad_closest_premium_never_falls_back_to_another_strike(change):
    snap=snapshot();key='NSE_FO|2026-11-27-CE-25000';snap['option_quotes'][key].update(change)
    state=advance(snap=snap)
    assert not state['open_positions']
    row=state['evaluations']['NIFTY']
    assert row['status']=='Armed' and row['selected_contract']['instrument_key']==key


def test_missing_depth_can_recover_before_deadline_but_never_fill_a_late_signal():
    snap=snapshot();key='NSE_FO|2026-11-27-CE-25000';snap['option_quotes'][key]['ask_qty']=0
    state=advance(snap=snap)
    now=NOW+timedelta(seconds=20);good=snapshot(now=now)
    recovered=advance(state,good,now)
    assert recovered['open_positions'][0]['entry_at']==now.isoformat()
    assert all(check['passed'] for check in recovered['open_positions'][0]['signal_at_entry']['checks'].values())
    late=NOW+timedelta(seconds=100);missed=advance(state,snapshot(now=late),late)
    assert not missed['open_positions'] and next(iter(missed['setups'].values()))['status']=='Expired'


def test_entry_snapshot_supplies_initial_pnl_but_cannot_be_reused_as_a_later_exit():
    snap=snapshot();key='NSE_FO|2026-11-27-CE-25000'
    quote_at=NOW-timedelta(seconds=1);snap['option_quotes'][key]['quoted_at']=quote_at.isoformat()
    state=advance(snap=snap);p=state['open_positions'][0]
    assert p['net_pnl']<0 and p['quote_at']==quote_at.isoformat() and p['entry_at']==NOW.isoformat()
    later=NOW+timedelta(seconds=2)
    snap['cash_quote'].update(ltp=p['cash_stop']-1,quoted_at=later.isoformat())
    result=advance(state,snap,later)
    assert not result['closed_trades'] and result['open_positions'][0]['pending_exit_reason']=='supertrend_stop'


@pytest.mark.parametrize('direction',[1,-1])
def test_trailing_stop_never_loosens_and_a_colour_flip_requires_a_fresh_exit_bid(monkeypatch,direction):
    snap=snapshot(direction);state=advance(snap=snap);p=state['open_positions'][0];old=p['cash_stop'];key=p['instrument_key']
    original=st.indicators;trail=[old+5*direction];trend=[direction]
    def observed(rows,c):
        result=original(rows,c)
        if result:result[-1].update(supertrend=trail[0],supertrend_direction=trend[0])
        return result
    monkeypatch.setattr(st,'indicators',observed)
    def next_snap(now):
        result=snapshot(direction,now);result['option_quotes'][key]=quote(key,260,now)
        return result
    now=NOW+timedelta(minutes=5);state=advance(state,next_snap(now),now)
    assert state['open_positions'][0]['cash_stop']==old+5*direction
    trail[0]=old-10*direction;now+=timedelta(minutes=5);state=advance(state,next_snap(now),now)
    assert state['open_positions'][0]['cash_stop']==old+5*direction
    trend[0]=-direction;now+=timedelta(minutes=5);bad=next_snap(now);bad['option_quotes'][key]['bid_qty']=0
    state=advance(state,bad,now)
    assert state['open_positions'][0]['pending_exit_reason']==('supertrend_red' if direction==1 else 'supertrend_green')
    assert not state['closed_trades']
    recovered_at=now+timedelta(seconds=20);recovery=next_snap(recovered_at);recovery['bars']=[]
    state=advance(state,recovery,recovered_at)
    closed,=state['closed_trades']
    assert closed['exit_at']==recovered_at.isoformat() and closed['exit_price']==259.5
    assert closed['instrument_key']==key and closed['exit_quote']['quoted_at']==recovered_at.isoformat()


def test_squareoff_and_kill_switch_work_even_without_candle_history():
    initial=advance();key=initial['open_positions'][0]['instrument_key']
    for now,settings in [(NOW.replace(hour=15,minute=15),C),(NOW+timedelta(seconds=10),replace(C,kill_switch=True))]:
        snap=snapshot(now=now);snap['bars']=[];snap['option_quotes'][key]=quote(key,255,now)
        state=advance(initial,snap,now,settings)
        assert not state['open_positions'] and state['closed_trades'][0]['exit_at']==now.isoformat()


@pytest.mark.parametrize('direction',[1,-1])
def test_a_missed_post_entry_wick_stop_exits_at_the_current_bid_without_backdating(direction):
    state=advance(snap=snapshot(direction));p=state['open_positions'][0];stop=p['cash_stop'];key=p['instrument_key']
    now=NOW+timedelta(minutes=10);snap=snapshot(direction,now)
    snap['bars'][-1]['low' if direction==1 else 'high']=stop-direction
    snap['option_quotes'][key]=quote(key,260,now)
    result=advance(state,snap,now);closed=result['closed_trades'][0]
    assert closed['exit_reason']=='supertrend_stop' and closed['exit_price']==259.5
    assert closed['exit_at']==now.isoformat() and closed['exit_quote']['quoted_at']==now.isoformat()
    assert closed['exit_signal']['basis']=='completed_post_entry_candle'
    assert closed['exit_signal']['stop']==stop


def test_a_pre_entry_wick_cannot_be_applied_to_a_new_position():
    state=advance();p=state['open_positions'][0];now=NOW+timedelta(minutes=5)
    snap=snapshot(now=now);snap['bars'][-1]['low']=p['cash_stop']-1
    result=advance(state,snap,now)
    assert not result['closed_trades']


def test_expired_reconciliation_does_not_offer_a_futile_current_price_popup(monkeypatch):
    from app.services import paper_execution as execution
    state=advance();state['open_positions'][0].update(reconciliation_required=True,price_stale=True)
    monkeypatch.setattr(execution,'save_checks',lambda *a:pytest.fail('An expired contract cannot be repaired with a current quote'))
    @execution.paper_cycle(st.SCANNER)
    def check():execution.track_state(state,NOW)
    check()


def test_outside_entry_window_funding_and_capacity_do_not_create_delayed_entries():
    for now in [NOW.replace(hour=9,minute=25),NOW.replace(hour=14,minute=30)]:
        assert not advance(snap=snapshot(now=now),now=now)['open_positions']
    assert not advance(c=replace(C,initial_capital=1000))['open_positions']
    state=advance();now=NOW+timedelta(minutes=5);snap=snapshot(now=now)
    # Existing position retains its exact contract even with a fresh signal.
    state=advance(state,snap,now)
    assert len(state['open_positions'])==1 and len([r for r in state['setups'].values() if r['status']=='Entered'])==1


def test_persisted_book_routes_permissions_and_settings_are_independent(monkeypatch):
    from app.services.option_buying_books import service
    from app.services.app_auth import ALL_SCANNERS
    from app import api_server
    from app.services import scanner_parameter_settings as parameters
    state=advance();service.persist(st.BOOK,lambda _:state)
    result=service.read_payload(st.SCANNER)
    assert result['open_positions'][0]['contract']==state['open_positions'][0]['contract']
    assert result['mode']=='paper_only' and result['version']==st.VERSION
    assert st.SCANNER in ALL_SCANNERS and __import__('app.services.strategy_catalog',fromlist=['ROUTES']).ROUTES['nifty-supertrend']==st.SCANNER


def test_native_five_minute_source_survives_minute_retention_without_any_provider_download(monkeypatch):
    from app.db import SessionLocal
    from app.models import QueryableCandle
    from app.services import candle_projection as projection,market_data_store
    from app.services.option_buying_books import nifty_supertrend_data as data
    snap=snapshot();records=[];demands=[]
    for i,b in enumerate(snap['bars']):
        records.append(projection.normalized({'complete':True,'instrument_key':st.SPOT_KEY,
            'interval':'5minute_complete','event_id':f'supertrend-{i}','observed_at':NOW,'received_at':NOW},
            [b['time'],b['open'],b['high'],b['low'],b['close'],0,None]))
    prior=snap['previous_daily']
    records.append(projection.normalized({'complete':True,'instrument_key':st.SPOT_KEY,
        'interval':'day','event_id':'supertrend-prior','observed_at':NOW,'received_at':NOW},
        [prior['date']+'T09:15:00+05:30',prior['open'],prior['high'],prior['low'],prior['close'],0,None]))
    with SessionLocal.begin() as db:
        db.query(QueryableCandle).filter(QueryableCandle.instrument_key==st.SPOT_KEY).delete()
        projection.upsert(db,records,dirty=False)
    monkeypatch.setattr(market_data_store,'STORE',SimpleNamespace(demand=lambda *a,**kw:demands.append(a),candles=lambda *a,**kw:[]))
    monkeypatch.setattr('requests.Session.request',lambda *a,**kw:pytest.fail('Local source must not download history'))
    result=data.source(NOW,set())
    assert len(result['bars'])==180 and result['previous_daily']['date']=='2026-11-25'
    assert st.evaluate('NIFTY',result,NOW,C)['status']=='Qualified'
    assert demands and demands[0][0]==[st.SPOT_KEY]


@pytest.mark.parametrize('direction',[1,-1])
@pytest.mark.parametrize('mode',['qualified','held','consumed','disabled','unqualified'])
def test_input_reader_polls_only_qualified_nearest_expiry_or_held_exact_contracts(monkeypatch,direction,mode):
    from app.services.option_buying_books import nifty_supertrend_data as data,service
    from app.services import monthly_options_data as quotes,market_data_store,upstox_client
    snap=snapshot(direction);state={};calls=[];catalogue=[]
    if mode=='held':state=advance(snap=snap)
    if mode=='consumed':
        row=st.evaluate('NIFTY',snap,NOW,C);state={'setups':{row['setup_id']:{'consumed_at':NOW.isoformat()}}}
    if mode=='unqualified':snap['previous_daily']={}
    client=SimpleNamespace(is_authenticated=lambda:True)
    monkeypatch.setattr(upstox_client,'UpstoxClient',lambda:client)
    monkeypatch.setattr(market_data_store,'register_state',lambda *a:None)
    monkeypatch.setattr(quotes,'market_calendar',lambda *a:set())
    monkeypatch.setattr(data,'source',lambda *a:copy.deepcopy(snap))
    def contracts(*args):catalogue.append(args);return snap['contracts']
    monkeypatch.setattr('app.services.option_buying_books.data.contracts',contracts)
    def current(client,keys):
        keys=set(keys);calls.append(keys)
        return {k:copy.deepcopy(snap['cash_quote'] if k==st.SPOT_KEY else snap['option_quotes'][k]) for k in keys}
    monkeypatch.setattr(quotes,'_quotes',current)
    c=replace(C,enabled=False) if mode=='disabled' else C
    inputs,trading,_=data.load_inputs(state,NOW,c)
    assert trading and calls[0]=={st.SPOT_KEY}
    if mode=='qualified':
        assert len(catalogue)==1 and len(calls[-1])==3
        assert all('2026-11-27' in key and ('CE' if direction==1 else 'PE') in key for key in calls[-1])
    elif mode=='held':
        assert not catalogue and calls[-1]=={state['open_positions'][0]['instrument_key']}
    else:assert not catalogue and not calls[-1]


def test_expired_held_contract_is_not_filled_or_replaced_with_a_new_expiry():
    state=advance();key=state['open_positions'][0]['instrument_key']
    late=NOW.replace(day=30);snap=snapshot(now=late);snap['option_quotes'][key]=quote(key,1000,late)
    result=advance(state,snap,late)
    assert not result['closed_trades']
    assert result['open_positions'][0]['instrument_key']==key
    assert result['open_positions'][0]['pending_exit_reason']=='expired_contract_reconciliation_required'


def test_chart_studies_use_previous_session_pivots_and_the_same_indicator_values():
    snap=snapshot();day={**snap['previous_daily'],'time':snap['previous_daily']['date']}
    result=st.chart_studies(snap['bars'],[day],C)
    last=result['rows'][-1];signal=st.evaluate('NIFTY',snap,NOW,C)
    assert last['supertrend']==signal['supertrend'] and last['rsi']==signal['rsi']
    assert last['R1']==25020 and last['S1']==24980 and last['pivot_session']=='2026-11-25'
    assert result['parameters']['bb_deviation']==2


def test_first_open_has_a_chartable_nifty_placeholder_without_creating_signals_or_trades(monkeypatch):
    from app.services.option_buying_books import service
    monkeypatch.setattr(service,'read_state',lambda key:{})
    monkeypatch.setattr(service,'settings',lambda key:C)
    result=service.payload(st.BOOK)
    row,=result['watchlist']
    assert row['symbol']=='NIFTY' and row['cash_key']==st.SPOT_KEY and row['status']=='Pending'
    assert not row.get('setup_id') and not row.get('signal_time')
    assert not result['open_positions'] and not result['closed_trades'] and not result['recent_decisions']
    assert result['version']==st.VERSION and result['settings']['enabled']


def test_http_snapshot_detail_export_and_charts_enforce_the_new_permission(monkeypatch):
    import asyncio,httpx
    from app import api_server
    from app.services import app_auth
    from app.services.option_buying_books import service,charts
    state=advance();service.persist(st.BOOK,lambda _:state);trade=state['open_positions'][0]
    user={'id':1,'is_admin':False,'scanner_permissions':[st.SCANNER,'researchAccess']}
    monkeypatch.setattr(app_auth,'verify_token',lambda token:user)
    monkeypatch.setattr('requests.Session.request',lambda *a,**kw:pytest.fail('Snapshots and exports must be local reads'))
    monkeypatch.setattr(charts,'chart',lambda scanner,*a:dict(scanner=scanner,symbol='NIFTY',underlying=[],option=[]))
    async def requests():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=api_server.app),base_url='http://test') as client:
            response=await client.get('/api/scanners/nifty-supertrend')
            assert response.status_code==200 and response.json()['book']==st.BOOK
            response=await client.get('/api/scanners/nifty-supertrend/export?format=json')
            assert response.status_code==200 and trade['instrument_key'] in response.json()['csv']
            response=await client.get('/api/scanners/nifty-supertrend/signals/'+trade['trade_id'])
            assert response.status_code==200 and response.json()['signal_at_entry']['source_candles']
            response=await client.get('/api/scanners/nifty-supertrend/charts/NIFTY?tf=5m')
            assert response.status_code==200 and response.json()['scanner']==st.SCANNER
            response=await client.get('/api/scanners/nifty-supertrend?book=ema_refinement')
            assert response.status_code==400
            user['scanner_permissions']=[]
            for path in ['', '/export','/charts/NIFTY','/signals/'+trade['trade_id']]:
                assert (await client.get('/api/scanners/nifty-supertrend'+path)).status_code==403
    asyncio.run(requests())
