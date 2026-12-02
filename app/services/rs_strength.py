"""Transparent 1–99 price-strength ratings. Advisory only; never changes trades."""
from bisect import bisect_left, bisect_right
from hashlib import sha256
import json
from datetime import datetime, timezone

VERSION = 'rs-strength-v1'
WINDOWS = (63, 126, 189, 252)
WEIGHTS = (.4, .2, .2, .2)


def rating_for(score, distribution):
    if score is None or len(distribution) < 2:
        return None
    lo, hi = bisect_left(distribution, score), bisect_right(distribution, score)
    # Midranks give identical scores the same rating. Non-members are placed on
    # the same reference distribution, never reranked within a display filter.
    position = lo + max(0, hi-lo-1)/2
    return max(1, min(99, int(1+98*position/(len(distribution)-1)+.5)))


def score_at(prices, dates, at):
    result = {'rating': None, 'weighted_score_pct': None, 'history_status': 'Unavailable', 'returns': {}, 'substituted_windows': []}
    if at < 126 or prices.get(dates[at]) is None:
        return {**result, 'reason': 'Need an as-of close and at least six months of comparison history'}
    current = prices[dates[at]]
    for window in WINDOWS:
        first = dates[at-window] if at >= window else None
        value = prices.get(first)
        if value is None:
            # Only genuinely newer listings may substitute six-month returns;
            # a hole in an established stock's price series is not an IPO.
            if window <= 126 or (first is not None and any(d < first for d in prices)):
                return {**result, 'reason': f'Missing exact {window}-session comparison close'}
            result['substituted_windows'].append(window)
        else:
            result['returns'][str(window)] = (current/value-1)*100
    six = result['returns']['126']
    weighted = sum(weight*result['returns'].get(str(window), six) for window, weight in zip(WINDOWS, WEIGHTS))
    return {**result, 'weighted_score_pct': weighted, 'history_status': 'Short history' if result['substituted_windows'] else 'Full history',
            'reason': 'Six-month return substitutes for unavailable older listing windows' if result['substituted_windows'] else None}


def price_studies(prices, dates):
    values = [prices.get(d) for d in dates]
    # Missing benchmark-session prices invalidate that average, never compress
    # time or forward-fill an old stock price into a missing trading session.
    lines = {n: [None]*len(dates) for n in (50, 150)}
    for n in lines:
        total, missing = 0.0, 0
        for i, value in enumerate(values):
            total += value or 0
            missing += value is None
            if i >= n:
                total -= values[i-n] or 0
                missing -= values[i-n] is None
            if i >= n-1 and not missing:
                lines[n][i] = total/n
    stages = []
    for i, value in enumerate(values):
        current, previous = lines[150][i], lines[150][i-20] if i >= 20 else None
        if value is None or current is None or previous is None:
            stages.append(None)
            continue
        slope = (current/previous-1)*100
        if slope > 1 and value > current:
            stages.append('Advancing')
        elif slope < -1 and value < current:
            stages.append('Declining')
        elif value < current and slope >= -1:
            stages.append('Topping')
        else:
            stages.append('Basing')
    return values, lines, stages


def health_at(prices, dates, rating, studies=None):
    values, lines, stages = studies or price_studies(prices, dates)
    if not dates:
        return {}
    price, fast, slow = values[-1], lines[50][-1], lines[150][-1]
    prior = lines[150][-21] if len(dates) >= 21 else None
    def check(label, passed):
        return {'label': label, 'passed': passed}
    checks = [check('Price above 150-session SMA (≈30 weeks)', price > slow if price is not None and slow is not None else None),
              check('150-session SMA rising over 20 sessions', slow > prior if slow is not None and prior is not None else None),
              check('50-session SMA above 150-session SMA', fast > slow if fast is not None and slow is not None else None),
              check('Price above 50-session SMA (≈10 weeks)', price > fast if price is not None and fast is not None else None),
              check('RS rating at least 70', rating >= 70 if rating is not None else None)]
    stage, since = stages[-1], None
    if stage:
        i = len(stages)-1
        while i > 0 and stages[i-1] == stage:
            i -= 1
        since = dates[i]
    window = values[-252:]
    full = len(window) == 252 and all(v is not None for v in window)
    high, low = (max(window), min(window)) if full else (None, None)
    return {'last_close': price, 'sma50': fast, 'sma150': slow, 'stage': stage, 'stage_since': since,
            'trend_health': sum(c['passed'] is True for c in checks) if all(c['passed'] is not None for c in checks) else None,
            'trend_checks': checks, 'checks_available': sum(c['passed'] is not None for c in checks),
            'extension_pct': (price/slow-1)*100 if price is not None and slow is not None else None,
            'close_252_high': high, 'close_252_low': low,
            'from_high_pct': (price/high-1)*100 if high is not None and price is not None else None}


def build_strength(histories, benchmarks, end, reference_symbols, *, classify=None, archived=None):
    from app.relative_strength_api import closes
    from app.services.rs_classification import classify_stock
    classify = classify or classify_stock
    indices = {k: {d: p for d, p in closes(rows).items() if d <= end} for k, rows in benchmarks.items()}
    dates = sorted(set(indices.get('nifty50', {})) & set(indices.get('nifty500', {})))
    if len(dates) < 253:
        raise ValueError('At least 253 matching completed Nifty 50 and Nifty 500 sessions are required for the rating reference')
    values = {s: {d: p for d, p in closes(rows).items() if d <= dates[-1]} for s, rows in histories.items()}
    reference_symbols = sorted(set(reference_symbols))
    def observation(at):
        scores = {s: score_at(p, dates, at) for s, p in values.items()}
        distribution = sorted(scores[s]['weighted_score_pct'] for s in reference_symbols
                              if s in scores and scores[s]['weighted_score_pct'] is not None)
        for row in scores.values():
            row['rating'] = rating_for(row['weighted_score_pct'], distribution)
        return scores, len(distribution)
    current, count = observation(len(dates)-1)
    previous = {}
    for offset in (5, 21):
        at = len(dates)-1-offset
        if at < 252:
            previous[offset] = ({}, None, 'Unavailable')
            continue
        old = (archived or {}).get(dates[at])
        if old and old.get('model_version') == VERSION:
            previous[offset] = (old.get('ratings') or {}, dates[at], 'Recorded snapshot')
        else:
            rows, n = observation(at)
            previous[offset] = ({s: r['rating'] for s, r in rows.items()}, dates[at], 'Reconstructed with current membership')
    rows = []
    for symbol, score in current.items():
        row = {'symbol': symbol, **classify(symbol), **score, **health_at(values[symbol], dates, score['rating'])}
        for key, index in indices.items():
            ret = row['returns'].get('63')
            growth = index[dates[-1]]/index[dates[-64]] if len(dates) >= 64 and dates[-1] in index and dates[-64] in index else None
            row['rs_'+key+'_3m'] = (1+ret/100)/growth if ret is not None and growth is not None else None
        for offset, label in ((5, '1w'), (21, '1m')):
            ratings, day, source = previous[offset]
            old = ratings.get(symbol)
            row[f'rating_change_{label}'] = row['rating']-old if row['rating'] is not None and old is not None else None
            row[f'change_{label}_date'] = day
            row[f'change_{label}_source'] = source
        rows.append(row)
    # Extra display percentiles reuse this prepared universe and exact closes.
    # They do not change the weighted rating, ranking, or any trading gate.
    for window,label in ((21,'1m'),(63,'3m'),(126,'6m'),(252,'12m')):
        first=dates[-1-window] if len(dates)>window else None
        returns={symbol:(prices[dates[-1]]/prices[first]-1)*100 for symbol,prices in values.items()
                 if first and prices.get(first) and prices.get(dates[-1])}
        distribution=sorted(returns[s] for s in reference_symbols if s in returns)
        for row in rows:row.setdefault('horizon_ratings',{})[label]=rating_for(returns.get(row['symbol']),distribution)
    rows.sort(key=lambda r: (r['rating'] is None, -(r['rating'] or 0), -(r['weighted_score_pct'] or 0), r['symbol']))
    return {'model_version': VERSION, 'as_of': dates[-1], 'reference_universe': 'Installed Nifty Total Market 750 constituent list',
            'reference_total': len(reference_symbols), 'reference_eligible': count, 'rows': rows,
            'method': {'windows': list(WINDOWS), 'weights': list(WEIGHTS), 'rating_range': [1, 99],
                       'ties': 'Equal scores receive equal midrank ratings; nearest-integer rounding',
                       'short_history': 'At least 126 sessions; use the 6-month return for absent 9/12-month listing history, explicitly flagged',
                       'stage': 'Advancing: price > SMA150 and 20-session SMA150 rise >1%; Declining: price < SMA150 and fall >1%; Topping: price < SMA150 and slope ≥−1%; otherwise Basing. Requires exact price/average history.',
                       'averages': '50/150-session SMAs approximate 10/30 weeks; not completed-week SMAs',
                       'price_basis': 'Provider daily closes; corporate-action adjustment is unverified. Splits/bonuses can distort returns. No total-return/dividend adjustment.',
                       'history': 'Reconstructed changes use current membership unless an observed daily snapshot exists; not a survivorship-free backtest.'}}


def stock_detail(histories, benchmarks, end, symbol, row):
    from app.relative_strength_api import closes
    indices = {k: {d: v for d, v in closes(bars).items() if d <= end} for k, bars in benchmarks.items()}
    dates = sorted(set(indices.get('nifty50', {})) & set(indices.get('nifty500', {})))
    prices = closes(histories.get(symbol) or [])
    values, lines, stages = price_studies(prices, dates)
    visible = range(max(0, len(dates)-252), len(dates))
    bases = {k: None for k in indices}
    base_dates = {k: None for k in indices}
    chart = []
    for i in visible:
        p = values[i]
        point = {'time': dates[i], 'close': p, 'sma50': lines[50][i], 'sma150': lines[150][i]}
        for k in indices:
            index_close=indices[k].get(dates[i])
            ratio = p/index_close if p is not None and index_close is not None else None
            if ratio is not None:
                if bases[k] is None:base_dates[k]=dates[i]
                bases[k] = ratio if bases[k] is None else bases[k]
            point['rs_'+k] = ratio/bases[k]*100 if ratio is not None else None
        chart.append(point)
    history = []
    for i in range(len(dates)):
        if stages[i] and (not history or history[-1]['stage'] != stages[i]):
            history.append({'date': dates[i], 'stage': stages[i]})
    from app.services.rs_benchmarks import BENCHMARKS,metadata as benchmark_metadata, growth as benchmark_growth
    comparisons=[]
    first,last=(dates[-64] if len(dates)>=64 else None),(dates[-1] if dates else None)
    stock_growth=benchmark_growth(prices,first,last)
    for key,definition in BENCHMARKS.items():
        growth=benchmark_growth(indices.get(key,{}),first,last)
        ratio=stock_growth/growth if stock_growth is not None and growth is not None else None
        comparisons.append({'key':key,'name':definition['name'],'start_date':first,'end_date':last,
            'stock_return_pct':(stock_growth-1)*100 if stock_growth is not None else None,
            'index_return_pct':(growth-1)*100 if growth is not None else None,'rs_ratio':ratio,
            'rs_pct':(ratio-1)*100 if ratio is not None else None,
            'status':'Available' if ratio is not None else 'Missing exact stock/index comparison close'})
    return {'stock': row, 'chart': chart, 'stage_history': history[-12:],
            'benchmarks':benchmark_metadata(),'benchmark_baselines':base_dates,'benchmark_comparisons_3m':comparisons,
            'chart_note': 'Last 252 benchmark sessions. RS lines are rebased to 100 on the first matching visible stock/index close; these are not percentile ratings. Range uses closing prices only.'}


def canonical_symbols():
    import csv
    from pathlib import Path
    path = Path(__file__).resolve().parents[1]/'data'/'cash_v2_total_market_sectors.csv'
    with path.open(encoding='utf-8-sig', newline='') as f:
        return sorted({r['Symbol'].strip().upper() for r in csv.DictReader(f) if r.get('Symbol')})


def save_snapshot(snapshot):
    """One observed daily record per model/date, idempotent across API/collector runs."""
    from sqlalchemy.dialects.postgresql import insert
    from app.db import SessionLocal
    from app.models import AppRuntimeState
    payload = {k: snapshot[k] for k in ('model_version', 'as_of', 'reference_universe', 'reference_total', 'reference_eligible')}
    payload['ratings'] = {r['symbol']: r['rating'] for r in snapshot['rows']}
    payload['membership'] = snapshot['reference_symbols']
    fingerprint = sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()[:16]
    payload['data_version'] = fingerprint
    with SessionLocal() as db:
        stmt = insert(AppRuntimeState).values(key=f"{VERSION}:{snapshot['as_of']}", payload=payload, updated_at=datetime.now(timezone.utc))
        # An observed session is archived once, not overwritten by browsing or filters.
        db.execute(stmt.on_conflict_do_nothing(index_elements=['key']))
        db.commit()
    from .terminal_display_snapshot import publish_strength
    publish_strength(snapshot)
    return True


def load_snapshots(days):
    from app.db import SessionLocal
    from app.models import AppRuntimeState
    with SessionLocal() as db:
        rows = db.query(AppRuntimeState).filter(AppRuntimeState.key.in_([f'{VERSION}:{d}' for d in days])).all()
        return {row.payload['as_of']: row.payload for row in rows}
