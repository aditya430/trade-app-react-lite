"""Frozen cash-candle evidence and completed-close exits; no provider calls."""
from copy import deepcopy
from datetime import date, datetime, timedelta
import math

from .engine import IST, close_at, previous_session, sessions

RULE = 'cash_candle_low_close_v1'
VERSION = 'leader-pullback-candle-low-close-v4'


def active(row):
    return row.get('stop_rule') == RULE


def number(value):
    return (float(value) if type(value) in (int, float) and math.isfinite(value) and value > 0 else None)


def anchor(setup, cash, now, touched_today):
    """Choose the candle supplying the entry condition, using only known data."""
    reclaim = setup['previous_cash_close'] <= setup['ema21_previous']
    if touched_today or reclaim:
        raw = cash.get('session_ohlc') or {}
        low, high, price = (number(raw.get('low')), number(raw.get('high')), number(cash.get('ltp')))
        try:
            at = datetime.fromisoformat(cash['quoted_at'].replace('Z', '+00:00'))
            same_session = at.tzinfo is not None and at.astimezone(IST).date() == now.date()
        except (KeyError, TypeError, ValueError):
            same_session = False
        if not same_session or not low or not high or not price or not low <= price <= high:
            return None
        ohlc = {k: raw[k] for k in ('open', 'high', 'low') if number(raw.get(k)) is not None}
        return dict(date=str(now.date()), low=low,
                    kind='same_day_touch' if touched_today else 'same_day_reclaim',
                    observed_at=now.isoformat(), quote_at=cash['quoted_at'],
                    provisional=True, ohlc=ohlc, cash_price=price)
    recent = setup.get('recent_touch_dates') or []
    selected = max(recent) if recent else None
    candle = next((r for r in setup.get('source_candles', []) if r['time'] == selected), None)
    if not candle or not number(candle.get('low')):
        return None
    return dict(date=selected, low=float(candle['low']), kind='recent_touch',
                observed_at=now.isoformat(), provisional=False,
                ohlc={k: candle[k] for k in ('open', 'high', 'low', 'close')})


def valid(row):
    evidence = row.get('stop_anchor') or {}
    try:
        date.fromisoformat(evidence['date'])
    except (KeyError, TypeError, ValueError):
        return False
    return active(row) and number(row.get('cash_stop_price')) is not None and row['cash_stop_price'] == evidence.get('low')


def fields(setup, now, holidays=()):
    if not valid(setup):
        raise ValueError('Verified EMA21 qualifying candle low is required; no percentage-stop fallback')
    return dict(stop_rule=RULE, stop_basis='cash_daily_close', cash_stop_price=setup['cash_stop_price'],
                stop_anchor=deepcopy(setup['stop_anchor']),
                last_candle_stop_session=previous_session(str(now.date()), holidays))


def completed_closes(position, cash, day, now, holidays=()):
    """Process every required close, including entry day, without inventing fills."""
    from . import trailing_stop
    if trailing_stop.active(position):return trailing_stop.completed_closes(position,cash,day,now,holidays)
    if not valid(position):
        return 'Frozen qualifying cash candle low unavailable; no substitute stop can be reconstructed'
    entry_day = position.get('root_entry_date') or str(position['entry_at'])[:10]
    cursor = position.get('last_candle_stop_session') or previous_session(entry_day, holidays)
    first = max(entry_day, str(date.fromisoformat(cursor) + timedelta(days=1)))
    by_day = {row['time']: row for row in cash}
    for session in sessions(first, day, holidays):
        if close_at(session) > now:
            break
        if session not in by_day:
            return f'Missing completed stock candle {session}; cash closing SL remains unverified until repaired'
        close = by_day[session]['close']
        position['last_candle_stop_session'] = session
        position['candle_stop_check'] = dict(session=session, close=close, cash_stop_price=position['cash_stop_price'], checked_at=now.isoformat())
        if close < position['cash_stop_price']:
            position.setdefault('pending_exit', dict(reason='bounce_candle_low_close', signal_session=session,
                cash_close=close, cash_stop_price=position['cash_stop_price'], created_at=now.isoformat()))
            position['pending_exit_reason'] = 'Daily cash close below frozen bounce-candle low; waiting for a fresh executable futures bid'
            break
    return None
