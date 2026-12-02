export function numeric(value){
 if(typeof value==='number')return Number.isFinite(value)?value:null;
 const text=String(value??'').trim().replaceAll(',','').replaceAll('₹','').replaceAll('−','-').replace(/[%×]$/,'').trim();
 return /^[+-]?(?:\d+(?:\.\d*)?|\.\d+)$/.test(text)?Number(text):null;
}
export function compareCells(a,b,direction='asc'){
 const empty=v=>v==null||['','—','–','N/A'].includes(String(v).trim());
 if(empty(a)||empty(b))return empty(a)-empty(b);
 const na=numeric(a),nb=numeric(b);
 const date=v=>/^(?:\d{4}-\d\d-\d\d|\d{1,2} [A-Za-z]{3} \d{4})/.test(String(v))?Date.parse(v):NaN;
 const da=date(a),db=date(b);
 const result=na!=null&&nb!=null?na-nb:Number.isFinite(da)&&Number.isFinite(db)?da-db:String(a).localeCompare(String(b),undefined,{numeric:true,sensitivity:'base'});
 return direction==='desc'?-result:result;
}
export function cellMatches(value,filter){
 if(!filter||!filter.op)return true;
 const text=String(value??'').trim(),q=String(filter.value??'').trim(),blank=['','—','–','N/A'].includes(text);
 if(filter.op==='empty')return blank;if(filter.op==='notEmpty')return !blank;
 if(!q)return true;
 if(filter.op==='contains')return text.toLowerCase().includes(q.toLowerCase());
 if(filter.op==='notContains')return !text.toLowerCase().includes(q.toLowerCase());
 if(filter.op==='equals')return text.toLowerCase()===q.toLowerCase();
 if(filter.op.startsWith('date')){const d=tableDate(text),target=tableDate(q);if(!d||!target)return false;return filter.op==='dateEquals'?d===target:filter.op==='dateGte'?d>=target:filter.op==='dateLte'?d<=target:false;}
 const n=numeric(text),target=numeric(q);if(n==null||target==null)return false;
 return filter.op==='gt'?n>target:filter.op==='gte'?n>=target:filter.op==='lt'?n<target:filter.op==='lte'?n<=target:filter.op==='numberEquals'?n===target:false;
}
export function tableDate(value){
 const text=String(value??'').trim(),iso=text.match(/^(\d{4}-\d{2}-\d{2})(?:$|T|\s)/);
 if(iso){const at=Date.parse(iso[1]+'T00:00:00Z');if(!Number.isFinite(at)||new Date(at).toISOString().slice(0,10)!==iso[1])return null;
  if(/T.*(?:Z|[+-]\d{2}:?\d{2})$/i.test(text)&&Number.isFinite(Date.parse(text)))return new Intl.DateTimeFormat('en-CA',{timeZone:'Asia/Kolkata',year:'numeric',month:'2-digit',day:'2-digit'}).format(new Date(text));return iso[1];}
 const display=text.match(/^(\d{1,2})\s+([A-Za-z]{3})\s+(\d{4})/);
 if(display){const month=['jan','feb','mar','apr','may','jun','jul','aug','sep','oct','nov','dec'].indexOf(display[2].toLowerCase());return month<0?null:tableDate(`${display[3]}-${String(month+1).padStart(2,'0')}-${display[1].padStart(2,'0')}`);}
 return null;
}
export function columnType(label,values=[]){
 const samples=values.filter(v=>!['','—','–','N/A'].includes(String(v??'').trim())).slice(0,30);
 if(/symbol|contract|instrument|^id$|side|state|status|reason|action|strategy|channel|source|type|name|^sector$|^industry$|^theme$/i.test(label))return 'text';
 if(/date|time|expiry|\(IST\)|\bat$|^observed|^available|^received/i.test(label)||samples.length&&samples.every(v=>tableDate(v)))return 'date';
 if(/price|premium|p&l|p\/l|return|quantity|^qty$|lots|volume|^oi|score|rank|rvol|^rsi|spread|turnover|cost|count|requests|failures|^average|^recent p95|^maximum|^bid|^ask|^ltp|^entry$|^stop$|^target|%|₹/i.test(label)||samples.length&&samples.every(v=>numeric(v)!=null))return 'number';
 return 'text';
}
export const COLUMN_OPERATORS={text:[['contains','Contains'],['notContains','Does not contain'],['equals','Equals text']],number:[['numberEquals','Equals number'],['gt','Greater than'],['gte','At least'],['lt','Less than'],['lte','At most']],date:[['dateEquals','On date'],['dateGte','On or after'],['dateLte','On or before']]};
export function columnLabel(label){return ({'F ENTR PRICE':'Futures entry','F ENTRY PRICE':'Futures entry','FUTURES LTP':'Futures LTP','CASH ENTR PRICE':'Cash entry','CASH ENTRY PRICE':'Cash entry'})[label.toUpperCase()]||label;}
export function reconcileOrder(saved,ids){return [...(saved||[]).filter((v,i,a)=>ids.includes(v)&&a.indexOf(v)===i),...ids.filter(v=>!(saved||[]).includes(v))];}
export function moveColumn(order,from,to){const copy=[...order],i=copy.indexOf(from),j=copy.indexOf(to);if(i<0||j<0)return copy;copy.splice(i,1);copy.splice(j,0,from);return copy;}

export function nextColumnSort(current,id){return current?.id!==id?{id,direction:"asc"}:current.direction==="asc"?{id,direction:"desc"}:null;}
