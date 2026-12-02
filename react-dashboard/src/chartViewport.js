import {bookTime,optionBookLatestRange, rebaseOptionBookRange} from './optionBookChart.js';

export function latestChartRange(times,tf,session){
 const day=bookTime(session,'1D');
 const end=day==null?times.length:times.findLastIndex(time=>time<day+86400)+1;
 return ['1D','1W','1M'].includes(tf)?{from:Math.max(0,end-180),to:end+4}:optionBookLatestRange(times,tf,session);
}

// Preserve a manual view using actual times when a year of older bars arrives.
// Automatic refresh follows the latest day until the user pans or zooms.
export function updateChartViewport(chart, previous, times, key, tf,session) {
  if (!times.length) return previous;
  const scale=chart.timeScale(),same=previous?.key===key;
  const latestSession=Math.floor((bookTime(session,'1D')??times.at(-1))/86400);
  const newSession=same&&previous.latestSession!=null&&previous.latestSession!==latestSession;
  const following=!same||newSession||previous.following!==false;
  const range=!following&&rebaseOptionBookRange(previous.range,previous.times,times);
  scale.setVisibleLogicalRange(range||latestChartRange(times,tf,session));
  return {key,times,latestSession,following,range:range||latestChartRange(times,tf,session)};
}

export function observeChartInteraction(host, onInteract) {
  let start=null;
  const press=event=>{start=[event.clientX,event.clientY];};
  const move=event=>{if(start&&event.buttons&&Math.hypot(event.clientX-start[0],event.clientY-start[1])>3)onInteract();};
  const release=()=>{start=null;};
  const events={pointerdown:press,pointermove:move,pointerup:release,pointercancel:release,wheel:onInteract,touchmove:onInteract};
  Object.entries(events).forEach(([event,listener])=>host.addEventListener(event,listener,{passive:true}));
  return ()=>Object.entries(events).forEach(([event,listener])=>host.removeEventListener(event,listener));
}

export {rebaseOptionBookRange};
