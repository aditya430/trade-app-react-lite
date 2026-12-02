import {RS_BENCHMARKS} from './rsBenchmarks.js';
export function strengthRows(rows,{query='',sector='',industry='',theme='',minimum='',stage='',sort='rating',drillFilter=''}={}){
  return rows.filter(r=>(!query||`${r.symbol} ${r.sector} ${r.industry} ${(r.themes||[]).join(' ')}`.toLowerCase().includes(query.toLowerCase()))&&(!sector||r.sector===sector)&&(!industry||r.industry===industry)&&(!theme||(r.themes||[]).includes(theme))&&(!stage||r.stage===stage)&&(minimum===''||(r.rating!=null&&r.rating>=Number(minimum)))&&(drillFilter!=='above1'||r.rs_ratio>1)&&(drillFilter!=='available'||r.comparison_status==='Available')&&(!drillFilter?.symbols||drillFilter.symbols.includes(r.symbol))&&(!drillFilter?.theme||(r.themes||[]).includes(drillFilter.theme)))
    .sort((a,b)=>((b[sort]??-Infinity)-(a[sort]??-Infinity))||((b.weighted_score_pct??-Infinity)-(a.weighted_score_pct??-Infinity))||a.symbol.localeCompare(b.symbol));
}
export function strengthComparisonPath(start,asOf,universe){
  if(!/^\d{4}-\d{2}-\d{2}$/.test(start||'')||!/^\d{4}-\d{2}-\d{2}$/.test(asOf||'')||start>=asOf)return null;
  return `/scanners/relative-strength?${new URLSearchParams({start,end:asOf,universe})}`;
}
export function combineStrengthStocks(rankings,comparison,asOf,universe,{pending=false,error=''}={}){
  // Never attach a ratio calculated for a different end date or universe.
  const ready=!!comparison&&comparison.end_date===asOf&&comparison.universe===universe;
  const peers=new Map((ready?comparison.rows:[]).map(row=>[row.symbol,row]));
  return rankings.map(rank=>{
    const peer=peers.get(rank.symbol);
    const ratios=Object.fromEntries(RS_BENCHMARKS.map(({key})=>['rs_'+key+'_ratio',peer?.['rs_'+key+'_pct']==null?null:1+peer['rs_'+key+'_pct']/100]));
    return {...peer,...rank,...ratios,rs_ratio:peer?.rs_ratio,comparison_status:peer?.status??(pending?'Loading comparison…':error?'Comparison unavailable':ready?'No saved stock comparison':'Unavailable')};
  });
}
export function rankingCsv(rows,meta){
  const keys=['as_of','model_version','reference_eligible','symbol','sector','industry','themes','rating','rating_change_1w','rating_change_1m','history_status','weighted_score_pct','return_3m','return_6m','return_9m','return_12m','stage','stage_since','trend_health','extension_pct','from_high_pct','sma50','sma150','last_close','rs_nifty50_3m','rs_nifty500_3m','reason','change_1w_source','change_1m_source','comparison_start','comparison_end','stock_return_pct','rs_ratio','rs_nifty50_pct','rs_nifty500_pct','rs_nifty500_ratio','rs_vs_sector','rs_vs_industry','industry_peer_count','start_price','end_price','classification_status','comparison_status',...RS_BENCHMARKS.filter(b=>!['nifty50','nifty500'].includes(b.key)).flatMap(({key})=>['rs_'+key+'_ratio','rs_'+key+'_pct','excess_'+key+'_pp',key+'_comparison_status'])];
  const cell=v=>'"'+String(v??'').replaceAll('"','""')+'"';
  return '\uFEFF'+[keys,...rows.map(r=>keys.map(k=>k.startsWith('return_')?r.returns?.[{'return_3m':'63','return_6m':'126','return_9m':'189','return_12m':'252'}[k]]:k==='themes'?(r.themes||[]).join(' | '):k.endsWith('_comparison_status')?r.benchmark_status?.[k.replace('_comparison_status','')]:r[k]??meta[k]))].map(r=>r.map(cell).join(',')).join('\r\n');
}
