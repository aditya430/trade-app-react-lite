from copy import deepcopy
from datetime import timedelta
from sqlalchemy import select
from app.services import monthly_options as m,weekly_leadership_options as w
from app.services.unhedged_option_call import MONTHLY_BOOK,WEEKLY_BOOK,VERSION,levels,trigger,alternatives,atm_call
from tests.test_monthly_options import ts,market,step,BUY
from tests.test_weekly_leadership_pullback import NOW,inputs,quote,ready


def test_monthly_alternate_is_one_atm_call_and_keeps_spread_intact():
    state=step();p=state[MONTHLY_BOOK]['open_positions'][0]
    assert len(p['legs'])==1 and BUY not in state
    assert p['legs'][0]['side']=='BUY' and p['legs'][0]['strike']==100
    assert p['premium_stop']==p['entry_price']*.5 and p['premium_target']==p['entry_price']*2
    assert p['rule_version']==VERSION


def target_market(now,spot=140):
    snap=market(now,spot)
    q=snap['quotes']['2026-10-27-100-CE'];q.update(bid=40.5,ask=40.7,ltp=40.6)
    return snap


def test_monthly_target_books_observed_bid_and_rebuys_current_atm_same_expiry():
    state=step();first=deepcopy(state[MONTHLY_BOOK]['open_positions'][0]);now=ts(at='10:01')
    state=step(state,now,target_market(now));book=state[MONTHLY_BOOK]
    closed=book['closed_trades'][0];child=book['open_positions'][0]
    assert closed['exit_price']==40.5 and closed['exit_reason']=='PREMIUM_TARGET'
    assert child['legs'][0]['strike']==140 and child['expiry']==first['expiry']
    assert child['reentry_from']==first['position_id'] and child['entry_price']==20.2
    assert child['entry_number']==2 and child['premium_stop']==14.14 and child['premium_target']==30.3
    again=step(deepcopy(state),ts(at='10:02'),market(ts(at='10:02'),140))
    assert len(again[MONTHLY_BOOK]['open_positions'])==1 and len(again[MONTHLY_BOOK]['closed_trades'])==1


def test_monthly_stop_does_not_restart_or_change_the_hedged_position():
    state=step();now=ts(at='10:01');snap=market(now)
    snap['quotes']['2026-10-27-100-CE'].update(bid=10.1,ask=10.3,ltp=10.2)
    state=step(state,now,snap);book=state[MONTHLY_BOOK]
    assert not book['open_positions'] and book['closed_trades'][0]['exit_reason']=='PREMIUM_STOP'
    state=step(state,ts(at='10:02'))
    assert not state[MONTHLY_BOOK]['open_positions']


def test_monthly_target_reentry_waits_for_depth_and_keeps_its_expiry_after_restart():
    state=step();now=ts(at='10:01');snap=target_market(now)
    snap['quotes']['2026-10-27-140-CE']['ask_qty']=0
    state=step(state,now,snap);book=state[MONTHLY_BOOK]
    assert not book['open_positions'] and len(book['closed_trades'])==1
    assert book['reentries']['TEST']['expiry']=='2026-10-27'
    state=step(deepcopy(state),ts(at='10:02'),market(ts(at='10:02'),140))
    assert len(state[MONTHLY_BOOK]['open_positions'])==1
    assert state[MONTHLY_BOOK]['open_positions'][0]['expiry']=='2026-10-27'


def test_monthly_no_target_reentry_if_parent_drops_or_expiry_window_closes():
    state=step();now=ts(at='10:01')
    state=step(state,now,target_market(now),symbols=[])
    assert not state[MONTHLY_BOOK]['open_positions'] and not state[MONTHLY_BOOK]['reentries']
    state=step();now=ts('2026-10-23','11:01')
    state=step(state,now,market(now))
    assert not state[MONTHLY_BOOK]['open_positions']
    assert state[MONTHLY_BOOK]['closed_trades'][0]['exit_reason']=='expiry_friday_rollover'


def test_monthly_target_without_depth_does_not_fabricate_profit_or_restart():
    state=step();now=ts(at='10:01');snap=target_market(now,100)
    snap['quotes']['2026-10-27-100-CE']['bid_qty']=0
    state=step(state,now,snap)
    assert not state[MONTHLY_BOOK]['closed_trades'] and len(state[MONTHLY_BOOK]['open_positions'])==1




def test_pending_target_reset_expires_and_next_scheduled_month_can_start():
    state=step();now=ts(at='10:01');snap=target_market(now)
    snap['quotes']['2026-10-27-140-CE']['ask_qty']=0
    state=step(state,now,snap)
    now=ts('2026-10-23','11:01')
    state=step(state,now,market(now,140))
    assert not state[MONTHLY_BOOK]['reentries'] and not state[MONTHLY_BOOK]['open_positions']
    now=ts('2026-10-26')
    state=step(state,now,market(now,140))
    assert state[MONTHLY_BOOK]['open_positions'][0]['expiry']=='2026-11-24'


def weekly_entry(monkeypatch):
    db,Trade=ready(monkeypatch);w.advance(db,[],inputs(),quote(),NOW,set());db.commit()
    row=db.scalars(select(Trade).where(Trade.scanner_id==WEEKLY_BOOK)).one()
    return db,Trade,row


def test_weekly_alternative_isolated_from_existing_book_and_premium_rules_frozen(monkeypatch):
    db,Trade,row=weekly_entry(monkeypatch)
    assert len(list(db.scalars(select(Trade))))==1
    assert row.payload['scanner_id']=='weeklyOptionBuying' and row.payload['book_variant']=='unhedged'
    assert row.payload['premium_stop']==5 and row.payload['premium_target']==20
    assert len(row.payload['legs'])==1 and 'cash_stop' not in row.payload
    assert row.payload['cost']==150


def test_weekly_target_reentry_changes_atm_without_new_pullback_and_deduplicates(monkeypatch):
    db,Trade,row=weekly_entry(monkeypatch);first=row.trade_id;later=NOW+timedelta(minutes=1)
    snap=inputs();snap['AAA']['daily']=[];snap['AAA']['cash_quote'].update(ltp=110,quoted_at=later.isoformat())
    q=quote(later,20);q['105']['ask']=20.2
    q['110']={**q['105'],'instrument_key':'110','bid':10,'ask':10.2,'ltp':10}
    w.advance(db,[],snap,q,later,set());db.commit()
    children=list(db.scalars(select(Trade).where(Trade.scanner_id==WEEKLY_BOOK)))
    assert len(children)==2
    closed=next(r for r in children if r.status=='closed');opened=next(r for r in children if r.status=='open')
    assert closed.payload['exit_reason']=='PREMIUM_TARGET' and closed.payload['exit_price']==20
    assert closed.payload['net_pnl']==850 # Target uses premium, not net return after costs.
    assert opened.payload['legs'][0]['strike']==110 and opened.expiry==closed.expiry
    assert opened.payload['reentry_from']==first and opened.payload['entry_number']==2
    assert opened.payload['premium_stop']==7.14 and opened.payload['premium_target']==15.3
    assert closed.payload['reentry_trade_id']==opened.trade_id
    w.advance(db,[],snap,q,later,set());db.commit()
    assert len(list(db.scalars(select(Trade).where(Trade.scanner_id==WEEKLY_BOOK))))==2


def test_weekly_stop_missing_depth_pending_fill_then_no_restart(monkeypatch):
    db,Trade,row=weekly_entry(monkeypatch);later=NOW+timedelta(minutes=1)
    snap=inputs();snap['AAA']['cash_quote']['quoted_at']=later.isoformat()
    q=quote(later,5);q['105']['ask']=5.2;q['105']['bid_qty']=0
    w.advance(db,[],snap,q,later,set());db.commit();db.refresh(row)
    assert row.status=='open' and row.payload['pending_exit_reason']=='PREMIUM_STOP'
    later+=timedelta(seconds=1);snap['AAA']['cash_quote']['quoted_at']=later.isoformat()
    q=quote(later,4.5);q['105']['ask']=4.7
    w.advance(db,[],snap,q,later,set());db.commit();db.refresh(row)
    assert row.status=='closed' and row.payload['exit_price']==4.5
    assert row.payload['exit_reason']=='PREMIUM_STOP'
    assert len(list(db.scalars(select(Trade).where(Trade.scanner_id==WEEKLY_BOOK))))==1


def test_weekly_manual_exit_never_restarts_even_if_premium_target_also_crossed(monkeypatch):
    db,Trade,row=weekly_entry(monkeypatch)
    row.payload={**row.payload,'manual_exit_requested_at':NOW.isoformat()};db.commit()
    q=quote(NOW,20);q['105']['ask']=20.2
    w.advance(db,[],inputs(),q,NOW,set());db.commit();db.refresh(row)
    assert row.status=='closed' and row.payload['exit_reason']=='MANUAL_EXIT'
    assert len(list(db.scalars(select(Trade).where(Trade.scanner_id==WEEKLY_BOOK))))==1


def test_weekly_parent_exit_blocks_target_reset(monkeypatch):
    from app.models import PnfShortlistTradeStint as Stint
    db,Trade,row=weekly_entry(monkeypatch)
    db.scalars(select(Stint)).one().active=False;db.commit()
    q=quote(NOW,20);q['105']['ask']=20.2
    w.advance(db,[],inputs(),q,NOW,set());db.commit();db.refresh(row)
    assert row.status=='closed' and row.payload['reentry_status']=='cancelled_parent_exit'
    assert len(list(db.scalars(select(Trade).where(Trade.scanner_id==WEEKLY_BOOK))))==1


def test_premium_trigger_rejects_stale_future_wrong_contract_and_crossed_quotes():
    p={**levels(10),'legs':[{'instrument_key':'NSE_FO|A'}]}
    q=dict(instrument_key='NSE_FO|A',quoted_at=NOW.isoformat(),bid=20,ask=20.2)
    assert trigger(p,q,NOW)=='PREMIUM_TARGET'
    for changed in ({'quoted_at':(NOW-timedelta(seconds=16)).isoformat()},
                    {'quoted_at':(NOW+timedelta(seconds=1)).isoformat()},
                    {'instrument_key':'NSE_FO|B'},{'ask':19}):
        assert trigger(p,{**q,**changed},NOW) is None
    later=NOW.replace(hour=16)
    assert trigger(p,{**q,'quoted_at':later.isoformat()},later) is None
    assert trigger({**p,'entry_quote':{'quoted_at':NOW.isoformat()}},{**q,'quoted_at':(NOW-timedelta(seconds=1)).isoformat()},NOW) is None


def test_missing_or_fractional_atm_lot_never_switches_to_a_farther_strike():
    rows=market(ts())['contracts']
    for invalid in (None,0,1.5):
        bad=deepcopy(rows)
        next(c for c in bad if c['expiry']=='2026-10-27' and c['option_type']=='CE' and c['strike']==100)['lot_size']=invalid
        assert atm_call(bad,100,'2026-10-27') is None


def test_variant_snapshot_aggregates_dashboard_but_keeps_each_ledger_separate():
    result=alternatives({'holdings':[{'trade_id':'old'}],'closed_trades':[]},
                        {'holdings':[{'trade_id':'new'}],'closed_trades':[]})
    assert result['default_variant']=='unhedged' and len(result['holdings'])==1
    assert set(result['books'])=={'unhedged','original'}
    assert result['books']['original']['holdings'][0]['trade_id']=='old'
    assert result['books']['unhedged']['holdings'][0]['trade_id']=='new'
