"""Terminal presentation only; the Research/execution catalogue is unchanged."""
from .strategy_catalog import BY_ID
from .app_auth import can_access_scanner

MOMENTUM_MEMBERS=('momentum15','cash','cashv2','futuresMomentum','fnoLeadership','leaderPullback21','weeklyMomentum12m')
SCANNERS=(
    ('vcp','VCP',('vcp',)),
    ('momentumLeaders','Momentum Leaders',MOMENTUM_MEMBERS),
    ('leaderPullback21','Leader Pullback to 21 EMA',('leaderPullback21',)),
    ('flagPole','Flag & Pole',('flagPole',)),
    ('high52Breakout','52-week High Breakout',('high52Breakout',)),
    ('athBreakout','ATH Breakout',('athBreakout',)),
)


def allowed(user):
    result=[]
    for identity,name,members in SCANNERS:
        permitted=list(members) if identity in {'flagPole','high52Breakout','athBreakout'} and can_access_scanner(user,'researchTerminal') else [member for member in members if can_access_scanner(user,member)]
        if not permitted:continue
        base=BY_ID.get(permitted[0],BY_ID['futuresMomentum'])
        result.append({'id':identity,'name':name,'group':'cash','members':permitted,
            'terminal':True,'cash_only':True,'chart_instrument':'cash',
            **({'fixed_limit':25} if identity=='momentumLeaders' else {}),
            'chart_timeframe':'1D' if identity=='momentumLeaders' else base['chart_timeframe'],
            'signal_instrument':base['signal_instrument'] if identity!='momentumLeaders' else 'cash'})
    return result
