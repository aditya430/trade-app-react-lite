"""Canonical active-candle requests and V3's bounded retrieval windows.

Legacy strategy callers keep their interface; all actual active-candle HTTP
requests use V3. Expired-contract research retains its separate V2 identity.

Limits: https://upstox.com/developer/api-documentation/v3/get-historical-candle-data/
"""
from datetime import date, timedelta
import re
from urllib.parse import quote, unquote


class CandleResponseError(ValueError):
    """A safe, actionable provider-response diagnostic without URLs or secrets."""


def parse_request(path):
    native = re.fullmatch(r'/(?:v3/)?historical-candle/(?P<live>intraday/)?(?P<key>[^/]+)/(?P<unit>minutes|hours|days|weeks|months)/(?P<number>\d+)(?:/(?P<last>\d{4}-\d{2}-\d{2})/(?P<first>\d{4}-\d{2}-\d{2}))?', path)
    if native:
        value = native.groupdict(); number = int(value['number'])
        unit = value['unit']
        if number < 1 or unit == 'minutes' and number > 300 or unit == 'hours' and number > 5 or unit in {'days','weeks','months'} and number != 1:
            return None
        interval = f'{number}minute' if unit == 'minutes' else f'{number}hour' if unit == 'hours' else {'days':'day','weeks':'week','months':'month'}[unit]
        return {**value, 'number':number, 'interval':interval, 'key':unquote(value['key']), 'expired':False, 'version':'v3'}
    legacy = re.fullmatch(r'/(?P<expired>expired-instruments/)?historical-candle/(?P<live>intraday/)?(?P<key>[^/]+)/(?P<interval>\d+minute|\d+hourly|day|daily|week|month)(?:/(?P<last>\d{4}-\d{2}-\d{2})/(?P<first>\d{4}-\d{2}-\d{2}))?', path)
    if not legacy:return None
    value = legacy.groupdict(); interval = value['interval']
    if interval.endswith('minute'):unit,number='minutes',int(interval[:-6])
    elif interval.endswith('hourly'):unit,number='hours',int(interval[:-6])
    else:unit,number={'day':'days','daily':'days','week':'weeks','month':'months'}[interval],1
    return {**value, 'key':unquote(value['key']), 'unit':unit, 'number':number,
            'interval':'day' if interval=='daily' else interval, 'expired':bool(value['expired']), 'version':'v2'}


def request_plans(path):
    value = parse_request(path)
    if not value or value['expired']:return [(path,None)]
    root = f"/historical-candle/{'intraday/' if value['live'] else ''}{quote(value['key'],safe='')}/{value['unit']}/{value['number']}"
    if value['live']:return [(root,'v3')]
    if not value['first'] or not value['last']:return [(path,None)]
    first,last=date.fromisoformat(value['first']),date.fromisoformat(value['last'])
    if first>last:raise ValueError('Historical candle start must not follow its end')
    # Stay inside the documented month / quarter / decade retrieval limits.
    if value['unit']=='minutes':days=28 if value['number']<=15 else 84
    elif value['unit']=='hours':days=84
    elif value['unit']=='days':days=3650
    else:days=None
    plans=[];cursor=first
    while cursor<=last:
        end=min(last,cursor+timedelta(days=days-1)) if days else last
        plans.append((f'{root}/{end}/{cursor}','v3'));cursor=end+timedelta(days=1)
    return plans
