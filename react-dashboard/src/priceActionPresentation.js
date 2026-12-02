export const PRICE_ACTION_SETUPS=['Range Breakout','Support Bounce / Retest','Trendline Continuation','Bearish Breakdown / Rejection'];
export function priceActionRows(data,tab,{query='',setup='all',profile='all',side='all',month='',state='all'}={}){
 return (data?.[tab]||[]).filter(r=>(r.symbol||'').toLowerCase().includes(query.toLowerCase())&&(setup==='all'||r.setup===setup)&&(profile==='all'||r.profile===profile)&&(side==='all'||r.side===side)&&(!month||String(r.exit_at||'').slice(0,7)===month)&&(state==='all'||r.status===state)).sort((a,b)=>String(tab==='closed_trades'?b.exit_at:b.signal_time||b.entry_at||'').localeCompare(String(tab==='closed_trades'?a.exit_at:a.signal_time||a.entry_at||'')));
}
