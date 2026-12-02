"""Isolated, after-cost setup comparisons. No live ledger writes or alerts."""
import copy
import csv
import io
import json
import math
import uuid
from collections import Counter,defaultdict
from dataclasses import asdict,replace
from datetime import datetime,timedelta
from pathlib import Path

from .engine import IST,defaults,stamp,ident
from .price_action import SETUPS,SWITCHES,VERSION,patterns,clean,advance

ROOT=Path(__file__).resolve().parents[3]/'data'/'price_action_research'
BUILTIN=Path(__file__).resolve().parents[2]/'data'/'research'/'price_action'
BASE_LIMITATIONS=[
 'Objective price-action approximations; not the channel’s verified scanner or verified fills.',
 'Current F&O universe creates survivorship bias. Missing source bars remain missing.',
 'Each setup/profile comparison has independent identical capital and capacity; combined results enforce shared limits.',
]


def metrics(trades,curve,capital):
    pnls=[r['net_pnl'] for r in trades if r.get('status')=='closed'];gp=sum(max(0,v) for v in pnls);gl=-sum(min(0,v) for v in pnls)
    peak=capital;dd=0
    for r in curve:peak=max(peak,r['equity']);dd=min(dd,(r['equity']/peak-1)*100)
    ending=curve[-1]['equity'] if curve else capital
    years=(stamp(curve[-1]['time'])-stamp(curve[0]['time'])).total_seconds()/(365.25*86400) if len(curve)>1 else 0
    annual=[];prior=capital
    for year in sorted({r['time'][:4] for r in curve}):
        closing=[r['equity'] for r in curve if r['time'].startswith(year)][-1]
        annual.append({'year':year,'net_pnl':closing-prior,'return_pct':(closing/prior-1)*100 if prior>0 else None,'closing_equity':closing});prior=closing
    return {'trades':len(pnls),'win_rate_pct':sum(v>0 for v in pnls)/len(pnls)*100 if pnls else None,
            'profit_factor':gp/gl if gl else None,'profit_factor_note':'No losing closed trades' if gp and not gl else None,
            'expectancy':sum(pnls)/len(pnls) if pnls else None,'return_pct':(ending/capital-1)*100,
            'cagr_pct':((ending/capital)**(1/years)-1)*100 if years>=1 and ending>0 else None,
            'max_drawdown_pct':dd,'costs':sum(r.get('cost',0) for r in trades),'ending_equity':ending,
            'unresolved_positions':sum(r.get('status')!='closed' for r in trades),'annual':annual}


def cash_replay(histories,profile,c,*,setup_key=None,start=None,end=None,slippage_pct=.05,turnover_cost_pct=.1,prepared=None):
    """Fully reserved directional underlying-price proxy, equal share allocations.

    Cash-price bearish carry is hypothetical short exposure, not an executable
    overnight cash short. It does not model option premium, theta, IV or depth.
    """
    histories={s:clean(b) for s,b in histories.items() if b}
    moments=sorted({b['time'] for rows in histories.values() for b in rows if (not start or b['time'][:10]>=start) and (not end or b['time'][:10]<=end)})
    if not moments or not any(len(rows)>c.pa_lookback for rows in histories.values()):return {'profile':profile,'setup_key':setup_key,'status':'unavailable','message':'No completed source candles in this period; no zero return implied','metrics':None,'trades':[],'equity_curve':[]}
    indexed={s:{b['time']:i for i,b in enumerate(rows)} for s,rows in histories.items()}
    opened={};pending={};trades=[];curve=[];cash=c.initial_capital;blocked=Counter();entries_day=Counter();symbol_days=set()
    slip=slippage_pct/100
    def fee(entry,exit,qty):return c.brokerage_per_lot*(1+c.gst_pct/100)+(entry+exit)*qty*turnover_cost_pct/100
    def close(s,b,raw,reason):
        nonlocal cash
        p=opened.pop(s);exit=raw*(1-slip*p['direction']);gross=(exit-p['entry_price'])*p['quantity']*p['direction'];fees=fee(p['entry_price'],exit,p['quantity'])
        p.update(status='closed',exit_at=b['time'],exit_price=exit,exit_reason=reason,gross_pnl=gross,cost=fees,net_pnl=gross-fees)
        cash+=p['reserved']+p['net_pnl'];trades.append(p)
    for t in moments:
        for s in sorted(histories):
            i=indexed[s].get(t)
            if i is None:continue
            rows=histories[s];b=rows[i];day=t[:10];dts=stamp(t)
            if s in opened:
                p=opened[s];d=p['direction'];p['mark']=b['close'];p['bars_held']+=1
                p['holding_days'].add(day)
                stop_touch=b['low']<=p['cash_stop'] if d==1 else b['high']>=p['cash_stop']
                target_touch=b['high']>=p['cash_target'] if d==1 else b['low']<=p['cash_target']
                if stop_touch:close(s,b,min(b['open'],p['cash_stop']) if d==1 else max(b['open'],p['cash_stop']),'stop_first')
                elif target_touch:close(s,b,max(b['open'],p['cash_target']) if d==1 else min(b['open'],p['cash_target']),'target')
                elif profile=='intraday' and (day!=p['entry_at'][:10] or dts.hour*60+dts.minute>=c.flat_minute-15):close(s,b,b['close'],'intraday_square_off')
                elif profile=='positional' and len(p['holding_days'])>c.max_holding_sessions:close(s,b,b['close'],'holding_limit')
            signal=pending.pop(s,None)
            if signal and s not in opened:
                d=1 if signal['side']=='CE' else -1;trigger=signal['trigger']
                touched=b['high']>trigger if d==1 else b['low']<trigger
                if touched:
                    raw=max(b['open'],trigger) if d==1 else min(b['open'],trigger)
                    allowed=abs(raw/trigger-1)*100<=c.entry_drift_pct
                    if len(opened)>=c.max_positions:blocked['capacity']+=1
                    elif entries_day[day]>=c.max_entries_per_day or (s,day) in symbol_days:blocked['session_limit']+=1
                    elif not allowed:blocked['gap_drift']+=1
                    else:
                        equity=cash+sum(p['reserved']+(p['mark']-p['entry_price'])*p['quantity']*p['direction']-fee(p['entry_price'],p['mark'],p['quantity']) for p in opened.values())
                        entry=raw*(1+slip*d);budget=min(cash,equity/c.max_positions);qty=int(max(0,budget-c.brokerage_per_lot*(1+c.gst_pct/100))/(entry*(1+2*turnover_cost_pct/100)))
                        reserved=qty*entry
                        if qty<1 or reserved+fee(entry,entry,qty)>cash:blocked['funding']+=1
                        elif (entry-signal['cash_stop'])*d<=0 or (signal['cash_target']-entry)*d<=0:blocked['levels']+=1
                        else:
                            p={'trade_id':ident(VERSION,profile,signal['setup_key'],s,t),'symbol':s,'setup_key':signal['setup_key'],
                               'setup':SETUPS[signal['setup_key']],'profile':profile,'side':signal['side'],'direction':d,'status':'open',
                               'signal_time':signal['signal_time'],'entry_at':t,'entry_price':entry,'quantity':qty,'reserved':reserved,
                               'cash_stop':signal['cash_stop'],'cash_target':signal['cash_target'],'mark':b['close'],
                               'bars_held':0,'holding_days':{day},'execution_basis':'underlying candle approximation; not an option fill'}
                            opened[s]=p;cash-=reserved;entries_day[day]+=1;symbol_days.add((s,day))
                            # OHLC does not disclose pre/post-trigger order. Use
                            # stop-first when entry and stop can share a candle;
                            # never credit a same-entry-bar target.
                            if b['low']<=p['cash_stop'] if d==1 else b['high']>=p['cash_stop']:close(s,b,p['cash_stop'],'entry_bar_stop_first')
                else:blocked['trigger_expired']+=1
            if s in opened:continue
            if profile=='intraday' and not c.entry_start_minute<=dts.hour*60+dts.minute+15<c.entry_end_minute:continue
            if i<c.pa_lookback:continue
            found=prepared.get((s,t)) if prepared is not None else patterns(rows[max(0,i-c.pa_lookback):i+1],c)
            candidates=[(k,r) for k,r in (found or {}).items() if r['qualified'] and getattr(c,SWITCHES[k]) and (setup_key is None or k==setup_key)]
            if candidates:
                k,r=candidates[0];pending[s]={**r,'setup_key':k,'signal_time':t}
        equity=cash+sum(p['reserved']+(p['mark']-p['entry_price'])*p['quantity']*p['direction']-fee(p['entry_price'],p['mark'],p['quantity']) for p in opened.values())
        curve.append({'time':t,'equity':equity,'open_positions':len(opened)})
    for s,p in opened.items():
        gross=(p['mark']-p['entry_price'])*p['quantity']*p['direction'];fees=fee(p['entry_price'],p['mark'],p['quantity'])
        p.update(gross_pnl=gross,cost=fees,net_pnl=gross-fees);trades.append(p)
    for p in trades:p['holding_days']=sorted(p['holding_days'])
    return {'profile':profile,'setup_key':setup_key,'setup':SETUPS.get(setup_key,'Combined'),
            'status':'evaluated_cash_proxy','metrics':metrics(trades,curve,c.initial_capital),
            'source_period':{'start':moments[0][:10],'end':moments[-1][:10]},
            'blocked':dict(blocked),'trades':trades,'equity_curve':curve}


def compare_cash(histories,c=None,*,profile='positional',start=None,end=None,progress=lambda x:None,daily_context=None):
    c=c or defaults('price_action');histories={s:clean(rows) for s,rows in histories.items()};prepared={}
    if profile=='intraday':
        histories={s:rows for s,rows in histories.items() if len((daily_context or {}).get(s,[]))>=c.pa_lookback}
    for n,(s,rows) in enumerate(sorted(histories.items())):
        for i in range(c.pa_lookback,len(rows)):
            if (start and rows[i]['time'][:10]<start) or (end and rows[i]['time'][:10]>end):continue
            context=[b for b in (daily_context or {}).get(s,[]) if b['time'][:10]<rows[i]['time'][:10]][-c.pa_lookback-1:] if daily_context else ()
            if profile=='intraday' and len(context)<c.pa_lookback:continue
            found=patterns(rows[i-c.pa_lookback:i+1],c,context)
            if any(r['qualified'] for r in found.values()):prepared[(s,rows[i]['time'])]=found
        progress({'phase':'patterns','done':n+1,'total':len(histories)})
    return [cash_replay(histories,profile,c,setup_key=k,start=start,end=end,prepared=prepared) for k in [*SETUPS,None]]


def replay_options(frames,c=None):
    """Replay timestamped snapshots through the SAME live decision lifecycle."""
    c=c or defaults('price_action');frames=list(frames);results=[]
    for profile in ('intraday','positional'):
        for setup in SETUPS:
            settings=replace(c,enabled=True,kill_switch=False,pa_intraday=profile=='intraday',pa_positional=profile=='positional',
                             **{v:k==setup for k,v in SWITCHES.items()})
            state={};curve=[];available=0
            for now,snapshots in frames:
                available+=sum(bool(s.get('option_quotes')) for s in snapshots.values())
                state=advance(state,snapshots,now,settings,holidays=next(iter(snapshots.values()),{}).get('holidays',()))
                curve.append({'time':now.isoformat(),'equity':state.get('equity',c.initial_capital)})
            trades=state.get('closed_trades',[])+state.get('open_positions',[])
            diagnostics=Counter(reason for r in state.get('setups',{}).values() for reason in r.get('reasons',[]))
            score=metrics(trades,curve,c.initial_capital) if trades else None
            if score:
                score['cagr_pct']=None
                score['cagr_note']='Sampled option observations do not establish a complete-period portfolio CAGR'
            results.append({'profile':profile,'setup_key':setup,'setup':SETUPS[setup],
                            'status':'evaluated_sampled_options' if trades else 'unavailable_no_fills',
                            'metrics':score,'trades':trades,'equity_curve':curve,
                            'diagnostics':dict(diagnostics),'observed_option_frames':available,
                            'message':None if trades else 'No executable recorded fills; no zero return implied'})
    return results


def csv_text(rows):
    if not rows:return ''
    keys=list(dict.fromkeys(k for row in rows for k in row));output=io.StringIO();w=csv.DictWriter(output,keys);w.writeheader()
    for row in rows:w.writerow({k:json.dumps(v,ensure_ascii=False) if isinstance(v,(list,dict)) else v for k,v in row.items()})
    return output.getvalue()


def save(result,root=ROOT):
    run=result.setdefault('run_id',uuid.uuid4().hex);directory=Path(root)/run;directory.mkdir(parents=True,exist_ok=False)
    result.setdefault('created_at',datetime.now(IST).isoformat());result.setdefault('version',VERSION)
    result.setdefault('limitations',BASE_LIMITATIONS)
    (directory/'result.json').write_text(json.dumps(result,allow_nan=False,ensure_ascii=False))
    (directory/'trades.csv').write_text(csv_text([{'comparison':r.get('setup_key') or 'combined',**p} for r in result['results'] for p in r['trades']]))
    (directory/'equity.csv').write_text(csv_text([{'profile':r['profile'],'comparison':r.get('setup_key') or 'combined',**p} for r in result['results'] for p in r['equity_curve']]))
    overview=copy.deepcopy(result)
    for r in overview['results']:r.pop('trades',None);r.pop('equity_curve',None)
    (directory/'overview.json').write_text(json.dumps(overview,allow_nan=False,ensure_ascii=False))
    return overview


def summary(run=None):
    if run and (len(run)!=32 or any(c not in '0123456789abcdef' for c in run)):raise ValueError('Invalid research run')
    directories=[ROOT/run] if run else sorted((p for p in ROOT.glob('*') if p.is_dir()),key=lambda p:p.stat().st_mtime,reverse=True)
    for directory in directories:
        p=directory/'overview.json'
        if p.is_file():return json.loads(p.read_text())
    from app.services.runtime_state import get_runtime_state
    saved_id=run or (get_runtime_state('price_action_research_latest',{}) or {}).get('run_id')
    if saved_id:
        saved=get_runtime_state('price_action_research_run:'+saved_id,{}) or {}
        if saved.get('run_id')==saved_id:
            result=copy.deepcopy(saved)
            for row in result.get('results',[]):row.pop('trades',None);row.pop('equity_curve',None)
            return result
    bundled=BUILTIN/'overview.json'
    if bundled.is_file():
        value=json.loads(bundled.read_text())
        if not run or value['run_id']==run:return value
    return {'status':'not_run','results':[]}
