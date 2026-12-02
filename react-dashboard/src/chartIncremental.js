// Reconcile immutable chart snapshots without replacing unchanged series data.
const histories=new WeakMap(),markerHistory=new WeakMap();
const timeKey=time=>typeof time==='object'?JSON.stringify(time):String(time);
export function updateChartSeries(series,rows,identity=''){
 if(!series)return 'unavailable';
 if(series._realSeries)return updateChartSeries(series._realSeries,rows,series._dataIdentity??identity);
 const data=rows||[],times=data.map(row=>timeKey(row.time)),hashes=data.map(row=>JSON.stringify(row)),old=histories.get(series);
 const reset=!old||old.identity!==identity||data.length<old.times.length||old.times.some((time,index)=>times[index]!==time)||typeof series.update!=='function';
 if(reset){series.setData(data);histories.set(series,{times,hashes,identity});return 'reset';}
 let changed=0;
 for(let i=0;i<data.length;i++)if(old.hashes[i]!==hashes[i]){
  series.update(data[i],i<old.times.length-1);changed++;
 }
 histories.set(series,{times,hashes,identity});return changed?'updated':'unchanged';
}
export function updateChartMarkers(plugin,markers){
 if(!plugin)return;
 const signature=JSON.stringify(markers||[]);
 if(markerHistory.get(plugin)!==signature){plugin.setMarkers(markers||[]);markerHistory.set(plugin,signature);}
}
export function mergeChartPages(previous,next){
 const byTime=new Map((previous||[]).map(row=>[timeKey(row.time),row]));
 for(const row of next||[])byTime.set(timeKey(row.time),row);
 return [...byTime.values()].sort((a,b)=>typeof a.time==='number'&&typeof b.time==='number'?a.time-b.time:String(a.time).localeCompare(String(b.time)));
}
