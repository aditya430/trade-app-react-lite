"""Small isolated correctness replay. Synthetic prices are never performance evidence."""
import copy
from datetime import datetime,timedelta
from dataclasses import replace
from .engine import Settings,IST,evaluate,advance


def fixture(side='CE'):
    now=datetime(2026,11,12,9,30,tzinfo=IST);prev='2026-11-11'
    def bar(at,o,h,l,c):return {'time':at.isoformat(),'open':o,'high':h,'low':l,'close':c,'volume':1000,'vwap':c-1}
    ub=[bar(now.replace(hour=9,minute=m),96,102,95,101) for m in (15,20,25)]
    if side=='PE':
        for b in ub:b.update(open=94,high=95,low=88,close=89,vwap=90)
    history=[bar(now.replace(day=11,hour=13,minute=50)+timedelta(minutes=5*i),80,82,78,80) for i in range(20)]
    ob=history+[bar(now.replace(minute=15),85,86,84,85),bar(now.replace(minute=20),103,105,102,104),bar(now.replace(minute=25),104.5,106,104,105)]
    key='NSE_FO|TEST_'+side;contract={'instrument_key':key,'contract':'TEST NOV '+side,'option_type':side,'expiry':'2026-11-24','strike':105 if side=='CE' else 85,'lot_size':50,'tick_size':.05,'monthly':True}
    q={'bid':104.9,'ask':105,'ltp':105,'bid_qty':10000,'ask_qty':10000,'quoted_at':now.isoformat()}
    s={'kind':'stock','previous_session':prev,'underlying_daily':{'date':prev,'open':94,'high':100,'low':90,'close':95},'underlying_bars':ub,'underlying_quote':{'ltp':101 if side=='CE' else 89,'quoted_at':now.isoformat()},'contracts':[contract],
        'options':{key:{'instrument_key':key,'daily':{'date':prev,'open':75,'high':110,'low':50,'close':80},'bars':ob,'quote':q}}}
    return now,s,key


def tick(snapshot,key,now,price,*,depth=10000):
    s=copy.deepcopy(snapshot);s['underlying_quote']['quoted_at']=now.isoformat()
    s['options'][key]['quote'].update(ltp=price,bid=price,ask=price+.1,bid_qty=depth,ask_qty=depth,quoted_at=now.isoformat())
    return s


def correctness_replay():
    checks=[]
    for side in ('CE','PE'):
        now,s,key=fixture(side);config=replace(Settings(),enabled=True)
        assert evaluate('TEST',s,now,config)['status']=='Armed'
        state=advance({}, {'TEST':s},now,config)
        s=tick(s,key,now+timedelta(seconds=1),106.1)
        state=advance(state,{'TEST':s},now+timedelta(seconds=1),config)
        assert len(state['open_positions'])==1
        position=state['open_positions'][0];lots=position['lots']
        s=tick(s,key,now+timedelta(seconds=2),118)
        state=advance(state,{'TEST':s},now+timedelta(seconds=2),config)
        assert state['open_positions'][0]['remaining_lots']==lots-position['t1_lots']
        s=tick(s,key,now+timedelta(seconds=3),141)
        state=advance(state,{'TEST':s},now+timedelta(seconds=3),config)
        assert not state['open_positions'] and len(state['closed_trades'])==1
        p=state['closed_trades'][0]
        assert sum(f.get('cost',0) for f in p['fills'])==lots*150
        assert abs(sum(f.get('net_pnl',0) for f in p['fills'])-p['realized_pnl'])<1e-8
        again=advance(state,{'TEST':s},now+timedelta(seconds=4),config)
        assert not again['open_positions']
        checks.append(side+' entry, whole-lot split, R3, costs and consumed-signal persistence')
    return {'passed':True,'version':'gap-fibo-v1','checks':checks,'kind':'synthetic correctness only; no return estimate'}
