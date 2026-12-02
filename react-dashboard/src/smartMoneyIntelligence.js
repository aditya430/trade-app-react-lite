export const REPORT_FIELDS={
 bulk_block:['symbol','event_time','participant','deal_type','side','quantity','price','available_at','received_at','availability_basis'],
 flow:['event_time','participant_category','market_segment','buy_value','sell_value','net_value','available_at','received_at'],
 holding:['symbol','holder','reporting_period','ownership_pct','prior_period','prior_ownership_pct','change_pp','comparison','source_url','event_time','available_at','received_at'],
 shareholding:['symbol','holder','reporting_period','ownership_pct','prior_period','prior_ownership_pct','change_pp','comparison','source_url','event_time','available_at','received_at'],
};
export const FUTURES_POSITIONING = [
 {id:'long_buildup',label:'Long buildup',inference:'Possible long buildup',formula:'Price ↑ · OI ↑',tone:'positive'},
 {id:'short_buildup',label:'Short buildup',inference:'Possible short buildup',formula:'Price ↓ · OI ↑',tone:'negative'},
 {id:'short_covering',label:'Short covering',inference:'Possible short covering',formula:'Price ↑ · OI ↓',tone:'positive'},
 {id:'long_unwinding',label:'Long unwinding',inference:'Possible long unwinding',formula:'Price ↓ · OI ↓',tone:'negative'},
];
export function futuresPositioningView(futures={},selected='all'){
 const rows=Object.entries(futures).map(([symbol,row])=>({symbol,...row,interpretation:FUTURES_POSITIONING.find(item=>item.inference===row.label)?.id||null}));
 const counts=Object.fromEntries(FUTURES_POSITIONING.map(item=>[item.id,rows.filter(row=>row.interpretation===item.id).length]));
 return {counts,total:rows.length,unclassified:rows.filter(row=>!row.interpretation).length,
  rows:selected==='all'?rows:rows.filter(row=>row.interpretation===selected)};
}
export function optionQuantityStatus(rows=[]){
 const observed=rows.filter(row=>row.volume!=null||row.oi!=null);
 const known=unit=>unit==='units'||unit==='contracts';
 return {observed:observed.length,unverified:observed.filter(row=>(row.volume!=null&&!known(row.volume_unit))||(row.oi!=null&&!known(row.oi_unit))).length};
}
export function activityReadiness(rows=[]){
 const states={confirmed:0,detected:0,unavailable:0},blockers=new Map();
 for(const row of rows){
  if(row.status in states)states[row.status]++;
  const checks=(row.checks||[]).filter(check=>check.passed!==true);
  for(const check of checks)blockers.set(check.label,(blockers.get(check.label)||0)+1);
  if(!checks.length&&row.status==='unavailable'&&row.reason)blockers.set(row.reason,(blockers.get(row.reason)||0)+1);
 }
 return {...states,total:rows.length,blockers:[...blockers].map(([reason,count])=>({reason,count})).sort((a,b)=>b.count-a.count)};
}
export function optionActivityState(rows=[],selection='auto',confirmedOnly=false){
 if(confirmedOnly)return 'confirmed';
 return selection==='auto'?(rows.some(row=>row.status==='confirmed')?'confirmed':'all'):selection;
}
export function recordedOverviewEvidence(diagnostics={}){
 const observed=(row,keys)=>keys.some(key=>row[key]!=null&&typeof row[key]!=='boolean'&&String(row[key]).trim()!==''&&Number.isFinite(Number(row[key])));
 return {
  futures:Object.fromEntries(Object.entries(diagnostics.futures||{}).filter(([,r])=>observed(r,['price_change_pct','oi_change_pct','basis_points','rvol']))),
  options:(diagnostics.intelligence?.options||[]).filter(r=>observed(r,['price','premium_turnover','spread_pct','underlying_change_pct'])),
 };
}
export function participationReadiness(diagnostics={}){
 const interpreted=futuresPositioningView(diagnostics.futures).total-futuresPositioningView(diagnostics.futures).unclassified;
 const checks=new Map(),evaluations=[];
 const addChecks=items=>items.filter(item=>item.passed!==true).forEach(item=>{const key=`${item.passed==null?'Unavailable':'Failed'}: ${item.label}`;checks.set(key,(checks.get(key)||0)+1);});
 const perStock=diagnostics.publication_policy==='per_symbol_v2';
 const ready=perStock?(diagnostics.fresh_symbols||[]).length>0:diagnostics.status==='ready';let confirmedFutures=0,dailyCandidates=0;
 for(const [symbol,row] of Object.entries(diagnostics.futures||{})){
  const confirmed=row.status==='confirmed';if(confirmed)confirmedFutures++;
  const allowed=perStock?row.publication_allowed===true:ready;
  const blocked=(row.checks||[]).filter(item=>item.passed!==true);addChecks(blocked);
  evaluations.push({id:`future:${symbol}`,symbol,type:'Futures positioning',direction:row.direction||'neutral',reading:row.label||'Unavailable',
   state:confirmed?(allowed?'qualified':'blocked_by_coverage'):row.status==='unavailable'?'unavailable':'not_qualified',
   checks:row.checks||[],reason:confirmed?(allowed?'Meets recorded futures checks; consult signal history for the stored event.':diagnostics.reason||'Required source coverage blocks publication.'):
    blocked.length?blocked.map(item=>`${item.passed==null?'Unavailable':'Failed'}: ${item.label}`).join(' · '):row.reason||'Confirmation checks are not recorded for this interpretation.'});
 }
 for(const stock of diagnostics.diagnostics||[])for(const row of stock.diagnostics||[]){
  if(row.candidate)dailyCandidates++;addChecks(row.checks||[]);
  const allowed=perStock?stock.publication_allowed===true:ready;
  const featureBlocked=perStock&&row.coverage!=null&&row.coverage*100<(row.minimum_coverage_pct??80);
  evaluations.push({id:`daily:${stock.symbol}:${row.direction}`,symbol:stock.symbol,type:row.direction==='bullish'?'Accumulation':'Distribution',direction:row.direction,
   reading:row.confirmed?'Confirmed candidate':row.candidate?'Detected candidate':'Entry checks not met',
   state:row.candidate?(!allowed||featureBlocked?'blocked_by_coverage':row.confirmed?'qualified':'detected_candidate'):'not_qualified',checks:row.checks||[],score:row.score,coverage:row.coverage,
   reason:row.candidate?(!allowed?diagnostics.reason||'Required source coverage blocks publication.':featureBlocked?`Feature coverage ${(row.coverage*100).toFixed(0)}% / ${row.minimum_coverage_pct??80}% required. Missing: ${(row.missing_features||[]).map(v=>v.replaceAll('_',' ')).join(', ')||'see source checks'}.`:row.confirmed?'Meets recorded confirmation checks.':'Candidate recorded; breakout or score is not confirmed.'):
    (row.checks||[]).filter(item=>item.passed!==true).map(item=>`${item.passed==null?'Unavailable':'Failed'}: ${item.label}`).join(' · ')||'The required candidate check count was not met.'});
 }
 return {interpreted,confirmedFutures,dailyCandidates,ready,evaluations,blockers:[...checks].map(([reason,count])=>({reason,count})).sort((a,b)=>b.count-a.count)};
}
export function smartMoneyOverviewEvidence(diagnostics={}){
 const futures=Object.fromEntries(Object.entries(diagnostics.futures||{}).filter(([,row])=>row.status==='confirmed'));
 const options=(diagnostics.intelligence?.options||[]).filter(row=>row.status==='confirmed');
 const readiness=participationReadiness(diagnostics);
 const participation=overviewParticipationRows(readiness.evaluations);
 return {futures,options,participation,qualified:participation.filter(row=>row.state==='qualified').length,
  blocked:participation.filter(row=>row.state==='blocked_by_coverage').length};
}
export function overviewParticipationRows(evaluations=[]){
 // Futures already have their own Overview table. Keep distinct daily studies,
 // including when the same stock also has confirmed futures positioning.
 return evaluations.filter(row=>row.id.startsWith('daily:')&&['qualified','blocked_by_coverage'].includes(row.state));
}
export function reportCsv(rows,fields){
 const cell=value=>{let text=value==null?'':String(value);if(/^[\s]*[=+\-@]/.test(text)&&typeof value!=='number')text="'"+text;return '"'+text.replaceAll('"','""')+'"';};
 return '\ufeff'+[fields.map(cell).join(','),...rows.map(row=>fields.map(key=>cell(row[key])).join(','))].join('\r\n');
}
export function saveCsv(filename,csv){const url=URL.createObjectURL(new Blob([csv],{type:'text/csv;charset=utf-8'}));const a=document.createElement('a');a.href=url;a.download=filename;a.click();URL.revokeObjectURL(url);}
