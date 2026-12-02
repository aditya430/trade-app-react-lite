import {mergeChartPages} from './chartIncremental.js';

// An archive page that is still preparing is not an exhausted page. Keep its
// frontier retryable instead of permanently marking the cursor as loaded.
export function chartCursorReady(cursor,history={}){
 return !history.pending||!!(history.next_before&&Date.parse(history.next_before)<Date.parse(cursor));
}

export const chartRetryAt=(history={},now=Date.now())=>now+Math.max(0,Number(history.retry_after_seconds)||0)*1000;

export function mergePairedChart(current,value,isOlder,cursor){
 const next={...(isOlder?current:value)};
 for(const field of ['underlying','option','futures'])next[field]=isOlder?mergeChartPages(value[field],current?.[field]):mergeChartPages(current?.[field],value[field]);
 if(value.studies||current?.studies)next.studies={...(isOlder?current?.studies:value.studies),
  rows:isOlder?mergeChartPages(value.studies?.rows,current?.studies?.rows):mergeChartPages(current?.studies?.rows,value.studies?.rows)};
 next.history=mergeChartHistory(current?.history,value.history,isOlder,cursor);
 return next;
}

export function mergeChartHistory(current={},incoming={},older=false,cursor=null){
 if(older){
  const waiting=!!incoming.pending&&!chartCursorReady(cursor,incoming);
  return {...current,...incoming,older_loaded:true,
   available_through:current.available_through||incoming.available_through,
   ...(waiting?{has_older:current.has_older||incoming.has_older,next_before:cursor||current.next_before}:{}),
  };
 }
 return current.older_loaded?{...incoming,...current,pending:incoming.pending,
  available_through:incoming.available_through||current.available_through}:incoming;
}
