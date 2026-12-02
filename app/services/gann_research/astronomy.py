"""Geocentric Lahiri sidereal research features, sampled at 15:30 IST.

Swiss Ephemeris/Moshier is used explicitly: no undocumented silent fallback.
No planetary configuration is assigned an assumed market direction.
"""
from datetime import datetime, time, timedelta, timezone
from functools import lru_cache
from threading import RLock
from zoneinfo import ZoneInfo
import math

IST = ZoneInfo('Asia/Kolkata')
LOCK = RLock()
NAKSHATRAS = 'Ashwini Bharani Krittika Rohini Mrigashira Ardra Punarvasu Pushya Ashlesha Magha Purva-Phalguni Uttara-Phalguni Hasta Chitra Swati Vishakha Anuradha Jyeshtha Mula Purva-Ashadha Uttara-Ashadha Shravana Dhanishta Shatabhisha Purva-Bhadrapada Uttara-Bhadrapada Revati'.split()
RASHIS = 'Mesha Vrishabha Mithuna Karka Simha Kanya Tula Vrischika Dhanu Makara Kumbha Meena'.split()
YOGAS = 'Vishkambha Priti Ayushman Saubhagya Shobhana Atiganda Sukarma Dhriti Shula Ganda Vriddhi Dhruva Vyaghata Harshana Vajra Siddhi Vyatipata Variyana Parigha Shiva Siddha Sadhya Shubha Shukla Brahma Indra Vaidhriti'.split()
BODIES = ('Sun','Moon','Mercury','Venus','Mars','Jupiter','Saturn','Rahu','Ketu')
ASTRO = [f'astro_{p}_{axis}' for p in BODIES for axis in ('sin','cos','speed')] + ['astro_phase_sin','astro_phase_cos']


def available():
    try:
        import swisseph
        return {'available':True,'version':swisseph.version,'method':'Lahiri sidereal · geocentric · Moshier · mean lunar node'}
    except ImportError:
        return {'available':False,'message':'Install requirements-research.txt to enable the Vedic calendar and astro models'}


def panchanga(sun, moon):
    phase=(moon-sun)%360
    half=int(phase/6)
    karana='Kimstughna' if half==0 else ('Shakuni','Chatushpada','Naga')[half-57] if half>=57 else ('Bava','Balava','Kaulava','Taitila','Gara','Vanija','Vishti')[(half-1)%7]
    return {'tithi':int(phase/12)+1,'paksha':'Shukla' if phase<180 else 'Krishna',
            'nakshatra':NAKSHATRAS[int(moon/(360/27))%27], 'pada':int((moon%(360/27))/(360/108))+1,
            'yoga':YOGAS[int(((sun+moon)%360)/(360/27))], 'karana':karana, 'phase_degrees':phase}


@lru_cache(maxsize=20000)
def snapshot(day):
    import swisseph as swe
    stamp=datetime.combine(datetime.fromisoformat(day).date(),time(15,30),IST).astimezone(timezone.utc)
    with LOCK:
        swe.set_sid_mode(swe.SIDM_LAHIRI)
        jd=swe.julday(stamp.year,stamp.month,stamp.day,stamp.hour+stamp.minute/60)
        flags=swe.FLG_MOSEPH|swe.FLG_SPEED|swe.FLG_SIDEREAL
        planets=[]
        for name, code in zip(BODIES[:-1], (swe.SUN,swe.MOON,swe.MERCURY,swe.VENUS,swe.MARS,swe.JUPITER,swe.SATURN,swe.MEAN_NODE)):
            values, returned=swe.calc_ut(jd,code,flags)
            longitude=values[0]%360
            planets.append({'name':name,'longitude':longitude,'speed':values[3], 'retrograde':values[3]<0,
                            'rashi':RASHIS[int(longitude/30)],'rashi_index':int(longitude/30)})
        rahu=planets[-1]
        ketu=(rahu['longitude']+180)%360
        planets.append({**rahu,'name':'Ketu','longitude':ketu,'rashi':RASHIS[int(ketu/30)],'rashi_index':int(ketu/30)})
        ayanamsha=swe.get_ayanamsa_ut(jd)
    sun,moon=planets[0]['longitude'],planets[1]['longitude']
    pan=panchanga(sun,moon)
    vector={}
    for planet in planets:
        radians=math.radians(planet['longitude'])
        vector.update({f"astro_{planet['name']}_sin":math.sin(radians),f"astro_{planet['name']}_cos":math.cos(radians),f"astro_{planet['name']}_speed":planet['speed']})
    vector.update(astro_phase_sin=math.sin(math.radians(pan['phase_degrees'])),astro_phase_cos=math.cos(math.radians(pan['phase_degrees'])))
    aspects=[]
    for source in planets[:7]:
        # Whole-sign Parashari aspects; node aspects intentionally unspecified.
        offsets={'Mars':(3,6,7),'Jupiter':(4,6,8),'Saturn':(2,6,9)}.get(source['name'],(6,))
        for target in planets[:7]:
            if source['name'] != target['name'] and (target['rashi_index']-source['rashi_index'])%12 in offsets:
                aspects.append(f"{source['name']} → {target['name']}")
    return {'date':day,'sample_time':'15:30 IST','ayanamsha':ayanamsha,'planets':planets,**pan,'drishti':aspects,'features':vector}


def calendar(start, days=30):
    if not available()['available']: return {'status':'unavailable',**available(),'rows':[]}
    rows=[]
    previous=snapshot((start-timedelta(days=1)).isoformat())
    for offset in range(days):
        current=snapshot((start+timedelta(days=offset)).isoformat())
        events=[]
        for old,new in zip(previous['planets'],current['planets']):
            if old['rashi'] != new['rashi']: events.append(f"{new['name']} entered {new['rashi']} since prior sample")
            if old['retrograde'] != new['retrograde']: events.append(f"{new['name']} changed motion since prior sample")
        if current['tithi']==1 and previous['tithi']!=1: events.append('New-moon tithi at sample')
        if current['tithi']==16 and previous['tithi']!=16: events.append('Full-moon boundary passed since prior sample')
        rows.append({**{k:v for k,v in current.items() if k!='features'},'events':events})
        previous=current
    return {'status':'ok',**available(),'rows':rows,'note':'Daily snapshots, not exact event times or a sunrise/location Panchanga. No assumed bullish/bearish effect.'}
