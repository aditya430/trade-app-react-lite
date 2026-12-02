"""Small selected-candidate replay journal in the existing PostgreSQL archive."""
import copy
import hashlib
import json
from .engine import stamp

_SEEN={}


def record(inputs,selected,now,holidays=(),history_limit=65):
    if not selected:return
    from app.services.market_archive.capture import capture
    updates={};quotes={};day=now.date().isoformat()
    for symbol in sorted(selected):
        s=inputs.get(symbol,{})
        base={'holidays':list(holidays),'cash_key':s.get('cash_key'),'daily':s.get('daily',[])[-history_limit:],
              'bars15':s.get('bars15',[])[-history_limit:],'contracts':s.get('contracts',[])}
        fingerprint=hashlib.sha256(json.dumps(base,sort_keys=True).encode()).hexdigest()
        if _SEEN.get((day,symbol))!=fingerprint:updates[symbol]=base;_SEEN[(day,symbol)]=fingerprint
        tokens={c['instrument_key'] for c in s.get('contracts',[])}|set(s.get('replay_held_keys',[]))
        quotes[symbol]={'cash_quote':s.get('cash_quote',{}),
                        'option_quotes':{k:v for k,v in s.get('option_quotes',{}).items() if k in tokens}}
    capture('strategy_replay',{'schema':1,'observed_at':now.isoformat(),'active_symbols':sorted(selected),
                              'updates':updates,'quotes':quotes},dataset='price-action-options',
            event_at=now,observed_at=now,context={'coverage':'selected candidates and held exact contracts only'})
    for key in list(_SEEN):
        if key[0]!=day:_SEEN.pop(key,None)


def frames(start,end):
    from app.services.market_archive.reader import search,details
    events=[];cursor=None
    while True:
        page=search(kind='strategy_replay',dataset='price-action-options',start=start,end=end,before=cursor,limit=500)
        events+=page['events'];cursor=page['next_cursor']
        if not cursor:break
        if len(events)>50000:raise ValueError('Select a smaller recorded replay period (50,000-observation limit)')
    cache={}
    for event in sorted(events,key=lambda e:(e['received_at'],e['event_id'])):
        value=details(event['event_id'])['payload'];cache.update(value.get('updates',{}));snapshots={}
        for symbol in value.get('active_symbols',[]):
            snapshots[symbol]={**copy.deepcopy(cache.get(symbol,{})),**value.get('quotes',{}).get(symbol,{})}
        yield stamp(value['observed_at']),snapshots
