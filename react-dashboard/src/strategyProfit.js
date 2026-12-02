import {monthlyMomentumHome} from './homeMonthlyMomentum.js';
import {valuationSummary,valuationTime} from './valuation.js';
const number=value=>value==null||value===''||typeof value==='boolean'||!Number.isFinite(Number(value))?null:Number(value);
export const usesUnhedgedCard=id=>['weeklyOptionBuying','monthlyOptionBuying'].includes(id);
export function strategyCardSnapshot(id,snapshot){
 if(!usesUnhedgedCard(id)||!snapshot)return snapshot;
 const book=snapshot.books?.unhedged;
 if(book)return {...snapshot,...book,client_saved_at:snapshot.client_saved_at};
 // Lightweight Dashboard responses retain variant-tagged open rows, without
 // the full nested ledgers. Never treat a legacy spread book as Unhedged.
 const rows=Array.isArray(snapshot.holdings)?snapshot.holdings:Array.isArray(snapshot.open_positions)?snapshot.open_positions:null;
 if(rows&&(rows.some(row=>row.book_variant)||snapshot.summary?.book_open_counts?.unhedged===0)){
  const opened=rows.filter(row=>row.book_variant==='unhedged');
  return {...snapshot,holdings:opened,open_positions:opened};
 }
 return null;
}
export function profitTotal(rows,keys=['net_pnl','net_pnl_inr','option_net_pnl_inr','futures_pnl_inr','pnl_inr','unhedged_pnl_inr','unrealized_pnl','pnl']){
 const values=rows.map(row=>keys.map(key=>number(row[key])).find(value=>value!==null)??null);
 const result=valuationSummary(values,{stale:rows.some(row=>row.price_stale||row.quote_stale),asOf:valuationTime(rows)});
 return {...result,pnl:result.amount};
}
export function strategyOpenProfitSummary(id,snapshot){
 const unhedged=usesUnhedgedCard(id);
 snapshot=strategyCardSnapshot(id,snapshot);
 const rows=Array.isArray(snapshot?.holdings)?snapshot.holdings:Array.isArray(snapshot?.open_positions)?snapshot.open_positions:null;
 if(!rows)return {pnl:null,priced:0,total:null,stale:false,unhedged};
 // Recorded stale marks remain useful, but are labelled as last observed.
 // Missing prices never become zero; a partial total shows its coverage.
 const total=profitTotal(id==='futuresMomentum'?rows.map(row=>({...row,pnl:monthlyMomentumHome(row).pnl})):rows,
  id==='futuresMomentum'?['pnl']:undefined);
 return {...total,unhedged};
}
export function strategyOpenProfit(id,snapshot){
 return strategyOpenProfitSummary(id,snapshot).pnl;
}
export function sortByProfit(items,profit=item=>item.openPnl){
 return [...items].sort((a,b)=>{
  const left=number(profit(a)),right=number(profit(b));
  return left===null?(right===null?0:1):right===null?-1:right-left;
 });
}
