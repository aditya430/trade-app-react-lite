"""Analytical cash-price setups. Never submits orders or changes a paper ledger."""
from datetime import datetime, timedelta
from math import isfinite

from .market_data_store import IST, epoch, minute_row

VERSION = 'rs-today-shortlist-v1'
RULES = {'long_rs_min': 85, 'short_rs_max': 15, 'timeframe_minutes': 15,
         'opening_range_minutes': 15, 'confirmation_valid_minutes': 15,
         'max_quote_age_seconds': 90, 'minimum_group_members': 3,
         'minimum_group_coverage_pct': 70, 'maximum_candle_candidates': 160}


def finite(value):
    if isinstance(value, bool): return None
    try:
        value = float(value)
        return value if isfinite(value) else None
    except (ValueError, TypeError): return None


def source_end(now):
    start = now.replace(hour=9, minute=15, second=0, microsecond=0)
    minutes = max(0, min(375, int((now-start).total_seconds()//60)))
    return start, start+timedelta(minutes=minutes//15*15)


def session_studies(rows, now):
    """Full observed minutes only, with session VWAP at each completed 15m end."""
    first, end = source_end(now)
    valid = {}
    for raw in rows or []:
        value = minute_row(raw)
        if value and first.timestamp() <= value[0] < end.timestamp(): valid[value[0]] = value[1]
    expected = int((end-first).total_seconds()//60)
    if expected < 15:
        return {'bars': [], 'reason': 'Wait for the 09:15–09:30 opening range to complete', 'received': len(valid), 'required': 15}
    missing = [first+timedelta(minutes=i) for i in range(expected) if int(first.timestamp())+i*60 not in valid]
    if missing:
        return {'bars': [], 'reason': f'Stored session candles incomplete: {len(valid)}/{expected} minutes; first gap {missing[0]:%H:%M} IST. VWAP / breakout unavailable', 'received': len(valid), 'required': expected}
    minutes = [valid[int(first.timestamp())+i*60] for i in range(expected)]
    # Strategies run on 5-minute bars: roll today's live feed minutes into
    # complete 5-minute bars, then build 15-minute bars and VWAP from those.
    parts = []
    for i in range(0, expected - expected % 5, 5):
        group = minutes[i:i+5]
        parts.append([group[0][0], group[0][1], max(b[2] for b in group), min(b[3] for b in group),
                      group[-1][4], sum(b[5] for b in group)])
    volume = value = 0.; bars = []
    for i, candle in enumerate(parts):
        volume += candle[5]
        value += (candle[2]+candle[3]+candle[4])/3*candle[5]
        if (i+1)%3: continue
        bucket = parts[i-2:i+1]; start = first+timedelta(minutes=5*(i-2))
        bars.append({'time': start.isoformat(), 'end_time': (start+timedelta(minutes=15)).isoformat(),
                     'open': bucket[0][1], 'high': max(b[2] for b in bucket),
                     'low': min(b[3] for b in bucket), 'close': bucket[-1][4],
                     'vwap': value/volume if volume else None})
    return {'bars': bars, 'received': len(valid), 'required': expected,
            'reason': None if volume else 'Positive recorded session volume is required for VWAP'}


def candidate(stock, side, rating, rating_as_of, previous_session, groups, now, phase, benchmark):
    """Expose every prerequisite; missing data never counts as a passed gate."""
    sign = 1 if side == 'LONG' else -1
    checks = {}
    def check(key, label, passed, reason):
        checks[key] = {'label': label, 'passed': passed, 'reason': reason}
    observed = epoch(stock.get('quote_at')); price = finite(stock.get('last_price'))
    current = bool(observed is not None and 0 <= now.timestamp()-observed <= RULES['max_quote_age_seconds']
                   and datetime.fromtimestamp(observed, IST).date() == now.date()
                   and stock.get('status') == 'available' and price is not None and price > 0)
    check('session', 'Live exchange session', phase == 'live', 'Only the current regular session is actionable')
    check('quote', 'Current stock quote', current, stock.get('reason') or 'Current same-session cash quote required (maximum age 90 seconds)')
    benchmark_at = epoch(benchmark.get('quote_at'))
    check('benchmark', 'Current benchmark quote', benchmark_at is not None and
          0 <= now.timestamp()-benchmark_at <= RULES['max_quote_age_seconds'] and benchmark.get('status') == 'available',
          'Current same-session benchmark quote and previous close required')
    rs = finite(rating)
    check('rating', 'Completed-session RS', rs is not None and rating_as_of == previous_session
          and (rs >= RULES['long_rs_min'] if sign == 1 else rs <= RULES['short_rs_max']),
          f"Need {previous_session} RS ≥85 for Long or ≤15 for Short; received {rating_as_of or 'no rating session'}")
    change, excess = finite(stock.get('today_return_pct')), finite(stock.get('excess_pp'))
    check('stock_direction', 'Stock Today direction', change is not None and change*sign > 0,
          f'Stock must be {"rising" if sign == 1 else "falling"} today')
    check('relative_direction', 'Stock vs benchmark', excess is not None and excess*sign > 0,
          f'Stock must be {"outperforming" if sign == 1 else "underperforming"} the current benchmark')
    found = {}
    source_times = [observed] if observed is not None else []
    if benchmark_at is not None: source_times.append(benchmark_at)
    for dimension in ('sector', 'industry'):
        group = groups.get(dimension, {}).get(stock.get(dimension)) or {}
        found[dimension] = group
        group_time = epoch(group.get('oldest_quote_at'))
        if group_time is not None: source_times.append(group_time)
        ret, relative = finite(group.get('today_return_pct')), finite(group.get('excess_pp'))
        passed = bool(group_time is not None and 0 <= now.timestamp()-group_time <= RULES['max_quote_age_seconds']
                      and group.get('count', 0) >= RULES['minimum_group_members']
                      and group.get('coverage_pct', 0) >= RULES['minimum_group_coverage_pct']
                      and ret is not None and relative is not None and ret*sign > 0 and relative*sign > 0)
        check(dimension, f'{dimension.title()} Today strength', passed,
              f'{dimension.title()} needs ≥3 current members, ≥70% coverage, and matching absolute / benchmark direction')
    return {'id': f"{now.date()}:{stock['symbol']}:{side}", 'symbol': stock['symbol'], 'side': side,
            'sector': stock.get('sector'), 'industry': stock.get('industry'), 'rating': rating,
            'rating_as_of': rating_as_of, 'last_price': price, 'quote_at': stock.get('quote_at'),
            'source_valid_until': datetime.fromtimestamp(min(source_times)+RULES['max_quote_age_seconds'], IST).isoformat() if source_times else None,
            'today_return_pct': change, 'excess_pp': excess,
            **{f'{d}_{k}': found[d].get(k) for d in found for k in ('today_return_pct', 'excess_pp', 'coverage_pct')},
            'checks': checks, 'entry': None, 'stop': None, 'vwap': None, 'breakout_level': None,
            'signal_time': None, 'valid_until': None, 'risk_pct': None, 'state': 'Blocked'}


def finish(row):
    failures = [f"{c['label']}: {c['reason']}" for c in row['checks'].values() if c['passed'] is not True]
    row['reasons'] = failures
    row['eligibility_reason'] = 'All checks passed; indicative cash entry at the current observed price' if not failures else ' · '.join(failures)
    return row


def confirm(row, rows, now, *, pending=False):
    sign = 1 if row['side'] == 'LONG' else -1
    if any(c['passed'] is not True for c in row['checks'].values()): return finish(row)
    if rows is None:
        row['checks']['source_budget'] = {'label': 'Shortlist coverage', 'passed': False,
            'reason': 'Outside the strongest 160 matching live-excess candidates in this universe; select a smaller universe to inspect it'}
        return finish(row)
    study = session_studies(rows, now)
    row['coverage'] = {k: study[k] for k in ('received', 'required')}
    row['checks']['candles'] = {'label': 'Completed session candles', 'passed': not study['reason'],
                               'reason': ('Reading stored session candles in the background' if pending else study['reason'])}
    if study['reason']: return finish(row)
    opening, bars = study['bars'][0], study['bars'][1:]
    row['breakout_level'] = opening['high'] if sign == 1 else opening['low']
    row['vwap'] = study['bars'][-1]['vwap']
    signal = next((b for b in bars if b['vwap'] is not None and
                   sign*(b['close']-row['breakout_level']) > 0 and sign*(b['close']-b['vwap']) > 0), None)
    row['checks']['confirmation'] = {'label': '15-minute close + VWAP', 'passed': bool(signal),
        'reason': 'Awaiting a completed 15-minute close beyond the 09:15–09:30 range and on the correct side of session VWAP'}
    if not signal:
        row['state'] = 'Watching'; return finish(row)
    row['confirmation_candle'] = signal
    row['stop'] = signal['low'] if sign == 1 else signal['high']
    at = datetime.fromisoformat(signal['end_time'])
    until = at+timedelta(minutes=RULES['confirmation_valid_minutes'])
    row.update(signal_time=at.isoformat(), valid_until=until.isoformat())
    valid = at <= now < until
    row['checks']['window'] = {'label': 'Fresh confirmation', 'passed': valid,
        'reason': f'First confirmation {"valid until" if valid else "expired at"} {until:%H:%M} IST; no late entry or automatic rearm'}
    price = row['last_price']
    aligned = all(sign*(price-level) > 0 for level in (row['breakout_level'], row['vwap'], row['stop']))
    row['checks']['price_alignment'] = {'label': 'Current price alignment', 'passed': aligned,
        'reason': 'Current price must retain opening-range / VWAP alignment and remain beyond the stop'}
    if valid and aligned:
        row.update(state='Eligible', entry=price, risk_pct=abs(price-row['stop'])/price*100)
    else: row['state'] = 'Expired' if not valid else 'Invalidated'
    return finish(row)


def build_shortlist(today, ratings, candles, *, now, rating_warning=None, history_pending=False):
    groups = {d: {g['name']: g for g in today.get('groups', {}).get(d, [])} for d in ('sector', 'industry')}
    as_of = ratings.get('as_of'); values = ratings.get('ratings') or {}; rows = []; excluded = 0
    for stock in today.get('stocks', []):
        rating = finite(values.get(stock['symbol']))
        if rating is not None and (not 1 <= rating <= 99 or rating != int(rating)): rating = None
        side = 'LONG' if rating is not None and rating >= RULES['long_rs_min'] else 'SHORT' if rating is not None and rating <= RULES['short_rs_max'] else None
        if side is None:
            if rating is not None: excluded += 1; continue
            # Unavailable is visible and never assigned a fabricated direction.
            rows.append({'id': f"{now.date()}:{stock['symbol']}:unavailable", **stock, 'side': 'Unavailable',
                         'rating': None, 'rating_as_of': as_of, 'state': 'Blocked', 'entry': None, 'stop': None,
                         'checks': {'rating': {'label': 'Completed-session RS', 'passed': None,
                            'reason': rating_warning or 'Latest completed-session RS rating unavailable'}},
                         'reasons': [rating_warning or 'Latest completed-session RS rating unavailable'],
                         'eligibility_reason': rating_warning or 'Latest completed-session RS rating unavailable'})
            continue
        row = candidate(stock, side, rating, as_of, today['previous_session'], groups, now, today['phase'], today['benchmark'])
        rows.append(confirm(row, candles.get(stock.get('instrument_key'), []), now, pending=history_pending))
    order = {'Eligible': 0, 'Watching': 1, 'Invalidated': 2, 'Expired': 3, 'Blocked': 4}
    rows.sort(key=lambda r: (order[r['state']], -abs(r.get('excess_pp') or 0), r['symbol']))
    return {'model_version': VERSION, 'mode': 'analysis_only', 'generated_at': now.isoformat(),
            'session_date': today['session_date'], 'previous_session': today['previous_session'],
            'phase': today['phase'], 'benchmark': today['benchmark'], 'universe': today.get('universe'),
            'rating_as_of': as_of, 'warning': ' · '.join(filter(None, [rating_warning, today.get('warning'), candles.get('_warning')])) or None, 'history_pending': history_pending,
            'rules': RULES, 'rows': rows, 'excluded_middle_ratings': excluded,
            'counts': {s: sum(r['state'] == s for r in rows) for s in order},
            'long_eligible': sum(r['state'] == 'Eligible' and r['side'] == 'LONG' for r in rows),
            'short_eligible': sum(r['state'] == 'Eligible' and r['side'] == 'SHORT' for r in rows),
            'note': 'Indicative cash levels only. No orders, option premium fills or paper trades. First qualifying 15-minute confirmation per side/session; validity is one further candle. Stops are confirmation-candle extremes, not guaranteed exit prices.'}
