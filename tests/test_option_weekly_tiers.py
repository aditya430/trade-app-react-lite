"""Tier context is observational for M-Buying and mandatory for W-Leader buys."""

from copy import deepcopy
from datetime import timedelta

import pytest
from sqlalchemy import select

from app.db import SessionLocal
from app.models import AppRuntimeState
from app.services import monthly_options as monthly
from app.services import option_buying_eligibility as tiers
from app.services import weekly_leadership_options as weekly
from app.services.pnf_cash_auto import latest_completed_friday
from app.services.unhedged_option_call import MONTHLY_BOOK, WEEKLY_BOOK
from tests.test_monthly_options import market, step, ts
from tests.test_unhedged_option_books import target_market, weekly_entry
from tests.test_weekly_leadership_pullback import NOW, inputs, quote, ready

KEY = "tests:option-weekly-tier"


@pytest.fixture(autouse=True)
def saved_ranking(monkeypatch):
    monkeypatch.setattr(tiers, "_state_key", lambda root: KEY)
    with SessionLocal.begin() as db:
        db.query(AppRuntimeState).filter_by(key=KEY).delete()
    yield
    with SessionLocal.begin() as db:
        db.query(AppRuntimeState).filter_by(key=KEY).delete()


def save(now, stocks, day=None):
    day = day or latest_completed_friday(now).isoformat()
    with SessionLocal.begin() as db:
        row = db.get(AppRuntimeState, KEY)
        data = {
            "generated_reports": {day: {"stocks": stocks}, "2017-01-06": {"stocks": [{"symbol": "OLD", "score": 99}]}},
            "portfolio": {"holdings": {"PRIVATE": {"pnl": 999999}}},
        }
        if row:
            row.payload = data
        else:
            db.add(AppRuntimeState(key=KEY, payload=data))


def test_saved_weekly_thresholds_and_missing_stale_future_data():
    save(
        NOW,
        [
            {"symbol": "LEAD", "score": 0.15, "rank": 20},
            {"symbol": "TREND", "score": 0.15, "rank": 21},
            {"symbol": "NOISE", "score": 0.1499, "rank": 1},
            {"symbol": "BAD", "score": "NaN"},
        ],
    )
    ranking = tiers.load_ranking(NOW)
    assert set(ranking["stocks"]) == {"LEAD", "TREND", "NOISE"}
    assert tiers.entry_check(ranking, "lead")[0]["tier"] == "Leadership"
    assert tiers.entry_check(ranking, "TREND")[0]["tier"] == "Trend"
    assert "Choppy" in tiers.entry_check(ranking, "NOISE")[1]
    assert tiers.entry_check(ranking, "BAD")[0] is None
    assert "PRIVATE" not in str(ranking)
    for day in ("2026-11-06", "2026-11-27"):
        save(NOW, [{"symbol": "LEAD", "score": 0.5, "rank": 1}], day)
        ranking = tiers.load_ranking(NOW)
        assert tiers.entry_check(ranking, "LEAD")[0] is None
        assert tiers.annotation(ranking, "LEAD")["weekly_ranking_status"] == "stale"


@pytest.mark.parametrize("score", [0.1, 0, -0.12])
def test_monthly_noise_enters_with_context_and_does_not_change_its_rules(score):
    now = ts()
    save(now, [{"symbol": "TEST", "score": score, "rank": 30}])
    state = step(now=now)
    (position,) = state[MONTHLY_BOOK]["open_positions"]
    assert position["weekly_tier"] == ("Choppy" if score>0 else "Noise") and position["weekly_score"] == score
    assert position["weekly_ranking_date"] == "2026-09-25"
    assert position["premium_stop"] == 10.1 and position["premium_target"] == 40.4
    if "monthlyOptionBuying" in state:
        assert state["monthlyOptionBuying"]["open_positions"][0]["weekly_tier"] == "Noise"


def test_monthly_missing_ranking_cannot_block_entry_and_old_trade_is_not_backfilled():
    state = step()
    position = state[MONTHLY_BOOK]["open_positions"][0]
    assert position["weekly_tier"] is None and position["weekly_ranking_status"] == "unavailable"
    for key in list(position):
        if key.startswith("weekly_"):
            position.pop(key)
    save(ts(), [{"symbol": "TEST", "score": 0.1, "rank": 30}])
    updated = step(deepcopy(state), ts(at="10:01"))
    assert "weekly_tier" not in updated[MONTHLY_BOOK]["open_positions"][0]
    assert updated[MONTHLY_BOOK]["watchlist"][0]["weekly_tier"] == "Choppy"


def test_monthly_entry_evidence_is_frozen_across_rank_change_and_target_reentry():
    save(ts(), [{"symbol": "TEST", "score": 0.3, "rank": 1}])
    state = step()
    save(ts(), [{"symbol": "TEST", "score": 0.1, "rank": 30}])
    now = ts(at="10:01")
    state = step(deepcopy(state), now, target_market(now))
    assert state[MONTHLY_BOOK]["closed_trades"][0]["weekly_tier"] == "Leadership"
    assert state[MONTHLY_BOOK]["open_positions"][0]["weekly_tier"] == "Choppy"
    assert state[MONTHLY_BOOK]["open_positions"][0]["entry_number"] == 2


@pytest.mark.parametrize("tier", ["Leadership", "Trend"])
def test_weekly_accepts_and_freezes_both_eligible_tiers(monkeypatch, tier):
    db, Trade = ready(monkeypatch)
    ranking = tiers.load_ranking(NOW)
    ranking["stocks"]["AAA"]["tier"] = tier
    weekly.advance(db, [], inputs(), quote(), NOW, set())
    db.commit()
    row = db.scalars(select(Trade).where(Trade.scanner_id == WEEKLY_BOOK)).one()
    assert row.payload["weekly_tier"] == tier and row.payload["weekly_score"] == 0.25
    assert row.payload["weekly_ranking_date"] == "2026-11-13"
    db.close()


@pytest.mark.parametrize("blocked", ["noise", "missing", "stale"])
def test_weekly_live_parent_alone_does_not_allow_ineligible_new_buy(monkeypatch, blocked):
    db, Trade = ready(monkeypatch)
    ranking = tiers.load_ranking(NOW)
    if blocked == "noise":
        ranking["stocks"]["AAA"]["tier"] = "Noise"
    elif blocked == "missing":
        ranking["stocks"] = {}
    else:
        ranking["reason"] = "Weekly Cash ranking stale"
    watch = weekly.advance(db, [], inputs(), quote(), NOW, set())
    db.commit()
    assert not list(db.scalars(select(Trade).where(Trade.scanner_id.in_(weekly.BUYING_BOOKS))))
    assert any("Weekly Cash" in row["reason"] for row in watch)
    db.close()


def test_weekly_tier_downgrade_preserves_open_protection_but_blocks_target_reset(monkeypatch):
    db, Trade, row = weekly_entry(monkeypatch)
    ranking = tiers.load_ranking(NOW)
    ranking["stocks"]["AAA"]["tier"] = "Noise"
    later = NOW + timedelta(minutes=1)
    snap = inputs()
    snap["AAA"]["cash_quote"]["quoted_at"] = later.isoformat()
    weekly.advance(db, [], snap, quote(later), later, set())
    db.commit()
    db.refresh(row)
    assert row.status == "open" and row.payload["weekly_tier"] == "Leadership"
    later += timedelta(seconds=1)
    snap["AAA"]["cash_quote"]["quoted_at"] = later.isoformat()
    prices = quote(later, 20)
    prices["105"]["ask"] = 20.2
    weekly.advance(db, [], snap, prices, later, set())
    db.commit()
    db.refresh(row)
    assert row.status == "closed" and row.payload["exit_reason"] == "PREMIUM_TARGET"
    assert len(list(db.scalars(select(Trade).where(Trade.scanner_id == WEEKLY_BOOK)))) == 1
    db.close()


def test_monthly_protective_monitor_never_waits_for_weekly_ranking(monkeypatch):
    state = step()
    monkeypatch.setattr(tiers, "load_ranking", lambda *a, **kw: pytest.fail("Protection must not read rankings"))
    now = ts(at="10:01")
    snap = market(now)
    snap["quotes"]["2026-10-27-100-CE"].update(bid=10.1, ask=10.3, ltp=10.2)
    state = monthly.advance(state, {"TEST": snap}, [], now, set(), monitor_only=True)
    assert state[MONTHLY_BOOK]["closed_trades"][0]["exit_reason"] == "PREMIUM_STOP"


def test_weekly_ranking_read_failure_cannot_prevent_a_protective_exit(monkeypatch):
    db, Trade, row = weekly_entry(monkeypatch)
    monkeypatch.setattr(
        tiers, "load_ranking", lambda *a, **kw: {"reason": "Weekly Cash ranking unavailable", "stocks": {}}
    )
    later = NOW + timedelta(minutes=1)
    snap = inputs()
    snap["AAA"]["cash_quote"]["quoted_at"] = later.isoformat()
    weekly.advance(db, [], snap, quote(later, 5), later, set())
    db.commit()
    db.refresh(row)
    assert row.status == "closed" and row.payload["exit_reason"] == "PREMIUM_STOP"
    assert row.payload["weekly_tier"] == "Leadership"
    assert len(list(db.scalars(select(Trade).where(Trade.scanner_id == WEEKLY_BOOK)))) == 1
    db.close()


@pytest.mark.parametrize('tier',['Noise','Leadership'])
def test_retired_legacy_rollover_closes_without_replacement(monkeypatch,tier):
    from app.models import PnfShortlistTradeStint as Stint

    db, Trade, row = weekly_entry(monkeypatch)
    db.query(Trade).filter(Trade.trade_id != row.trade_id).delete()
    row.scanner_id = 'weeklyOptionBuying'
    row.payload = {**row.payload, 'rule_version': 'weekly-leadership-call-spread-v1'}
    later = NOW.replace(day=25, hour=15, minute=16)
    db.scalars(select(Stint)).one().last_seen_at = later
    db.commit()
    ranking = tiers.load_ranking(NOW)
    ranking['stocks']['AAA']['tier'] = tier
    snap = inputs()
    snap['AAA']['cash_quote']['quoted_at'] = later.isoformat()
    weekly.advance(db, [], snap, quote(later), later, set())
    db.commit()
    db.refresh(row)
    assert row.status == 'closed' and row.payload['exit_reason'] == 'ROLLOVER'
    assert 'retired' in row.payload['rollover_blocked_reason']
    assert not list(db.scalars(select(Trade).where(Trade.status == 'open')))
    db.close()
