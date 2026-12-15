"""Shared presentation catalogue. It never enables execution or changes trading rules."""
import json
from pathlib import Path

CATALOG = json.loads((Path(__file__).resolve().parents[1]/'data'/'strategy_catalog.json').read_text())
STRATEGIES = CATALOG['strategies']
BY_ID = {row['id']:row for row in STRATEGIES}
# Private parent/ranking dependency, absent from STRATEGIES and public routes.
BY_ID['fnoLeadership'] = {'id': 'fnoLeadership', 'workspace': 'futures', 'name': 'Weekly Leadership', 'api_path': 'fno-leadership', 'admin_only': False, 'signal_instrument': 'cash', 'execution_instrument': 'futures', 'chart_instrument': 'futures', 'chart_timeframe': '1D', 'cadence': 'weekly', 'max_data_age_seconds': 604800, 'positions': True, 'capabilities': ['watchlist', 'positions', 'closed', 'ledger'], 'load_snapshot': True}
ROUTES = {row['api_path']:row['id'] for row in STRATEGIES if row['api_path']}
if len(BY_ID)!=len(STRATEGIES)+1 or len(ROUTES)!=sum(bool(row['api_path']) for row in STRATEGIES):
    raise ValueError('Strategy IDs and route names must be unique')
# Terminal-only analysis metadata. It is neither a Research strategy nor an
# executable account selection and deliberately has no scanner/trading route.
BY_ID['flagPole'] = {**BY_ID['vcp'],'id':'flagPole','name':'Flag & Pole','positions':False,
                     'api_path':None,'capabilities':['watchlist'],'chart_timeframe':'1D'}
for identity,name in [('high52Breakout','52-week High Breakout'),('athBreakout','ATH Breakout'),('emaScanner','EMA Near & Bounce')]:
    BY_ID[identity] = {**BY_ID['vcp'],'id':identity,'name':name,'positions':False,
                      'api_path':None,'capabilities':['watchlist'],'chart_timeframe':'1D'}
for row in STRATEGIES:
    if row['chart_timeframe'] not in ('1D','1W','5m') or row['chart_instrument'] not in ('cash','futures'):
        raise ValueError('Unsupported shared chart default')


def readiness():
    return {'state':'ready','version':CATALOG['version'],'strategies':len(STRATEGIES)}


def visible(user):
    from .app_auth import can_access_scanner
    return {'version':CATALOG['version'],'strategies':[dict(row) for row in STRATEGIES
        if (not row['admin_only'] or user.get('is_admin')) and can_access_scanner(user,row['id'])]}
