import {STRATEGY_BY_ID} from './strategyCatalog.js';
export function strategyChartTimeframe(scanner,row={}){
 const definition=STRATEGY_BY_ID[scanner];
 if(definition?.positions)return definition.chart_timeframe;
 return {'monthly':'1W','1m':'1W','1M':'1W','weekly':'1W','1w':'1W','daily':'1D','1d':'1D','4h':'4h','4 hr':'4h','4hour':'4h','1h':'1h','15m':'15m','5m':'5m'}[String(row?.timeframe||'').toLowerCase()]||'1D';
}

export function strategyChartInstrument(scanner){
 return STRATEGY_BY_ID[scanner]?.chart_instrument||'cash';
}
export const defaultCashHistoryYears=scanner=>STRATEGY_BY_ID[scanner]?.workspace==='futures'?10:1;

// Chart timestamps use IST-shifted seconds. Aggregate display candles only;
// neither execution timestamps nor the engine's signal timeframe is changed.
export function dailyDisplayRows(rows=[]){
 const grouped=new Map();
 for(const b of rows){
  const time=Math.floor(b.time/86400)*86400;
  if(b.open==null){if(!grouped.has(time))grouped.set(time,{time});continue;}
  const previous=grouped.get(time);
  grouped.set(time,previous?.open!=null?{...previous,high:Math.max(previous.high,b.high),low:Math.min(previous.low,b.low),close:b.close,volume:(previous.volume||0)+(b.volume||0),vwap:b.vwap}:{...b,time});
 }
 return [...grouped.values()].sort((a,b)=>a.time-b.time);
}
