import test from 'node:test';import assert from 'node:assert/strict';
import {readAnalysis,peekAnalysis,invalidateAnalysis} from './analysisSnapshots.js';
test('analysis reads share requests, retain source timestamps, and isolate API users',async()=>{
 let calls=0,resolve;const api=()=>{calls++;return new Promise(r=>resolve=r);};api.analysisScope='a';
 const path='/scanners/relative-strength/overview?universe=fno&end=2026-11-13';
 const first=readAnalysis(api,path),second=readAnalysis(api,path);await Promise.resolve();assert.equal(calls,1);
 resolve({as_of:'2026-11-13',stocks:[{symbol:'A'}]});assert.deepEqual(await first,await second);
 assert.equal(peekAnalysis(api,path).as_of,'2026-11-13');
 assert.equal(peekAnalysis(async()=>{},path),null);
});
test('saved analysis is user scoped and manual refresh bypasses recent cache',async()=>{
 const data=new Map();globalThis.localStorage={getItem:k=>data.get(k)||null,setItem:(k,v)=>data.set(k,v),removeItem:k=>data.delete(k)};
 let calls=0;const api=async()=>({as_of:'2026-11-13',count:++calls});api.analysisScope='user-a';const path='/v1/smart-money/overview';
 await readAnalysis(api,path);await readAnalysis(api,path);assert.equal(calls,1);
 await readAnalysis(api,path+'?refresh=true');assert.equal(calls,2);
 const next=async()=>{};next.analysisScope='user-a';assert.equal(peekAnalysis(next,path).count,2);
 const other=async()=>{};other.analysisScope='user-b';assert.equal(peekAnalysis(other,path),null);
 delete globalThis.localStorage;
});
test('invalidated inflight results do not repopulate the cache',async()=>{
 let resolve;const api=()=>new Promise(r=>resolve=r);const path='/v1/smart-money/signals';const task=readAnalysis(api,path);await Promise.resolve();invalidateAnalysis(api);resolve({rows:[1]});await task;assert.equal(peekAnalysis(api,path),null);
});

function storageFixture(){const values=new Map();return {get length(){return values.size},key:i=>[...values.keys()][i],getItem:k=>values.get(k)||null,setItem:(k,v)=>values.set(k,v),removeItem:k=>values.delete(k),keys:()=>[...values.keys()]};}
test('same-role reload preserves saved views; permission changes still invalidate them',async()=>{
 const storage=storageFixture();globalThis.localStorage=storage;
 const api=async()=>({as_of:'2026-11-30',groups:{industry:[]}});api.analysisScope='same-user';
 const path='/scanners/relative-strength/group-performance?end=2026-12-01&universe=fno';
 await readAnalysis(api,path);invalidateAnalysis(api,{persisted:false});
 assert.equal(peekAnalysis(api,path).as_of,'2026-11-30');
 invalidateAnalysis(api);assert.equal(peekAnalysis(api,path),null);assert.equal(storage.length,0);
 delete globalThis.localStorage;
});
test('Terminal version checks preserve the full saved board and do not collide with other filters',async()=>{
 globalThis.localStorage=storageFixture();let calls=0;const api=async()=>++calls===1?{status:'ok',version:'one',cards:[{source:{id:'vcp'},rows:[{symbol:'A'}]}]}:{status:'unchanged',version:'one'};api.analysisScope='terminal-user';
 const path='/screeners/terminal/board?group=cash&universe=nifty500';
 await readAnalysis(api,path);const value=await readAnalysis(api,path+'&version=one',{force:true});
 assert.equal(value.cards[0].rows[0].symbol,'A');assert.equal(peekAnalysis(api,path).version,'one');
 assert.equal(peekAnalysis(api,path.replace('nifty500','nifty50')),null);
 invalidateAnalysis(api);assert.equal(peekAnalysis(api,path),null);delete globalThis.localStorage;
});
test('saved analysis storage and memory are bounded across filters and large payloads',async()=>{
 const storage=storageFixture();globalThis.localStorage=storage;
 const api=async()=>({rows:['x'.repeat(350000)]});api.analysisScope='bounded';
 for(let i=0;i<20;i++)await readAnalysis(api,'/scanners/relative-strength/overview?universe=fno&end=2026-11-'+String(i+1).padStart(2,'0'));
 assert(storage.length<=8);assert(storage.keys().reduce((n,k)=>n+storage.getItem(k).length,0)<=3000000);
 assert.equal(peekAnalysis(api,'/scanners/relative-strength/overview?universe=fno&end=2026-11-01'),null);
 delete globalThis.localStorage;
});
test('latest saved completed-session preview stays within the same view, universe and benchmark',async()=>{
 const {analysisToday}=await import('./analysisSnapshots.js');const today=analysisToday(),yesterday=new Date(Date.parse(today+'T12:00:00Z')-86400000).toISOString().slice(0,10);
 globalThis.localStorage=storageFixture();const api=async()=>({as_of:yesterday,universe:'fno',benchmark:'nifty500'});api.analysisScope='dates';
 const path='/scanners/relative-strength/rotation?universe=fno&benchmark=nifty500&end='+yesterday;await readAnalysis(api,path);
 const preview=peekAnalysis(api,path.replace(yesterday,today));assert.equal(preview.as_of,yesterday);assert(preview.client_saved_fallback);
 assert.equal(peekAnalysis(api,path.replace(yesterday,today).replace('fno','nifty500')),null);
 assert.equal(peekAnalysis(api,path.replace(yesterday,today).replace('benchmark=nifty500','benchmark=nifty50')),null);
 assert.equal(peekAnalysis(api,path.replace(yesterday,'2020-01-01')),null);delete globalThis.localStorage;
});
test('Today previews reject another session and retain original quote freshness',async()=>{
 globalThis.localStorage=storageFixture();const original={session_date:'2026-12-01',generated_at:'2026-12-01T10:00:00+05:30',fresh_for_seconds:5};
 const api=async()=>original;api.analysisScope='quotes';const path='/scanners/relative-strength/today?universe=fno&benchmark=nifty500&session=2026-12-01';await readAnalysis(api,path);
 const saved=peekAnalysis(api,path,{accept:v=>v.session_date==='2026-12-01'});assert(saved.client_saved_at);assert.equal(saved.generated_at,original.generated_at);assert.equal(saved.fresh_for_seconds,5);
 assert.equal(peekAnalysis(api,path,{accept:v=>v.session_date==='2026-12-02'}),null);delete globalThis.localStorage;
});
