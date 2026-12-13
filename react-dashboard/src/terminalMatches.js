import {scannerAccent,setupPresentation} from './terminalPresentation.js';

// A stock may have several independent saved patterns. Keep every source row so
// choosing a tag never substitutes another scanner's signal or contract.
export function combinedTerminalRows(cards=[],page={}){
 const stocks=new Map();
 for(const card of cards)for(const row of card.rows||[]){
  const symbol=row.symbol?.trim().toUpperCase();if(!symbol)continue;
  if(!stocks.has(symbol))stocks.set(symbol,{id:`combined:${symbol}`,symbol,matches:[],saved_at:page.saved_at?.[symbol]||card.source_at});
  stocks.get(symbol).matches.push({source:card.source,row,source_at:card.source_at,status:card.status,new_match:card.changes?.new_symbols?.includes(symbol)||false});
 }
 const ordered=page.symbols||[...stocks.keys()];
 return ordered.map(symbol=>stocks.get(symbol)).filter(Boolean).map(stock=>{
  stock.matches.sort((a,b)=>String(b.source_at||'').localeCompare(String(a.source_at||''))||a.source.id.localeCompare(b.source.id));
  const primary=stock.matches[0],weekly=stock.matches.find(match=>match.source.id==='momentumLeaders')?.row;
  const states=[...new Map(stock.matches.map(match=>{const state=terminalMatchState(match);return [state.label,{state,source:match.source}];})).values()];
  return {...primary.row,...stock,tier:weekly?.tier??null,score:weekly?.score??null,score_as_of:weekly?.score_as_of??null,score_source:weekly?.score_source??null,source:primary.source,primary,states,setups:terminalSetups(stock.matches)};
 });
}
export function terminalSetups(matches){
 const unique=new Map();
 for(const match of matches){
  const state=terminalMatchState(match);
  const labels=match.source.id==='emaScanner'?state.label.split(' · '):[match.source.id==='vcp'&&!/^vcp/i.test(state.label)?`VCP ${state.label.toLowerCase()}`:state.label];
  for(const label of labels){const tone=match.source.id==='emaScanner'?setupPresentation(label,match.source).tone:state.tone;
   unique.set(`${match.source.id}:${label}`,{label,tone:match.row.archived_setup_missing?scannerAccent(match.source.id):tone,match});}
 }
 return [...unique.values()];
}
export function terminalMatchState(match){
 const {source,row}=match;
 if(row.archived_setup_missing)return {label:source.name||source.id,tone:scannerAccent(source.id)};
 const fields=row.watchlist||{},state=source.id==='flagPole'?fields['Flag status']:['high52Breakout','athBreakout'].includes(source.id)?fields['High status']:null;
 if(state)return setupPresentation(state,source);
 if(source.id==='emaScanner')return {label:fields['EMA matches']||'EMA match',tone:fields['EMA matches']?.includes('bounce')?'green':'sky'};
 if(source.id==='vcp')return {label:fields.Status||'VCP candidate',tone:'violet'};
 return {label:({momentumLeaders:'Momentum leader',leaderPullback21:'EMA 21 pullback',tightBaseBreakout:'Base breakout',ibrScanner:'Inside bar',breakoutScanner:'PnF breakout'})[source.id]||source.name,tone:scannerAccent(source.id)};
}
export function terminalBoardSummary(data){
 const cards=data?.cards||[],incomplete=cards.filter(card=>card.status==='partial'||card.status==='unavailable');
 return {stocks:data?.matches?.total??new Set(cards.flatMap(card=>card.members||card.rows?.map(row=>row.symbol)||[])).size,
  setups:cards.reduce((total,card)=>total+(card.total||0),0),scanners:cards.length,
  incomplete:incomplete.length,available:cards.filter(card=>card.status!=='unavailable').length,
  latest:cards.map(card=>card.source_at).filter(Boolean).sort().at(-1)};
}
export function combinedResearchSelection(rows,index){
 const entries=rows.map(stock=>({...stock.primary,matches:stock.matches}));
 return {source:entries[index].source,rows:entries.map(entry=>entry.row),entries,index};
}
export const TERMINAL_MATCH_COLUMNS=[
 {key:'rs_rating',label:'RS',numeric:true,decimals:0},
 {key:'tier',label:'Tier',help:'Momentum Leaders · saved weekly ranking tier; unavailable for stocks outside that scanner'},
 {key:'score',label:'Score',numeric:true,decimals:4,help:'Momentum Leaders · original weekly annualized momentum score, not a percentage'},
 {key:'price',label:'Cash price',numeric:true},
 {key:'change_pct',label:'Day %',numeric:true,percent:true,signed:true},
 {key:'rsi14',label:'RSI (14)',numeric:true,decimals:1,help:'Wilder RSI 14 · completed daily cash candles'},
 {key:'average_volume_20d',label:'Avg vol · 20D',numeric:true,decimals:0,help:'Average daily share volume over the latest 20 completed sessions'},
 {key:'average_volume_10d',label:'10-day avg vol',numeric:true,decimals:0,help:'Average daily share volume over the latest 10 completed sessions'},
 {key:'rvol20',label:'RVOL',numeric:true,suffix:'×',help:'Latest completed day volume / previous 20-session average volume'},
 {key:'ema20',label:'EMA 20',numeric:true,help:'Daily EMA 20 · completed cash candles; 101-session warm-up'},
 {key:'ema50',label:'EMA 50',numeric:true,help:'Daily EMA 50 · completed cash candles; 251-session warm-up'},
 {key:'saved_at',label:'Latest saved',datetime:true},
];
