export function readoutBar(event,candles,volume){
 const bar=event?.seriesData?.get(candles);
 if(!bar||!['open','high','low','close'].every(key=>Number.isFinite(bar[key])))return null;
 return {...bar,volume:event.seriesData.get(volume)?.value};
}
// Coalesce pointer events; no polling, retained history or extra chart instance.
export function bindChartReadout(chart,candles,volume,render,onMove){
 let frame=null,pending=null,disposed=false;
 const move=event=>{onMove?.(event);pending=readoutBar(event,candles,volume);if(frame==null)frame=requestAnimationFrame(()=>{frame=null;if(!disposed)render(pending);});};
 chart.subscribeCrosshairMove(move);
 return()=>{disposed=true;chart.unsubscribeCrosshairMove(move);if(frame!=null)cancelAnimationFrame(frame);};
}
export function readoutTime(time){
 if(time==null)return '—';
 if(typeof time==='object'&&time.year)return `${String(time.day).padStart(2,'0')}/${String(time.month).padStart(2,'0')}/${time.year}`;
 const daily=typeof time==='string'&&/^\d{4}-\d{2}-\d{2}$/.test(time);
 const date=typeof time==='number'?new Date((time-19800)*1000):new Date(time);
 return Number.isFinite(date.getTime())?date.toLocaleString('en-IN',{timeZone:'Asia/Kolkata',day:'2-digit',month:'short',year:'numeric',...(!daily?{hour:'2-digit',minute:'2-digit',hour12:false}:{})}):'—';
}
