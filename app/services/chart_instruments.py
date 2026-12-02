"""Display contract selection only. Never changes a frozen execution contract."""
from datetime import timedelta


def current_future(symbol, day):
    from app.services.futures_dashboard import resolve_stock_future
    # The nearest still-listed expiry also works after this month's expiry.
    row = resolve_stock_future(symbol, day, after_expiry=day-timedelta(days=1))
    if not row or not row.get('instrument_key'):
        raise ValueError(f'Current futures chart contract unavailable for {symbol}; no cash substitute is drawn')
    return row
