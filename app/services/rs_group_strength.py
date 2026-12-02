"""As-of group percentiles. Never substitute missing history or forward-fill prices."""
from bisect import bisect_right
from hashlib import sha256
from math import isfinite
from statistics import fmean

from app.services.rs_groups import group_members
from app.services.rs_strength import rating_for, WINDOWS, WEIGHTS

VERSION = 'group-strength-v1'
MIN_STOCKS = 3
MIN_COVERAGE = 70


def build_group_strength(histories, sessions, end, *, classify=None):
    from app.relative_strength_api import closes
    from app.services.rs_classification import classify_stock
    dates = sorted({day for day in sessions if day <= end})
    if not dates:
        raise ValueError('No completed sessions available for group ratings.')
    values = {symbol: closes(rows) for symbol, rows in histories.items()}
    prices = {symbol: [rows.get(d) for d in dates] for symbol, rows in values.items()}
    groups = group_members(histories, classify or classify_stock)
    daily_growth = {}
    snapshots = {}
    for offset in (0, 1, 5):
        at = len(dates)-1-offset
        if at < 0:
            continue
        snapshot = {}
        for dimension, baskets in groups.items():
            rows = []
            for name, group in baskets.items():
                members = [s for s in group['symbols'] if at >= 252 and
                           all(v is not None for v in prices[s][at-252:at+1])]
                coverage = 100*len(members)/len(group['symbols'])
                row = {'name': name, 'kind': dimension, 'sector': group['sector'],
                       'rating': None, 'rank': None, 'weighted_score_pct': None,
                       'count': len(members), 'total_stocks': len(group['symbols']),
                       'coverage_pct': coverage, 'members': members,
                       'cohort': sha256('|'.join(members).encode()).hexdigest()[:16], 'returns': {}}
                row['reason'] = None
                if at < 252:
                    row['reason'] = 'Needs 253 completed sessions for full 3/6/9/12-month group history.'
                elif len(members) < MIN_STOCKS or coverage < MIN_COVERAGE:
                    row['reason'] = f'Needs at least {MIN_STOCKS} stocks and {MIN_COVERAGE}% complete 253-session coverage; {len(members)}/{len(group["symbols"])} available.'
                else:
                    # Hold this observation's eligible members constant across
                    # all horizons; daily equal weights avoid high-price bias.
                    basket = [100.0]
                    cohort = daily_growth.setdefault((dimension, name, tuple(members)), {})
                    for t in range(at-251, at+1):
                        if t not in cohort:
                            cohort[t] = fmean(prices[s][t]/prices[s][t-1] for s in members)
                        basket.append(basket[-1]*cohort[t])
                    if all(isfinite(v) and v > 0 for v in basket):
                        row['returns'] = {str(w): (basket[-1]/basket[-1-w]-1)*100 for w in WINDOWS}
                        row['weighted_score_pct'] = sum(row['returns'][str(w)]*weight for w, weight in zip(WINDOWS, WEIGHTS))
                    else:
                        row['reason'] = 'Invalid basket growth; check source prices.'
                rows.append(row)
            distribution = sorted(r['weighted_score_pct'] for r in rows if r['weighted_score_pct'] is not None)
            for row in rows:
                score = row['weighted_score_pct']
                row['eligible_groups'] = len(distribution)
                row['rating'] = rating_for(score, distribution)
                if score is not None:
                    row['rank'] = 1+len(distribution)-bisect_right(distribution, score)
                    if len(distribution) < 2:
                        row['reason'] = 'Fewer than two eligible groups; a 1–99 percentile is unavailable.'
            snapshot[dimension] = rows
        snapshots[offset] = snapshot
    current = snapshots[0]
    for dimension, rows in current.items():
        # A percentile change is comparable only with the same eligible group
        # distribution AND constituent cohort for every group in that distribution.
        def signature(observations):
            return {(r['name'], r['cohort']) for r in observations if r['weighted_score_pct'] is not None}
        for row in rows:
            for offset, suffix in ((1, '1d'), (5, '1w')):
                prior = snapshots.get(offset, {}).get(dimension, [])
                old = next((r for r in prior if r['name'] == row['name']), None)
                comparable = bool(old and row['rating'] is not None and old['rating'] is not None
                                  and signature(rows) == signature(prior))
                row['rating_change_'+suffix] = row['rating']-old['rating'] if comparable else None
                row['rank_change_'+suffix] = old['rank']-row['rank'] if comparable else None
                row['comparison_date_'+suffix] = dates[-1-offset] if len(dates) > offset else None
                row['change_reason_'+suffix] = None if comparable else (
                    'Current or prior rating unavailable.' if not old or row['rating'] is None or old['rating'] is None
                    else 'Eligible groups or constituent coverage changed; rank movement is not comparable.')
        rows.sort(key=lambda r: (r['rating'] is None, -(r['rating'] or 0), r['rank'] or 10000, r['name']))
    return {'as_of': dates[-1], 'groups': current, 'model_version': VERSION,
            'method': 'Equal-weight daily-rebalanced price basket. Score = 40% × 63-session return + 20% each × 126/189/252-session returns. '
                      'Rating is a 1–99 percentile within the selected universe and group type; ties receive equal midranks. '
                      'Rank 1 is strongest (ties share a rank); positive rank change means places gained. '
                      '1D / 1W compare 1 / 5 completed trading sessions. At least 3 stocks and 70% complete 253-session coverage are required. '
                      'Changes are unavailable when any eligible group or its constituent cohort changes. '
                      'Changes are recomputed from completed historical prices, using current membership rather than archived point-in-time memberships. Price returns exclude dividends. '
                      'Ratings are neither RSI, return percentages nor success probabilities; small group populations produce coarse percentiles.'}
