import {chartTime, finite} from './chartStudies.js';

export const NIFTY_CHART_MINUTES = {'5m':5, '15m':15, '30m':30, '1h':60,'1D':375};
export const executionStamp = value => {
  const raw=String(value || '');
  return Date.parse(/^\d{4}-\d\d-\d\dT\d\d:\d\d(:\d\d(\.\d+)?)?$/.test(raw) ? raw+'+05:30' : raw);
};

export function niftyChartBars(bars=[]) {
  const byTime=new Map();
  for (const row of bars) {
    const stamp=executionStamp(row.time), prices=['open','high','low','close'].map(key=>finite(row[key]));
    if (!Number.isFinite(stamp) || prices.some(value=>value == null || value<=0)) continue;
    const [open,high,low,close]=prices;
    if (low>Math.min(open,close) || high<Math.max(open,close)) continue;
    const time=new Date(stamp).toISOString();
    byTime.set(stamp,{...row,time,open,high,low,close,ema9:finite(row.ema9),ema21:finite(row.ema21),chartTime:chartTime(time)});
  }
  return [...byTime.values()].sort((a,b)=>a.chartTime-b.chartTime);
}

export function executionBarIndex(bars, timestamp, tf='5m') {
  const stamp=executionStamp(timestamp);
  if (!Number.isFinite(stamp)) return -1;
  return bars.findIndex(row=>{
    const start=executionStamp(row.time), suppliedEnd=executionStamp(row.end_time);
    const end=Number.isFinite(suppliedEnd)?suppliedEnd:start+NIFTY_CHART_MINUTES[tf]*60000;
    return start<=stamp && stamp<end;
  });
}

export function niftyTradeMarkers(bars, trades=[], tf='5m') {
  const markers=[], events=[], missing=[];
  const unique=new Map(trades.map(trade=>[String(trade.id),trade]));
  for (const trade of unique.values()) {
    const legs=[['entry',trade.entry_time,trade.entry_price]];
    if (trade.status==='closed' && trade.exit_time) legs.push(['exit',trade.exit_time,trade.exit_price]);
    for (const [kind,timestamp,premium] of legs) {
      if (!Number.isFinite(executionStamp(timestamp))) continue;
      const index=executionBarIndex(bars,timestamp,tf);
      const event={id:`${trade.id}:${kind}`,tradeId:String(trade.id),kind,timestamp,premium:finite(premium),trade};
      if (index<0) {missing.push(event);continue;}
      const bullish=trade.side==='CE', below=kind==='entry'?bullish:!bullish;
      const text=`${trade.side || ''} ${kind}${finite(premium)!=null ? ' ₹'+Number(premium).toFixed(2) : ''}`;
      markers.push({id:event.id,time:bars[index].chartTime,position:below?'belowBar':'aboveBar',shape:below?'arrowUp':'arrowDown',color:kind==='exit'?'#f4c16b':bullish?'#38d5a9':'#f17f91',text});
      events.push({...event,index,time:bars[index].chartTime});
    }
  }
  markers.sort((a,b)=>a.time-b.time || a.id.localeCompare(b.id));
  return {markers,events,missing};
}

export function niftyTradeRange(bars, trade, tf='5m') {
  if (!bars.length) return null;
  if (!trade) return {from:Math.max(0,bars.length-95),to:bars.length+4};
  const entry=executionBarIndex(bars,trade.entry_time,tf), exit=trade.exit_time?executionBarIndex(bars,trade.exit_time,tf):-1;
  if (entry<0) return {from:Math.max(0,bars.length-95),to:bars.length+4};
  const end=exit>=entry?exit:bars.length-1;
  return {from:Math.max(0,entry-15),to:Math.min(bars.length+4,Math.max(end+12,entry+30))};
}

export function updateNiftyViewport(chart, previous, bars, key, trade, tf='5m') {
  if (!bars.length) return previous;
  const scale=chart.timeScale();
  if (!previous || previous.key!==key) {
    chart.priceScale('right').setAutoScale(true);
    scale.setVisibleLogicalRange(niftyTradeRange(bars,trade,tf));
  } else if (previous.following) scale.scrollToRealTime();
  else if (previous.first!==bars[0].chartTime && previous.timeRange) scale.setVisibleRange(previous.timeRange);
  else if (previous.logicalRange) scale.setVisibleLogicalRange(previous.logicalRange);
  return {key,first:bars[0].chartTime};
}
