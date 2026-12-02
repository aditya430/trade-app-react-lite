from __future__ import annotations

import math
from datetime import date, timedelta
import numpy as np
import pandas as pd

VERSION = 'gann-vedic-daily-v2'
CYCLES = (30, 45, 60, 90, 120, 144, 180, 360)
TECH = ['return_1', 'return_5', 'return_20', 'ema50_distance', 'ema200_distance', 'rsi14', 'atr_pct', 'vol20']
GANN = ['gann_support_distance', 'gann_resistance_distance', 'gann_fan_distance', 'gann_mid_distance', 'gann_cycle_distance', 'gann_anchor_age']


def clean_bars(rows):
    """Reject malformed input rather than training on repaired prices."""
    data = []
    for row in rows:
        stamp = str(row.get('time') or row.get('date') or '')[:10]
        date.fromisoformat(stamp)
        values = {key: float(row[key]) for key in ('open', 'high', 'low', 'close')}
        if not all(math.isfinite(v) and v > 0 for v in values.values()):
            raise ValueError(f'Invalid OHLC at {stamp}')
        if values['high'] < max(values['open'], values['close'], values['low']) or values['low'] > min(values['open'], values['close']):
            raise ValueError(f'Inconsistent OHLC at {stamp}')
        data.append({'date': stamp, **values, 'volume': float(row.get('volume') or 0)})
    frame = pd.DataFrame(data)
    if frame.empty:
        raise ValueError('No completed daily candles available')
    if frame['date'].duplicated().any():
        raise ValueError('Duplicate daily candles; reconcile the source before research')
    return frame.sort_values('date').reset_index(drop=True)


def square_nine(anchor, price_unit=1.0, turns=2, *, reference_price=None):
    if not math.isfinite(anchor) or not math.isfinite(price_unit) or anchor <= 0 or price_unit <= 0:
        raise ValueError('Anchor and price unit must be positive')
    root = math.sqrt(anchor / price_unit)
    steps=set(range(-8*turns,8*turns+1))
    if reference_price is not None:
        if not math.isfinite(reference_price) or reference_price<=0:raise ValueError('Reference price must be positive and finite')
        # Keep the original anchor and 45-degree spacing. Extend the ladder
        # around today's price rather than clipping it at +/- two rotations.
        center=math.floor(4*(math.sqrt(reference_price/price_unit)-root))
        steps.update(range(center-4,center+6))
    levels = []
    for step in sorted(steps):
        degrees=step*45
        shifted = root + degrees/180
        if shifted > 0:
            levels.append({'degrees': degrees, 'price': round(shifted**2*price_unit, 4)})
    return levels


def features(frame, pivot_bars=3, price_unit=1.0):
    f = frame.copy()
    close = f.close
    ema50, ema200 = close.ewm(span=50, adjust=False).mean(), close.ewm(span=200, adjust=False).mean()
    tr = pd.concat([f.high-f.low, (f.high-close.shift()).abs(), (f.low-close.shift()).abs()], axis=1).max(axis=1)
    atr = tr.ewm(alpha=1/14, adjust=False, min_periods=14).mean()
    delta = close.diff()
    gain = delta.clip(lower=0).ewm(alpha=1/14, adjust=False, min_periods=14).mean()
    loss = (-delta.clip(upper=0)).ewm(alpha=1/14, adjust=False, min_periods=14).mean()
    rsi = 100-100/(1+gain/loss.replace(0, np.nan))
    rsi = rsi.where(loss != 0, 100).where((gain != 0) | (loss != 0), 50)
    for n in (1,5,20): f[f'return_{n}'] = close.pct_change(n)
    f['ema50_distance'], f['ema200_distance'] = close/ema50-1, close/ema200-1
    f['rsi14'], f['atr_pct'], f['vol20'], f['atr'] = rsi/100, atr/close, close.pct_change().rolling(20).std(), atr
    f['trend_side'] = np.where(close >= ema50, 1, -1)
    for key in GANN: f[key] = np.nan
    pivots, anchor, last_low, last_high = [], None, None, None
    latest = None
    reference_history=[]
    for i in range(len(f)):
        j = i-pivot_bars
        if j >= pivot_bars:
            window = f.iloc[j-pivot_bars:i+1]
            kind = 'low' if f.low.iloc[j] < window.low.drop(j).min() else 'high' if f.high.iloc[j] > window.high.drop(j).max() else None
            if kind and np.isfinite(atr.iloc[i]) and atr.iloc[i] > 0:
                anchor = {'date': f.date.iloc[j], 'confirmed_at': f.date.iloc[i], 'index': j, 'kind': kind,
                          'price': float(f[kind].iloc[j]), 'scale': float(atr.iloc[i])}
                pivots.append(anchor.copy())
                if kind == 'low': last_low = anchor
                else: last_high = anchor
        if anchor is None: continue
        price, age = float(close.iloc[i]), i-anchor['index']
        levels = square_nine(anchor['price'], price_unit, reference_price=price)
        below, above = [v['price'] for v in levels if v['price'] < price], [v['price'] for v in levels if v['price'] > price]
        support, resistance = max(below, default=None), min(above, default=None)
        direction = 1 if anchor['kind']=='low' else -1
        fans = [{'ratio': ratio, 'price': anchor['price']+direction*anchor['scale']*age*ratio} for ratio in (.125,.25,.5,1,2,4,8)]
        midpoint = (last_low['price']+last_high['price'])/2 if last_low and last_high else None
        cycle_distance = min(abs(age-cycle) for cycle in CYCLES)
        vals = [(price-support)/price if support else np.nan, (resistance-price)/price if resistance else np.nan,
                (price-fans[3]['price'])/price, (price-midpoint)/price if midpoint else np.nan, cycle_distance, age]
        f.loc[i,GANN] = vals
        previous=latest
        latest = {'anchor': anchor.copy(), 'levels': levels, 'support': support, 'resistance': resistance, 'midpoint': midpoint,
                  'reference_price':price,'reference_as_of':str(f.date.iloc[i]),'reference_basis':'completed_daily_close',
                  'ladder_extended':any(abs(v['degrees'])>720 for v in levels),
                  'support_distance_points':price-support if support is not None else None,
                  'resistance_distance_points':resistance-price if resistance is not None else None,
                  'previous_session':{'date':previous['reference_as_of'],'close':previous['reference_price'],
                                      'support':previous['support'],'resistance':previous['resistance'],
                                      'anchor_changed':previous['anchor']['confirmed_at']!=anchor['confirmed_at']} if previous else None,
                  'fans': fans, 'trading_age': age, 'cycles': [{'cycle':c,'sessions_remaining':c-age,
                  'calendar_date':(date.fromisoformat(anchor['date'])+timedelta(days=c)).isoformat()} for c in CYCLES],
                  'price_time_ratio': abs(price-anchor['price'])/anchor['scale']/max(age,1),
                  'price_unit': price_unit, 'scale_rule':'ATR(14) frozen at pivot confirmation, price units per trading bar'}
        reference_history.append({'date':str(f.date.iloc[i]),'support':support,'resistance':resistance,'midpoint':midpoint,
                                  'anchor_date':anchor['date'],'anchor_confirmed_at':anchor['confirmed_at']})
    if latest:latest['reference_history']=reference_history[-180:]
    return f, latest, pivots
