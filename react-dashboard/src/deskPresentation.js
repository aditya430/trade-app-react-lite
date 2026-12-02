export function duration(ms){
 if(ms==null||!Number.isFinite(Number(ms)))return '—';
 const n=Math.max(0,Number(ms));return n>=3600000?`${(n/3600000).toFixed(1)} h`:n>=60000?`${(n/60000).toFixed(1)} min`:n>=1000?`${(n/1000).toFixed(1)} s`:`${n.toLocaleString('en-IN',{maximumFractionDigits:1})} ms`;
}
export function telegramLanding(data,isAdmin,now=Date.now()){
 if(!isAdmin)return 'Calls';
 if(!data?.channels?.length)return 'Connections';
 return data.approvals?.some(a=>!['completed','rejected','approved','skipped','expired','cancelled'].includes(a.status)&&(!a.expires_at||Date.parse(a.expires_at)>now))?'Approvals':'Calls';
}
export function correctionDelta(current,price){
 const old=Number(current?.exit_price),next=Number(price),qty=Number(current?.quantity);
 if(!price||!Number.isFinite(old)||!Number.isFinite(next)||!Number.isFinite(qty)||qty<=0||Number(current?.partial_lots)>0)return null;
 const side=String(current?.side||'').toLowerCase();
 if(!['long','buy','short','sell'].includes(side))return null;
 return (next-old)*qty*(['short','sell'].includes(side)?-1:1);
}
export function savedRsView(storage,key,tabs){
 try{const value=JSON.parse(storage.getItem(key)||'{}');return {tab:tabs.includes(value.tab)?value.tab:'groups',mode:['completed','today','shortlist'].includes(value.mode)?value.mode:'completed'};}catch{return {tab:'groups',mode:'completed'};}
}
