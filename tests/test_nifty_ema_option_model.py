from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from app.services.nifty_ema_option_model import (
    Settings, advisory_probability, completed_candles, evaluate_signal,
    select_otm_contract, validate_option_quote,
)

IST = ZoneInfo("Asia/Kolkata")


def _bars():
    start = datetime(2026, 11, 10, 9, 15, tzinfo=IST)
    rows = []
    for i in range(60):
        value = 24000 + i * 0.5
        rows.append({"time": (start + timedelta(minutes=5 * i)).isoformat(),
                     "open": value, "high": value + 2, "low": value - 2,
                     "close": value + 1, "volume": 100})
    return rows


def test_unfinished_candle_cannot_produce_signal():
    bars = _bars()
    now = datetime(2026, 11, 10, 14, 11, tzinfo=IST)
    bars[-1].update(time=datetime(2026, 11, 10, 14, 10, tzinfo=IST).isoformat(), close=99999, high=99999)
    selected = completed_candles(bars, now)
    assert selected[-1]["close"] != 99999


def test_no_entry_after_window_or_on_stale_bars():
    bars = _bars()
    result = evaluate_signal(bars, datetime(2026, 11, 11, 18, 0, tzinfo=IST))
    assert result["status"] == "blocked"
    assert any("stale" in reason.lower() for reason in result["reasons"])


def test_opening_range_signal_uses_completed_candle_and_structural_stop():
    yesterday = datetime(2026, 11, 10, 9, 15, tzinfo=IST)
    today = datetime(2026, 11, 11, 9, 15, tzinfo=IST)
    bars = [{"time": (yesterday + timedelta(minutes=5 * i)).isoformat(),
             "open": 24000, "high": 24002, "low": 23998, "close": 24000, "volume": 100} for i in range(35)]
    bars += [{"time": (today + timedelta(minutes=5 * i)).isoformat(),
              "open": 24000, "high": 24002, "low": 23998, "close": 24000, "volume": 100} for i in range(3)]
    bars.append({"time": (today + timedelta(minutes=15)).isoformat(),
                 "open": 24000, "high": 24011, "low": 23999, "close": 24010, "volume": 130})
    result = evaluate_signal(bars, today + timedelta(minutes=20, seconds=2))
    assert result["status"] == "candidate"
    assert result["side"] == "CE"
    assert result["setup"] == "opening_range"
    assert result["index_stop"] == 23998


def test_first_listed_otm_contract_is_selected_from_chain():
    chain = [
        {"strike_price": 24000, "expiry": "2026-11-17", "call_instrument_key": "ATM", "put_instrument_key": "ATM-P"},
        {"strike_price": 24050, "expiry": "2026-11-17", "call_instrument_key": "OTM", "put_instrument_key": "ITM-P"},
        {"strike_price": 24100, "expiry": "2026-11-17", "call_instrument_key": "FAR", "put_instrument_key": "ITM2-P"},
        {"strike_price": 23950, "expiry": "2026-11-17", "call_instrument_key": "ITM", "put_instrument_key": "OTM-P"},
    ]
    now = datetime(2026, 11, 11, 11, 0, tzinfo=IST)
    assert select_otm_contract(chain, "CE", 24010, now)["instrument_key"] == "OTM"
    assert select_otm_contract(chain, "PE", 24010, now)["instrument_key"] == "ATM-P"


def test_quote_rejects_stale_or_wide_market_and_uses_ask():
    now = datetime(2026, 11, 11, 11, 0, tzinfo=IST)
    quote = {"bid": 95, "ask": 100, "quoted_at": now.isoformat()}
    assert validate_option_quote(quote, now) == (100, None)
    assert validate_option_quote({**quote, "ask": 110}, now)[0] is None
    assert validate_option_quote({**quote, "quoted_at": (now-timedelta(minutes=2)).isoformat()}, now)[0] is None


def test_learning_does_not_claim_probability_with_tiny_sample():
    rows = [{"status": "closed", "setup": "opening_range", "side": "CE", "net_pnl": 100,
             "risk_rupees": 300} for _ in range(10)]
    result = advisory_probability(rows, "opening_range", "CE")
    assert result["probability"] is None
    assert result["state"] == "collecting"


def test_malformed_and_off_session_candles_are_excluded():
    now = datetime(2026, 11, 10, 12, 0, tzinfo=IST)
    good = {"time": "2026-11-10T10:00:00+05:30", "open": 100, "high": 102, "low": 98, "close": 101}
    rows = [good, {**good, "time": "2026-11-10T08:00:00+05:30"},
            {**good, "time": "2026-11-10T10:01:00+05:30"},
            {**good, "time": "2026-11-10T10:05:00+05:30", "high": 99},
            {**good, "time": "2026-11-10T10:10:00+05:30", "close": float('nan')}]
    assert len(completed_candles(rows, now)) == 1


def test_missing_confirmation_predecessor_blocks_entry():
    rows = _bars()
    rows.pop(-2)
    result = evaluate_signal(rows, datetime(2026, 11, 10, 14, 15, tzinfo=IST))
    assert result['status'] == 'blocked'
    assert any('missing' in reason for reason in result['reasons'])


def test_invalid_spot_does_not_select_contract():
    chain = [{'instrument_key': 'CE', 'instrument_type': 'CE', 'strike_price': 24050, 'expiry': '2026-11-17'}]
    now = datetime(2026, 11, 11, 11, 0, tzinfo=IST)
    assert select_otm_contract(chain, 'CE', float('nan'), now) is None


def _learning_trades():
    start = datetime(2026, 10, 1, 10, 0, tzinfo=IST)
    rows = []
    for i in range(200):
        ce = i % 2 == 0
        win = (i % 10 != 0) if ce else (i % 10 == 1)
        pnl = (100 if win else -1) if i < 140 else (1 if win else -100)
        entered = start + timedelta(minutes=i * 10)
        rows.append({'id': str(i), 'status': 'closed', 'setup': 'opening_range',
                     'side': 'CE' if ce else 'PE', 'entry_time': entered.isoformat(),
                     'exit_time': (entered + timedelta(minutes=5)).isoformat(),
                     'net_pnl': str(pnl), 'risk_rupees': '100'})
    return rows


def test_learning_requires_positive_later_expectancy_not_training_profit():
    result = advisory_probability(_learning_trades(), 'opening_range', 'CE')
    assert result['state'] == 'unvalidated'
    assert result['probability'] is None
    assert result['mean_net_r'] > 0
    assert result['holdout_mean_net_r'] < 0


def test_learning_deduplicates_and_purges_overlapping_outcomes():
    rows = _learning_trades()
    assert advisory_probability(rows + rows, 'opening_range', 'CE')['total_samples'] == 200
    # The earlier trades' labels are not available when validation starts.
    for row in rows[:140]:
        row['exit_time'] = rows[-1]['exit_time']
    assert advisory_probability(rows, 'opening_range', 'CE')['state'] == 'collecting'


def test_signal_expires_ninety_seconds_after_candle_completion():
    rows = _bars()
    now = datetime(2026, 11, 10, 14, 16, 31, tzinfo=IST)
    result = evaluate_signal(rows, now)
    assert result['status'] == 'blocked'
    assert any('stale' in reason for reason in result['reasons'])


def test_pullback_needs_directional_rejection_then_immediate_confirmation(monkeypatch):
    from app.services import nifty_ema_option_model as model
    from dataclasses import replace
    for side in ("CE", "PE"):
        rows = _bars()[:35]
        for row in rows:
            row.update(open=24000, high=24010, low=23990, close=24000)
        today = datetime(2026, 11, 11, 9, 15, tzinfo=IST)
        rows += [{"time": (today+timedelta(minutes=5*i)).isoformat(), "open":24000,"high":24010,"low":23990,"close":24000} for i in range(3)]
        rows += [{"time":(today+timedelta(minutes=15)).isoformat(),"open":23999,"high":24003,"low":23999,"close":24002},
                 {"time":(today+timedelta(minutes=20)).isoformat(),"open":24002,"high":24004,"low":24001,"close":24004}]
        if side == "PE":
            rows = [{**r,"open":48000-r["open"],"high":48000-r["low"],"low":48000-r["high"],"close":48000-r["close"]} for r in rows]
        monkeypatch.setattr(model,"ema",lambda values,period: [24000 if period==9 else (23999 if side=="CE" else 24001)]*len(values))
        result=model.evaluate_signal(rows,today+timedelta(minutes=25))
        assert result["status"]=="candidate" and result["side"]==side
        assert result["setup"]=="ema_pullback"
        assert result["checks"][side]["pullback"]["rejection_passed"]
        rows[-1].update(open=24002 if side=="CE" else 23998,close=24003 if side=="CE" else 23997)
        assert model.evaluate_signal(rows,today+timedelta(minutes=25))["status"]=="blocked"


def test_alignment_blocks_wrong_colour_entries_and_equal_emas(monkeypatch):
    from app.services import nifty_ema_option_model as model
    rows=_bars()
    now=datetime(2026,11,10,14,15,tzinfo=IST)
    for slow in (25000,24000):
        monkeypatch.setattr(model,"ema",lambda values,period: [24000 if period==9 else slow]*len(values))
        result=model.evaluate_signal(rows,now)
        assert result.get("side")!="CE"
        assert not result["checks"]["CE"]["alignment_passed"]
        assert "CE blocked: EMA 9" in " ".join(result["reasons"])


def _near_touch_bars(gap_pct):
    """Uptrend whose second-last candle's low sits gap_pct above EMA 9, then a strong confirmation."""
    from app.services.nifty_ema_option_model import ema
    bars = _bars()
    prior, current = bars[-2], bars[-1]
    # A green rejection candle closing above EMA 9 (EMA 9 includes this close).
    previous_e9 = ema([row["close"] for row in bars[:-2]], 9)[-1]
    prior["close"] = previous_e9 + 30
    e9 = ema([row["close"] for row in bars[:-1]], 9)[-1]
    prior.update(low=e9 * (1 + gap_pct / 100), high=prior["close"] + 1)
    prior["open"] = prior["low"] + 0.5
    current.update(open=prior["close"], low=prior["close"], close=prior["high"] + 3, high=prior["high"] + 3)
    return bars


def test_pullback_low_just_above_ema9_counts_as_a_touch_within_tolerance():
    at = datetime(2026, 11, 10, 14, 15, 5, tzinfo=IST)
    near = evaluate_signal(_near_touch_bars(0.01), at)["checks"]["CE"]["pullback"]
    assert near["touch_passed"] and near["touch_tolerance_points"] > 0
    far = evaluate_signal(_near_touch_bars(0.05), at)["checks"]["CE"]["pullback"]
    assert not far["touch_passed"]
    strict = evaluate_signal(_near_touch_bars(0.01), at, Settings(ema_touch_tolerance_pct=0))["checks"]["CE"]["pullback"]
    assert not strict["touch_passed"]
