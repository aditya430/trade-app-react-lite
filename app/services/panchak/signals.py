"""Pure interval coverage and completed-candle signals; no assumed astro bias."""
from datetime import datetime, time, timedelta
from hashlib import sha256
import json
import math
from .calendar import IST, VERSION
from app.services.sr_rejection.engine import stamp, completed_bars, normalize_minutes

BAR=timedelta(minutes=5)  # all inputs are completed 5-minute NIFTY bars


def valid_prices(row):
    try:
        p={k:float(row[k]) for k in ('open','high','low','close')}
        return p if all(math.isfinite(v) and v>0 for v in p.values()) and p['low']<=min(p['open'],p['close'])<=max(p['open'],p['close'])<=p['high'] else None
    except (TypeError,ValueError,KeyError):return None


def completed_minutes(rows, now, observed_at):
    if not observed_at:return []
    cutoff=min(stamp(now),stamp(observed_at))
    return [r for r in normalize_minutes(rows,cutoff) if stamp(r['time'])+BAR<=cutoff]


def interval_range(cycle, minutes, daily, now, *, observed_at=None, daily_observed_at=None, holidays=()):
    start,end=stamp(cycle['start_at']),stamp(cycle['end_at']);now=stamp(now)
    until=min(end,now);by_time={stamp(r['time']):r for r in completed_minutes(minutes,now,observed_at)}
    days={}
    for row in daily:
        prices=valid_prices(row)
        if prices:
            day=str(row.get('time') or row.get('date') or '')[:10]
            days[day]=prices
    expected=covered=0;selected=[];coverage=[];evidence=[]
    day=start.date()
    while day<=until.date():
        if day.weekday()<5 and day.isoformat() not in holidays:
            opening=datetime.combine(day,time(9,15),IST);closing=datetime.combine(day,time(15,30),IST)
            a,b=max(start,opening),min(until,closing)
            if a<b:
                # Whole-session daily OHLC is exact at session resolution. Only
                # boundary sessions require minute bars; daily highs must never
                # leak prices from outside the astronomical interval.
                whole=a==opening and b==closing
                can_daily=whole and day.isoformat() in days and daily_observed_at and stamp(daily_observed_at)>=closing
                # Only 5-minute bars fully inside the interval count; a boundary
                # inside a bar excludes that whole bar (9:15-anchored grid).
                first=opening+BAR*math.ceil((a-opening)/BAR)
                stops=opening+BAR*((b-opening)//BAR)
                wanted=[first+BAR*i for i in range(max(0,int((stops-first)/BAR)))]
                count=len(wanted);present=count if can_daily else sum(t in by_time for t in wanted)
                expected+=count;covered+=present
                values=[days[day.isoformat()]] if can_daily else [by_time[t] for t in wanted if t in by_time]
                selected.extend(values)
                evidence.extend([{'time':day.isoformat(),**days[day.isoformat()],'resolution':'day'}] if can_daily else [{**r,'resolution':'5minute'} for r in values])
                coverage.append({'date':day.isoformat(),'expected_minutes':count,'covered_minutes':present,
                    'source':'completed daily OHLC' if can_daily else 'completed 5-minute OHLC',
                    'missing_minutes':count-present,'boundary_session':not whole})
        day+=timedelta(days=1)
    complete=end<=now and expected>0 and expected==covered
    prices={'high':max(r['high'] for r in selected),'low':min(r['low'] for r in selected)} if selected else {'high':None,'low':None}
    width=prices['high']-prices['low'] if prices['high'] is not None else None
    ready=complete and width is not None and width>0
    return {**cycle,**prices,'range_points':width,'target_points':width/5 if width is not None else None,
        'long_target':prices['high']+width/5 if width is not None else None,
        'short_target':prices['low']-width/5 if width is not None else None,
        'status':'Ready' if ready else 'Forming' if end>now else 'Missing data',
        'range_complete':ready,'coverage':coverage,'expected_minutes':expected,'covered_minutes':covered,
        'coverage_pct':round(covered/expected*100,2) if expected else None,
        'boundary_resolution':'5-minute fully-contained bars for partial sessions; partially covered boundary bars are excluded.',
        'reason':'Completed Panchak range; both breakout directions remain possible.' if ready else
                 'The actual Panchak interval is still open; levels are provisional.' if end>now else
                 'Complete session coverage and a positive high–low range are required before qualification.',
        'source_candles':evidence,
        'evidence_hash':sha256(json.dumps({'cycle':{k:cycle[k] for k in ('cycle_id','start_at','end_at','version') if k in cycle},'coverage':coverage,'candles':evidence},sort_keys=True).encode()).hexdigest()}


def signal_from_bars(window, minutes, now, *, observed_at, max_age_seconds=90, blocked=None):
    """Latest fresh 15m close cross, with day-to-confirmation extrema frozen.

    A continuously outside close cannot turn into a delayed entry after restart.
    The completed opening candle may confirm an opening gap; other candles need
    a preceding complete bar. Every opening-to-signal minute is required for SL.
    """
    def reject(reason):
        if blocked is not None:blocked.append(reason)
        return None
    if not window.get('range_complete'):return reject('Panchak range is forming or has missing coverage')
    now=stamp(now);clean=completed_minutes(minutes,now,observed_at)
    bars=completed_bars(clean,now,minutes=15,source_minutes=5)
    if not bars:return reject('No complete 15-minute NIFTY candle is available')
    bar=bars[-1];closed=stamp(bar['end']);began=stamp(bar['time'])
    if began<stamp(window['end_at']):return reject('The latest full candle began before Panchak ended')
    if not 0<=(now-closed).total_seconds()<=max_age_seconds:return reject('The latest completed breakout candle is older than the admission window')
    prior=bars[-2] if len(bars)>1 else None
    previous=prior['close'] if prior else None
    opening=began.hour==9 and began.minute==15
    side='LONG' if bar['close']>window['high'] and (previous<=window['high'] if previous is not None else opening) else \
         'SHORT' if bar['close']<window['low'] and (previous>=window['low'] if previous is not None else opening) else None
    if not side:return reject('No fresh 15-minute close crossing of the range; existing outside prices are not delayed entries')
    day_open=began.replace(hour=9,minute=15,second=0,microsecond=0)
    today={stamp(r['time']):r for r in clean if day_open<=stamp(r['time'])<closed}
    expected=int((closed-day_open)/BAR)
    if len(today)!=expected or any(day_open+BAR*i not in today for i in range(expected)):return reject('Opening-to-confirmation minutes are incomplete; day-low/high stop is unavailable')
    stop=min(r['low'] for r in today.values()) if side=='LONG' else max(r['high'] for r in today.values())
    target=window['long_target'] if side=='LONG' else window['short_target']
    sign=1 if side=='LONG' else -1
    if (bar['close']-stop)*sign<=0:return reject('The observed breakout-day stop is not beyond the confirmation close')
    if (target-bar['close'])*sign<=0:return reject('The confirmation has already passed the one-fifth-range target; do not chase')
    return {'setup_id':sha256(f"{VERSION}|{window['cycle_id']}|{side}|{bar['end']}".encode()).hexdigest(),
        'cycle_id':window['cycle_id'],'side':side,'direction':sign,'confirmation_at':bar['end'],
        'confirmation_candle':bar,'confirmation_close':bar['close'],'index_stop':stop,'index_target':target,
        'range_high':window['high'],'range_low':window['low'],'range_points':window['range_points'],
        'target_points':window['target_points'],'range_evidence_hash':window['evidence_hash'],
        'stop_basis':'Breakout-session low/high through the completed confirmation candle, frozen at signal time.',
        'version':VERSION}
