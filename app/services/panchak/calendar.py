"""Exact Lahiri sidereal Moon crossings, never five exchange sessions.

Reuses the installed Vedic engine and its process lock. Calendar calculations
perform no market-data or network requests. Source weekday claims are metadata,
not an input to price direction or execution.
"""
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from zoneinfo import ZoneInfo
from app.services.gann_research.astronomy import LOCK, available

IST = ZoneInfo('Asia/Kolkata')
VERSION = 'panchak-v1-lahiri-moshier'
REFERENCE = 'https://www.drikpanchang.com/panchang/panchak-dates-timings.html'
CLASSIFICATION = {
    0: ('Raj', 'Strength and institutional expansion'),
    1: ('Agni', 'Volatility and erratic moves'),
    2: ('Dosh', 'Range contraction and low activity'),
    3: ('Dosh', 'Range contraction and low activity'),
    4: ('Chor', 'False breakouts'),
    5: ('Mrityu', 'Selling pressure; the PDF also calls Saturday a bullish exception'),
    6: ('Rog', 'Whipsaws and gap rejection'),
}
# Paraphrases of user-supplied panchak.pdf. Conflicting/undefined predictions
# deliberately have no automatic trading effect.
SOURCE_RULES = [
    {'id':'half_cycle','rule':'Compare the first and second halves for an opposite directional move.', 'status':'Research hypothesis; halves use the actual interval midpoint.'},
    {'id':'weekday_bearish','rule':'Monday, Wednesday or Friday starts are described as bearish.', 'status':'Conflicts with the Monday strength classification.'},
    {'id':'weekday_bullish','rule':'Sunday, Tuesday or Saturday starts are described as bullish.', 'status':'Conflicts with general bearish and pressure descriptions.'},
    {'id':'month_followthrough','rule':'An initial rise is said to persist for a month.', 'status':'Not a price-confirmed entry rule.'},
    {'id':'ghati50','rule':'A 50-ghati timing condition is linked to a month of strength.', 'status':'Ambiguous timing wording; no executable calculation.'},
    {'id':'ghati45','rule':'A 45-ghati start/end condition and a Friday exception are proposed.', 'status':'Requires an agreed sunrise/location convention.'},
    {'id':'yoga','rule':'Indra, Vaidhriti or Vyatipata yoga is associated with strength.', 'status':'Unvalidated market hypothesis.'},
    {'id':'sunday_dhriti','rule':'Sunday with Dhriti yoga is associated with weakness.', 'status':'Unvalidated market hypothesis.'},
    {'id':'second_month','rule':'A second-month Friday direction is said to persist until Wednesday.', 'status':'Month and reference direction are not defined.'},
    {'id':'mrityu','rule':'Mrityu yoga at the start is associated with a 5–7% decline.', 'status':'No probability or target assumption is made.'},
    {'id':'tuesday_continuation','rule':'Tuesday strength, including strength after Saturday, is said to continue.', 'status':'Unvalidated market hypothesis.'},
    {'id':'general_bias','rule':'The NIFTY guide describes a general negative bias, with a Saturday exception.', 'status':'Conflicts with some other weekday claims; not a side filter.'},
    {'id':'range_break','rule':'After the interval ends, watch a break of its high or low; project one-fifth of its range.', 'status':'Implemented using completed price candles, with no assumed weekday direction.'},
    {'id':'new_moon','rule':'A decline absent during Panchak is said to occur after the new moon.', 'status':'Unvalidated timing hypothesis; does not request an exit or entry.'},
]


def _longitude(stamp):
    import swisseph as swe
    t = stamp.astimezone(timezone.utc)
    with LOCK:
        swe.set_sid_mode(swe.SIDM_LAHIRI)
        jd = swe.julday(t.year,t.month,t.day,t.hour+t.minute/60+t.second/3600+t.microsecond/3.6e9)
        values, flags = swe.calc_ut(jd,swe.MOON,swe.FLG_MOSEPH|swe.FLG_SIDEREAL)
        if not flags & swe.FLG_MOSEPH:
            raise ValueError('The configured Moshier ephemeris was not used')
    return values[0] % 360


def _crossing(left, right, before, distance):
    while (right-left).total_seconds() > .5:
        middle = left+(right-left)/2
        if (_longitude(middle)-before) % 360 < distance:
            left=middle
        else:
            right=middle
    return right.replace(microsecond=0).astimezone(IST)


@lru_cache(maxsize=16)
def _year_windows(year):
    if not 1901 <= year <= 2099:
        raise ValueError('Choose a calendar year from 1901 to 2099')
    if not available()['available']:
        raise ValueError('Install requirements-research.txt for the Panchak calendar')
    left=datetime(year-1,12,23,tzinfo=timezone.utc)
    stop=datetime(year+1,1,9,tzinfo=timezone.utc)
    before=_longitude(left); opened=None; rows=[]
    while left < stop:
        right=left+timedelta(hours=6); after=_longitude(right); arc=(after-before)%360
        for boundary in (300,360):
            distance=(boundary-before)%360
            if 0 < distance <= arc:
                crossed=_crossing(left,right,before,distance)
                if boundary==300:
                    opened=crossed
                elif opened is not None:
                    if opened.year==year:
                        kind,claim=CLASSIFICATION[opened.weekday()]
                        rows.append({'cycle_id':opened.date().isoformat(),'start_at':opened.isoformat(),'end_at':crossed.isoformat(),
                            'midpoint_at':(opened+(crossed-opened)/2).isoformat(),
                            'duration_hours':round((crossed-opened).total_seconds()/3600,3),
                            'start_weekday':opened.strftime('%A'),'classification':kind+' Panchak',
                            'source_claim':claim,'classification_basis':'Civil weekday of the start instant in IST; sunrise-based traditions can differ.',
                            'version':VERSION})
                    opened=None
        left,before=right,after
    return tuple(rows)


def windows(year):
    # Never return mutable references into the cache.
    return [dict(row) for row in _year_windows(int(year))]


def nearby(now):
    return sorted([r for y in range(max(1901,now.year-1),min(2099,now.year+1)+1) for r in windows(y)],key=lambda r:r['start_at'])
