import {loadStrategySnapshots,saveStrategySnapshot,readableStrategySnapshot,displayedStrategyResponse,strategyLoadError} from './dashboardLoading.js';

// No prefetch or new timer: only the selected root strategy view is retained.
const buckets=new WeakMap(),MAX_ENTRIES=3,MAX_BYTES=3000000;
const allowed=path=>/^\/scanners\/[^/?]+$/.test(path);
const storage=()=>{try{return globalThis.localStorage;}catch{return null;}};
function bucket(api){
 const scope=api.analysisScope||null;
 let value=buckets.get(api);
 if(!value||value.scope!==scope){value={scope,values:new Map(),pending:new Map()};buckets.set(api,value);}
 return value;
}
function remember(b,path,entry){
 entry.size??=JSON.stringify(entry.data).length;
 b.values.delete(path);b.values.set(path,entry);
 while(b.values.size>MAX_ENTRIES||[...b.values.values()].reduce((n,e)=>n+e.size,0)>MAX_BYTES)b.values.delete(b.values.keys().next().value);
}
export function peekStrategyView(api,path){
 if(!allowed(path))return null;
 const b=bucket(api),entry=b.values.get(path);
 if(entry)return {...entry.data,client_saved_at:entry.savedAt};
 const data=loadStrategySnapshots(storage(),b.scope,[path.slice(1)])[path.slice(1)];
 if(data)remember(b,path,{data,at:-Infinity,savedAt:data.client_saved_at});
 return data||null;
}
export function readStrategyView(api,path,{force=false}={}){
 if(!allowed(path))return api(path);
 const b=bucket(api);peekStrategyView(api,path);
 const prior=b.values.get(path);
 if(!force&&prior&&Date.now()-prior.at<15000)return Promise.resolve(prior.data);
 if(b.pending.has(path))return b.pending.get(path);
 const task=Promise.resolve().then(()=>api(path)).then(result=>{
  // A privilege change or mutation must not revive an older response.
  if(buckets.get(api)!==b||(api.analysisScope||null)!==b.scope)return null;
  if(!readableStrategySnapshot(result)&&['error','unavailable'].includes(result?.status))throw Error(strategyLoadError(result));
  const data=displayedStrategyResponse(prior?.data,result),savedAt=new Date().toISOString();
  if(readableStrategySnapshot(data)){
   remember(b,path,{data,at:Date.now(),savedAt});
   const saved=storage();saveStrategySnapshot(saved,b.scope,path.slice(1),data);
   // Bound persistent copies too; never scan or decode unrelated account data.
   if(saved&&b.scope)try{
    const prefix=`strategySnapshot:v1:${b.scope}:`;
    for(const key of Object.keys(saved))if(key.startsWith(prefix)&&!b.values.has('/'+key.slice(prefix.length)))saved.removeItem(key);
   }catch{}
  }
  return data;
 }).finally(()=>{if(b.pending.get(path)===task)b.pending.delete(path);});
 b.pending.set(path,task);return task;
}
export function invalidateStrategyViews(api){
 const b=buckets.get(api);buckets.delete(api);
 try{const saved=storage(),prefix=`strategySnapshot:v1:${b?.scope||api.analysisScope}:`;
  if(saved)for(const key of Object.keys(saved))if(key.startsWith(prefix))saved.removeItem(key);
 }catch{}
}
