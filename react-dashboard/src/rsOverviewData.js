export const rotationLabels={leading:'Leading',improving:'Improving',weakening:'Weakening',lagging:'Lagging',neutral:'Neutral',unavailable:'Unavailable'};
export const transitionLabels={leading_to_lagging:'Leading → Lagging',lagging_to_leading:'Lagging → Leading',new_leading:'Newly Leading',lost_leading:'Lost leadership',new_improving:'Newly Improving',new_lagging:'Newly Lagging'};
export const overviewPeriods=[{key:'1d',sessions:1,label:'1 session'},{key:'1w',sessions:5,label:'5 sessions'},{key:'20s',sessions:20,label:'20 sessions'}];
export function overviewStocks(rows,view='above85',period='1d',query=''){
 const text=query.trim().toLowerCase();
 return rows.filter(row=>(!text||`${row.symbol} ${row.sector} ${row.industry}`.toLowerCase().includes(text))&&(
  view==='all'||view==='above85'&&row.rating!=null&&row.rating>85||view==='trend5'&&row.trend_health===5||
  view in rotationLabels&&row.state===view||row[`changes_${period}`]?.[view]===true))
  .sort((a,b)=>(b.rating??-Infinity)-(a.rating??-Infinity)||a.symbol.localeCompare(b.symbol));
}
export function overviewCsv(rows,meta,period){
 const sessions=overviewPeriods.find(p=>p.key===period)?.sessions??5;
 const fields=['as_of','universe','benchmark','review_sessions','comparison_date','symbol','sector','industry','rating','rating_change_1w','trend_health','stage','last_close','state',`previous_state_${period}`,'rs_20d','momentum_pct',`return_${sessions}d_pct`];
 meta={...meta,review_sessions:sessions,comparison_date:meta.transitions?.[period]?.comparison_date};
 const cell=v=>'"'+String(v??'').replaceAll('"','""')+'"';
 return '\uFEFF'+[fields,...rows.map(r=>fields.map(k=>r[k]??meta[k]))].map(r=>r.map(cell).join(',')).join('\r\n');
}
