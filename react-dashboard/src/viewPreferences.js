import {cleanViews,readViews,writeViews,readPendingViews,writePendingViews} from './workspaceViews.js';

// One store per authenticated account. Serial PATCHes prevent a slow older
// choice from overwriting a newer choice; hydration never overwrites local edits.
export function createViewPreferences({userId,storage,request}){
  let views=readViews(storage,userId),error='',saving=false,disposed=false,loading=false,inFlight=null;
  let snapshot={views,error,saving};
  const listeners=new Set(),queue=new Map(Object.entries(readPendingViews(storage,userId))),touched=new Set(queue.keys());
  const publish=()=>{if(disposed)return;writeViews(storage,userId,views);writePendingViews(storage,userId,{...(inFlight?{[inFlight.workspace]:inFlight.view}:{}),...Object.fromEntries(queue)});snapshot={views,error,saving};listeners.forEach(fn=>fn());};
  async function flush(){
    if(saving||disposed||!queue.size)return;
    saving=true;error='';publish();
    while(queue.size&&!disposed){
      const [workspace,view]=queue.entries().next().value;queue.delete(workspace);
      inFlight={workspace,view};publish();
      try{await request('/me/ui-preferences',{method:'PATCH',headers:{'Content-Type':'application/json'},body:JSON.stringify({workspace,view}),invalidateSnapshots:false});}
      catch{
        if(!queue.has(workspace))queue.set(workspace,view);
        error='View saved on this device only. Account sync failed.';
        inFlight=null;
        break;
      }
      inFlight=null;
    }
    saving=false;publish();
  }
  async function load(){
    if(disposed||loading||userId==null)return;
    loading=true;
    try{
      const data=await request('/me/ui-preferences');
      if(disposed)return;
      const local=Object.fromEntries([...touched].map(ws=>[ws,views[ws]]));
      views={...views,...cleanViews(data.workspace_views),...local};error='';publish();
      if(queue.size)void flush();
    }catch{if(!disposed){error='Account views unavailable; using this device’s saved views.';publish();}}
    finally{loading=false;}
  }
  return {
    subscribe(fn){listeners.add(fn);return()=>listeners.delete(fn);},
    getSnapshot:()=>snapshot,
    load,
    choose(workspace,view){
      if(disposed||userId==null||cleanViews({[workspace]:view})[workspace]!==view)return;
      views={...views,[workspace]:view};touched.add(workspace);queue.set(workspace,view);publish();void flush();
    },
    retry:()=>queue.size?flush():load(),
    dispose(){disposed=true;listeners.clear();queue.clear();},
  };
}
