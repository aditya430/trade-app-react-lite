"""Median constituent price returns, using exact common session endpoints."""
from statistics import median
from app.services.rs_groups import group_members, group_names

PERIODS = [('1d', '1 day', 1), ('1w', '1 week', 5), ('1m', '1 month', 21)]


def build_group_performance(histories, sessions, end, *, classify=None):
    from app.relative_strength_api import closes
    from app.services.rs_classification import classify_stock
    classifications = {symbol: (classify or classify_stock)(symbol) for symbol in histories}
    classify = classifications.get
    dates = sorted({d for d in sessions if d <= end})
    if not dates:
        raise ValueError('No completed benchmark sessions are available for this date.')
    last = dates[-1]
    values = {symbol: closes(rows) for symbol, rows in histories.items()}
    groups = group_members(histories, classify)
    unmapped = {key: sum(not group_names(classify(s), key) for s in histories) for key in groups}
    periods = []
    for key, label, window in PERIODS:
        first = dates[-window-1] if len(dates) > window else None
        summaries = {}
        for dimension, baskets in groups.items():
            rows = []
            for group in baskets.values():
                members = [s for s in group['symbols'] if first and first in values[s] and last in values[s]]
                returns = [(values[s][last]/values[s][first]-1)*100 for s in members]
                rows.append({'name': group['name'], 'sector': group['sector'], 'count': len(members),
                             'total_stocks': len(group['symbols']), 'return_pct': median(returns) if returns else None,
                             'coverage_pct': len(members)/len(group['symbols'])*100})
            summaries[dimension] = sorted(rows, key=lambda r: (r['return_pct'] is None, -(r['return_pct'] or 0), r['name']))
        periods.append({'id': key, 'label': label, 'sessions': window, 'start_date': first, 'end_date': last,
                        'groups': summaries})
    from app.services.rs_group_strength import build_group_strength
    strength = build_group_strength(histories, dates, last, classify=classify)
    return {'as_of': last, 'periods': periods, 'unmapped': unmapped, 'total_stocks': len(histories), 'strength': strength,
            'note': 'Median constituent price return, not benchmark-relative RS or an official index return. '
                    '1 day / week / month = 1 / 5 / 21 completed trading sessions. Exact start and end closes are required; '
                    'missing prices are excluded and coverage is shown. Current universe and classifications are used. '
                    'No liquidity filter is applied. Returns exclude dividends.'}
