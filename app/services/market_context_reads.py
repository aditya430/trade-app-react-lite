"""Read index context from saved candles only; a view never downloads history."""
from datetime import datetime, timedelta, time
import logging

from app.services.market_data_store import IST, epoch

LOG = logging.getLogger(__name__)


def index_candles(key, interval, days, *, now=None):
    from app.services.candle_projection import read
    from app.services.chart_history import _saved_cache_rows
    from app.db import SessionLocal
    from app.services.market_data_store import STORE

    now = now or datetime.now(IST)
    first = datetime.combine(now.date()-timedelta(days=days), time.min, IST)
    # Retained exact-key cache is a read-only bootstrap while projection catches up.
    rows = _saved_cache_rows(key, (interval,), now)
    try:
        rows += read(key, (interval,), first, now, factory=SessionLocal,
                     limit=min(16000, days*375+1) if interval=='1minute' else min(4000, days*75+1) if interval=='5minute' else min(2000, days+1))
    except Exception:
        LOG.warning('Stored index context unavailable', extra={'operation': 'market-context:'+interval}, exc_info=True)
    if interval=='1minute':
        rows += [(interval, row) for row in STORE.candles(key, now.date(), complete=True)]
    elif interval=='5minute':
        # Today's live 1m feed rolled into completed 5m bars.
        from app.services.candle_cache import _stream_rows_for_interval
        rows += [(interval, row) for row in _stream_rows_for_interval(STORE.candles(key, now.date(), complete=True), interval)]
    selected = {}
    for _, row in rows:
        at = epoch(row[0])
        if at is None or not first.timestamp() <= at <= now.timestamp():continue
        if interval in ('1minute','5minute') and at+(60 if interval=='1minute' else 300) > now.timestamp():continue
        selected[at] = row
    return [{'time':datetime.fromtimestamp(at,IST).isoformat(),
             **dict(zip(('open','high','low','close','volume'), row[1:6]))}
            for at,row in sorted(selected.items())]


def daily_candles(key, first, last):
    """Same date-range signature as the analytical daily loader, without REST."""
    now = datetime.now(IST)
    rows = index_candles(key, 'day', max(1, (now.date()-first).days), now=now)
    return [row for row in rows if first.isoformat() <= row['time'][:10] <= last.isoformat()]
