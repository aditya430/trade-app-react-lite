// Compare complete symbol memberships, never a paginated or filtered table DOM.
// Only symbols and source dates are retained, bounded to 32 contexts per account.
export function watchlistChanges(storage,user,context,card){
 if(!user||!Array.isArray(card.members)||!['ok'].includes(card.status)||!card.source_at)return null;
 const symbols=[...new Set(card.members.filter(s=>typeof s==='string').map(s=>s.trim().toUpperCase()))].sort();
 if(symbols.length>2000)return null;
 const prefix=`terminalMembership:v1:${user}:`,key=prefix+JSON.stringify([card.source.id,...context]);
 try{
  const at=Date.parse(card.source_at);if(!Number.isFinite(at))return null;
  const old=JSON.parse(storage.getItem(key)||'null'),current={at:new Date(at).toISOString(),symbols};let saved=old;
  if(!old?.current||old.current.at<=current.at){
   if(!old?.current||old.current.at!==current.at||JSON.stringify(old.current.symbols)!==JSON.stringify(symbols)){
    const session=at=>new Date(Date.parse(at)+19800000).toISOString().slice(0,10);
    const sameDay=old?.current&&session(old.current.at)===session(current.at);
    saved={current,previous:sameDay?(old.previous||old.current):(old?.current||null)};
    storage.setItem(key,JSON.stringify(saved));
    const indexKey=prefix+'index',recent=JSON.parse(storage.getItem(indexKey)||'[]').filter(k=>k!==key);recent.push(key);
    while(recent.length>32)storage.removeItem(recent.shift());storage.setItem(indexKey,JSON.stringify(recent));
   }
  }else return null;
  if(!saved?.previous)return null;
  const before=new Set(saved.previous.symbols),after=new Set(symbols);
  return {baseline_at:saved.previous.at,new_symbols:symbols.filter(s=>!before.has(s)),dropped_symbols:[...before].filter(s=>!after.has(s))};
 }catch{return null;}
}

export function withWatchlistChanges(api,data,context){
 if(!data?.cards)return data;
 return {...data,cards:data.cards.map(card=>({...card,changes:watchlistChanges(localStorage,api.analysisScope,card.source.id==='momentumLeaders'?[...context,card.filters?.tier||'all',card.filters?.rules_version||'legacy']:context,card)}))};
}
