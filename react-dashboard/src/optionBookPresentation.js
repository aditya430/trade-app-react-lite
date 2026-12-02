// Watchlist selections follow the current evaluation for that symbol. Position
// selections retain the exact trade identity, including when filters change.
export function optionBookSelection(rows,selected,trades){
 if(!selected)return rows[0]||null;
 return rows.find(r=>trades?(r.trade_id||r.setup_id)===(selected.trade_id||selected.setup_id):r.symbol===selected.symbol)||null;
}
export function combinedOptionBook(books={}){
 const values=Object.values(books),rows=field=>values.flatMap(b=>b[field]||[]);
 const settings={};for(const key of ['risk_pct','lots'])if(values.length&&values.every(b=>b.settings?.[key]===values[0].settings?.[key]))settings[key]=values[0].settings?.[key];
 return {book:'all',settings,watchlist:rows('watchlist'),open_positions:rows('open_positions'),closed_trades:rows('closed_trades'),
  initial_capital:values.reduce((s,b)=>s+Number(b.initial_capital||0),0),equity:values.reduce((s,b)=>s+Number(b.equity||0),0),
  health:{error:values.map(b=>b.health?.error).filter(Boolean).join('; '),data_errors:values.flatMap(b=>b.health?.data_errors||[])}};
}
