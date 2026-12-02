import {ema} from './chartStudies.js';
export function bookTime(value,tf){
 const iso=/^\d{4}-\d{2}-\d{2}$/.test(value||'')?`${value}T00:00:00+05:30`:value;
 const n=Math.floor(Date.parse(iso)/1000)+19800;if(!Number.isFinite(n))return null;
 if(tf==='1D')return Math.floor(n/86400)*86400;
 const day=Math.floor(n/86400)*86400,start=day+555*60,step=({'5m':5,'15m':15,'1h':60}[tf]||5)*60;
 return start+Math.floor((n-start)/step)*step;
}
export function optionBookChartData(data,tf){
 const read=key=>[...new Map((data[key]||[]).map(b=>({...b,time:bookTime(b.time,tf)})).filter(b=>b.time!=null&&['open','high','low','close'].every(k=>Number.isFinite(b[k]))).map(b=>[b.time,b])).values()].sort((a,b)=>a.time-b.time);
 const underlying=read('underlying'),option=read('option');
 const fills=(data.trades||[]).flatMap(p=>[['entry',p.entry_at,p.entry_price,p.cash_entry],['exit',p.exit_at,p.exit_price,p.underlying_exit]].filter(([,at])=>at).map(([kind,at,premium,cash])=>({kind,time:bookTime(at,tf),premium,cash,side:p.side}))).filter(f=>f.time!=null);
 const times=[...new Set([...underlying,...option,...fills].map(b=>b.time))].sort((a,b)=>a-b);
 const align=rows=>{const byTime=new Map(rows.map(b=>[b.time,b]));return times.map(time=>byTime.get(time)||{time});};
 return {times,underlying:align(underlying),option:align(option),fills};
}
export function optionBookEma(rows,period){
 const real=rows.filter(b=>b.close!=null),values=ema(real.map(b=>b.close),period),byTime=new Map(real.map((b,i)=>[b.time,values[i]]));
 return rows.map(b=>byTime.get(b.time)==null?{time:b.time}:{time:b.time,value:byTime.get(b.time)});
}

// Intraday opens on the requested/current session; daily charts retain context.
// Empty sessions fall back to actual available data, without inventing candles.
export function optionBookLatestRange(times,tf,session){
 const requested=bookTime(session,'1D');
 const end=requested==null?times.length:times.findLastIndex(t=>t<requested+86400)+1;
 if(tf==='1D'||!times.length)return {from:Math.max(0,end-180),to:end+4};
 const latest=Math.floor(times[Math.max(0,end-1)]/86400)*86400;
 const day=requested!=null&&times.some(t=>t>=requested&&t<requested+86400)?requested:latest;
 const first=times.findIndex(t=>t>=day&&t<day+86400),last=times.findLastIndex(t=>t>=day&&t<day+86400);
 if(first<0)return {from:Math.max(0,times.length-100),to:times.length+4};
 return {from:Math.max(0,first-.5),to:Math.max(last+4,first+({'5m':75,'15m':25,'30m':13,'1h':7,'4h':2}[tf]||75)+3)};
}

// Repaired history can prepend or insert slots. Preserve a user's view by its
// actual time anchors rather than reusing indices that now name older dates.
export function rebaseOptionBookRange(range,before,after){
 if(!range||!before?.length||!after?.length)return null;
 const indices=new Map(after.map((time,i)=>[time,i]));
 const map=value=>{
  const index=Math.max(0,Math.min(before.length-1,Math.round(value)));
  if(indices.has(before[index]))return indices.get(before[index])+value-index;
  for(let distance=1;distance<before.length;distance++)for(const candidate of [index-distance,index+distance]){
   if(candidate>=0&&candidate<before.length&&indices.has(before[candidate]))return indices.get(before[candidate])+value-candidate;
  }
  return null;
 };
 const from=map(range.from),to=map(range.to);
 return from!=null&&to!=null&&to>from?{from,to}:null;
}

export function optionBookChartSelection(row,now=new Date()){
 const identity=row.trade_id||row.setup_id||'';
 const day=new Intl.DateTimeFormat('en-CA',{timeZone:'Asia/Kolkata',year:'numeric',month:'2-digit',day:'2-digit'}).format(now);
 return {identity,key:`${row.book}:${row.symbol}:${identity}:${row.side||''}:${row.status==='closed'?row.exit_at:day}`};
}
