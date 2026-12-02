export const todayDimensions=[['stock','Stocks'],['sector','Sectors'],['industry','Industries'],['theme','Themes']];
export const todayTone=value=>value==null?'muted':value>0?'positive':value<0?'negative':'';
export const todayComparison=value=>value==null?'Benchmark unavailable':value>0?'Outperforming today':value<0?'Underperforming today':'In line today';
export function todayRows(data,dimension,{query='',filter='all',sort='today_return_pct',members=null}={}){
 const rows=dimension==='stock'?data?.stocks||[]:data?.groups?.[dimension]||[],text=query.trim().toLowerCase();
 return rows.filter(row=>(!members||members.includes(row.symbol))&&(!text||`${row.symbol||row.name} ${row.sector||''} ${row.industry||''} ${(row.themes||[]).join(' ')}`.toLowerCase().includes(text))&&(
  filter==='all'||filter==='up'&&row.today_return_pct>0||filter==='down'&&row.today_return_pct<0||filter==='ahead'&&row.excess_pp>0||filter==='behind'&&row.excess_pp<0||filter==='unavailable'&&row.today_return_pct==null
 )).sort((a,b)=>(a[sort]==null)-(b[sort]==null)||(b[sort]??0)-(a[sort]??0)||String(a.symbol||a.name).localeCompare(b.symbol||b.name));
}
export function todayCsv(data,dimension,rows){
 const fields=dimension==='stock'?['symbol','sector','industry','last_price','previous_close','previous_close_source','today_return_pct','excess_pp','quote_at','last_trade_at','status','reason']:['name','sector','count','total_stocks','coverage_pct','today_return_pct','excess_pp','advancing','declining','oldest_quote_at','reason'];
 const keys=['mode','session_date','previous_session','generated_at','phase','benchmark',...fields];
 const cell=v=>'"'+String(v??'').replaceAll('"','""')+'"';
 return '\uFEFF'+[keys,...rows.map(row=>keys.map(k=>k==='benchmark'?data.benchmark.label:row[k]??data[k]))].map(row=>row.map(cell).join(',')).join('\r\n');
}
