import {normalizeTierSelection} from './terminalTiers.js';
// At most three bounded chart datasets per mounted Terminal/account.
export function createTerminalCache(max=3,maxBars=6000){const values=new Map();return {get(key){const data=values.get(key);if(data){values.delete(key);values.set(key,data);}return data;},set(key,data){values.delete(key);values.set(key,{...data,candles:(data.candles||[]).slice(-maxBars)});while(values.size>max)values.delete(values.keys().next().value);},clear(){values.clear();},get size(){return values.size;}};}
export const terminalCandleCacheKey=({symbol,instrument,exactKey,tf,years,identity})=>instrument==='cash'?JSON.stringify(['cash',symbol,exactKey||'',tf,years]):identity;
export function terminalBoardPath({universe='nifty500',market='all',rsAbove='',focused='',search='',offsets={},pageSizes={},version='',force=false,emaPeriod=0,emaState='all',combined=false,matchOffset=0,matchLimit=20,detailSymbols=null,momentumTier='all'}={}){
 momentumTier=normalizeTierSelection(momentumTier);
 const params=new URLSearchParams({group:'cash',universe,market,...(momentumTier!=='all'?{momentum_tier:momentumTier}:{}),...(detailSymbols!==null?{detail_symbols:JSON.stringify(detailSymbols)}:{}),...(combined?{combined:true,match_offset:matchOffset,match_limit:matchLimit}:{}),...(emaPeriod?{ema_period:emaPeriod}:{}),...(emaState!=='all'?{ema_state:emaState}:{}),...(rsAbove!==''?{rs_above:rsAbove}:{}),query:search,limit:20,offsets:JSON.stringify(offsets),sizes:JSON.stringify(pageSizes),...(focused?{source:focused}:{}),...(version?{version}:{}),...(force?{refresh:true}:{})});
 return '/screeners/terminal/board?'+params;
}
export const terminalMembershipContext=(universe,rs,search,market='all')=>market==='all'?[universe,rs,search]:[universe,rs,search,market];
export function terminalRefreshDue(data,documentObject=document,now=Date.now()){const due=Date.parse(data?.refresh?.next_update_at);return !documentObject.hidden&&Number.isFinite(due)&&now>=due;}
export function mergeTerminalBars(old=[],next=[]){const rows=new Map(old.map(r=>[r.time,r]));for(const r of next)rows.set(r.time,r);return [...rows.values()].sort((a,b)=>a.time.localeCompare(b.time));}
export const terminalSelection=(rows,selected)=>rows.find(r=>r.id===selected)||rows[0]||null;
export const terminalSourceKey=(source,query,rs,offset)=>JSON.stringify([source,query,rs,offset]);
export function visibleMarket(isLive,documentObject=document){return !documentObject.hidden&&typeof isLive==='function'&&isLive();}
export const formatTerminalValue=(value,d=2)=>value==null||value===''?'—':typeof value==='number'?value.toLocaleString('en-IN',{maximumFractionDigits:d}):String(value);
export function mergeTerminalWindow(current,result,older=false,maxBars=6000){
 const previous=current?.candles||[],incoming=result.candles||[];
 const overlaps=previous.length&&incoming.length&&incoming[0].time<=previous.at(-1).time&&incoming.at(-1).time>=previous[0].time;
 // Returning from a distant historical window starts a contiguous latest page.
 const retain=older||overlaps?previous:[];
 let candles=mergeTerminalBars(older?incoming:retain,older?retain:incoming);
 if(candles.length>maxBars)candles=older?candles.slice(0,maxBars):candles.slice(-maxBars);
 const history=older?result.history:{...result.history,...(retain.length&&current?.history?.has_older?{has_older:true,next_before:current.history.next_before}:{})};
 return {...result,candles,history};
}
export function terminalSignalIndex(rows,signal,tf){
 if(!rows.length||!signal)return -1;
 const at=Date.parse(/^\d{4}-\d{2}-\d{2}$/.test(signal)?signal+'T09:15:00+05:30':signal),span=({'5m':5,'15m':15,'30m':30,'1h':60,'4h':240,'1D':1440,'1W':10080,'1M':44640}[tf]||1440)*60000;
 if(!Number.isFinite(at)||at<Date.parse(rows[0].time)||at>=Date.parse(rows.at(-1).time)+span)return -1;
 let lo=0,hi=rows.length-1;while(lo<hi){const mid=Math.ceil((lo+hi)/2);if(Date.parse(rows[mid].time)<=at)lo=mid;else hi=mid-1;}return lo;
}
