import {leaderDailyStop,CASH_CANDLE_STOP} from './leaderDailyStop.js';
import {STRATEGY_BY_ID} from './strategyCatalog.js';
import {monthlyMomentumHome} from './homeMonthlyMomentum.js';
const first=(row,keys)=>{for(const key of keys)if(row[key]!=null&&row[key]!=='')return row[key];return null;};
// Explicit instrument adapters. Unknown execution prices never fall back to cash.
export function presentedTrade(row,scanner){
 if(!row)return row;
 scanner=row._scannerId||scanner;
 const meta=STRATEGY_BY_ID[scanner];if(!meta?.positions)return row;
 if(row.stop_rule===CASH_CANDLE_STOP){const stop=leaderDailyStop(row);row={...row,_viewStop:stop.value??NaN,_viewStopLabel:stop.label,_viewStopNote:stop.note};}
 const kind=meta.execution_instrument;
 const legacyFuture=['index003','futuresIndexPnf','fnoLeadership','ibrScanner','breakoutScanner'].includes(scanner);
 let entry,mark;
 if(scanner==='futuresMomentum'){({entry,ltp:mark}=monthlyMomentumHome(row));}
 else if(kind==='futures'){
  entry=first(row,legacyFuture?['futures_entry_price']:['entry_price','futures_entry_price']);
  mark=first(row,legacyFuture?['futures_ltp','futures_last_price']:['ltp','last_price','futures_ltp']);
 }else if(kind==='option'){
  entry=first(row,['option_entry_price','entry_price']);mark=first(row,['option_bid','bid','option_ltp','ltp']);
  // Multi-leg books have no meaningful single premium entry or quote.
  if(row.legs?.length>1){entry=null;mark=null;}
 }else{entry=first(row,['entry_price','cash_entry_price','Price']);mark=first(row,['last_price','ltp','cmp']);}
 return {...row,_viewEntry:row._viewEntry??entry??NaN,_viewLtp:row._viewLtp??mark??NaN,
  _viewEntryLabel:row._viewEntryLabel||`${kind==='option'?'Premium':kind==='futures'?'Futures':'Cash'} entry`,
  _viewLtpLabel:row._viewLtpLabel||`${kind==='option'?'Premium bid / mark':kind==='futures'?'Futures last price':'Cash last price'}`};
}
