// Bound the full request, including body decoding. Aborting a browser request
// does not prove that a server transaction failed; retain its retry identifier.
export function correctionRequestId(){
 return globalThis.crypto.randomUUID?.()||'xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx'.replace(/[xy]/g,c=>{
  const r=globalThis.crypto.getRandomValues(new Uint8Array(1))[0]%16;
  return (c==='x'?r:(r&3)|8).toString(16);
 });
}

export async function accountingRequest(apiFetch,path,options={},timeoutMs=15000){
 const controller=new AbortController();let timer;
 const writing=(options.method||'GET').toUpperCase()!=='GET';
 const timeout=new Promise((_,reject)=>{
  timer=setTimeout(()=>{
   reject(new Error(writing?'Save response timed out. Reload saved values before retrying; the correction may already have completed.':'Loading saved values timed out. Please retry.'));
   controller.abort();
  },timeoutMs);
 });
 try{return await Promise.race([Promise.resolve().then(()=>apiFetch(path,{...options,signal:controller.signal})),timeout]);}
 finally{clearTimeout(timer);}
}
