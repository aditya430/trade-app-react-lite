"""Same-day EMA entries over prepared daily selection and shared live quotes.

The closing daily candle is not known before 15:30. Entry evidence is explicitly
provisional; no intraday observation is persisted as a completed daily candle.
"""
from copy import deepcopy
from datetime import timedelta

from .candle_stop import RULE, anchor
from .trailing_stop import VERSION,seed
from .engine import (Settings, bars, close_at, emas, entry_due,
                     evaluate, ident, next_session, previous_session, valid_contract)

MODE = 'same_day_ema_reclaim'
SCANNER = 'leaderPullback21'


def window(setup):
    if setup.get('entry_mode') == MODE:
        end = close_at(setup['scheduled_entry_date'])
        return end - timedelta(minutes=15), end
    end = entry_due(setup['scheduled_entry_date'])
    return end - timedelta(seconds=Settings(**setup['parameters']).entry_window_seconds), end


def prepare(state, inputs, now, config, gate, *, holidays=()):
    """Reuse the unchanged completed-session universe, RS and selection gates."""
    day = inputs['session']
    due = next_session(day, holidays)
    calendar = [r['time'] for r in bars(inputs.get('index', []), day)]
    for symbol, snapshot in sorted(inputs.get('stocks', {}).items()):
        row = evaluate(SCANNER, symbol, snapshot, day,
                       inputs.get('ratings', {}).get(symbol), gate, config,
                       holidays, session_dates=calendar, selection_only=True)
        state['evaluations'][symbol] = {k: v for k, v in row.items() if k != 'source_candles'}
        if row['status'] != 'Qualified':
            continue
        key = ident(SCANNER, symbol, due, VERSION)
        if key in state['setups'] and state['setups'][key]['status'] not in {'Waiting data', 'Watching reclaim'}:
            continue
        history = bars(snapshot.get('daily', []), day)
        line = emas([r['close'] for r in history], config.pullback_ema)
        # Preserve compact touch/indicator evidence; canonical history is shared.
        row['source_candles'] = history[-max(2, config.touch_sessions):]
        # Today's candle occupies one slot in the existing recent-touch window.
        recent = range(max(0, len(history) - config.touch_sessions + 1), len(history))
        touches = [history[i]['time'] for i in recent if line[i] is not None
                   and history[i]['low'] <= line[i] * (1 + config.touch_tolerance_pct / 100)
                   and history[i]['high'] >= line[i] * (1 - config.touch_tolerance_pct / 100)]
        contract = next((r for r in snapshot.get('contracts', [])
                         if r['expiry'] > due and valid_contract(r)), None)
        row.update(setup_id=key, version=VERSION, entry_mode=MODE,
                   selection_session=day, rs_as_of=day, signal_date=due, scheduled_entry_date=due,
                   signal_close=None,
                   signal_provisional=True, cash_key=snapshot.get('cash_key'),
                   ema21_previous=line[-1], previous_cash_close=history[-1]['close'],
                   recent_touch_dates=touches, signal_market_gate=deepcopy(gate),
                   market_sma_tail=[r['close'] for r in inputs.get('index', [])[-max(0, config.market_sma - 1):]],
                   stop_rule=RULE, trailing_seed=seed(history), entry_contract=deepcopy(contract), status='Watching reclaim',
                   reason='Waiting for a fresh cash price above daily EMA21 during 15:15–15:30 IST; no confirmation candle')
        if not config.enabled or config.kill_switch:
            row.update(status='Rejected', reason='New paper entries disabled')
        elif now >= close_at(due):
            row.update(status='Expired', reason='Same-day entry window ended; no historical or next-session fill')
        elif any(p['symbol'] == symbol for p in state['open_positions']):
            row.update(status='Rejected', reason='A position is already open for this symbol')
        elif not contract or not row['cash_key']:
            row.update(status='Waiting data', reason='Exact cash mapping / monthly futures contract / lot / tick unavailable')
        state['setups'][key] = row


def refresh(state, quotes, now, config, *, holidays=()):
    """Only the selected daily candidates are checked in the closing window."""
    from .live_engine import quote_price, resolved

    for row in state['setups'].values():
        if row.get('entry_mode') != MODE or row['status'] not in {'Watching reclaim', 'Armed'}:
            continue
        start, end = window(row)
        if not start <= now < end:
            continue
        if row.get('selection_session') != previous_session(str(now.date()), holidays):
            row.update(status='Waiting data', reason='Latest completed-session selection unavailable; no stale entry')
            continue
        frozen = Settings(**row['parameters'])
        cash = quotes.get(row.get('cash_key'), {})
        price, error = quote_price(cash, row.get('cash_key'), now, config, index=True)
        if error:
            row.update(status='Watching reclaim', reason='Fresh exact cash quote unavailable; reclaim is unverified')
            continue
        prior = row['ema21_previous']
        ema = prior + 2 / (frozen.pullback_ema + 1) * (price - prior)
        ohlc = cash.get('session_ohlc') or {}
        try:
            low, high = float(ohlc['low']), float(ohlc['high'])
            touched_today = 0 < low <= price <= high and low <= ema * (1 + frozen.touch_tolerance_pct / 100) and high >= ema * (1 - frozen.touch_tolerance_pct / 100)
        except (KeyError, TypeError, ValueError):
            touched_today = False
        # A previous close below the EMA followed by a live reclaim also covers
        # a gap back above it; today's OHLC need not fabricate a touch in the gap.
        touched = bool(row['recent_touch_dates']) or touched_today or row['previous_cash_close'] <= prior
        evidence = anchor(row, cash, now, touched_today) if touched and price > ema else None
        passed = touched and price > ema and evidence is not None
        row['checks'].update(
            stop_anchor={'passed': evidence is not None, 'reason': 'Verified qualifying cash candle low required; no percentage-stop fallback'},
            touch={'passed': touched, 'reason': 'Recent EMA touch or prior close below EMA; same-day touch is included'},
            reclaim={'passed': price > ema, 'reason': 'Fresh cash price strictly above provisional daily EMA; no prior-high, prior-close or candle-colour gate'})
        row.update(ema21=ema, signal_close=price, signal_observed_at=now.isoformat(),
                   cash_signal_quote=deepcopy(cash), same_day_touch=touched_today,
                   touch_dates=row['recent_touch_dates'] + ([str(now.date())] if touched_today else []),
                   status='Armed' if passed else 'Watching reclaim',
                   reason='Same-day EMA reclaim verified; waiting for an executable futures ask' if passed else 'Qualifying cash candle low unavailable; no entry' if touched and price > ema else 'Waiting for an EMA touch / reclaim above daily EMA')
        row.update(cash_stop_price=evidence['low'] if evidence else None, stop_anchor=evidence)
        if passed:
            row.setdefault('armed_at', now.isoformat())
        else:
            resolved(state, row, 'entry')
