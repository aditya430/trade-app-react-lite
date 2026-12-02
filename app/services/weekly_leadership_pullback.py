"""Completed daily stock pullbacks for prospective single-call paper entries."""
from datetime import date
from .strategy_primitives import ema, pivots, stamp

RULE_VERSION = 'weekly-leadership-atm-ce-daily-pullback-v2'


def daily_pullback(bars, expected,require_swing=True):
    expected = date.fromisoformat(str(expected))
    # Exclude partial/current candles and reject an older cached confirmation.
    by_day = {stamp(b['time']).date(): b for b in bars if stamp(b['time']).date() <= expected}
    days = sorted(by_day)
    rows = [by_day[d] for d in days]
    if len(rows) < 50 or days[-1] != expected:
        return None, 'Latest completed daily stock history required (at least 50 sessions)'
    close = float(rows[-1]['close'])
    values = [float(b['close']) for b in rows]
    averages = {n: ema(values, n)[-1] for n in (9, 21)}
    touched = [n for n, value in averages.items() if float(rows[-1]['low']) <= value <= float(rows[-1]['high']) and close > value]
    if not touched:
        return None, 'Previous session did not touch EMA 9 or EMA 21 and close back above it'
    # A unique two-left/two-right daily low must already be confirmed at signal time.
    swings = [i for i in pivots(rows, 'low', 2) if i >= len(rows)-60 and float(rows[i]['low']) < close]
    if not swings and require_swing:
        return None, 'Previously confirmed daily swing low unavailable'
    swing = swings[-1] if swings else None
    return dict(version=RULE_VERSION, signal_date=expected.isoformat(), candle=dict(rows[-1]),
                ema9=averages[9], ema21=averages[21], touched_emas=touched,
                swing_date=days[swing].isoformat() if swing is not None else None,
                cash_stop=float(rows[swing]['low']) if swing is not None else None,
                swing_confirmation_date=days[swing+2].isoformat() if swing is not None else None), None


def stock_exit(payload, quote, now):
    """Only new-version calls use stock stop/target; legacy spreads keep their rules."""
    if payload.get('rule_version') != RULE_VERSION:
        return None
    from .paper_execution import fresh, positive
    if not fresh(quote, now, key=payload.get('cash_instrument_key')):
        return None
    spot = positive(quote.get('ltp'))
    if spot is None:
        return None
    if spot <= payload['cash_stop']:
        return 'STOP'
    if spot >= payload['cash_target']:
        return 'TARGET'
    return None
