// Missing, non-finite and boolean values are unknown, never zero.
export const finiteMoney=value=>value==null||value===''||typeof value==='boolean'||!Number.isFinite(Number(value))?null:Number(value);
export function valuationSummary(values,{complete=true,asOf=null,stale=false}={}){
 const known=values.map(finiteMoney).filter(value=>value!==null),total=values.length;
 const amount=known.length?known.reduce((sum,value)=>sum+value,0):complete&&total===0?0:null;
 const status=!complete&&!total?'preparing':amount===null?'unavailable':!complete||known.length<total?'partial':stale?'saved':'complete';
 return {amount,priced:known.length,total,asOf,status,stale,complete:complete&&known.length===total};
}
export const valuationLabel=summary=>summary.status==='preparing'?'Preparing':summary.status==='unavailable'?'Unavailable':summary.status==='partial'?`Partial · ${summary.priced}/${summary.total} priced`:summary.status==='saved'?'Last observed':'';
export function valuationTime(rows){
 const times=rows.map(row=>row.quoted_at||row.quote_at||row.quote_time||row.valuation_at||row.price_observed_at||row.futures_quote_at);
 return times.length&&times.every(value=>value&&Number.isFinite(Date.parse(value)))?new Date(Math.min(...times.map(Date.parse))).toISOString():null;
}
