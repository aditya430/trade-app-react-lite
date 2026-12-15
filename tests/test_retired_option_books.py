"""Retired Lite option books preserve fills and exits without new entries."""
from copy import deepcopy
from datetime import timedelta

import pytest
from app.services import monthly_options as engine,monthly_options_data as adapter
from app.services.unhedged_option_call import MONTHLY_BOOK
from tests.test_monthly_options import BUY,market,step,ts


def saved_spread():
    now=ts();snap=market(now)
    position={**engine.structure('TEST',BUY,snap,'2026-10-27',now),
        'position_id':'saved-hedge','status':'Open','entry_at':now.isoformat(),
        'pnl_inr':0.,'fees_included':False,'entry_reason':'monthly_entry'}
    engine._mark(position,snap,now)
    return {BUY:{'open_positions':[position],'closed_trades':[],
        'watchlist':[{'symbol':'STALE','status':'Candidate'}],'used':['TEST:2026-10-27'],
        'rollovers':{},'events':[]}}


def test_fresh_lite_only_opens_the_current_atm_book():
    state=step()
    assert BUY not in state and len(state[MONTHLY_BOOK]['open_positions'])==1
    assert len(state[MONTHLY_BOOK]['open_positions'][0]['legs'])==1


def test_saved_hedge_is_monitored_without_modifying_frozen_fills_or_opening_replacements():
    state=saved_spread();original=deepcopy(state[BUY]['open_positions'][0])
    later=ts(at='10:01');result=step(state,later,market(later,104))
    held=result[BUY]['open_positions'][0]
    assert [l['entry_price'] for l in held['legs']]==[l['entry_price'] for l in original['legs']]
    assert held['position_id']==original['position_id'] and held['entry_at']==original['entry_at']
    assert not result[BUY]['watchlist']
    later+=timedelta(minutes=1);closed=step(result,later,market(later,116))
    assert not closed[BUY]['open_positions']
    assert closed[BUY]['closed_trades'][0]['exit_reason']=='sold_call_strike_breached'
    assert not any(e['event']=='entry' for e in closed[BUY]['events'])
    assert state[BUY]['open_positions'][0]==original


def test_missing_exact_leg_keeps_exit_pending_then_retries_once():
    state=saved_spread();p=state[BUY]['open_positions'][0]
    later=ts(at='10:01');snap=market(later,116)
    snap['quotes'].pop(p['legs'][1]['instrument_key'])
    waiting=step(state,later,snap)
    assert waiting[BUY]['open_positions'][0]['pending_exit']=='sold_call_strike_breached'
    assert not waiting[BUY]['closed_trades']
    later+=timedelta(minutes=1);done=step(waiting,later,market(later,116))
    assert not done[BUY]['open_positions'] and len(done[BUY]['closed_trades'])==1
    again=step(done,later+timedelta(seconds=1),market(later+timedelta(seconds=1),116))
    assert len(again[BUY]['closed_trades'])==1


def test_saved_hedge_expiry_exit_cannot_roll_into_a_replacement():
    state=step(saved_spread())
    now=ts('2026-10-23','15:16')
    state=step(state,now,market(now))
    assert not state[BUY]['open_positions']
    assert state[BUY]['closed_trades'][0]['exit_reason']=='expiry_friday_rollover'
    now=ts('2026-10-26');state=step(state,now,market(now))
    assert not state[BUY]['open_positions'] and len(state[BUY]['closed_trades'])==1
    assert state[MONTHLY_BOOK]['open_positions'][0]['expiry']=='2026-11-24'


def test_retired_monthly_payload_preserves_ledger_separately_from_active_lists(monkeypatch):
    state=step(saved_spread());before=deepcopy(state)
    monkeypatch.setattr('app.services.runtime_state.get_runtime_state',lambda *a,**k:state)
    result=adapter.read_payload(BUY)
    retired=result['books']['original']
    assert retired['retired'] and retired['new_entries_enabled'] is False
    assert retired['holdings'][0]['position_id']=='saved-hedge'
    assert not retired['watchlist'] and not retired['rows']
    assert all(r['book_variant']=='unhedged' for r in result['holdings'])
    assert state==before


def test_exit_adapter_requests_held_exact_keys_without_history_or_candidate_scan(monkeypatch):
    from types import SimpleNamespace
    state=saved_spread();wanted={l['instrument_key'] for l in state[BUY]['open_positions'][0]['legs']}
    requested=[]
    monkeypatch.setattr('app.services.upstox_client.UpstoxClient',lambda:SimpleNamespace(is_authenticated=lambda:True))
    monkeypatch.setattr('app.services.market_data_store.register_state',lambda *a:None)
    monkeypatch.setattr('app.services.fetcher.get_instrument_key',lambda symbol:'NSE_EQ|TEST')
    monkeypatch.setattr(adapter,'market_calendar',lambda *a:set())
    def quotes(client,keys):
        requested.extend(keys);return {}
    monkeypatch.setattr(adapter,'_quotes',quotes)
    snapshots,_=adapter.load_position_inputs(state,ts())
    assert wanted.issubset(requested) and set(snapshots)=={'TEST'}


def test_monitor_only_protects_retired_hedge_without_reading_rankings(monkeypatch):
    state=saved_spread();now=ts(at='10:01')
    monkeypatch.setattr('app.services.option_buying_eligibility.load_ranking',lambda *a:pytest.fail('Exit monitoring cannot wait for rankings'))
    result=engine.advance(state,{'TEST':market(now,116)},[],now,set(),monitor_only=True)
    assert not result[BUY]['open_positions'] and len(result[BUY]['closed_trades'])==1
