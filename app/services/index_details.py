"""Read-only futures enrichment and field normalization for index analysis."""
from datetime import datetime
from math import isfinite
from zoneinfo import ZoneInfo

IST = ZoneInfo('Asia/Kolkata')


def _number(*values):
    for value in values:
        try:
            number = float(value)
            if value is not None and value != '' and isfinite(number):return number
        except (TypeError, ValueError):
            pass
    return None


def index_futures_values(snapshot):
    """Support stored canonical names and older aliases, including valid zeros."""
    fs = snapshot or {}
    actual = fs.get('futures_source') == 'actual_contract'
    price = _number(fs.get('futures_quote_ltp') if actual else None, fs.get('futures_price'), fs.get('ltp'))
    previous = _number(fs.get('futures_prev_close'), fs.get('prev_close'), fs.get('previous_close'))
    change = _number(fs.get('futures_change_pct'), fs.get('change_pct'))
    if change is None and price is not None and previous is not None and previous > 0:
        change = (price / previous - 1) * 100
    return {'futures_price': round(price, 2) if price is not None else None,
            'futures_oi': _number(fs.get('futures_oi'), fs.get('oi')),
            'futures_oi_change': _number(fs.get('futures_oi_change'), fs.get('oi_change')),
            'futures_change_pct': round(change, 2) if change is not None else None,
            'futures_contract': fs.get('futures_contract'), 'futures_expiry': fs.get('futures_expiry'),
            'futures_updated_at': fs.get('futures_updated_at')}


def fetch_index_futures_snapshot(symbol, client):
    """Quote a real, unexpired future; a spot quote carries no futures OI."""
    from app.services.futures_dashboard import _derivative_rows, _contract_kind, _instrument_key, _contract_label
    from app.services.fetcher import _extract_quote_metrics, _extract_quote_prev_close, _enrich_futures_quote_metrics
    today = datetime.now(IST).date()
    contracts = [(expiry, row) for expiry, row in _derivative_rows(symbol, today) if 'FUT' in _contract_kind(row) and expiry >= today]
    if not contracts:return {}
    expiry, row = min(contracts, key=lambda item: item[0])
    key = _instrument_key(row)
    quote = client.get_market_quote_payload(key)
    metrics = _extract_quote_metrics(quote)
    # Use the quote's trading date, rather than Saturday's date for Friday's
    # close. Otherwise the daily OI baseline can accidentally be the same day.
    observed = None
    for node in (quote.get('data') or {}).values():
        if not isinstance(node, dict):continue
        for value in (node.get('last_trade_time'), node.get('timestamp')):
            try:
                stamp = datetime.fromtimestamp(float(value)/1000, IST) if str(value).isdigit() else datetime.fromisoformat(str(value).replace('Z','+00:00'))
                if stamp.tzinfo is None:stamp=stamp.replace(tzinfo=IST)
                if stamp.year >= 2000 and stamp <= datetime.now(IST):observed=stamp.astimezone(IST);break
            except (TypeError, ValueError, OverflowError, OSError):
                pass
        if observed:break
    try:
        metrics = _enrich_futures_quote_metrics(key, metrics, client, session_day=observed.date() if observed else today)
    except Exception:
        # A history failure must not discard a valid quote/previous close.
        pass
    previous = _extract_quote_prev_close(quote, metrics.get('ltp'))
    price = metrics.get('ltp')
    return {'futures_instrument_key': key, 'futures_contract': _contract_label(row,symbol,expiry,'FUT'),
            'futures_expiry': expiry.isoformat(), 'futures_source': 'actual_contract',
            'futures_quote_ltp': price, 'futures_oi': metrics.get('oi'), 'futures_oi_change': metrics.get('oi_change'),
            'futures_volume': metrics.get('volume'), 'futures_prev_close': previous,
            'futures_change_pct': round((price/previous-1)*100, 2) if price is not None and previous and previous>0 else None,
            'futures_updated_at': observed.isoformat() if observed else datetime.now(IST).isoformat()}
