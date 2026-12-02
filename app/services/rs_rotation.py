"""Completed-close sector/industry rotation, advisory only; no trade side effects.

Custom transparent RS/momentum calculation, not the proprietary JdK RRG model.
Current universe/classifications are used, not point-in-time index membership.
"""
from hashlib import sha256
from math import ceil, isfinite
from statistics import mean
from app.services.rs_groups import group_members

MODEL_VERSION = 'rotation-v1'
PARAMETERS = {'windows': [5, 20, 60], 'momentum_sessions': 5, 'breakout_sessions': 20,
              'minimum_stocks': 3, 'minimum_coverage_pct': 70,
              'breakout_breadth50_pct': 50, 'breakout_participation_pct': 30}


def _closes(rows, end):
    from app.relative_strength_api import closes
    return {d: value for d, value in closes(rows).items() if d <= end}


def _ema(values, period):
    """Missing sessions reset warmup, rather than carrying a stale EMA forward."""
    out, value, count = [], None, 0
    alpha = 2/(period+1)
    for price in values:
        if price is None:
            value, count = None, 0
            out.append(None)
            continue
        value = price if value is None else alpha*price+(1-alpha)*value
        count += 1
        out.append(value if count >= period else None)
    return out


def _phase(rs, momentum):
    if abs(rs-1) < 1e-10 or abs(momentum) < 1e-10:
        return 'neutral'
    return ('leading' if momentum > 0 else 'weakening') if rs > 1 else ('improving' if momentum > 0 else 'lagging')


def build_rotation(histories, benchmarks, end, *, benchmark='nifty500', classify=None, trail_sessions=10):
    """Every historical observation uses only prices available on that date."""
    from app.services.rs_classification import classify_stock
    classify = classify or classify_stock
    if benchmark not in ('nifty50', 'nifty500'):
        raise ValueError('Rotation benchmark must be Nifty 50 or Nifty 500.')
    indices = {k: _closes(rows, end) for k, rows in benchmarks.items()}
    dates = sorted(set(indices.get('nifty50', {})) & set(indices.get('nifty500', {})))
    if len(dates) < 67:
        raise ValueError('Rotation needs at least 67 matching completed benchmark sessions and 61 stock closes. Refresh daily history first.')
    # Keep sufficient warmup for the historical trail and rank comparison. Do
    # not truncate before computing stock EMA histories.
    values = {s: _closes(rows, end) for s, rows in histories.items()}
    prices = {s: [rows.get(d) for d in dates] for s, rows in values.items()}
    emas = {s: {p: _ema(series, p) for p in (20, 50)} for s, series in prices.items()}
    groups = group_members(histories, classify)
    daily_growth = {}

    def observation(dimension, group, at):
        base = {'name': group['name'], 'sector': group['sector'], 'kind': dimension, 'date': dates[at],
                'total_stocks': len(group['symbols']), 'state': 'unavailable', 'early_watch': False, 'breakout_confirmed': False}
        members = [s for s in group['symbols'] if at >= 60 and all(v is not None for v in prices[s][at-60:at+1])]
        coverage = len(members)/len(group['symbols'])*100
        base.update(count=len(members), coverage_pct=coverage, members=members,
                    cohort=sha256('|'.join(members).encode()).hexdigest()[:16])
        if len(members) < PARAMETERS['minimum_stocks'] or coverage < PARAMETERS['minimum_coverage_pct']:
            return {**base, 'reason': f"Needs at least 3 stocks and 70% complete coverage; {len(members)}/{len(group['symbols'])} available."}
        start = at-60
        cohort = daily_growth.setdefault((dimension, group['name'], tuple(members)), {})
        # Equal-weight daily rebalanced price basket; each day's available
        # cohort is held fixed across all lookbacks used in this observation.
        basket = [100.0]
        for t in range(start+1, at+1):
            if t not in cohort:
                cohort[t] = mean(prices[s][t]/prices[s][t-1] for s in members)
            level = basket[-1]*cohort[t]
            if not isfinite(level) or level <= 0:
                return {**base, 'reason': 'Invalid basket price growth; check source prices.'}
            basket.append(level)
        def rs(window, key, offset=0):
            i = 60-offset
            return (basket[i]/basket[i-window])/(indices[key][dates[at-offset]]/indices[key][dates[at-offset-window]])
        ratios = {key: {str(w): rs(w, key) for w in PARAMETERS['windows']} for key in indices}
        rs20 = ratios[benchmark]['20']
        momentum = (rs20/rs(20, benchmark, 5)-1)*100
        def breadth(period, offset=0):
            t = at-offset
            good = [s for s in members if emas[s][period][t] is not None]
            return sum(prices[s][t] > emas[s][period][t] for s in good)/len(good)*100 if good else None
        breadth50, prior_breadth = breadth(50), breadth(50, 5)
        stock_rows = []
        for s in members:
            p = prices[s]
            stock_rows.append({'symbol': s, 'return_5d_pct': (p[at]/p[at-5]-1)*100,
                               'rs_20d': (p[at]/p[at-20])/(indices[benchmark][dates[at]]/indices[benchmark][dates[at-20]]),
                               'above_ema50': p[at] > emas[s][50][at],
                               'breakout': p[at] > max(p[at-20:at])})
        breakouts = sum(s['breakout'] for s in stock_rows)
        required = max(2, ceil(len(members)*PARAMETERS['breakout_participation_pct']/100))
        prior_high = max(basket[-21:-1])
        state = _phase(rs20, momentum)
        early_checks = [
            {'label': '20-session RS below 1, with positive 5-session RS momentum', 'passed': state == 'improving'},
            {'label': '5-session RS above 1', 'passed': ratios[benchmark]['5'] > 1},
            {'label': 'EMA-50 participation higher than five sessions ago', 'passed': breadth50 is not None and prior_breadth is not None and breadth50 > prior_breadth},
        ]
        breakout_checks = [
            {'label': 'Group basket close above prior 20-session closing high', 'passed': basket[-1] > prior_high},
            {'label': '5- and 20-session RS above 1', 'passed': ratios[benchmark]['5'] > 1 and rs20 > 1},
            {'label': 'Positive absolute 5-session basket return', 'passed': basket[-1] > basket[-6]},
            {'label': 'At least 50% of members above EMA-50', 'passed': breadth50 is not None and breadth50 >= 50},
            {'label': f'At least {required} stocks above their prior 20-session closing highs', 'passed': breakouts >= required},
        ]
        tail = []
        for offset in reversed(range(6)):
            ratio = rs(20, benchmark, offset)
            mom = (ratio/rs(20, benchmark, offset+5)-1)*100
            tail.append({'date': dates[at-offset], 'rs_20d': ratio, 'momentum_pct': mom})
        return {**base, 'state': state, 'reason': None, 'rs': ratios, 'rs_5d': ratios[benchmark]['5'],
                'rs_20d': rs20, 'rs_60d': ratios[benchmark]['60'], 'momentum_pct': momentum,
                'return_1d_pct': (basket[-1]/basket[-2]-1)*100,
                'return_5d_pct': (basket[-1]/basket[-6]-1)*100,
                'return_20d_pct': (basket[-1]/basket[-21]-1)*100,
                'breadth20_pct': breadth(20), 'breadth50_pct': breadth50,
                'breadth50_change_pp': breadth50-prior_breadth if breadth50 is not None and prior_breadth is not None else None,
                'breakout_count': breakouts, 'breakout_required': required,
                'breakout_distance_pct': (basket[-1]/prior_high-1)*100,
                'early_watch': all(c['passed'] for c in early_checks),
                'breakout_confirmed': all(c['passed'] for c in breakout_checks),
                'early_checks': early_checks, 'breakout_checks': breakout_checks,
                'stocks': sorted(stock_rows, key=lambda r: (-r['rs_20d'], r['symbol'])), 'tail': tail}

    # At most 30 historical observations, independently evaluated without
    # using today's membership eligibility to fabricate earlier signals.
    by_date = {}
    first = max(60, len(dates)-min(max(trail_sessions, 6), 30)-1)
    for at in range(first, len(dates)):
        day = {}
        for dimension, group_map in groups.items():
            rows = [observation(dimension, g, at) for g in group_map.values()]
            ranked = sorted((r for r in rows if r['state'] != 'unavailable'), key=lambda r: (-r['rs_20d'], r['name']))
            for rank, row in enumerate(ranked, 1):
                row['rank'] = rank
            day[dimension] = rows
        by_date[dates[at]] = day
    latest, prior = dates[-1], dates[-2]
    current, previous = by_date[latest], by_date[prior]
    for dimension, rows in current.items():
        before = {r['name']: r for r in previous[dimension]}
        five = {r['name']: r for r in by_date.get(dates[-6], {}).get(dimension, [])}
        for row in rows:
            prev, old = before.get(row['name']), five.get(row['name'])
            comparable = prev and prev['state'] != 'unavailable' and row['state'] != 'unavailable' and prev['cohort'] == row['cohort']
            row.update(previous_state=prev['state'] if comparable else None,
                       previous_rs_20d=prev.get('rs_20d') if comparable else None,
                       newly_improving=bool(comparable and row['early_watch'] and not prev['early_watch']),
                       newly_confirmed=bool(comparable and row['breakout_confirmed'] and not prev['breakout_confirmed']),
                       rank_change_5d=old['rank']-row['rank'] if old and old['cohort'] == row['cohort'] and old.get('rank') and row.get('rank') else None,
                       history=[{'date': d, 'cohort': r['cohort'], 'state': r['state'], 'rs_20d': r.get('rs_20d'), 'momentum_pct': r.get('momentum_pct'),
                                 'early_watch': r['early_watch'], 'breakout_confirmed': r['breakout_confirmed']}
                                for d, snap in by_date.items() for r in snap[dimension] if r['name'] == row['name']])
        rows.sort(key=lambda r: (r.get('rank', 10000), r['name']))
    from app.services.rs_group_strength import build_group_strength
    strength = build_group_strength(histories, dates, latest, classify=classify)
    for dimension, rows in current.items():
        ratings = {r['name']: r for r in strength['groups'][dimension]}
        for row in rows:
            row['strength'] = ratings.get(row['name'])
    return {'as_of': latest, 'previous_date': prior, 'comparison_start': dates[-21], 'benchmark': benchmark,
            'strength_method': strength['method'],
            'benchmark_label': 'Nifty 500' if benchmark == 'nifty500' else 'Nifty 50',
            'model_version': MODEL_VERSION, 'parameters': PARAMETERS, 'groups': current,
            'note': 'Custom daily-close rotation model; not JdK RRG. Equal-weight daily-rebalanced price baskets use current universe/classifications. No volume, dividends or trading orders. Breakout refers to a group closing-price basket, not an official index intraday high.'}


def rotation_events(snapshot):
    """Only the two requested fresh transitions, scoped to the model/universe."""
    events = []
    for dimension, rows in snapshot['groups'].items():
        for row in rows:
            for flag, event, label in (('newly_improving', 'rotation_improving', 'improving'), ('newly_confirmed', 'rotation_breakout', 'breakout_confirmed')):
                if not row.get(flag):
                    continue
                events.append({'id': f"{snapshot['as_of']}:{MODEL_VERSION}:{snapshot['universe']}:{snapshot['benchmark']}:{dimension}:{row['name']}:{event}",
                               'kind': dimension, 'name': row['name'], 'sector': row['sector'],
                               'event_type': event, 'status': label, 'previous_status': row['previous_state'],
                               'rs_ratio': row['rs_20d'], 'previous_rs_ratio': row['previous_rs_20d'],
                               'end_date': snapshot['as_of'], 'previous_date': snapshot['previous_date'],
                               'benchmark': snapshot['benchmark_label'], 'window_label': '20-session RS · 5-session momentum',
                               'universe_label': snapshot['universe_label'], 'universe': snapshot['universe'],
                               'model_version': MODEL_VERSION, 'classification_version': snapshot.get('classification_version'),
                               'data_version': snapshot.get('data_version'),
                               'parameters': PARAMETERS, 'breadth50_pct': row['breadth50_pct'],
                               'momentum_pct': row['momentum_pct'], 'breakout_count': row['breakout_count'],
                               'members': row['members'], 'checks': row['early_checks'] if flag == 'newly_improving' else row['breakout_checks']})
    return events
