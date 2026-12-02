// Keep the timer alive while a chart is hidden, but do not fetch. A stable
// visibility gate can then resume polling without remounting or refitting it.
export function startChartPolling(load,{intervalMs,shouldPoll,setTimer=setInterval,clearTimer=clearInterval,immediate=true}){
  let stopped=false,busy=false;
  const run=async()=>{
    if(stopped||busy)return;
    busy=true;
    try{await load();}finally{busy=false;}
  };
  const tick=()=>{if(!stopped&&shouldPoll())void run().catch(()=>{});};
  if(immediate)void run().catch(()=>{});
  const timer=setTimer(tick,intervalMs);
  return()=>{stopped=true;clearTimer(timer);};
}
