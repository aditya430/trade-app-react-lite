export const CASH_CANDLE_STOP='cash_candle_low_close_v1';
export function leaderDailyStop(row){
 const closing=row?.stop_rule===CASH_CANDLE_STOP;
 const raw=closing?row?.cash_stop_price:row?.stop_price;
 const value=raw!=null&&raw!==''&&Number.isFinite(Number(raw))&&Number(raw)>0?Number(raw):null;
 const date=closing?row?.stop_anchor?.date:null;
 const label=closing?'Closing SL — cash':'SL — futures';
 const note=closing?`Completed daily cash close strictly below the frozen ${date||'qualifying'} candle low. Intraday breaches do not exit; the actual fill uses the held futures contract. No 6% backup applies.`:'Recorded futures protective stop; this trade retains its frozen exit rules.';
 return {closing,value,date,label,note};
}
export function leaderDailySelection(row){
 if(!row)return row;
 const stop=leaderDailyStop(row);
 return {...row,setup_id:row.trade_id||row.setup_id,entryDate:row.entry_at,entryPrice:row.entry_price,
  exitDate:row.exit_at,exitPrice:row.exit_price,stopPrice:stop.closing?undefined:row.stop_price,side:'long',
  _viewStop:stop.value??NaN,_viewStopLabel:stop.label,_viewStopNote:stop.note};
}
