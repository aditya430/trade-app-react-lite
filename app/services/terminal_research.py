"""Small on-demand stock research from completed PostgreSQL cash candles only."""
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import select
from app.db import SessionLocal
from app.models import AppRuntimeState, QueryableCandle
from . import screener_terminal as terminal
from .rs_strength import health_at

IST = ZoneInfo('Asia/Kolkata')


def completed_session(now, holidays):
    day = now.date() - timedelta(days=now.time() < time(15, 30))
    while day.weekday() >= 5 or day.isoformat() in holidays:
        day -= timedelta(days=1)
    return day


def describe(rows, rating=None):
    """Display interpretation; it never feeds trading rules or invents patterns."""
    if not rows:
        return {'status': 'unavailable', 'reason': 'No completed daily cash candles are stored for this stock'}
    prices = {row['date']: row['close'] for row in rows}
    dates = sorted(prices)
    health = health_at(prices, dates, rating)
    close = prices[dates[-1]]
    average = lambda n, offset=0: sum(prices[d] for d in dates[len(dates)-n-offset:len(dates)-offset or None])/n if len(dates) >= n+offset else None
    fast, medium, slow, prior = average(50), average(150), average(200), average(200, 20)
    full_range = len(rows) >= 252 and (datetime.fromisoformat(dates[-1])-datetime.fromisoformat(dates[-252])).days <= 400
    high = max(row['high'] for row in rows[-252:]) if full_range else None
    low = min(row['low'] for row in rows[-252:]) if full_range else None
    from_high, from_low = (close/high-1)*100 if high else None, (close/low-1)*100 if low else None
    def check(label, values, fn):
        return {'label': label, 'passed': fn() if all(v is not None for v in values) else None}
    checks = [check('Price above 150 & 200 DMA', [medium,slow], lambda: close > medium and close > slow),
        check('150 DMA above 200 DMA', [medium,slow], lambda: medium > slow),
        check('200 DMA rising over 20 sessions', [slow,prior], lambda: slow > prior),
        check('50 DMA above 150 & 200 DMA', [fast,medium,slow], lambda: fast > medium and fast > slow),
        check('Price above 50 DMA', [fast], lambda: close > fast),
        check('At least 30% above 52-week low', [from_low], lambda: from_low >= 30),
        check('Within 25% of 52-week high', [from_high], lambda: from_high >= -25),
        check('RS rating at least 70', [rating], lambda: rating >= 70)]
    returns = {}
    for name, sessions, maximum_days in [('1m',21,45),('3m',63,120),('6m',126,220),('1y',252,400)]:
        available = len(dates) > sessions and (datetime.fromisoformat(dates[-1])-datetime.fromisoformat(dates[-1-sessions])).days <= maximum_days
        returns[name] = {'value': (close/prices[dates[-1-sessions]]-1)*100 if available else None,
                         'sessions': sessions, 'from': dates[-1-sessions] if available else None}
    bullish = fast is not None and medium is not None and close > fast > medium
    bearish = fast is not None and medium is not None and close < fast < medium
    trend = 'Bullish' if bullish else 'Bearish' if bearish else 'Mixed' if fast is not None and medium is not None else None
    stage = {'Basing':1,'Advancing':2,'Topping':3,'Declining':4}.get(health.get('stage'))
    recent = rows[-20:]
    traded = sum(row['close']*row['volume'] for row in recent)/20 if len(recent)==20 and all(row['volume'] is not None for row in recent) else None
    from .terminal_stock_metrics import calculate
    return {**calculate(rows),'status':'ok', 'as_of':dates[-1], 'sessions':len(dates), 'close':close,
        'change_pct':(close/prices[dates[-2]]-1)*100 if len(dates)>1 else None,
        'trend':trend, 'stage':stage, 'stage_name':health.get('stage'), 'stage_since':health.get('stage_since'),
        'returns':returns, 'range':{'high':high,'low':low,'from_high_pct':from_high,'from_low_pct':from_low},
        'averages':{'sma50':fast,'sma150':medium,'sma200':slow},'average_traded_value':traded,
        'checks':checks, 'checks_passed':sum(row['passed'] is True for row in checks),
        'checks_available':sum(row['passed'] is not None for row in checks),
        'method':'Completed daily cash candles. Returns use 21/63/126/252 stored sessions; range uses 252 sessions. '
                 'Stage follows the shared RS price/SMA150 method; trend uses price/SMA50/SMA150. '
                 'Corporate-action adjustment and dividends are unverified. Not an entry or exit signal.'}


def profile(user, source, symbol):
    if terminal.source_for(user, source) is None:
        raise PermissionError('Analysis source is not enabled for this login')
    symbol = symbol.strip().upper()
    if not symbol or len(symbol) > 40:
        raise ValueError('Invalid stock symbol')
    cash, _, _ = terminal.passive_instruments()
    instrument = cash.get(symbol)
    if not instrument:
        return {'status':'unavailable','symbol':symbol,'reason':'Saved cash instrument mapping is unavailable'}
    from .market_hours import saved_exchange_holidays
    now = datetime.now(IST)
    cutoff = completed_session(now, saved_exchange_holidays())
    end = datetime.combine(cutoff+timedelta(days=1),time.min,IST)
    with SessionLocal() as db:
        saved = db.execute(select(QueryableCandle.bar_time, QueryableCandle.open, QueryableCandle.high,
            QueryableCandle.low, QueryableCandle.close, QueryableCandle.volume)
            .where(QueryableCandle.instrument_key==instrument['instrument_key'],QueryableCandle.interval=='day',
                   QueryableCandle.bar_time<end).order_by(QueryableCandle.bar_time.desc()).limit(300)).all()
        rs = terminal.rs_record(db)
        snapshot = db.scalar(select(AppRuntimeState.payload).where(AppRuntimeState.key==rs.key)) if rs else {}
        from .rs_classification import classify_stock
        from .terminal_display_snapshot import read as read_display
        classification=classify_stock(symbol)
        display=read_display(db,symbol,classification['sector'],(snapshot or {}).get('as_of'),
            terminal.number(((snapshot or {}).get('ratings') or {}).get(symbol)),classification.get('industry'))
    rows = {}
    for row in reversed(saved):
        values = [terminal.number(value) for value in (row.open,row.high,row.low,row.close)]
        if any(value is None or value <= 0 for value in values):continue
        opened,high,low,close = values
        if low>min(opened,close) or high<max(opened,close):continue
        day = row.bar_time.astimezone(IST).date().isoformat()
        volume = terminal.number(row.volume)
        rows[day] = {'date':day,'open':opened,'high':high,'low':low,'close':close,'volume':volume if volume is not None and volume >= 0 else None}
    raw_rating = terminal.number(((snapshot or {}).get('ratings') or {}).get(symbol))
    rating = raw_rating if raw_rating is not None and 1<=raw_rating<=99 else None
    result = describe([rows[day] for day in sorted(rows)],rating)
    return {**result,**classification,**display,'symbol':symbol,'company':instrument.get('name') or instrument.get('asset_name') or symbol,
        'rs_rating':rating,'rs_as_of':(snapshot or {}).get('as_of'),'expected_session':cutoff.isoformat(),
        'stale':result.get('as_of') != cutoff.isoformat(),'price_basis':'Underlying cash · completed daily candles'}
