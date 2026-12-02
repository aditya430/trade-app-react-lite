import {useEffect,useRef,useState} from 'react';
import {startChartPolling} from './chartPolling.js';
import {chartCursorReady,chartRetryAt,mergePairedChart} from './chartHistoryPaging.js';

// Each paired chart retains its already loaded prefix across live refreshes.
export function usePagedChart({apiFetch,path,key,isLive,closed=false,intervalMs=30000,allowOlder=true,mergeResponse=mergePairedChart,refreshKey}){
 const [data,setData]=useState(null),[error,setError]=useState(''),[loading,setLoading]=useState(false),older=useRef(null);
 useEffect(()=>{
  let active=true,current=null,busy=false,pending=false,olderPending=false,lastLoad=0,retryAt=0;
  const controller=new AbortController(),cursors=new Set();setData(null);setError('');
  const merge=(value,isOlder,cursor=null)=>{
   const next=mergeResponse(current,value,isOlder,cursor);
   current={...next,key};setData(current);
  };
  const load=async()=>{
   if(busy)return;busy=true;setLoading(true);
   try{const value=await apiFetch(path,{signal:controller.signal});if(value.detail)throw Error(value.detail);if(active){pending=!!value.history?.pending;retryAt=chartRetryAt(value.history);lastLoad=Date.now();merge(value,false);setError('');}}
   catch(e){if(active&&e.name!=='AbortError')setError(e.message);}finally{busy=false;if(active)setLoading(false);}
  };
  older.current=async()=>{
   const cursor=current?.history?.next_before;
   if(busy||Date.now()<retryAt||!allowOlder||current?.preview_only||!current?.history?.has_older||!cursor||cursors.has(cursor))return;
   busy=true;
   try{const value=await apiFetch(`${path}&before=${encodeURIComponent(cursor)}`,{signal:controller.signal});if(value.detail)throw Error(value.detail);if(active){retryAt=chartRetryAt(value.history);olderPending=!!value.history?.pending&&!chartCursorReady(cursor,value.history);merge(value,true,cursor);if(!olderPending)cursors.add(cursor);}}
   catch(e){if(active&&e.name!=='AbortError')setError(e.message);}finally{busy=false;}
  };
  const stop=path?startChartPolling(()=>olderPending?older.current?.():load(),{intervalMs:2000,shouldPoll:()=>document.visibilityState==='visible'&&Date.now()>=retryAt&&(olderPending||pending||(!closed&&Date.now()-lastLoad>=intervalMs&&(typeof isLive!=='function'||isLive())))}):()=>{};
  return()=>{active=false;controller.abort();stop();older.current=null;};
 },[apiFetch,path,key,isLive,closed,intervalMs,allowOlder,mergeResponse,refreshKey]);
 return {data,error,loading,loadOlder:()=>older.current?.()};
}
