"""EMA screens are analytical, bounded and independent of all paper books."""

from datetime import date, datetime, timedelta

import pytest
from sqlalchemy import delete

from app.db import SessionLocal
from app.models import AppRuntimeState, StrategyReadModel
from app.services import ema_screener as ema
from app.services import ema_screener_live as live
from app.services.market_data_store import IST

NOW = datetime(2026, 12, 7, 10, tzinfo=IST)


def bars(count=251, *, prior=100, last=100.9, low=100):
    return [
        {
            "date": str(date(2025, 1, 1) + timedelta(days=i)),
            "close": prior if i == count - 2 else last if i == count - 1 else 100,
            "high": 110,
            "low": low if i == count - 1 else 99,
        }
        for i in range(count)
    ]


def test_daily_near_and_bounce_are_independent_and_have_per_ema_flags():
    near = ema.screen(bars())
    assert near["Signal time"] == bars()[-1]["date"]  # A daily bar does not identify a crossing time.
    assert (
        ema.signal_fields(NOW.isoformat())["signal_order"]
        == ema.signal_fields("2026-12-07T04:30:00+00:00")["signal_order"]
    )
    assert all(m["near"] and not m["bounce"] for m in near["ema_matches"].values())
    bounced = ema.screen(bars(prior=100.8, last=104, low=99.99))
    assert bounced["ema_matches"]["10"] == {"near": False, "bounce": True}
    crossed = ema.screen(bars(prior=99, last=100.5, low=100))
    assert all(not m["bounce"] for m in crossed["ema_matches"].values())
    deep = ema.screen(bars(prior=100.8, last=104, low=95))
    assert deep is None


def test_above_only_touch_is_near_never_bounce_and_below_is_explicit():
    # Gland-like case: low under the final rising EMA, but never below the
    # prior daily EMA. Comparing with the final EMA alone invents a bounce.
    above = ema.screen(bars(prior=100.8, last=100.9, low=100.2))
    assert above["ema_matches"]["10"] == {"near": True, "bounce": False}
    assert above["EMA 10 state"] == "Above EMA 10 (near)"
    below = ema.screen(bars(prior=100.8, last=99.5, low=99.4))
    assert below["ema_matches"]["10"] == {"near": True, "bounce": False}
    assert below["EMA 10 state"] == "Below EMA 10 (near)"
    assert "Below EMA 10 (near)" in below["EMA matches"]
    assert ema.screen(bars(last=100))["EMA 10 state"] == "At EMA 10 (near)"
    assert not ema.bullish_bounce(101, 100, 100, 100.9, 100.2)  # Touch is not below.
    assert not ema.bullish_bounce(101, 100, 100.1, 101.1, 100.3)


def test_live_above_only_is_not_bounce_and_below_near_matches_daily_labels():
    ref = {"close": 100.2, "emas": {"10": 100}}
    quote = {"price": 100.5, "low": 100.05, "high": 101, "open": 100.2, "at": NOW.isoformat()}
    found = live.match(ref, quote, NOW)
    assert found["ema_matches"]["10"] == {"near": True, "bounce": False}
    assert found["EMA matches"] == "Above EMA 10 (near)"
    below = live.match(ref, {**quote, "price": 99.5, "low": 99.4}, NOW)
    assert below["EMA matches"] == "Below EMA 10 (near)"


def test_inclusive_one_percent_boundaries_and_missing_warmup():
    alpha = 2 / 11
    close = 1.01 * (1 - alpha) * 100 / (1 - 1.01 * alpha)
    found = ema.screen(bars(last=close, low=90))
    assert found["ema_matches"]["10"]["near"]
    beyond = ema.screen(bars(last=close + 0.001, low=90))
    assert beyond is None or "10" not in beyond["ema_matches"]
    short = ema.screen(bars(51))
    assert set(short["ema_matches"]) == {"10"} and short["EMA 50"] is None
    assert ema.screen(bars(50)) is None
    assert ema.matches_filter(short, 10, "near")
    assert not ema.matches_filter(short, 50, "all")


def test_bad_bars_are_unavailable_and_never_zero_emas():
    broken = bars()
    broken[-1]["low"] = float("nan")
    assert ema.screen(broken) is None
    broken = bars()
    broken[-1]["date"] = broken[-2]["date"]
    assert ema.screen(broken) is None
    broken = bars()
    broken[-1]["close"] = True
    assert ema.screen(broken) is None


def test_live_bounce_updates_daily_ema_once_not_from_previous_intraday_marks():
    reference = {"close": 101, "emas": {"10": 100, "20": 100, "50": 100}}
    quote = {"price": 103, "low": 99.9, "high": 104, "open": 101, "at": NOW.isoformat()}
    first = live.match(reference, quote, NOW)
    assert first["EMA 10"] == 100 + 3 * 2 / 11 and first["ema_matches"]["10"]["bounce"]
    assert first["Signal basis"] == "Intraday snapshot"
    later = live.match(reference, {**quote, "price": 104}, NOW + timedelta(minutes=30))
    assert later["EMA 10"] == 100 + 4 * 2 / 11
    assert reference["emas"]["10"] == 100


def test_fresh_cash_session_observations_exclude_stale_future_manual_and_wrong_keys():
    key = "NSE_EQ|TEST"
    node = {
        "instrument_token": key,
        "last_price": 103,
        "timestamp": NOW.isoformat(),
        "ohlc": {"open": 101, "high": 104, "low": 99.9},
    }
    assert live.observation(node, key, NOW)
    for bad in [
        dict(node, timestamp=(NOW - timedelta(seconds=121)).isoformat()),
        dict(node, timestamp=(NOW + timedelta(seconds=1)).isoformat()),
        dict(node, last_trade_time=(NOW - timedelta(days=1)).isoformat()),
        dict(node, instrument_token="NSE_EQ|OTHER"),
        dict(node, paper_observation={"ltp": 103}),
        dict(node, ohlc={"low": 99}),
    ]:
        assert live.observation(bad, key, NOW) is None
    assert live.session_slot(NOW)[0] == 1
    assert live.session_slot(NOW.replace(hour=8)) is None
    assert live.session_slot(NOW.replace(day=6)) is None


@pytest.fixture
def clean(monkeypatch):
    monkeypatch.setattr(live, "_NEXT", None)
    monkeypatch.setattr("app.services.market_hours.saved_exchange_holidays", lambda: set())
    with SessionLocal.begin() as db:
        db.execute(delete(StrategyReadModel).where(StrategyReadModel.strategy_id == ema.IDENTITY))
        db.execute(
            delete(AppRuntimeState).where(AppRuntimeState.key.in_([live.STATE, "terminal:complete:" + ema.IDENTITY]))
        )
    yield
    with SessionLocal.begin() as db:
        db.execute(delete(StrategyReadModel).where(StrategyReadModel.strategy_id == ema.IDENTITY))
        db.execute(
            delete(AppRuntimeState).where(AppRuntimeState.key.in_([live.STATE, "terminal:complete:" + ema.IDENTITY]))
        )


def test_live_cadence_survives_restart_has_no_candle_downloads_and_keeps_daily_baseline(clean, monkeypatch):
    from app.services.terminal_snapshots import publish

    ref = {"instrument_key": "NSE_EQ|TEST", "close": 101, "emas": {"10": 100, "20": 100, "50": 100}}
    monkeypatch.setattr("app.services.terminal_universes.constituents", lambda universe: (("TEST",), "fixture"))
    monkeypatch.setattr(ema, "prepare", lambda now: False)
    monkeypatch.setattr("app.services.market_data_store.STORE.quote_nodes", lambda *a, **kw: {})
    day = "2026-12-04"
    publish(
        ema.IDENTITY,
        {
            "watchlist": [],
            "as_of": day,
            "source_at": day + "T18:00:00+05:30",
            "reference_session": day,
            "ema_reference": {"TEST": ref},
            "screener_diagnostics": {"complete": True},
        },
    )
    calls = []
    clock = [NOW]

    class Client:
        def is_authenticated(self):
            return True

        def _request(self, method, path, **kwargs):
            calls.append((method, path))
            assert path == "/market-quote/quotes"
            return {
                "data": {
                    "TEST": {
                        "instrument_token": "NSE_EQ|TEST",
                        "last_price": 103,
                        "timestamp": clock[0].isoformat(),
                        "ohlc": {"open": 101, "high": 104, "low": 99.9},
                    }
                }
            }

    assert live.refresh(NOW, client_factory=Client)
    assert not live.refresh(NOW + timedelta(minutes=1), client_factory=Client)
    monkeypatch.setattr(live, "_NEXT", None)
    assert not live.refresh(NOW + timedelta(minutes=2), client_factory=Client)
    clock[0] = NOW + timedelta(minutes=30)
    assert live.refresh(clock[0], client_factory=Client)
    assert len(calls) == 2
    with SessionLocal() as db:
        record = db.get(StrategyReadModel, ema.IDENTITY)
        assert record.open_rows == [] and record.closed_rows == []
        assert record.watchlist_rows[0]["price"] == 103
        assert record.metadata_json["screener_diagnostics"]["complete"] is False
        assert db.get(AppRuntimeState, "terminal:complete:" + ema.IDENTITY).payload["current"]["as_of"] == day
        assert db.get(AppRuntimeState, live.STATE).payload["slot"] == 2


def test_filters_apply_before_paging_and_live_price_is_not_overwritten_by_daily_metrics(clean, monkeypatch):
    from app.services import screener_terminal as terminal
    from app.services import terminal_boards
    from app.services.strategy_read_models import publish

    stocks = ("ONE", "TWO", "THREE")
    monkeypatch.setattr(terminal_boards, "constituents", lambda universe: (stocks, "fixture"))
    monkeypatch.setattr(
        terminal,
        "passive_instruments",
        lambda: ({s: {"instrument_key": "NSE_EQ|" + s} for s in stocks}, {"TWO": [{}]}, {}),
    )
    monkeypatch.setattr("app.services.terminal_stock_metrics.read", lambda *a: {s: {"cash_close": 90} for s in stocks})
    publish(
        ema.IDENTITY,
        {
            "watchlist": [
                {
                    "symbol": s,
                    "price": 103,
                    "Signal basis": "Intraday snapshot",
                    "EMA matches": "20 Bounce",
                    "ema_matches": {str(p): {"near": True, "bounce": True}},
                    "ema_rules_version": ema.RULE_VERSION,
                }
                for s, p in zip(stocks, (10, 20, 50))
            ],
            "source_at": NOW.isoformat(),
            "as_of": str(NOW.date()),
            "screener_diagnostics": {
                "intraday": True,
                "complete": False,
                "evaluated": 3,
                "universe_total": 3,
                "pending_count": 0,
            },
        },
    )
    user = {"id": 731, "is_admin": False, "scanner_permissions": []}
    card = terminal.board(user, "cash", source=ema.IDENTITY, ema_period=20, ema_state="bounce", limit=1)["cards"][0]
    assert card["total"] == 1 and card["rows"][0]["symbol"] == "TWO"
    assert card["rows"][0]["stock_type"] == "F&O" and card["rows"][0]["price"] == 103
    assert not card["has_more"] and card["status"] == "partial"
    assert card["filters"] == {"period": 20, "state": "bounce", "rules_version": ema.RULE_VERSION}
    for bad in (9, True, 100):
        with pytest.raises(ValueError):
            terminal.board(user, "cash", source=ema.IDENTITY, ema_period=bad)


def test_prepare_uses_canonical_cash_only_candles_and_invalidates_recent_repairs(clean, monkeypatch):
    from app.models import QueryableCandle
    from app.services import cash_analysis_calendar, screener_terminal, ema_screener_revision
    from app.services.terminal_snapshots import PREFIX

    end = NOW.replace(hour=18)
    calendar = cash_analysis_calendar.build(set())
    sessions = calendar.sessions(date(2025, 1, 1), end.date() + timedelta(days=1))[-251:]
    stocks = ("CASHONLY", "AWAITING")
    key = "NSE_EQ|EMATEST"
    monkeypatch.setattr("app.services.terminal_universes.constituents", lambda _: (stocks, "saved-members"))
    monkeypatch.setattr(screener_terminal, "rs_record", lambda db: None)
    monkeypatch.setattr(
        screener_terminal, "passive_instruments", lambda: ({s: {"instrument_key": key + s} for s in stocks}, {}, {})
    )
    revision = [NOW]
    monkeypatch.setattr(ema_screener_revision, "recent_daily_revision", lambda db: revision[0])
    with SessionLocal.begin() as db:
        for symbol in stocks:
            for day in sessions[:-1] if symbol == "AWAITING" else sessions:
                db.add(
                    QueryableCandle(
                        instrument_key=key + symbol,
                        interval="day",
                        bar_time=datetime.combine(day, datetime.min.time(), IST),
                        open=100,
                        high=110,
                        low=99,
                        close=100,
                        origin="provider",
                        source_event_id="ema-fixture",
                        fingerprint="ema-fixture",
                        observed_at=NOW,
                        received_at=NOW,
                    )
                )
    try:
        assert ema.prepare(end)
        with SessionLocal() as db:
            record = db.get(StrategyReadModel, ema.IDENTITY)
            assert [r["symbol"] for r in record.watchlist_rows] == ["CASHONLY"]
            assert record.watchlist_rows[0]["EMA 50"] == 100
            assert record.metadata_json["ema_reference"]["CASHONLY"]["emas"]["50"] == 100
            assert record.metadata_json["screener_diagnostics"]["pending_count"] == 1
            assert db.get(AppRuntimeState, PREFIX + ema.IDENTITY) is None
        assert not ema.prepare(end)
        with SessionLocal.begin() as db:
            db.add(
                QueryableCandle(
                    instrument_key=key + "AWAITING",
                    interval="day",
                    bar_time=datetime.combine(sessions[-1], datetime.min.time(), IST),
                    open=100,
                    high=110,
                    low=99,
                    close=100,
                    origin="provider",
                    source_event_id="ema-repair",
                    fingerprint="ema-repair",
                    observed_at=end,
                    received_at=end,
                )
            )
        revision[0] += timedelta(seconds=1)
        assert ema.prepare(end)
        with SessionLocal() as db:
            assert db.get(StrategyReadModel, ema.IDENTITY).metadata_json["screener_diagnostics"]["complete"]
            assert len(db.get(AppRuntimeState, PREFIX + ema.IDENTITY).payload["current"]["items"]) == 2
    finally:
        with SessionLocal.begin() as db:
            db.execute(delete(QueryableCandle).where(QueryableCandle.instrument_key.in_([key + s for s in stocks])))


def test_saved_shared_quotes_need_no_provider_calls_and_receipt_time_allows_new_observations(clean, monkeypatch):
    from app.services.terminal_snapshots import publish

    ref = {"instrument_key": "NSE_EQ|TEST", "close": 101, "emas": {"10": 100}}
    monkeypatch.setattr("app.services.terminal_universes.constituents", lambda _: (("TEST",), "fixture"))
    monkeypatch.setattr(ema, "prepare", lambda now: False)
    stamp = NOW + timedelta(seconds=5)
    node = {
        "instrument_token": ref["instrument_key"],
        "last_price": 103,
        "timestamp": stamp.isoformat(),
        "ohlc": {"open": 101, "high": 104, "low": 99.9},
    }
    monkeypatch.setattr(
        "app.services.market_data_store.STORE.quote_nodes", lambda *a, **kw: {ref["instrument_key"]: node}
    )
    publish(
        ema.IDENTITY,
        {"watchlist": [], "as_of": "2026-12-04", "reference_session": "2026-12-04", "ema_reference": {"TEST": ref}},
    )

    class Client:
        def is_authenticated(self):
            raise AssertionError("Fresh shared quote must be reused")

    assert live.refresh(NOW, client_factory=Client, clock=lambda: stamp)
    with SessionLocal() as db:
        assert datetime.fromisoformat(db.get(StrategyReadModel, ema.IDENTITY).watchlist_rows[0]["Observed at"]) == stamp


def test_budget_failure_stops_remaining_batches_and_never_creates_continuous_demand(clean, monkeypatch):
    from app.services.market_data_store import STORE
    monkeypatch.setattr(STORE,"demand",lambda *a,**kw:pytest.fail("EMA analysis must not create continuous demand"))
    from app.services.terminal_snapshots import publish

    stocks = tuple(f"EMA{i:03d}" for i in range(201))
    refs = {s: {"instrument_key": "NSE_EQ|" + s, "close": 101, "emas": {"10": 100}} for s in stocks}
    monkeypatch.setattr("app.services.terminal_universes.constituents", lambda _: (stocks, "fixture"))
    monkeypatch.setattr(ema, "prepare", lambda now: False)
    monkeypatch.setattr("app.services.market_data_store.STORE.quote_nodes", lambda *a, **kw: {})
    publish(
        ema.IDENTITY,
        {
            "watchlist": [{"symbol": stocks[0], "instrument_key": refs[stocks[0]]["instrument_key"]}],
            "as_of": "2026-12-04",
            "reference_session": "2026-12-04",
            "ema_reference": refs,
        },
    )
    calls = []

    class Client:
        def is_authenticated(self):
            return True

        def _request(self, method, path, **kw):
            calls.append(kw)
            assert len(kw["params"]["instrument_key"].split(",")) <= 100
            raise RuntimeError("Shared budget cooldown")

    assert live.refresh(NOW, client_factory=Client)
    assert not live.refresh(NOW + timedelta(minutes=10), client_factory=Client)
    assert len(calls) == 1
    with SessionLocal() as db:
        diagnostics = db.get(StrategyReadModel, ema.IDENTITY).metadata_json["screener_diagnostics"]
        assert diagnostics["pending_count"] == 201 and diagnostics["evaluated"] == 0


def test_recent_first_and_cash_fno_rs_filters_apply_before_paging(clean, monkeypatch):
    from app.services import screener_terminal as terminal
    from app.services import terminal_boards
    from app.services.terminal_snapshots import publish

    stocks = ("OLD", "LATEST", "FNO", "LOWRS")
    monkeypatch.setattr(terminal_boards, "constituents", lambda _: (stocks, "fixture"))
    monkeypatch.setattr(terminal, "rs_record", lambda db: None)
    monkeypatch.setattr(terminal, "passive_instruments", lambda: ({}, {"FNO": [{}]}, {}))
    rows = [
        {
            "symbol": s,
            "rs_rating": rs,
            "signal_at": at,
            **ema.signal_fields(at),
            "ema_matches": {"10": {"near": True, "bounce": False}},
            "EMA matches": "Below EMA 10 (near)",
        }
        for s, rs, at in [
            ("OLD", 99, "2026-12-04T15:30:00+05:30"),
            ("LATEST", 86, "2026-12-07T10:00:00+05:30"),
            ("FNO", 95, "2026-12-07T10:01:00+05:30"),
            ("LOWRS", 70, "2026-12-07T10:02:00+05:30"),
        ]
    ]
    publish(
        ema.IDENTITY,
        {
            "watchlist": rows,
            "source_at": NOW.isoformat(),
            "as_of": str(NOW.date()),
            "rules_version": ema.RULE_VERSION,
            "screener_diagnostics": {"complete": True},
        },
    )
    user = {"id": 731, "is_admin": False, "scanner_permissions": []}
    recent = terminal.board(user, "cash", source=ema.IDENTITY, limit=1)
    assert recent["cards"][0]["rows"][0]["symbol"] == "LOWRS"  # Not RS 99 OLD.
    cash = terminal.board(user, "cash", source=ema.IDENTITY, market="cash", rs_above=85, limit=1)
    assert cash["cards"][0]["total"] == 2
    assert cash["cards"][0]["rows"][0]["symbol"] == "LATEST"
    assert cash["cards"][0]["rows"][0]["stock_type"] == "Cash"
    second = terminal.board(
        user, "cash", source=ema.IDENTITY, market="cash", rs_above=85, limit=1, offsets={ema.IDENTITY: 1}
    )
    assert second["cards"][0]["rows"][0]["symbol"] == "OLD"
    fno = terminal.board(user, "cash", source=ema.IDENTITY, market="fno", rs_above=85)
    assert [r["symbol"] for r in fno["cards"][0]["rows"]] == ["FNO"]
    assert cash["version"] != fno["version"] != recent["version"]


def test_old_above_zone_bounce_results_and_baselines_are_not_relabelled_as_current(clean, monkeypatch):
    from app.services import screener_terminal as terminal
    from app.services import terminal_boards
    from app.services.terminal_snapshots import publish

    monkeypatch.setattr(terminal_boards, "constituents", lambda _: (("GLAND",), "fixture"))
    publish(
        ema.IDENTITY,
        {
            "watchlist": [{"symbol": "GLAND", "EMA matches": "10 Bounce", "ema_matches": {"10": {"bounce": True}}}],
            "rules_version": "ema-support-v1",
            "source_at": NOW.isoformat(),
            "as_of": str(NOW.date()),
            "screener_diagnostics": {"complete": True},
        },
    )
    card = terminal.board({"id": 731, "is_admin": True}, "cash", source=ema.IDENTITY)["cards"][0]
    assert card["rows"] == [] and card["total"] == 0 and card["status"] == "partial"
    assert "updated below-EMA bounce rule" in card["reason"]
    assert "comparison_baseline" not in card and "last_complete" not in card
