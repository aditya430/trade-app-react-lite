"""Completed-candle ranking and duplicate-safe paper lifecycle. No broker orders."""
import copy
import json
import math
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta

import pandas as pd

from app.services.sr_rejection.engine import IST, book, ident, stamp
from app.services.daily_trend.engine import previous_session, costs

SCANNER = 'weeklyMomentum12m'
VERSION = 'weekly-momentum-12m-v2'


@dataclass(frozen=True)
class Settings:
    enabled: bool = True
    kill_switch: bool = False
    initial_capital: float = 2500000
    max_positions: int = 5
    return_sessions: int = 252
    min_price: float = 20
    stock_fast_ema: int = 50
    stock_slow_ema: int = 200
    high_lookback: int = 252
    max_high_distance_pct: float = 20
    market_ema: int = 50
    market_nifty500: bool = True
    entry_breadth_pct: float = 50
    exit_breadth_pct: float = 40
    exit_closes: int = 3
    breadth_min_members: int = 100
    freshness_coverage_pct: float = 95
    entry_start_minute: int = 555
    entry_end_minute: int = 560
    rollover_minute: int = 915
    quote_max_age_seconds: int = 30
    spread_max_pct: float = .2
    estimated_margin_pct: float = 30
    margin_budget_pct: float = 90
    brokerage_per_lot: float = 500
    stt_pct: float = .05
    exchange_pct: float = .00183
    sebi_pct: float = .0001
    stamp_pct: float = .002
    gst_pct: float = 18


def validate(c):
    if type(c.market_nifty500) is not bool: raise ValueError('market_nifty500 must be true or false')
    for key, value in asdict(c).items():
        if not isinstance(value, (bool, int, float)) or not math.isfinite(value) or value < 0:
            raise ValueError(f'{key} must be finite and nonnegative')
    for key in ('max_positions', 'return_sessions', 'stock_fast_ema', 'stock_slow_ema', 'high_lookback',
                'market_ema', 'exit_closes', 'breadth_min_members', 'entry_start_minute', 'entry_end_minute',
                'rollover_minute', 'quote_max_age_seconds'):
        if type(getattr(c, key)) is not int or getattr(c, key) < 1: raise ValueError(f'{key} must be a positive integer')
    if not 555 <= c.entry_start_minute < c.entry_end_minute <= 600: raise ValueError('Weekly entries must be within 09:15–10:00 IST')
    if not 555 <= c.rollover_minute < 930: raise ValueError('Rollover must be within the market session')
    if c.stock_fast_ema >= c.stock_slow_ema: raise ValueError('Stock fast EMA must be below slow EMA period')
    if not 0 <= c.exit_breadth_pct < c.entry_breadth_pct <= 100: raise ValueError('Exit breadth must be below entry breadth')
    if not 0 < c.initial_capital or not 0 < c.estimated_margin_pct <= 100 or not 0 < c.margin_budget_pct <= 100: raise ValueError('Positive capital and valid margin percentages required')
    if not 0 < c.freshness_coverage_pct <= 100 or c.max_high_distance_pct > 100: raise ValueError('Invalid coverage or distance percentage')
    return c


def position_settings(parameters):
    # Positions predating v2 used Nifty 750. Never silently change their exits.
    return Settings(**{'market_nifty500':False,**parameters})


def next_session(day, holidays):
    day += timedelta(days=1)
    for _ in range(20):
        if day.weekday() < 5 and day.isoformat() not in holidays: return day
        day += timedelta(days=1)
    raise ValueError('Exchange calendar unavailable')


def review_date(now, holidays):
    day = previous_session(now.date(), holidays)
    for _ in range(20):
        if next_session(day, holidays).isocalendar()[:2] != day.isocalendar()[:2]: return day
        day = previous_session(day, holidays)
    raise ValueError('Completed weekly session unavailable')


def close_map(rows, before):
    out = {}
    for row in rows:
        try:
            day = str(row[0])[:10]; value = float(row[1])
            if day < before.isoformat() and math.isfinite(value) and value > 0: out[day] = value
        except (TypeError, ValueError, IndexError): continue
    return out


def prepare(histories, index_history, universe, now, c=Settings(), holidays=(), *, breadth_universe=None):
    """Same trailing eligibility as the research, ranked by plain 252-session return.

    Breadth is above EMA50 / members with 50 exact benchmark-session closes.
    EMA uses first-observation seeding (pandas adjust=False), matching research.
    Missing sessions never get forward-filled or compressed into a shorter year.
    """
    validate(c)
    index = close_map(index_history, now.date()); days = sorted(index)
    previous = previous_session(now.date(), holidays).isoformat()
    weekly = review_date(now, holidays).isoformat()
    benchmark='Nifty 500' if c.market_nifty500 else 'Nifty 750'
    if not days or days[-1] != previous or weekly not in index: raise ValueError(f'Latest completed {benchmark} candle or weekly session missing')
    if len(days) < max(c.market_ema, c.exit_closes, c.return_sessions + 1): raise ValueError('Insufficient market history')
    frame = pd.DataFrame({s: close_map(rows, now.date()) for s, rows in histories.items()}, index=days, dtype=float)
    if frame.empty: raise ValueError(f'{benchmark} member history unavailable')
    fast = frame.apply(lambda s: s.dropna().ewm(span=c.stock_fast_ema, adjust=False).mean()).reindex(frame.index)
    slow = frame.apply(lambda s: s.dropna().ewm(span=c.stock_slow_ema, adjust=False).mean()).reindex(frame.index)
    ready = frame.notna().rolling(50, min_periods=50).sum().eq(50)
    breadth_ema = fast if c.stock_fast_ema == 50 else frame.apply(lambda s: s.dropna().ewm(span=50, adjust=False).mean()).reindex(frame.index)
    members=sorted(set(breadth_universe)) if breadth_universe is not None else list(frame.columns)
    reference_ready=ready.reindex(columns=members,fill_value=False)
    counts = reference_ready.sum(axis=1)
    above=((frame > breadth_ema) & ready).reindex(columns=members,fill_value=False)
    breadth = above.sum(axis=1) / counts.where(counts >= c.breadth_min_members) * 100
    market = pd.Series(index).reindex(days); ema = market.ewm(span=c.market_ema, adjust=False).mean()
    gate_rows = []
    for at in range(len(days)-c.exit_closes, len(days)):
        gate_rows.append(dict(date=days[at], price=float(market.iloc[at]), ema=float(ema.iloc[at]),
                             breadth_pct=float(breadth.iloc[at]) if pd.notna(breadth.iloc[at]) else None,
                             members=int(counts.iloc[at])))
    coverage = float(frame.reindex(columns=members).iloc[-1].notna().sum()/len(members)*100) if members else 0.
    available = coverage >= c.freshness_coverage_pct and all(r['breadth_pct'] is not None for r in gate_rows)
    last = gate_rows[-1]
    gate = dict(available=available, benchmark=benchmark, reference_members=len(members), **last, coverage_pct=coverage,
                entry_passed=available and last['price'] > last['ema'] and last['breadth_pct'] >= c.entry_breadth_pct,
                exit_passed=available and (all(r['price'] < r['ema'] for r in gate_rows) or all(r['breadth_pct'] < c.exit_breadth_pct for r in gate_rows)),
                observations=gate_rows)
    if not available:gate['reason']=f"{benchmark} reference coverage {coverage:.1f}% (required {c.freshness_coverage_pct:g}%); {last['members']} members with 50 completed sessions (minimum {c.breadth_min_members})."
    i = days.index(weekly); ranking = []; evaluations = []
    for symbol in sorted(universe):
        values = frame[symbol] if symbol in frame else pd.Series(index=days, dtype=float)
        window = values.iloc[max(0, i-c.return_sessions):i+1]
        valid = len(window) == c.return_sessions+1 and window.notna().all()
        checks = {'history': dict(passed=bool(valid), reason=f'{c.return_sessions+1} exact completed daily closes through {weekly} required')}
        row = dict(symbol=symbol, side='LONG', signal_date=weekly, checks=checks, status='Not qualified')
        if valid:
            price = float(values.iloc[i]); f = float(fast[symbol].iloc[i]); s = float(slow[symbol].iloc[i])
            high_window = values.iloc[max(0, i-c.high_lookback+1):i+1]
            high = float(high_window.max()); distance = (high-price)/high*100
            row.update(signal_close=price, return_12m_pct=(price/float(window.iloc[0])-1)*100,
                       ema50=f, ema200=s, high_distance_pct=distance)
            checks.update(price=dict(passed=price >= c.min_price, reason=f'Cash close >= ₹{c.min_price:g}'),
                          trend=dict(passed=price > f > s, reason=f'Close > EMA-{c.stock_fast_ema} > EMA-{c.stock_slow_ema}'),
                          high_distance=dict(passed=len(high_window)==c.high_lookback and high_window.notna().all() and distance <= c.max_high_distance_pct,
                                             reason=f'Within {c.max_high_distance_pct:g}% of trailing {c.high_lookback}-session closing high'))
            if all(v['passed'] for v in checks.values()): ranking.append(row)
        evaluations.append(row)
    ranking.sort(key=lambda r: (-r['return_12m_pct'], r['symbol']))
    for rank, row in enumerate(ranking, 1):
        row.update(rank=rank, status='Watching' if rank <= c.max_positions else 'Outside top five')
        if rank <= c.max_positions:
            row['source_closes'] = [[d,float(v)] for d,v in frame[row['symbol']].iloc[i-c.return_sessions:i+1].items()]
    # An incomplete F&O ranking must not replace held stocks using a partial universe.
    ranking_available = bool(universe) and all(s in frame and pd.notna(frame[s].iloc[i]) for s in universe)
    return dict(review_date=weekly, execution_date=next_session(datetime.fromisoformat(weekly).date(), holidays).isoformat(),
                ranking=ranking, evaluations=evaluations, market_gate=gate, ranking_available=ranking_available)


def trade_cost(p, price):
    return costs(p['entry_price'], price, p['quantity'], 1, position_settings(p['parameters']))


def mark(p, q, now):
    price = book(q, now, position_settings(p['parameters']), p['quantity'], 1, False)
    p['price_stale'] = price is None
    if price is not None:
        p.update(ltp=q.get('ltp', price), last_price=q.get('ltp', price), executable_price=price,
                 daily_change_pct=q.get('daily_change_pct'), gross_pnl=(price-p['entry_price'])*p['quantity'],
                 cost=trade_cost(p, price), trade_return_pct=(price/p['entry_price']-1)*100)
        p['net_pnl'] = p['gross_pnl']-p['cost']; p['pnl_inr'] = p['net_pnl']
    return price


def close(state, p, price, now, reason):
    p.update(status='closed', exit_at=now.isoformat(), exit_price=price, exit_reason=reason, pending_exit_reason=None)
    p.update(gross_pnl=(price-p['entry_price'])*p['quantity'], cost=trade_cost(p, price))
    p['net_pnl'] = p['gross_pnl']-p['cost']; p['pnl_inr'] = p['net_pnl']
    state['open_positions'].remove(p); state['closed_trades'].append(p)
    state['events'].append(dict(id=ident(p['trade_id'], 'closed'), type='closed', trade_id=p['trade_id'], time=now.isoformat()))


def open_position(state, setup, contract, q, now, **extra):
    c = position_settings(setup['parameters']); quantity = contract['lot_size']
    fill = book(q, now, c, quantity, 1, True)
    if fill is None: return None
    p = dict(trade_id=ident(setup['setup_id'], contract['instrument_key']), setup_id=setup['setup_id'], symbol=setup['symbol'],
             side='LONG', direction=1, status='open', entry_at=now.isoformat(), entry_price=fill,
             quantity=quantity, lots=1, lot_size=quantity, contract=contract, futures_contract=contract['contract'],
             futures_instrument_key=contract['instrument_key'], futures_expiry=contract['expiry'],
             parameters=setup['parameters'], settings_version=setup['settings_version'], version=VERSION,
             signal_at_entry=copy.deepcopy(setup),market_benchmark='Nifty 500' if c.market_nifty500 else 'Nifty 750', signal_basis='cash_daily', timeframe='daily', execution_basis='futures', **extra)
    mark(p, q, now); state['open_positions'].append(p)
    state['events'].append(dict(id=ident(p['trade_id'], 'opened'), type='opened', trade_id=p['trade_id'], time=now.isoformat()))
    return p


def advance(state, inputs, review, now, c=Settings(), *, holidays=(), trading_day=True):
    validate(c); state = copy.deepcopy(state or {})
    for k, v in [('setups', {}), ('open_positions', []), ('closed_trades', []), ('events', []), ('evaluations', {})]: state.setdefault(k, v)
    clock = now.hour*60+now.minute
    if not trading_day or now.weekday() >= 5 or not 540 <= clock < 930: return state
    gate = review.get('market_gate') or {}; state['market_gate'] = gate
    selected = review.get('ranking', [])[:c.max_positions]; target = {r['symbol'] for r in selected}
    valid_review = review.get('ranking_available', False)
    # Consume exits before admissions. Missing executable quotes retain pending exits.
    if clock >= 555:
        for p in list(state['open_positions']):
            snap = inputs.get(p['symbol'], {}); frozen = position_settings(p['parameters'])
            q = snap.get('quotes', {}).get(p['futures_instrument_key'], {}); price = mark(p, q, now)
            reason = p.get('pending_exit_reason')
            position_gate = review.get('position_gates', {}).get(p['settings_version'], gate)
            if c.kill_switch: reason = 'admin_kill_switch'
            elif position_gate.get('exit_passed'): reason = 'market_regime_exit'
            elif valid_review and review['execution_date'] <= now.date().isoformat() and p['symbol'] not in target: reason = 'outside_weekly_top5'
            if reason:
                if price is None: p['pending_exit_reason'] = reason
                else: close(state, p, price, now, reason)
                continue
            expiry = datetime.fromisoformat(p['futures_expiry']).date(); roll_day = previous_session(expiry, holidays)
            if now.date() > expiry: p['pending_exit_reason'] = 'expired_contract_quote_required'; continue
            if now.date() < roll_day or (now.date() == roll_day and clock < frozen.rollover_minute): continue
            successor = next((r for r in snap.get('contracts', []) if r['expiry'] > p['futures_expiry']), None)
            nq = snap.get('quotes', {}).get(successor['instrument_key'], {}) if successor else {}
            new = book(nq, now, frozen, successor['lot_size'], 1, True) if successor else None
            if price is None or new is None:
                p['rollover_status'] = 'Pending · fresh old/new contract prices and one-lot depth required'; continue
            if any(x.get('price_stale') for x in state['open_positions'] if x is not p):
                p['rollover_status'] = 'Pending · other portfolio marks unavailable for margin check'; continue
            others = sum(x.get('executable_price', x['entry_price'])*x['quantity']*position_settings(x['parameters']).estimated_margin_pct/100 for x in state['open_positions'] if x is not p)
            equity = c.initial_capital+sum(x.get('net_pnl', 0) for x in state['closed_trades']+state['open_positions'])
            if others+new*successor['lot_size']*frozen.estimated_margin_pct/100 > equity*c.margin_budget_pct/100:
                close(state, p, price, now, 'rollover_margin_block'); continue
            setup = copy.deepcopy(p['signal_at_entry']); setup.update(setup_id=ident(p['setup_id'], 'roll', successor['instrument_key']), status='Entered', reason='One-lot rollover of continuing weekly momentum')
            close(state, p, price, now, 'rollover'); state['setups'][setup['setup_id']] = setup
            open_position(state, setup, successor, nq, now, rolled_from=p['trade_id'], root_trade_id=p.get('root_trade_id', p['trade_id']))
    parameters = asdict(c); settings_version = ident(VERSION, json.dumps(parameters, sort_keys=True))
    for row in review.get('evaluations', []): state['evaluations'][row['symbol']] = row
    for row in selected:
        key = ident(SCANNER, review['review_date'], row['symbol'])  # Settings edits cannot reopen a consumed weekly identity.
        setup = state['setups'].setdefault(key, {**copy.deepcopy(row), 'setup_id':key, 'parameters':parameters,
            'settings_version':settings_version, 'version':VERSION, 'execution_date':review['execution_date'],
            'source_review':copy.deepcopy(review.get('source', {})), 'reason':'Waiting for next-session weekly entry window'})
        if setup['status'] != 'Watching': continue
        if position_settings(setup['parameters']).market_nifty500 != c.market_nifty500:
            setup.update(parameters=parameters,settings_version=settings_version,version=VERSION)
        def block(reason, status='Rejected'): setup.update(status=status, reason=reason)
        if setup['execution_date'] < now.date().isoformat() or clock >= c.entry_end_minute: block('Weekly entry window missed; no delayed admission', 'Expired'); continue
        if setup['execution_date'] != now.date().isoformat() or clock < c.entry_start_minute: continue
        if not c.enabled or c.kill_switch: block('New paper entries disabled'); continue
        if not valid_review: setup['reason'] = 'Incomplete F&O ranking; waiting for fresh completed closes'; continue
        if not gate.get('available'): setup['reason'] = 'Market breadth/index history unavailable or stale'; continue
        if not gate.get('entry_passed') or gate.get('exit_passed'): block('Market entry gate not passed'); continue
        setup['entry_market_gate'] = copy.deepcopy(gate)
        setup['checks']['market_gate'] = {'passed':True, 'reason':f"{gate.get('benchmark','Nifty 500' if c.market_nifty500 else 'Nifty 750')} {gate.get('price')} above EMA{c.market_ema} {gate.get('ema')}; breadth {gate.get('breadth_pct')}% >= {c.entry_breadth_pct}%"}
        if any(p['symbol'] == setup['symbol'] for p in state['open_positions']): block('Existing symbol retained; no duplicate entry', 'Retained'); continue
        if len(state['open_positions']) >= c.max_positions: block('Five-position capacity full; signal consumed, never queued'); continue
        if any(p.get('price_stale') or p.get('pending_exit_reason') for p in state['open_positions']): setup['reason'] = 'Existing positions have unavailable marks or pending exits'; continue
        snap = inputs.get(setup['symbol'], {}); contract = next((r for r in snap.get('contracts', []) if now.date() < previous_session(datetime.fromisoformat(r['expiry']).date(), holidays) or (now.date() == previous_session(datetime.fromisoformat(r['expiry']).date(), holidays) and clock < c.rollover_minute)), None)
        if not contract: setup['reason'] = 'Tradable monthly futures contract unavailable'; continue
        if type(contract.get('lot_size')) is not int or contract['lot_size'] <= 0: setup['reason'] = 'Verified current futures lot size required'; continue
        frozen = position_settings(setup['parameters']); q = snap.get('quotes', {}).get(contract['instrument_key'], {})
        fill = book(q, now, frozen, contract['lot_size'], 1, True)
        if fill is None: setup['reason'] = 'Fresh futures ask/bid, <=0.2% spread and whole-lot depth required'; continue
        equity = c.initial_capital+sum(p.get('net_pnl', 0) for p in state['closed_trades']+state['open_positions'])
        used = sum(p.get('executable_price', p['entry_price'])*p['quantity']*position_settings(p['parameters']).estimated_margin_pct/100 for p in state['open_positions'])
        reserve = costs(fill, fill, contract['lot_size'], 1, frozen)
        if used+fill*contract['lot_size']*frozen.estimated_margin_pct/100 > (equity-reserve)*c.margin_budget_pct/100: block('One lot exceeds estimated margin budget'); continue
        if open_position(state, setup, contract, q, now, capital_at_entry=equity): block('Observed futures ask filled; one lot, no profit-based scaling', 'Entered')
    state['updated_at'] = now.isoformat()
    if review.get('review_date'): state.update(review_date=review['review_date'], execution_date=review['execution_date'])
    state['equity'] = c.initial_capital+sum(p.get('net_pnl', 0) for p in state['closed_trades']+state['open_positions'])
    return state
