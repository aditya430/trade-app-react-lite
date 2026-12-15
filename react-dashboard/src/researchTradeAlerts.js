import {STRATEGY_BY_ID} from './strategyCatalog.js';
export const tradeAlertStorageKey=user=>`researchTradeAlerts:v1:${user}`;
export function tradeAlertWeekStart(now=Date.now()){
 const day=new Date(now+330*60000),weekday=(day.getUTCDay()+6)%7;
 day.setUTCDate(day.getUTCDate()-weekday);day.setUTCHours(0,0,0,0);
 return new Date(day.getTime()-330*60000).toISOString();
}
export function readTradeAlertState(storage,key){
 try{const value=JSON.parse(storage.getItem(key)||'null');return value&&Number.isFinite(Date.parse(value.after))?{...value,seen:Array.isArray(value.seen)?value.seen.filter(id=>typeof id==='string').slice(-2000):[]}:null;}catch{return null;}
}
export function saveTradeAlertState(storage,key,value){try{storage.setItem(key,JSON.stringify({...value,seen:(value.seen||[]).slice(-2000)}));}catch{}}
export function isIndexTradeAlert(event){
 return event?.segment==='index'||STRATEGY_BY_ID[event?.scanner_id]?.workspace==='index'||['index003','futuresIndexPnf','panchak'].includes(event?.scanner_id);
}
export function isRetiredBuyingTradeAlert(event){
 return ['monthlyOptionBuying','weeklyOptionBuying'].includes(event?.scanner_id)&&(event.book_variant||event.book)!=='unhedged';
}
const inactiveStatuses=new Set(['closed','exited','flat','cancelled','canceled','rejected','failed','expired','candidate','pending','armed','watchlist','entry_pending']);
export function currentTradeAlerts(data,now=Date.now()){
 if(!data||!(Date.parse(data.reset_at)>now&&Date.parse(data.week_start)<=now))return null;
 const events=data.events||[],visible=events.filter(event=>!isIndexTradeAlert(event)&&!isRetiredBuyingTradeAlert(event)&&!inactiveStatuses.has(String(event.status||'').trim().toLowerCase())&&Date.parse(event.sort_at)>=Date.parse(data.week_start)&&Date.parse(event.sort_at)<=now);
 return visible.length===events.length?data:{...data,events:visible,total:Math.max(visible.length,(data.total??events.length)-(events.length-visible.length))};
}
export function unseenTradeAlerts(data,state,now=Date.now()){
 const active=currentTradeAlerts(data,now);
 if(!active)return [];
 const seen=new Set(Date.parse(state?.week_start)===Date.parse(active.week_start)?state.seen||[]:[]);
 return (active.events||[]).filter(event=>!seen.has(event.id));
}
export function tradeAlertTime(value){
 if(!value)return '—';const onlyDay=/^\d{4}-\d{2}-\d{2}$/.test(value);
 return new Date(onlyDay?`${value}T00:00:00+05:30`:value).toLocaleString('en-IN',{timeZone:'Asia/Kolkata',dateStyle:'medium',...(onlyDay?{}:{timeStyle:'short'})});
}
