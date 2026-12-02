import {useEffect,useRef,useState} from 'react';
import {peekAnalysis,readAnalysis} from './analysisSnapshots.js';
import {startChartPolling} from './chartPolling.js';

// One visible view owns one refresh timer. Saved data paints before validation;
// background checks share the existing request/cache rather than preloading tabs.
export default function useAnalysisView(api,path,{refreshKey=0,isLive,pollMs=60000,pendingMs=15000,refreshParam=true,peekOptions}={}){
 const options=useRef(peekOptions);options.current=peekOptions;
 const [state,setState]=useState(()=>({api,path,value:peekAnalysis(api,path,peekOptions),busy:false,error:''}));
 const manual=useRef(0),reload=useRef(null);
 useEffect(()=>{
  let active=true,pending=false,last=0,started=false,reading=false,firstForce=refreshKey>manual.current;
  manual.current=refreshKey;const controller=new AbortController();
  setState(previous=>({api,path,value:previous.api===api&&previous.path===path?previous.value:peekAnalysis(api,path,options.current),busy:false,error:''}));
  const load=async(force=false)=>{
   if(!active||reading)return;reading=true;started=true;setState(previous=>({...previous,busy:true,error:''}));
   const target=force&&refreshParam?path+(path.includes('?')?'&':'?')+'refresh=true':path;
   try{const value=await readAnalysis(api,target,{force,signal:controller.signal});pending=['refreshing','waiting'].includes(value.history_refresh?.status);
    if(active)setState({api,path,value,busy:false,error:''});
   }catch(error){if(active&&error.name!=='AbortError')setState(previous=>({...previous,busy:false,error:error.message}));}
   finally{reading=false;last=Date.now();}
  };
  const market=()=>typeof isLive==='function'?isLive():!!isLive;
  const due=()=>!document.hidden&&(!started||((pending||market())&&Date.now()-last>=(pending?pendingMs:pollMs)));
  const run=()=>{const force=firstForce;firstForce=false;return load(force);};
  const stop=startChartPolling(run,{intervalMs:Math.min(pollMs,pendingMs),shouldPoll:due,immediate:!document.hidden});
  const visible=()=>{if(due())void run();};document.addEventListener('visibilitychange',visible);
  reload.current=()=>load(true);
  return()=>{active=false;controller.abort();stop();document.removeEventListener('visibilitychange',visible);reload.current=null;};
 },[api,path,refreshKey,isLive,pollMs,pendingMs,refreshParam]);
 const current=state.api===api&&state.path===path?state:null;
 return {data:current?.value||null,busy:current?.busy||false,error:current?.error||'',reload:()=>reload.current?.(),setError:error=>setState(previous=>({...previous,error}))};
}
