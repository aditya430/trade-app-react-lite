"""Shared daily-history reads and bounded executable quotes outside page requests."""
from datetime import datetime
import threading

from .engine import IST, Settings, prepare, position_settings
from . import history as reference_history

_LOCK = threading.Lock()
_PREPARED = {}


def load_inputs(state, now, c):
    from dataclasses import asdict
    from app.services.upstox_client import UpstoxClient
    from app.services.monthly_options_data import market_calendar
    from app.services.cash_daily_history import load_daily_history
    from app.services.daily_trend.data import catalogue, quotes, _CATALOGUE_ISSUES
    client = UpstoxClient()
    if not client.is_authenticated(): raise ValueError('Market data login required')
    calendar_ok = True
    try: holidays = market_calendar(client, now)
    except Exception: holidays = set(); calendar_ok = False
    if now.weekday() >= 5 or now.date().isoformat() in holidays: return {}, {}, False, holidays
    shared = load_daily_history(); meta = {}
    try: meta = catalogue(now.date().isoformat()) if calendar_ok else {}
    except Exception: calendar_ok = False
    review = {}; data_errors = []
    if calendar_ok:
        from app.services.daily_trend.engine import previous_session
        previous=previous_session(now.date(),holidays)
        ref=reference_history.reference(c.market_nifty500)
        payload=reference_history.load(c.market_nifty500)
        progress=reference_history.request_refresh(now,previous,c.market_nifty500,meta,shared)
        frozen_payloads={}
        for p in state.get('open_positions',[]):
            frozen=position_settings(p['parameters'])
            if frozen.market_nifty500!=c.market_nifty500:
                reference_history.request_refresh(now,previous,frozen.market_nifty500,meta,shared)
                frozen_payloads[frozen.market_nifty500]=reference_history.load(frozen.market_nifty500)
        key = (now.date().isoformat(), payload.get('updated_at'), tuple(asdict(c).values()),
               tuple(sorted(meta)),tuple((k,v.get('updated_at')) for k,v in sorted(frozen_payloads.items())),
               tuple(sorted({p['settings_version'] for p in state.get('open_positions', [])})))
        with _LOCK:
            if key not in _PREPARED:
                histories=payload.get('histories',{})
                universe=sorted(meta) if c.market_nifty500 else sorted(set(meta)&set(ref['symbols']))
                try:
                    if not universe: raise ValueError('Current stock F&O universe unavailable')
                    review=prepare(histories,payload.get('index_history',[]),universe,now,c,holidays,breadth_universe=ref['symbols'])
                except ValueError as exc:
                    review={'ranking':[], 'evaluations':[], 'market_gate':{'benchmark':ref['name'],'available':False,'reason':str(exc)},
                            'data_errors':[{'symbol':ref['name'],'reason':str(exc)}]}
                review['position_gates']={}
                for p in state.get('open_positions',[]):
                    frozen=position_settings(p['parameters'])
                    if asdict(frozen)==asdict(c) or p['settings_version'] in review['position_gates']:continue
                    fref=reference_history.reference(frozen.market_nifty500)
                    fp=frozen_payloads.get(frozen.market_nifty500,payload)
                    try:
                        prepared=prepare(fp.get('histories',{}),fp.get('index_history',[]),universe,now,frozen,holidays,breadth_universe=fref['symbols'])
                        review['position_gates'][p['settings_version']]=prepared['market_gate']
                    except ValueError:review['position_gates'][p['settings_version']]={}
                review['data_errors']=review.get('data_errors',[])+list(_CATALOGUE_ISSUES.get(now.date().isoformat(),[]))
                review['source']={'benchmark':ref['name'],'instrument_key':ref['instrument_key'],
                    'constituent_source':ref['source'],'reference_members':len(ref['symbols']),
                    'history_updated_at':payload.get('updated_at'),'through':payload.get('through')}
                _PREPARED.clear();_PREPARED[key]=review
            review=dict(_PREPARED[key])
        review['history_status']=progress
        if not review.get('market_gate',{}).get('available'):
            review['data_errors']=list(review.get('data_errors',[]))+[{'symbol':'History refresh','reason':progress['message']}]
    else:
        data_errors.append({'symbol':'Market', 'reason':'Exchange calendar/catalog unavailable; ranking and rollover paused'})
    wanted = {r['symbol'] for r in review.get('ranking', [])[:c.max_positions]} | {p['symbol'] for p in state.get('open_positions', [])}
    inputs = {s:{'contracts':list(meta.get(s, {}).get('contracts', [])), 'quotes':{}} for s in wanted}
    keys = set()
    for p in state.get('open_positions', []):
        inputs[p['symbol']]['contracts'] = sorted({r['instrument_key']:r for r in inputs[p['symbol']]['contracts']+[p['contract']]}.values(), key=lambda r:r['expiry'])
        keys.add(p['futures_instrument_key'])
    for snap in inputs.values(): keys.update(r['instrument_key'] for r in snap['contracts'][:2])
    if now.hour*60+now.minute >= 555:
        observed = quotes(client, keys)
        for snap in inputs.values(): snap['quotes'] = {r['instrument_key']:observed.get(r['instrument_key'], {}) for r in snap['contracts']}
    if not calendar_ok:
        # Fresh executable marks and explicit pending exits remain possible;
        # calendar-sensitive entry/roll actions have no candidate contracts.
        for snap in inputs.values(): snap['contracts'] = []
        review = {'data_errors':data_errors, 'market_gate':{}, 'ranking':[], 'evaluations':[]}
    return inputs, review, True, holidays
