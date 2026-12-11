import {readableStrategySnapshot,strategyLoadError} from './dashboardLoading';
import {useCallback,useEffect,useRef,useState} from 'react';
import {peekStrategyView,readStrategyView} from './strategyViewSnapshots.js';

// Dedicated views share the same requests and last-known data as Home.
export function useStrategySnapshot({path,apiFetch,isLive,snapshot,loadSnapshot,pollMs=60000}){
  const [local,setLocal]=useState(()=>loadSnapshot?null:peekStrategyView(apiFetch,path)),[error,setError]=useState(''),[busy,setBusy]=useState(false);
  const generation=useRef(0);
  const refresh=useCallback(async({force=true}={})=>{
    const current=generation.current;setBusy(true);
    try{
      const result=loadSnapshot?await loadSnapshot(path,{force,priority:10}):await readStrategyView(apiFetch,path,{force});
      if(!result || result.detail || (['error','unavailable'].includes(result.status)&&!readableStrategySnapshot(result)))throw Error(result?.detail||strategyLoadError(result));
      if(generation.current===current){setLocal(result);setError(['error','unavailable'].includes(result.status)?strategyLoadError(result):'');}
      return result;
    }catch(e){if(generation.current===current)setError(e.message);return null;}
    finally{if(generation.current===current)setBusy(false);}
  },[path,apiFetch,loadSnapshot]);
  useEffect(()=>{
    generation.current++;setLocal(loadSnapshot?null:peekStrategyView(apiFetch,path));setError('');refresh({force:false});
    const timer=setInterval(()=>{if(!document.hidden&&(typeof isLive!=='function'||isLive()))refresh();},pollMs);
    return()=>{generation.current++;clearInterval(timer);};
  },[refresh,isLive,pollMs]);
  return {data:snapshot||local,error,setError,busy,refresh};
}
