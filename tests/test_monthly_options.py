from datetime import datetime, timedelta
from copy import deepcopy

from app.services.monthly_options import advance, expiry_schedule, structure, payload, IST

BUY, SELL = 'monthlyOptionBuying', 'monthlyOptionSelling'


def ts(day='2026-10-01', at='10:00'):
    return datetime.fromisoformat(f'{day}T{at}:00').replace(tzinfo=IST)


def market(now, spot=100, holidays=None):
    contracts, quotes = [], {}
    for expiry in ('2026-10-27', '2026-11-24'):
        for typ in ('CE', 'PE'):
            for strike in range(70, 161, 5):
                key = f'{expiry}-{strike}-{typ}'
                premium = max(0.5 * (spot - strike if typ == 'CE' else strike - spot) + 20, 1)
                contracts.append(dict(instrument_key=key, contract=key, expiry=expiry, option_type=typ, strike=strike, lot_size=50))
                quotes[key] = dict(bid_qty=10000, ask_qty=10000, bid=premium, ask=premium + .2, ltp=premium+.1, quoted_at=now.isoformat())
    return dict(spot=spot, quoted_at=now.isoformat(), contracts=contracts, quotes=quotes, daily=[],
                zones=[dict(type='support', bottom=91, top=94, strength=50)])


def step(state=None, now=None, snap=None, symbols=None, holidays=None):
    now = now or ts()
    return advance(state or {}, {'TEST': snap or market(now)}, symbols if symbols is not None else ['TEST'], now, holidays or set())
