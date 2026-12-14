export const tradeAlertStorageKey=user=>`researchTradeAlerts:v1:${user}`;
export function readTradeAlertState(storage,key){
 try{const value=JSON.parse(storage.getItem(key)||'null');return value&&Number.isFinite(Date.parse(value.after))?{...value,seen:Array.isArray(value.seen)?value.seen.filter(id=>typeof id==='string').slice(-2000):[]}:null;}catch{return null;}
}
export function saveTradeAlertState(storage,key,value){try{storage.setItem(key,JSON.stringify({...value,seen:(value.seen||[]).slice(-2000)}));}catch{}}
export function currentTradeAlerts(data,now=Date.now()){
 return data&&Date.parse(data.reset_at)>now&&Date.parse(data.week_start)<=now?data:null;
}
export function unseenTradeAlerts(data,state,now=Date.now()){
 if(!currentTradeAlerts(data,now)||!state||state.week_start!==data.week_start)return [];
 const seen=new Set(state.seen||[]),after=Date.parse(state.after);
 return (data.events||[]).filter(event=>Date.parse(event.sort_at)>after&&!seen.has(event.id));
}
export function tradeAlertTime(value){
 if(!value)return '—';const onlyDay=/^\d{4}-\d{2}-\d{2}$/.test(value);
 return new Date(onlyDay?`${value}T00:00:00+05:30`:value).toLocaleString('en-IN',{timeZone:'Asia/Kolkata',dateStyle:'medium',...(onlyDay?{}:{timeStyle:'short'})});
}
