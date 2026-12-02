import {exitTimestamp} from './closedTradeMonths.js';

const ENTRY=['entry_at','entry_time','entry_date','entered_at','opened_at','futures_entry_at','option_entry_at','cash_entry_at','index_entry_at','joined_at'];
const EXIT=['exit_at','exit_time','exit_date','exited_at','closed_at','futures_exit_at','option_exit_at','cash_exit_at','index_exit_at'];
export const positionSymbol=row=>String(row?.symbol||row?.Symbol||row?.symbol_name||row?.ticker||'').trim().toUpperCase();
export function exchangeDay(value){
 if(arguments.length===0)value=Date.now();
 if(value==null)return null;
 if(typeof value==='string'&&/^\d{4}-\d{2}-\d{2}$/.test(value)){
  const at=Date.parse(value+'T00:00:00Z');return Number.isFinite(at)&&new Date(at).toISOString().slice(0,10)===value?value:null;
 }
 const stamp=exitTimestamp(value);return stamp==null?null:new Date(stamp+19800000).toISOString().slice(0,10);
}
export const positionEvent=(row,kind)=> (kind==='new'?ENTRY:EXIT).map(key=>row?.[key]).find(value=>exchangeDay(value))??null;
const PERIODIC=new Set(['cash','cashv2','momentum15','momentum10','futuresMomentum','fnoLeadership','weeklyMomentum12m','weeklyOptionBuying','weeklyOptionSelling','monthlyOptionBuying','monthlyOptionSelling']);
export function defaultActivityDay(snapshot,scanner,now=Date.now()){
 const today=exchangeDay(now),eligible=value=>{const day=exchangeDay(value);return day&&day<=today?day:null;};
 if(!PERIODIC.has(scanner))return {day:today,basis:'today'};
 const recorded=[snapshot?.activity_rebalance_at,snapshot?.last_rebalance_at,snapshot?.last_rebalance_date,snapshot?.rebalance_date,snapshot?.execution_date].map(eligible).filter(Boolean);
 if(recorded.length)return {day:recorded.sort().at(-1),basis:'rebalance'};
 // Historical books may predate the rebalance timestamp. Actual entries are
 // evidence; ranking/snapshot/last-price dates are not execution dates.
 const entries=[...(snapshot?.open_positions||snapshot?.holdings||[]),...(snapshot?.closed_trades||snapshot?.closed_positions||[])].map(row=>eligible(positionEvent(row,'new'))).filter(Boolean);
 return entries.length?{day:entries.sort().at(-1),basis:'entries'}:{day:today,basis:'today'};
}
export function positionIdentity(row){
 if(!row)return '';
 const book=[row.book_variant||row.book||'',row.profile||''];
 const id=['trade_id','position_id','id'].map(key=>row[key]).find(value=>value!=null&&value!=='');
 if(id!=null)return JSON.stringify([...book,String(id)]);
 // An underlying symbol alone cannot distinguish option contracts or re-entries.
 return JSON.stringify([...book,positionSymbol(row),row.lineage_id||row.setup_id||row.signal_key||'',
  row.instrument_key||row.option_instrument_key||row.futures_instrument_key||row.contract||row.futures_contract||
   (row.legs||[]).map(leg=>leg.instrument_key||leg.contract||[leg.expiry,leg.strike,leg.option_type].join(':')).join('|'),
  row.side||'',positionEvent(row,'new')||positionEvent(row,'dropped')||'']);
}
const unique=rows=>[...new Map(rows.map(row=>[positionIdentity(row),row])).values()];
export function scopedPositionBook(snapshot,match){
 if(!snapshot)return snapshot;
 return {...snapshot,...Object.fromEntries(['open_positions','holdings','closed_trades','closed_positions'].filter(key=>Array.isArray(snapshot[key])).map(key=>[key,snapshot[key].filter(match)]))};
}
export function positionActivity(snapshot,day=exchangeDay(),now=Date.now()){
 const opened=Array.isArray(snapshot?.open_positions)?snapshot.open_positions:Array.isArray(snapshot?.holdings)?snapshot.holdings:[];
 const closed=Array.isArray(snapshot?.closed_trades)?snapshot.closed_trades:Array.isArray(snapshot?.closed_positions)?snapshot.closed_positions:[];
 const available=Boolean(snapshot&&[snapshot.open_positions,snapshot.holdings,snapshot.closed_trades,snapshot.closed_positions].some(Array.isArray));
 const occurred=(row,kind)=>{
  const value=positionEvent(row,kind),date=exchangeDay(value);if(date!==day||!date||date>exchangeDay(now))return false;
  // Session-only dates stay session-only; scheduled signal times never enter this list.
  return /^\d{4}-\d{2}-\d{2}$/.test(String(value))||exitTimestamp(value)<=now;
 };
 const newOpen=unique(opened.filter(row=>occurred(row,'new'))),newClosed=unique(closed.filter(row=>occurred(row,'new'))),dropped=unique(closed.filter(row=>occurred(row,'dropped')));
 const entered=unique([...newClosed,...newOpen]);
 return {day,available,new:entered.length,dropped:dropped.length,newOpen,newClosed,droppedRows:dropped,
  missingEntryDates:unique([...opened,...closed]).filter(row=>!positionEvent(row,'new')).length,
  missingExitDates:closed.filter(row=>!positionEvent(row,'dropped')).length};
}
export function activityRows(activity,focus){
 return focus==='new'?activity.newOpen:focus==='newClosed'?activity.newClosed:focus==='dropped'?activity.droppedRows:[];
}
export const activityView=(focus,openView='open_positions',closedView='closed_trades')=>focus==='new'?openView:closedView;
