// Resize on the next animation frame. Writing chart dimensions directly in a
// ResizeObserver callback can trigger observer-loop errors when panes relayout.
export function observeChartSize(container,chart) {
  let frame=null,active=true;
  const resize=()=>{
    frame=null;
    if(active && container.clientWidth>0 && container.clientHeight>0) chart.resize(container.clientWidth,container.clientHeight);
  };
  const observer=new ResizeObserver(()=>{
    if(frame!=null)cancelAnimationFrame(frame);
    frame=requestAnimationFrame(resize);
  });
  observer.observe(container);resize();
  return ()=>{active=false;observer.disconnect();if(frame!=null)cancelAnimationFrame(frame);};
}
