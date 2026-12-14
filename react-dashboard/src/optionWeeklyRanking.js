export const WEEKLY_RANKING_KEYS=['weekly_tier','weekly_score','weekly_ranking_date'];
export function optionWeeklyColumns(keys){
 const rest=keys.filter(key=>!WEEKLY_RANKING_KEYS.includes(key)),at=rest.indexOf('symbol');
 return [...rest.slice(0,at+1),...WEEKLY_RANKING_KEYS,...rest.slice(at+1)];
}
export function optionWeeklyHeader(key,watchlist=false){
 const label={weekly_tier:'Weekly tier',weekly_score:'Weekly score',weekly_ranking_date:'Ranking week'}[key];
 return label?`${label}${watchlist?'':' at entry'}`:null;
}
export function weeklyRankingValue(row,key,watchlist=false){
 const value=row[key];
 if(value==null||value==='')return key==='weekly_tier'?(watchlist?'Unavailable':'Not recorded'):'—';
 if(key==='weekly_score')return Number.isFinite(Number(value))?Number(value).toLocaleString('en-IN',{maximumFractionDigits:4}):'—';
 if(key==='weekly_ranking_date')return /^\d{4}-\d{2}-\d{2}$/.test(value)?new Date(`${value}T00:00:00+05:30`).toLocaleDateString('en-IN',{timeZone:'Asia/Kolkata',day:'2-digit',month:'short',year:'numeric'}):'—';
 return `${value}${row.weekly_ranking_status==='stale'?' · stale':''}`;
}
