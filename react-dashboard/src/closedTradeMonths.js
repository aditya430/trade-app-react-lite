import {numeric} from './tableData.js';

export const exitDateColumn=labels=>labels.findIndex(label=>/^(?:(?:futures|option)\s+)?(?:exit|closed|exited)(?:\s+(?:date|time|at))?(?:\s*[·(]\s*IST\)?)?$/i.test(label.trim()));
export function pnlColumn(labels){
 for(const expression of [/total.*(?:p&l|p\/l)/i,/(?:net.*(?:p&l|p\/l)|^net\s*₹)/i,/(?:p&l|p\/l)/i]){
  const index=labels.findIndex(label=>!/(?:gross|unrealized)/i.test(label)&&expression.test(label));
  if(index>=0)return index;
 }
 return -1;
}
export function exitTimestamp(value){
 if(value==null||['','—','N/A'].includes(String(value).trim()))return null;
 if(value instanceof Date)return Number.isFinite(value.getTime())?value.getTime():null;
 if(typeof value==='number')return value>1e12?value:value>1e9?value*1000:null;
 let text=String(value).trim();
 if(!/^(?:\d{4}-\d\d-\d\d|\d{1,2}[\/-]\d{1,2}[\/-]\d{4}|\d{1,2}\s+[A-Za-z]{3,9}\s+\d{4})/.test(text))return null;
 const local=text.match(/^(\d{1,2})[\/-](\d{1,2})[\/-](\d{4})(.*)$/);
 if(local)text=`${local[3]}-${local[2].padStart(2,'0')}-${local[1].padStart(2,'0')}${local[4]}`;
 // Date-only values are already exchange-session dates. Formatted IST labels
 // must never be interpreted in the browser's timezone.
 if(/^\d{4}-\d\d-\d\d$/.test(text))text+='T15:30:00+05:30';
 else if(!/(?:Z|[+-]\d\d:?\d\d|GMT|UTC)$/i.test(text))text+=/^\d{4}-\d\d-\d\dT/.test(text)?'+05:30':' GMT+0530';
 const stamp=Date.parse(text);return Number.isFinite(stamp)?stamp:null;
}
export function exitMonth(value){
 const stamp=exitTimestamp(value);if(stamp==null)return 'unknown';
 const parts=new Intl.DateTimeFormat('en-CA',{timeZone:'Asia/Kolkata',year:'numeric',month:'2-digit'}).formatToParts(stamp);
 return `${parts.find(p=>p.type==='year').value}-${parts.find(p=>p.type==='month').value}`;
}
export const monthLabel=month=>month==='unknown'?'Exit date unavailable':new Date(`${month}-15T12:00:00+05:30`).toLocaleDateString('en-IN',{timeZone:'Asia/Kolkata',month:'long',year:'numeric'});
export function closedRows(rows,{dateValue,pnlValue,month='all'}){
 const dated=rows.map((row,index)=>({row,index,value:dateValue(row),at:exitTimestamp(dateValue(row))}));
 const months=[...new Set(dated.map(r=>exitMonth(r.value)))].sort((a,b)=>a==='unknown'?1:b==='unknown'?-1:b.localeCompare(a));
 const selected=dated.filter(r=>month==='all'||exitMonth(r.value)===month).sort((a,b)=>(b.at??-Infinity)-(a.at??-Infinity)||a.index-b.index).map(r=>r.row);
 const values=selected.map(row=>numeric(pnlValue(row)));
 return {rows:selected,months,pnl:values.reduce((sum,value)=>sum+(value??0),0),priced:values.filter(value=>value!=null).length,unpriced:values.filter(value=>value==null).length};
}
