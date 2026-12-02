"""Distinguish ranking cadence, source bars, quote marks and actual worker checks."""
from datetime import datetime
from zoneinfo import ZoneInfo

from app.services.cash_daily_history import completed_day
from app.services.market_hours import is_market_hours
from app.services.pnf_cash_performance import timestamp

IST = ZoneInfo('Asia/Kolkata')


def scanner_freshness(state, scanner, report_date=None, *, now=None):
    from app.services.pnf_cash_auto import latest_completed_friday
    from app.services.pnf_cash_growth_momentum import latest_completed_month_end
    now = now or datetime.now(IST)
    monthly = scanner in {'momentum10', 'momentum15'}
    weekly = scanner in {'cash', 'cashv2'}
    cadence = 'monthly' if monthly else 'weekly' if weekly else 'daily'
    expected = (latest_completed_month_end(now) if monthly else latest_completed_friday(now) if weekly else completed_day(now)).isoformat()
    snapshot = state.get('scanner_snapshot') or {}
    dates = [str(d)[:10] for d in (state.get('generated_reports') or {})]
    ranking_date = report_date or (state.get('report') or {}).get('date') or max(dates, default=None)
    ranking_current = str(ranking_date or '')[:10] == expected if (monthly or weekly) else None
    auto = state.get('auto_status') or {}
    status = state.get('status') if isinstance(state.get('status'), dict) else {}
    checks = [state.get(k) for k in ('last_weekly_cycle_triggered_at', 'last_monthly_cycle_triggered_at',
                                    'last_stop_check_triggered_at', 'last_scanner_check_at')]
    if scanner in {'momentum10', 'vcp'}:
        checks.append(state.get('updated_at') or (state.get('portfolio') or {}).get('updated_at'))
    parsed = [timestamp(v) for v in checks]
    last_check = max((v for v in parsed if v is not None and v <= now), default=None)
    worker_stale = is_market_hours(now) and (last_check is None or (now - last_check).total_seconds() > 20 * 60)
    expected_daily = completed_day(now).isoformat()
    data_through = snapshot.get('through') or ranking_date
    requested_date = snapshot.get('requested_date') or data_through
    data_current = ranking_current if weekly else str(requested_date or '')[:10] == expected_daily
    holdings = (state.get('portfolio') or {}).get('holdings') or {}
    quote_stamps = [timestamp(h.get('last_price_at')) for h in holdings.values()]
    last_quote = max((v for v in quote_stamps if v and v <= now), default=None)
    disabled = state.get('enabled') is False or (state.get('auto_config') or {}).get('enabled') is False
    stale = bool(not data_current or ((monthly or weekly) and not ranking_current) or worker_stale)
    reason = auto.get('error') or state.get('review_error')
    if not reason and status.get('state') in {'error', 'waiting', 'data_unavailable'}:
        reason = status.get('message')
    if disabled:
        label, reason = 'paused', reason or 'Scanner automation is paused'
    elif (monthly or weekly) and not ranking_current:
        label, reason = 'ranking overdue', reason or f'Waiting for the {expected} {cadence} ranking; check collector and broker connection'
    elif not data_current:
        label, reason = 'daily data stale', reason or 'Ranking schedule is separate from daily price and exit checks; waiting for refreshed completed bars'
    elif worker_stale:
        label, reason = 'worker check overdue', reason or 'No recent collector check recorded during market hours'
    else:
        label, reason = 'ready', None
    return {'cadence': cadence, 'ranking_date': ranking_date, 'expected_ranking_date': expected if monthly or weekly else None,
            'ranking_current': ranking_current, 'data_through': data_through, 'expected_daily_date': expected_daily,
            'last_check_at': last_check.isoformat() if last_check else None, 'requested_date': requested_date,
            'last_quote_at': last_quote.isoformat() if last_quote else None,
            'stale': stale or disabled, 'status': label, 'reason': reason}


def refresh_freshness(value, *, now):
    """Re-evaluate persisted health against today's schedule without inventing a run."""
    from app.services.pnf_cash_auto import latest_completed_friday
    from app.services.pnf_cash_growth_momentum import latest_completed_month_end
    result = dict(value)
    cadence = result.get('cadence')
    expected = (latest_completed_month_end(now) if cadence == 'monthly' else latest_completed_friday(now) if cadence == 'weekly' else completed_day(now)).isoformat()
    if cadence in {'weekly', 'monthly'} and result.get('ranking_date') != expected:
        result['stale'] = True
    if cadence != 'weekly' and str(result.get('requested_date') or result.get('data_through') or '')[:10] != completed_day(now).isoformat():
        result['stale'] = True
    last = timestamp(result.get('last_check_at'))
    if is_market_hours(now) and (last is None or (now-last).total_seconds() > 1200):
        result['stale'] = True
    return result
