export const CASH_CANDLE_STOP='cash_candle_low_close_v1';
export const CASH_ATR_TRAIL='cash_atr_2r_close_v1';
export function leaderDailyStop(row){
 const closing=row?.stop_rule===CASH_CANDLE_STOP,trailing=closing&&row?.trailing_rule===CASH_ATR_TRAIL,active=trailing&&!!row?.trailing_state?.active;
 const raw=closing?(trailing?(active?row?.cash_trailing_stop_price:row?.cash_trailing_stop_price??row?.cash_stop_price):row?.cash_stop_price):row?.stop_price;
 const value=raw!=null&&raw!==''&&Number.isFinite(Number(raw))&&Number(raw)>0?Number(raw):null;
 const date=closing?(active?row?.trailing_stop_session:row?.stop_anchor?.date):null;
 const label=active?'Trailing closing SL — cash':closing?'Closing SL — cash':'SL — futures';
 const initial=row?.cash_stop_price,activation=trailing&&Number(row?.initial_risk_cash)>0?Number(row.cash_entry_reference)+Number(row.trail_activation_r)*Number(row.initial_risk_cash):null;
 const note=trailing?`Initial qualifying candle low ${initial??'unavailable'}. Full-position trailing activates after a completed cash close at +${row.trail_activation_r??2}R${activation!=null?` (${activation.toFixed(2)})`:''}; thereafter max(previous stop, cash entry reference, highest completed cash close minus ${row.trail_atr_multiple??2.5} × ATR${row.trail_atr_period??14}). Updated after the close for subsequent sessions; never lowered. Completed close below the previously published level only. Existing EMA exit remains active. Cash entry reference is not guaranteed net breakeven.${row.trailing_unavailable_reason?' '+row.trailing_unavailable_reason:''}${row.trailing_data_pending?' '+row.trailing_data_pending:''}`:closing?`Completed daily cash close strictly below the frozen ${date||'qualifying'} candle low. Intraday breaches do not exit; the actual fill uses the held futures contract. No 6% backup applies.`:'Recorded futures protective stop; this trade retains its frozen exit rules.';
 return {closing,trailing,active,value,date,label,note,initial,activation};
}
export function leaderDailySelection(row){
 if(!row)return row;
 const stop=leaderDailyStop(row);
 return {...row,setup_id:row.trade_id||row.setup_id,entryDate:row.entry_at,entryPrice:row.entry_price,
  exitDate:row.exit_at,exitPrice:row.exit_price,stopPrice:stop.closing?undefined:row.stop_price,side:'long',
  _viewStop:stop.value??NaN,_viewStopLabel:stop.label,_viewStopNote:stop.note};
}
