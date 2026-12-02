export const shortlistTone=value=>value==null?'':value>0?'positive':value<0?'negative':'';

export function currentShortlistRows(data,now=Date.now(),unavailable=false){
 return (data?.rows||[]).map(row=>{
  if(row.state!=='Eligible')return row;
  const expired=!(Date.parse(row.valid_until)>now);
  const fresh=Date.parse(row.source_valid_until)>now&&Date.parse(data.benchmark?.quote_at)+90000>now;
  if(!expired&&fresh&&!unavailable)return row;
  const reason=expired?'Confirmation window expired; no late entry':unavailable?'Live refresh unavailable; entry suppressed':'Source quotes have aged; wait for a fresh live evaluation';
  return {...row,state:expired?'Expired':'Blocked',entry:null,risk_pct:null,
   eligibility_reason:reason,reasons:[reason,...(row.reasons||[])],checks:{...row.checks,current_display:{label:'Current live snapshot',passed:false,reason}}};
 });
}

export function filterShortlist(rows,{side='all',state='all',query=''}={}){
 const search=query.trim().toLowerCase();
 return rows.filter(r=>(side==='all'||r.side===side)&&(state==='all'||r.state===state)
  &&(!search||[r.symbol,r.sector,r.industry,r.eligibility_reason].some(v=>String(v||'').toLowerCase().includes(search))));
}

export function shortlistCsv(data,rows){
 const fields=['symbol','side','state','rating','rating_as_of','sector','industry','today_return_pct','excess_pp','sector_excess_pp','industry_excess_pp','last_price','entry','stop','risk_pct','breakout_level','vwap','signal_time','valid_until','quote_at','eligibility_reason'];
 const keys=['session_date','model_version','benchmark',...fields];
 return '\uFEFF'+[keys,...rows.map(row=>keys.map(k=>k==='benchmark'?data.benchmark?.label:row[k]??data[k]))]
  .map(row=>row.map(v=>'"'+String(v??'').replaceAll('"','""')+'"').join(',')).join('\r\n');
}
