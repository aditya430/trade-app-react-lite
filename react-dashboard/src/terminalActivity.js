// Full saved memberships drive change filters; paging never invents removals.
export function terminalActivity(cards,kind){
 const comparisons={},sources={},stamps=new Map();
 for(const card of cards){
  if(!card.changes||kind==='dropped'&&(card.status==='partial'||card.changes.dropped_paused))continue;
  const symbols=card.changes[kind==='new'?'new_symbols':'dropped_symbols']||[];
  comparisons[card.source.id]={...card.changes,symbols};sources[card.source.id]=card.source;
  for(const symbol of symbols)stamps.set(symbol,kind==='dropped'?card.changes.baseline_at:card.source_at);
 }
 return {kind,comparisons,sources,symbols:[...stamps.keys()].sort((a,b)=>String(stamps.get(b)||'').localeCompare(String(stamps.get(a)||''))||a.localeCompare(b))};
}
function grouped(rows=[]){const map=new Map();for(const row of rows){if(!map.has(row.symbol))map.set(row.symbol,[]);map.get(row.symbol).push(row);}return map;}
export function terminalActivityData(data,activity,offset,limit){
 if(!activity||!data)return data;
 const paused=activity.kind==='dropped'&&data.cards.some(card=>card.status==='partial'||card.changes?.dropped_paused);
 const symbols=paused?[]:activity.symbols.slice(offset,offset+limit),saved_at={};
 const cards=data.cards.map(card=>{
  const comparison=activity.comparisons[card.source.id],members=new Set(comparison?.symbols||[]);
  const current=grouped(card.rows),previous=grouped(card.comparison_rows),lastComplete=grouped(card.last_complete?.rows);
  const source_at=activity.kind==='dropped'?comparison?.baseline_at:card.source_at;
  const rows=symbols.filter(symbol=>(members.has(symbol)||activity.kind==='new'&&data.matches&&current.has(symbol))&&Object.hasOwn(data.stock_details||{},symbol)).flatMap(symbol=>{
   // A late repair/re-add may have superseded the selected comparison.
   if(activity.kind==='new'&&!card.members.includes(symbol)||activity.kind==='dropped'&&card.members.includes(symbol))return [];
   const originals=(activity.kind==='new'?current.get(symbol):previous.get(symbol)||lastComplete.get(symbol))||[null],metrics=data.stock_details[symbol];
   saved_at[symbol]=[saved_at[symbol],source_at].filter(Boolean).sort().at(-1);
   return originals.map(original=>({...original,...metrics,id:original?.id||`activity:${card.source.id}:${symbol}`,source_id:card.source.id,symbol,
    price:activity.kind==='new'&&original?.price!=null?original.price:metrics.cash_close??null,
    change_pct:activity.kind==='new'&&original?.change_pct!=null?original.change_pct:metrics.cash_change_pct??null,
    rs_rating:activity.kind==='new'?metrics.rs_rating??original?.rs_rating??null:metrics.rs_rating??null,activity_kind:activity.kind,activity_at:source_at,archived_setup_missing:!original,watchlist:original?.watchlist||{}}));
  });
  return {...card,rows,source_at,total:paused?0:comparison?.symbols.length||0,offset,page_size:limit,has_more:!paused&&offset+limit<activity.symbols.length,reason:paused?'Dropped comparison is paused until coverage completes.':card.reason,activity_kind:activity.kind};
 });
 return {...data,cards,activity_paused:paused,matches:{...data.matches,total:paused?0:activity.symbols.length,offset,limit,symbols,saved_at,has_more:!paused&&offset+limit<activity.symbols.length}};
}
