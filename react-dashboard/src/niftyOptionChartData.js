import {niftyChartBars,executionStamp,NIFTY_CHART_MINUTES} from './niftyEmaChartData.js';
export function pairedNiftyBars(index,option,trade,tf='5m'){
 const premium=niftyChartBars(option),indexMap=new Map(index.map(b=>[b.chartTime,b])),premiumMap=new Map(premium.map(b=>[b.chartTime,b]));
 const step=(NIFTY_CHART_MINUTES[tf]||5)*60000;
 const fills=[];
 for(const [kind,timestamp,price] of [['entry',trade?.entry_time,trade?.entry_price],['exit',trade?.exit_time,trade?.exit_price]]){
  const raw=executionStamp(timestamp);if(!Number.isFinite(raw)||!Number.isFinite(Number(price))||Number(price)<=0)continue;
  const ist=raw+19800000,day=Math.floor(ist/86400000)*86400000,start=day+555*60000;
  const chartTime=Math.floor((start+Math.floor((ist-start)/step)*step)/1000);
  fills.push({kind,time:chartTime,price:Number(price),timestamp});
 }
 const times=[...new Set([...indexMap.keys(),...premiumMap.keys(),...fills.map(f=>f.time)])].sort((a,b)=>a-b);
 const series=map=>times.map(time=>{const b=map.get(time);return b?{time,open:b.open,high:b.high,low:b.low,close:b.close}:{time};});
 const axis=times.map(chartTime=>({chartTime,time:new Date((chartTime-19800)*1000).toISOString()}));
 return {times,axis,index:series(indexMap),option:series(premiumMap),premium,fills};
}
export function synchronizeNiftyCharts(charts){
 let syncing=false;
 const clean=charts.map(chart=>{const onChange=range=>{if(syncing||!range)return;syncing=true;try{for(const other of charts)if(other!==chart)other.timeScale().setVisibleLogicalRange(range);}finally{syncing=false;}};chart.timeScale().subscribeVisibleLogicalRangeChange(onChange);return()=>chart.timeScale().unsubscribeVisibleLogicalRangeChange(onChange);});
 return ()=>clean.forEach(fn=>fn());
}
