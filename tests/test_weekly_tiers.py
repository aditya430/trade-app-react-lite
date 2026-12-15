"""Four saved-score tiers; existing execution membership stays unchanged."""
import pytest
from app.services.weekly_tiers import weekly_tier


@pytest.mark.parametrize('score,rank,expected',[
    (.15,20,'Leadership'),(.15,21,'Trend'),(.3,None,'Trend'),(.3,0,'Trend'),
    (.149999,1,'Choppy'),(.000001,1,'Choppy'),(0,1,'Noise'),(-.1,1,'Noise'),
    (None,1,None),(True,1,None),('bad',1,None),(float('nan'),1,None),(float('inf'),1,None),
])
def test_shared_tier_boundaries_and_unavailable_inputs(score,rank,expected):
    assert weekly_tier(score,rank)==expected


def test_shortlist_splits_counts_without_changing_long_or_short_membership(monkeypatch):
    from app.services import pnf_breakout_leadership_shortlist as shortlist
    rows=[{'symbol':s,'rank':r,'score':v} for s,r,v in
          [('LEAD',20,.15),('TREND',21,.15),('CHOPPY',22,.1),('NOISE',23,0),('DECLINE',24,-.1),('MISSING',25,None),('BAD',26,True)]]
    monkeypatch.setattr(shortlist,'load_state',lambda:{'generated_reports':{'2026-12-11':{'stocks':rows}}})
    monkeypatch.setattr('app.services.instrument_master.get_equity_fo_underlyings',lambda:[r['symbol'] for r in rows])
    value=shortlist.load_fo_leadership_trend_list()
    assert {r['symbol']:r['tier'] for r in value['stocks']}=={
        'LEAD':'Leadership','TREND':'Trend','CHOPPY':'Choppy','NOISE':'Noise','DECLINE':'Noise'}
    assert value['long_symbols']=={'LEAD','TREND'}
    assert value['short_symbols']=={'CHOPPY','NOISE','DECLINE'}
    assert [value[k] for k in ['leadership_count','trend_count','choppy_count','noise_count']]==[1,1,1,2]


def test_leaving_trend_for_choppy_retains_the_existing_exit_notification(monkeypatch):
    from app.services import pnf_breakout_leadership_shortlist as shortlist,runtime_state
    calls=[];saved=[]
    monkeypatch.setattr(shortlist,'load_fo_leadership_trend_list',lambda:{'date':'2026-12-11','stocks':[{'symbol':'TEST','tier':'Choppy'}]})
    monkeypatch.setattr('app.services.telegram_alert_settings.is_fo_leadership_alerts_enabled',lambda:True)
    monkeypatch.setattr(runtime_state,'get_runtime_state',lambda *a,**k:{'date':'2026-12-04','tiers':{'TEST':'Trend'}})
    monkeypatch.setattr(runtime_state,'set_runtime_state',lambda *a:saved.append(a))
    monkeypatch.setattr('app.services.telegram.send_fo_leadership_exit_alert',lambda **kw:calls.append(kw))
    monkeypatch.setattr('app.services.telegram.send_fo_leadership_entry_alert',lambda **kw:pytest.fail('Choppy cannot trigger an entry alert'))
    shortlist.dispatch_fo_leadership_telegram_alerts()
    assert len(calls)==1 and calls[0]['symbol']=='TEST' and calls[0]['prev_tier']=='Trend'
    assert saved[0][1]['tiers']=={'TEST':'Choppy'}
