from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import delete

from app.db import SessionLocal
from app.models import AppRuntimeState
from app.services import terminal_refresh as refresh

IST = ZoneInfo("Asia/Kolkata")
NOW = datetime(2026, 12, 3, 18, tzinfo=IST)


@pytest.fixture(autouse=True)
def isolated(monkeypatch):
    monkeypatch.setattr(refresh, "_SCOPE", None)
    monkeypatch.setattr(refresh, "_NEXT", 0)
    with SessionLocal.begin() as db:
        db.execute(delete(AppRuntimeState).where(AppRuntimeState.key == refresh.STATE))
    yield
    with SessionLocal.begin() as db:
        db.execute(delete(AppRuntimeState).where(AppRuntimeState.key == refresh.STATE))


def test_daytime_gate_performs_no_database_or_candle_work(monkeypatch):
    monkeypatch.setattr(refresh, "SessionLocal", object())
    assert not refresh.run(NOW.replace(hour=10))
    assert not refresh.run(NOW.replace(hour=17, minute=59))


def test_incomplete_day_end_is_bounded_and_survives_process_restart(monkeypatch):
    from app.services import flag_pole, high_breakouts

    elapsed = [0.0]
    monkeypatch.setattr(refresh.clock, "monotonic", lambda: elapsed[0])
    calls = []
    monkeypatch.setattr(flag_pole, "prepare", lambda now: calls.append("flag"))
    monkeypatch.setattr(high_breakouts, "prepare", lambda now: calls.append("high"))
    assert refresh.run(NOW)
    assert calls == ["flag", "high"]
    elapsed[0] = 60
    assert not refresh.run(NOW + timedelta(minutes=1))
    monkeypatch.setattr(refresh, "_SCOPE", None)
    monkeypatch.setattr(refresh, "_NEXT", 0)
    elapsed[0] = 120
    assert not refresh.run(NOW + timedelta(minutes=2))
    assert len(calls) == 2
    elapsed[0] = 960
    assert refresh.run(NOW + timedelta(minutes=16))
    assert len(calls) == 4


def test_completed_day_is_not_recomputed_and_next_run_is_next_trading_day(monkeypatch):
    from app.services.flag_pole import RULES
    from app.services.high_breakouts import RULE_VERSION

    rules = [[list(item) for item in RULES.items()], RULE_VERSION]
    with SessionLocal.begin() as db:
        db.add(
            AppRuntimeState(
                key=refresh.STATE,
                payload={"session": "2026-12-03", "rules": rules, "status": "complete"},
                updated_at=NOW,
            )
        )
    assert not refresh.run(NOW + timedelta(hours=1))
    status = refresh.display({"session": "2026-12-03", "rules": rules, "status": "complete"}, NOW)
    assert status["next_update_at"] == "2026-12-04T18:00:00+05:30"
    friday = NOW.replace(day=4)
    assert (
        refresh.display({"session": "2026-12-04", "rules": rules, "status": "complete"}, friday)["next_update_at"]
        == "2026-12-07T18:00:00+05:30"
    )


def test_failures_preserve_state_and_report_safe_retry_message(monkeypatch):
    from app.services import flag_pole, high_breakouts

    def broken(now):
        raise RuntimeError("private provider error")

    monkeypatch.setattr(flag_pole, "prepare", broken)
    monkeypatch.setattr(high_breakouts, "prepare", lambda now: False)
    assert refresh.run(NOW)
    with SessionLocal() as db:
        saved = db.get(AppRuntimeState, refresh.STATE).payload
    assert saved["status"] == "waiting" and "private" not in str(saved)
    assert refresh.display(saved, NOW)["next_update_at"] == "2026-12-03T18:15:00+05:30"


def test_successful_day_end_publication_is_recorded_once(monkeypatch):
    from app.services import flag_pole, high_breakouts
    from app.services.strategy_read_models import publish
    from app.models import StrategyReadModel

    calls = []

    def flags(now):
        calls.append("flag")
        publish(
            "flagPole",
            {
                "watchlist": [],
                "status": "ok",
                "as_of": str(now.date()),
                "source_at": now.isoformat(),
                "rules": flag_pole.RULES,
                "screener_diagnostics": {"complete": True},
            },
        )

    def highs(now):
        calls.append("high")
        for identity in high_breakouts.IDS:
            publish(
                identity,
                {
                    "watchlist": [],
                    "status": "ok",
                    "as_of": str(now.date()),
                    "source_at": now.isoformat(),
                    "rules_version": high_breakouts.RULE_VERSION,
                },
            )

    monkeypatch.setattr(flag_pole, "prepare", flags)
    monkeypatch.setattr(high_breakouts, "prepare", highs)
    try:
        assert refresh.run(NOW)
        with SessionLocal() as db:
            assert db.get(AppRuntimeState, refresh.STATE).payload["status"] == "complete"
        monkeypatch.setattr(refresh, "_SCOPE", None)
        monkeypatch.setattr(refresh, "_NEXT", 0)
        assert not refresh.run(NOW + timedelta(seconds=30))
        assert calls == ["flag", "high"]
    finally:
        with SessionLocal.begin() as db:
            db.execute(
                delete(StrategyReadModel).where(StrategyReadModel.strategy_id.in_(["flagPole", *high_breakouts.IDS]))
            )


def test_database_failure_does_not_create_a_worker_retry_loop(monkeypatch):
    calls = []

    class Broken:
        @staticmethod
        def begin():
            calls.append(True)
            raise RuntimeError("database unavailable")

    monkeypatch.setattr(refresh, "SessionLocal", Broken)
    with pytest.raises(RuntimeError):
        refresh.run(NOW)
    assert not refresh.run(NOW + timedelta(minutes=1))
    assert len(calls) == 1


def test_old_rule_checkpoint_does_not_delay_new_rules_until_tomorrow():
    rules = refresh.rule_signature()
    old_rules = [[[key, 40 if key == "pole_sessions" else value] for key, value in rules[0]], rules[1]]
    status = refresh.display({"session": "2026-12-03", "rules": old_rules, "status": "complete"}, NOW)
    assert status["status"] == "scheduled"
    assert status["next_update_at"] == "2026-12-03T18:15:00+05:30"
    assert "complete" not in status["message"]
