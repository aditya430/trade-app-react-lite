import catalog from '../../app/data/terminal_columns.json' with {type:'json'};
export const terminalSchemas=Object.freeze(Object.fromEntries(Object.entries(catalog.scanners).map(([identity,schema])=>[identity,Object.freeze({...schema,columns:Object.freeze(schema.columns.map(column=>Object.freeze(typeof column==='string'?catalog.fields[column]:column))),details:Object.freeze((schema.details||[]).map(column=>Object.freeze(column)))})])));
export const terminalMetrics=['volume_10d_vs_avg_pct','momentum_3m_pct','range_10w_pct'].map(key=>catalog.fields[key]);
export function terminalNativeColumns(source){const schema=terminalSchemas[typeof source==='string'?source:source.id];return [...(schema?.columns||[]),...(schema?.details||[])].filter(column=>column.key.startsWith('watchlist:'));}
export const insideBarFields=terminalNativeColumns('ibrScanner');
export function terminalColumns(card){
 const defined=terminalSchemas[card.source.id];if(defined)return defined.columns.filter(column=>column.key!=='stock_type');
 // Preserve older analytical callers; visible Terminal scanners use their own schema.
 const columns=[catalog.fields.rs_rating,catalog.fields.price,catalog.fields.change_pct,...terminalMetrics];
 if(card.source.group==='cash')for(const [key,label] of [['weekly_close','Weekly close'],['daily_ema50','Daily EMA 50']])if((card.rows||[]).some(row=>row[key]!=null))columns.push({key,label,numeric:true});
 return columns;
}
export const terminalCell=(row,key)=>key.startsWith('watchlist:')?row.watchlist?.[key.slice(10)]:row[key];
export const terminalName=(source,naming)=>source.terminal?source.name:naming.scanner(source.id,source.name);
export function terminalNumericValue(value){
 if(value==null||value===''||typeof value==='boolean')return null;
 const parsed=Number(typeof value==='string'?value.trim().replace(/[%×]$/,''):value);
 return Number.isFinite(parsed)?parsed:null;
}
export function terminalNumber(value,decimals=2){
 if(value==null||value==='')return '—';
 const parsed=terminalNumericValue(value);
 return parsed==null?String(value):parsed.toLocaleString('en-IN',{minimumFractionDigits:decimals,maximumFractionDigits:decimals});
}
export function terminalDisplayValue(value,column){
 if(value==null||value==='')return '—';
 if(typeof value==='boolean')return value?'Yes':'No';
 if(column.datetime){const at=Date.parse(value),dateOnly=/^\d{4}-\d\d-\d\d$/.test(value);return Number.isFinite(at)?new Date(at).toLocaleString('en-IN',{timeZone:'Asia/Kolkata',day:'2-digit',month:'short',year:'numeric',...(!dateOnly?{hour:'2-digit',minute:'2-digit'}:{})}):'—';}
 const numeric=terminalNumericValue(value);
 if(column.numeric&&numeric!=null)return `${column.signed&&numeric>0?'+':''}${terminalNumber(numeric,column.decimals??2)}${column.percent?'%':column.suffix||''}`;
 return String(value);
}
