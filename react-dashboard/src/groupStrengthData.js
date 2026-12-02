export const groupLabels={sector:'Sectors',industry:'Industries',theme:'Themes'};
export const strengthTone=value=>value==null?'muted':value>0?'positive':value<0?'negative':'muted';
export const groupStrengthFields=['name','kind','rating','rank','eligible_groups','rating_change_1d','rating_change_1w','rank_change_1d','rank_change_1w','comparison_date_1d','comparison_date_1w','weighted_score_pct','return_63','return_126','return_189','return_252','count','total_stocks','coverage_pct','cohort','members','reason','change_reason_1d','change_reason_1w'];
export function groupStrengthRows(rows,query='',sort='rating'){
  return rows.filter(r=>!query||`${r.name} ${r.sector||''}`.toLowerCase().includes(query.toLowerCase()))
    .sort((a,b)=>(sort==='name'?a.name.localeCompare(b.name):sort==='rank'?(a.rank??Infinity)-(b.rank??Infinity):(b[sort]??-Infinity)-(a[sort]??-Infinity))||a.name.localeCompare(b.name));
}
export function groupStrengthCsv(rows,meta){
  const fields=[...Object.keys(meta),...groupStrengthFields];
  const value=(r,key)=>key.startsWith('return_')?r.returns?.[key.slice(7)]:key==='members'?(r.members||[]).join(' | '):meta[key]??r[key];
  const cell=v=>'"'+String(v??'').replaceAll('"','""')+'"';
  return '\uFEFF'+[fields,...rows.map(r=>fields.map(key=>value(r,key)))].map(row=>row.map(cell).join(',')).join('\r\n');
}
