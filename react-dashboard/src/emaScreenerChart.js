import {ema,chartTime} from './chartStudies.js';
export const EMA_PERIODS=[10,20,50];
export const EMA_COLORS={10:'#38bdf8',20:'#f59e0b',50:'#a855f7'};
const positive=value=>typeof value==='number'&&Number.isFinite(value)&&value>0;
const dayOf=row=>{const stamp=chartTime(row?.time);return Number.isFinite(stamp)?new Date(stamp*1000).toISOString().slice(0,10):null;};
export function emaOverlayPoints(rows,period,readings={},signalPrice){
 if(!EMA_PERIODS.includes(period)||!rows.length)return [];
 const signalDay=readings['Signal date'],intraday=readings['Signal basis']==='Intraday snapshot';
 const signalIndex=signalDay?rows.findIndex(r=>dayOf(r)===signalDay):-1;
 // The live scanner updates the prior completed daily EMA ONCE with today's
 // observation. Keep its 251 completed seed bars, then append today's candle;
 // slicing the last 251 after appending would silently change that seed.
 const boundary=signalIndex>=0?signalIndex+(intraday?0:1):rows.length;
 const start=Math.max(0,boundary-251),base=rows.slice(start,boundary);
 if(base.some(r=>!positive(r.close)))return [];
 const saved=readings[`EMA ${period}`],alpha=2/(period+1);
 // Recover the actual prior daily EMA from the recorded observation. Updating
 // it with the chart's later close must not pin the line to a stale signal.
 const anchored=intraday&&signalIndex>0&&positive(saved)&&positive(signalPrice);
 if(base.length<period*5+(intraday?0:1)&&!anchored)return [];
 const values=base.length>=period*5?ema(base.map(r=>r.close),period):[];
 const points=base.flatMap((r,i)=>values[i]==null?[]:[{time:chartTime(r.time),value:values[i]}]);
 let previous=values.at(-1);
 if(anchored){
  previous=(saved-alpha*signalPrice)/(1-alpha);
  if(!positive(previous))return [];
  // It is a calculation seed, not a manufactured historical chart point.
  // Missing prior candles must never attach this value to an older session.
 }
 if(!positive(previous))return [];
 for(const bar of rows.slice(boundary)){
  if(!positive(bar.close))return [];
  previous+=(bar.close-previous)*alpha;
  points.push({time:chartTime(bar.time),value:previous});
 }
 return points;
}
export function emaChartSummary(rows,row,overlays){
 const last=rows.at(-1),w=row?.watchlist||{},price=last?.close;
 const values=EMA_PERIODS.flatMap(period=>{
  if(!Object.hasOwn(overlays,period))return [];
  const point=overlays[period]?.at(-1),value=point?.time===chartTime(last?.time)?point.value:null;
  const state=!positive(value)||!positive(price)?'Unavailable':Math.abs(price-value)<value*1e-12?'At':price<value?'Below':'Above';
  return [{period,value,state}];
 });
 const failed=values.filter(({period,state})=>state==='Below'&&/bounce/i.test(w[`EMA ${period} state`]||w['EMA matches']?.split(' · ').find(label=>new RegExp(`(?:EMA )?${period}\\b`).test(label))||''));
 return {price,day:dayOf(last),values,failed:failed.map(v=>v.period),snapshot:!!last?.signal_snapshot,provisional:!!last?.provisional};
}
export function emaChartRows(rows,row,tf){
 const w=row?.watchlist,day=w?.['Signal date'];
 if(tf!=='1D'||w?.['Signal basis']!=='Intraday snapshot'||!day||!rows.length)return rows;
 const lastDay=new Date(chartTime(rows.at(-1).time)*1000).toISOString().slice(0,10);
 if(lastDay>day||lastDay===day&&rows.at(-1).completed)return rows;
 const observed=Date.parse(w['Observed at']),loaded=Date.parse(rows.at(-1).observed_at);
 // Sparse live minutes may be older than the scanner's actual quote. A final
 // daily candle or a newer timed observation wins; a stale partial bar doesn't.
 if(lastDay===day&&(!rows.at(-1).provisional||!Number.isFinite(observed)||Number.isFinite(loaded)&&loaded>=observed))return rows;
 const open=w['Day open'],high=w['Day high'],low=w['Day low'],close=row.price;
 if(![open,high,low,close].every(v=>typeof v==='number'&&Number.isFinite(v)&&v>0)||!(low<=close&&close<=high&&low<=open&&open<=high))return rows;
 const snapshot={time:lastDay===day?rows.at(-1).time:day+'T09:15:00+05:30',open,high,low,close,provisional:true,signal_snapshot:true,observed_at:w['Observed at']};
 return [...(lastDay===day?rows.slice(0,-1):rows),snapshot];
}
