import {CASH_CANDLE_STOP,leaderDailyStop} from './leaderDailyStop.js';
export function leaderDailyOverlay(rows,selected,instrument){
 const setup=selected?.signal_at_entry||selected;
 if(!rows.length||!setup?.signal_date)return {markers:[],levels:[]};
 const first=instrument==='cash'?setup.signal_date:String(selected.entry_at||setup.signal_date).slice(0,10);
 const start=rows.find(r=>String(r.time).slice(0,10)>=first)?.time,end=rows.at(-1).time;
 const signal=instrument==='cash'?rows.find(r=>String(r.time).slice(0,10)===setup.signal_date):null;
 const values=instrument==='cash'?[['Frozen base high',setup.base_high,'#58a6ff'],['Frozen base low',setup.base_low,'#e3b341'],['Signal EMA21',setup.ema21,'#c9a6ff'],[leaderDailyStop(selected?.stop_rule===CASH_CANDLE_STOP?selected:setup).label,selected?.stop_rule===CASH_CANDLE_STOP?leaderDailyStop(selected).value:setup.stop_rule===CASH_CANDLE_STOP?leaderDailyStop(setup).value:undefined,'#ef5350']]:[['Futures entry',selected.entry_price,'#58a6ff'],['Futures stop',selected.stop_price,'#ef5350']];
 return {markers:signal?[{time:signal.time,text:setup.base_high!=null?'Base breakout signal':'EMA21 reclaim signal',short:false}]:[],
  levels:start&&start!==end?values.filter(([,v])=>typeof v==='number'&&Number.isFinite(v)).map(([label,value,color])=>({label,value,color,start,end})):[]};
}
