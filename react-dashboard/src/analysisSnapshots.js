// Saved display results are scoped to the authenticated account. Source dates
// stay intact; a cached observation is never promoted to a fresh execution quote.
const buckets=new WeakMap(),MAX_ENTRIES=16,MAX_BYTES=3000000,MAX_VALUE=1500000;
const allowed=path=>/^\/(scanners\/relative-strength(?:[/?]|$)|v1\/smart-money\/(overview|signals)(?:[/?]|$)|screeners\/terminal\/(sources|board)(?:[/?]|$))/.test(path);
const completed=path=>/^\/scanners\/relative-strength\/(overview|group-performance|rotation|strength-ranking)$/.test(path);
const canonical=path=>{const u=new URL(path,'http://local');u.searchParams.delete('refresh');if(u.pathname==='/screeners/terminal/board')u.searchParams.delete('version');u.searchParams.sort();return u.pathname+(u.search?'?'+u.searchParams.toString():'');};
const bucket=api=>{if(!buckets.has(api))buckets.set(api,{values:new Map(),pending:new Map(),epoch:0});return buckets.get(api);};
const storeKey=(api,key)=>api.analysisScope?`analysisSnapshot:v1:${api.analysisScope}:${key}`:null;
const storageKeys=()=>typeof localStorage.length==='number'&&typeof localStorage.key==='function'?Array.from({length:localStorage.length},(_,i)=>localStorage.key(i)).filter(Boolean):Object.keys(localStorage);
export const analysisToday=()=>new Intl.DateTimeFormat('en-CA',{timeZone:'Asia/Kolkata',year:'numeric',month:'2-digit',day:'2-digit'}).format(new Date());
function save(api,key,data,savedAt){
 try{const storage=storeKey(api,key);if(!storage)return;const value=JSON.stringify({saved_at:savedAt,data});if(value.length>MAX_VALUE)return;
  localStorage.setItem(storage,value);const prefix=storeKey(api,'');
  const entries=storageKeys().filter(k=>k.startsWith(prefix)).map(k=>{const value=localStorage.getItem(k)||'';let at=0;try{at=Date.parse(JSON.parse(value).saved_at)||0;}catch{}return {key:k,size:value.length,at};}).sort((a,b)=>a.at-b.at);
  let size=entries.reduce((n,e)=>n+e.size,0);while(entries.length>MAX_ENTRIES||size>MAX_BYTES){const old=entries.shift();size-=old.size;localStorage.removeItem(old.key);}
 }catch{} // Storage quota does not prevent the in-memory view from updating.
}
function remember(b,key,entry){entry.size??=JSON.stringify(entry.data).length;b.values.delete(key);b.values.set(key,entry);while(b.values.size>MAX_ENTRIES||[...b.values.values()].reduce((n,e)=>n+e.size,0)>MAX_BYTES)b.values.delete(b.values.keys().next().value);}
function cachedEntry(api,key){
 const b=bucket(api),memory=b.values.get(key);if(memory)return memory;
 try{const storage=storeKey(api,key),saved=storage&&JSON.parse(localStorage.getItem(storage)||'null');if(saved?.data){const entry={data:saved.data,saved_at:saved.saved_at,at:-Infinity};remember(b,key,entry);return entry;}}catch{}
 return null;
}
export function peekAnalysis(api,path,{latest=true,maxAgeMs=86400000,accept=()=>true}={}){
 if(!allowed(path))return null;const key=canonical(path),b=bucket(api);
 const usable=entry=>{const age=Date.now()-Date.parse(entry?.saved_at);return entry?.data&&age>=0&&age<maxAgeMs&&accept(entry.data);};
 const exact=cachedEntry(api,key);if(usable(exact))return {...exact.data,client_saved_at:exact.saved_at};
 const wanted=new URL(key,'http://local');if(!latest||!completed(wanted.pathname)||wanted.searchParams.get('end')!==analysisToday())return null;
 const requested=wanted.searchParams.get('end');wanted.searchParams.delete('end');const view=wanted.toString();let best=null;
 const matches=candidate=>{const u=new URL(candidate,'http://local'),end=u.searchParams.get('end');u.searchParams.delete('end');return end&&end<=requested&&u.toString()===view;};
 const candidates=new Set([...b.values.keys()]);try{const prefix=storeKey(api,'');if(prefix)for(const stored of storageKeys())if(stored.startsWith(prefix))candidates.add(stored.slice(prefix.length));}catch{}
 for(const candidate of candidates){if(!matches(candidate))continue;const entry=cachedEntry(api,candidate),day=entry?.data?.as_of;if(!usable(entry)||!day||day>requested)continue;if(!best||day>best.data.as_of)best=entry;}
 return best?{...best.data,client_saved_at:best.saved_at,client_saved_fallback:true}:null;
}
export function readAnalysis(api,path,{force=false,...options}={}){
 if(!allowed(path))return api(path,options);
 force=force||new URL(path,'http://local').searchParams.get('refresh')==='true';
 const key=canonical(path),b=bucket(api);cachedEntry(api,key);
 const saved=b.values.get(key);if(!force&&saved&&Date.now()-saved.at<5000)return Promise.resolve(saved.data);
 if(b.pending.has(key))return b.pending.get(key);
 const epoch=b.epoch;
 // Cancellation belongs to each consumer. One hidden view cannot cancel a
 // shared request that another visible view needs.
 const {signal,...requestOptions}=options;
 const task=Promise.resolve().then(()=>api(path,requestOptions)).then(data=>{
  if(data?.detail||data?.status==='error')throw Error(data.detail||data.message||'Analysis unavailable');
  if(epoch===b.epoch){
   if(data?.status==='unchanged'){if(saved){remember(b,key,{...saved,at:Date.now()});return saved.data;}return data;}
   const savedAt=new Date().toISOString();remember(b,key,{data,at:Date.now(),saved_at:savedAt});save(api,key,data,savedAt);
  }
  return data;
 }).finally(()=>{if(b.pending.get(key)===task)b.pending.delete(key);});b.pending.set(key,task);return task;
}
export function invalidateAnalysis(api,{persisted=true}={}){const b=bucket(api);b.epoch++;b.values.clear();b.pending.clear();if(persisted)try{const prefix=storeKey(api,'');if(prefix)storageKeys().filter(k=>k.startsWith(prefix)).forEach(k=>localStorage.removeItem(k));}catch{}}
