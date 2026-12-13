// Display labels only. Persisted trade directions and exit codes remain intact.
export function tradeSide(value){
 const side=String(value??'');
 return ({long:'Long',short:'Short'})[side.toLowerCase()]||value;
}
export function tradeExitReason(value){
 const reason=String(value??'').trim(),key=reason.toLowerCase().replaceAll(' ','_');
 return ({atr_trailing_close:'ATR trailing closing stop (cash)',bounce_candle_low_close:'Cash candle-low closing SL',stop:'Stopped',premium_stop:'Stopped',premium_target:'Target',stopped:'Stopped',sl:'Stopped',stop_loss:'Stopped',stop_hit:'Stopped',sl_hit:'Stopped',t1:'Target',t1_hit:'Target',target:'Target',target_1:'Target',target_hit:'Target',replaced:'Closed Manually',manual_exit:'Closed Manually'})[key]||reason.replaceAll('_',' ')||'—';
}
export const POSITION_DETAIL_COLUMNS=['Gross ₹','Gross P&L ₹','Gross P&L (₹)','Cost ₹','Costs ₹','Costs (₹)','Quote time','Held sessions','Monitoring','Execution','Checks'];
export function positionColumnOrder(labels){
 const pnl=label=>!/^gross/i.test(label)&&/(?:p&l|p\/l|^net\s*₹)/i.test(label);
 const closed=labels.some(label=>/^exit\b/i.test(label));
 if(closed||!labels.some(pnl))return labels.map((_,i)=>i);
 const returns=label=>/\breturn(?:\s*%|$)/i.test(label)||/^(?:trade\s*%|change(?:\s*%|$))/i.test(label);
 return [labels.map((_,i)=>i).filter(i=>!returns(labels[i])&&!pnl(labels[i])),labels.map((_,i)=>i).filter(i=>returns(labels[i])),labels.map((_,i)=>i).filter(i=>pnl(labels[i]))].flat();
}
