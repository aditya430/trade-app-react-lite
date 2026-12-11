export function dailyChangeNumber(value){
 if(value==null||value===''||typeof value==='boolean')return null;
 const number=Number(value);return Number.isFinite(number)?number:null;
}
export function dailyChangeTitle(row){
 const basis=row?.daily_change_basis==='cash'?'cash price':'held futures contract';
 if(dailyChangeNumber(row?.daily_change_pct)==null)return row?.daily_change_reason||`Daily change is unavailable for the ${basis}.`;
 const at=Date.parse(row.daily_change_at);
 return `Last traded ${basis} price versus its previous session close. This is separate from the trade return.${Number.isFinite(at)?' As of '+new Date(at).toLocaleString('en-IN',{timeZone:'Asia/Kolkata'})+' IST.':''}`;
}
