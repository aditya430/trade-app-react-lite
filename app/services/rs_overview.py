"""RS landing summary: separate percentile ratings from benchmark rotation states."""
from collections import Counter
from app.services.rs_rotation import _phase

STATES=('leading','improving','weakening','lagging','neutral','unavailable')
TRANSITIONS=('leading_to_lagging','lagging_to_leading','new_leading','lost_leading','new_improving','new_lagging')
PERIODS=((1,'1d'),(5,'1w'),(20,'20s'))


def stock_rotation(prices,benchmark,dates,at):
    if at<25:return {'state':'unavailable','rs_20d':None,'momentum_pct':None}
    window=dates[at-25:at+1]
    if any(prices.get(d) is None or benchmark.get(d) is None for d in window):
        return {'state':'unavailable','rs_20d':None,'momentum_pct':None}
    current=(prices[dates[at]]/prices[dates[at-20]])/(benchmark[dates[at]]/benchmark[dates[at-20]])
    prior=(prices[dates[at-5]]/prices[dates[at-25]])/(benchmark[dates[at-5]]/benchmark[dates[at-25]])
    momentum=(current/prior-1)*100
    return {'state':_phase(current,momentum),'rs_20d':current,'momentum_pct':momentum,
            'return_5d_pct':(prices[dates[at]]/prices[dates[at-5]]-1)*100}


def transition_flags(before,after):
    comparable=before in STATES[:-1] and after in STATES[:-1]
    return {name:(None if not comparable else value) for name,value in {
        'leading_to_lagging':before=='leading' and after=='lagging',
        'lagging_to_leading':before=='lagging' and after=='leading',
        'new_leading':after=='leading' and before!='leading',
        'lost_leading':before=='leading' and after!='leading',
        'new_improving':after=='improving' and before!='improving',
        'new_lagging':after=='lagging' and before!='lagging',
    }.items()}


def build_overview(ranking,rotation,histories,benchmarks,*,benchmark='nifty500'):
    from app.relative_strength_api import closes
    cutoff=ranking['as_of'];index={d:p for d,p in closes(benchmarks[benchmark]).items() if d<=cutoff}
    other=closes(benchmarks['nifty50' if benchmark=='nifty500' else 'nifty500'])
    dates=sorted(set(index)&set(other));at=len(dates)-1;stocks=[]
    for r in ranking['rows']:
        prices=closes(histories.get(r['symbol'],[]));current=stock_rotation(prices,index,dates,at)
        row={k:r.get(k) for k in ('symbol','sector','industry','themes','rating','rating_change_1w','trend_health','stage','last_close','history_status','reason')}
        row.update(current)
        for offset,label in PERIODS:
            previous=stock_rotation(prices,index,dates,at-offset)
            row['previous_state_'+label]=previous['state']
            row['changes_'+label]=transition_flags(previous['state'],current['state'])
            window=dates[at-offset:at+1] if at>=offset else []
            row[f'return_{offset}d_pct']=(prices[window[-1]]/prices[window[0]]-1)*100 if window and all(prices.get(d) is not None for d in window) else None
        stocks.append(row)
    stocks.sort(key=lambda r:(r['rating'] is None,-(r['rating'] or 0),r['symbol']))
    valid=sum(r['state']!='unavailable' for r in stocks)
    rated=sum(r['rating'] is not None for r in stocks)
    transitions={}
    for offset,label in PERIODS:
        comparable=sum(r['changes_'+label]['new_leading'] is not None for r in stocks)
        transitions[label]={'comparison_date':dates[at-offset] if at>=offset else None,'comparable_stocks':comparable,
            'unavailable_stocks':len(stocks)-comparable,
            'counts':{key:sum(r['changes_'+label][key] is True for r in stocks) if comparable else None for key in TRANSITIONS}}
    top_groups={};bottom_groups={};rotation_summary={}
    for dimension in ('sector','industry','theme'):
        groups=(rotation or {}).get('groups',{}).get(dimension,[])
        group_rows=[]
        for group in groups:
            row={k:group.get(k) for k in ('name','sector','state','rs_20d','momentum_pct','return_1d_pct','return_5d_pct','return_20d_pct','breadth50_pct','breakout_confirmed','early_watch','count','total_stocks','coverage_pct','strength')}
            for offset,label in PERIODS:
                day=dates[at-offset] if at>=offset else None
                old=next((h for h in group.get('history',[]) if h['date']==day),None)
                # A changed member cohort must not masquerade as rotation.
                previous=old['state'] if old and old.get('cohort')==group.get('cohort') else 'unavailable'
                row['previous_state_'+label]=previous
                row['changes_'+label]=transition_flags(previous,row['state'])
                row['new_breakout_'+label]=bool(row['breakout_confirmed'] and not old.get('breakout_confirmed')) if old and previous!='unavailable' and row['state']!='unavailable' else None
                row['new_early_'+label]=bool(row['early_watch'] and not old.get('early_watch')) if old and previous!='unavailable' and row['state']!='unavailable' else None
            group_rows.append(row)
        eligible=sorted((r for r in group_rows if (r.get('strength') or {}).get('rating') is not None),
                        key=lambda r:(-r['strength']['rating'],r['strength'].get('rank') or 10000,r['name']))
        top_groups[dimension]=eligible[:5]
        bottom_groups[dimension]=sorted(eligible,key=lambda r:(r['strength']['rating'],-(r['strength'].get('rank') or 0),r['name']))[:5]
        available=[r for r in group_rows if r['state']!='unavailable'];counts=Counter(r['state'] for r in group_rows)
        group_transitions={}
        for offset,label in PERIODS:
            comparable=sum(r['changes_'+label]['new_leading'] is not None for r in group_rows)
            group_transitions[label]={'comparison_date':dates[at-offset] if at>=offset else None,
                'comparable_groups':comparable,'unavailable_groups':len(group_rows)-comparable,
                'counts':{key:sum(r['changes_'+label][key] is True for r in group_rows) if comparable else None for key in TRANSITIONS},
                'new_breakouts':sum(r['new_breakout_'+label] is True for r in group_rows) if comparable else None,
                'newly_qualified':sum(r['new_early_'+label] is True for r in group_rows) if comparable else None}
        rotation_summary[dimension]={
            'total':len(groups),'available':len(available),
            'transitions':group_transitions,
            'counts':{state:counts[state] if available or state=='unavailable' else None for state in STATES},
            'new_leading':group_transitions['1d']['counts']['new_leading'],
            'early_recovery':sum(bool(r.get('early_watch')) for r in available) if available else None,
            'newly_improving':group_transitions['1d']['newly_qualified'],
            'breakouts':sum(bool(r.get('breakout_confirmed')) for r in available) if available else None,
            'new_breakouts':group_transitions['1d']['new_breakouts'],
            'improving':[r for r in available if r['state']=='improving'],
            'leading':[r for r in available if r['state']=='leading'],
        }
    return {'as_of':cutoff,'fresh':ranking.get('fresh',False),'expected_session':ranking.get('expected_session'),
            'universe':ranking['universe'],'universe_label':ranking['universe_label'],
            'benchmark':benchmark,'benchmark_label':'Nifty 500' if benchmark=='nifty500' else 'Nifty 50',
            'stocks':stocks,'stock_counts':{'total':len(stocks),'rated':rated,'rotation_available':valid,
                'above_85':sum(r['rating'] is not None and r['rating']>85 for r in stocks) if rated else None,
                'trend_health_5':sum(r['trend_health']==5 for r in stocks) if any(r['trend_health'] is not None for r in stocks) else None,
                **{state:sum(r['state']==state for r in stocks) if valid or state=='unavailable' else None for state in STATES}},
            'transitions':transitions,'top_groups':top_groups,'bottom_groups':bottom_groups,'rotation_summary':rotation_summary,
            'session_periods':[{'sessions':offset,'key':label,'comparison_date':transitions[label]['comparison_date']} for offset,label in PERIODS],
            'rotation_as_of':(rotation or {}).get('as_of'),'comparison_start':(rotation or {}).get('comparison_start'),
            'reference_eligible':ranking.get('reference_eligible'),'reference_total':ranking.get('reference_total'),
            'method':'Ratings retain the fixed Nifty 750 reference. Stock rotation uses 20-session growth relative to the selected benchmark and its five-session momentum, matching the group quadrant definitions. Changes compare exact completed sessions with current membership; missing prices suppress comparisons. Rating >85 is strict, not >=85. Group ratings compare eligible groups within the selected universe and group type. Themes overlap.',
            'warning':ranking.get('warning'),'archive_warning':ranking.get('archive_warning')}
