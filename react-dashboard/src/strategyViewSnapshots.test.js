import test,{beforeEach,afterEach} from 'node:test';
import assert from 'node:assert/strict';
import {peekStrategyView,readStrategyView,invalidateStrategyViews} from './strategyViewSnapshots.js';

beforeEach(()=>{const saved={};Object.defineProperties(saved,{
 getItem:{value:key=>saved[key]??null,configurable:true},setItem:{value:(key,value)=>{saved[key]=value;}},removeItem:{value:key=>{delete saved[key];}}
});globalThis.localStorage=saved;});
afterEach(()=>{delete globalThis.localStorage;});
const apiFor=fn=>Object.assign(fn,{analysisScope:'lite:account-a'});
const view=version=>({status:'ok',holdings:[{symbol:'A',last_price:version}],watchlist:[],data_through:'2026-12-10'});

test('selected Research views share requests and paint their last observation on returning',async()=>{
 let finish,calls=0;
 const api=apiFor(()=>{calls++;return new Promise(resolve=>{finish=resolve;});});
 const first=readStrategyView(api,'/scanners/cash');
 assert.equal(readStrategyView(api,'/scanners/cash'),first);
 await Promise.resolve();finish(view(1));await first;
 assert.equal(calls,1);
 assert.equal(peekStrategyView(api,'/scanners/cash').holdings[0].last_price,1);
 assert.equal(peekStrategyView(api,'/scanners/cash').data_through,'2026-12-10');
 assert.ok(peekStrategyView(api,'/scanners/cash').client_saved_at);
 await readStrategyView(api,'/scanners/cash');assert.equal(calls,1);
 const refresh=readStrategyView(api,'/scanners/cash',{force:true});await Promise.resolve();
 assert.equal(peekStrategyView(api,'/scanners/cash').holdings[0].last_price,1);
 finish(view(2));await refresh;assert.equal(calls,2);
 assert.equal(peekStrategyView(api,'/scanners/cash').holdings[0].last_price,2);
});

test('cache retention is bounded to three views in memory and storage',async()=>{
 const api=apiFor(async()=>view(1));
 for(let i=0;i<4;i++)await readStrategyView(api,'/scanners/s'+i);
 assert.equal(peekStrategyView(api,'/scanners/s0'),null);
 assert.equal(Object.keys(localStorage).length,3);
 assert.ok(peekStrategyView(api,'/scanners/s3'));
});

test('privilege changes and mutations cannot revive old responses',async()=>{
 let finish;const api=apiFor(()=>new Promise(resolve=>{finish=resolve;}));
 const old=readStrategyView(api,'/scanners/cash');await Promise.resolve();
 api.analysisScope='lite:account-b';assert.equal(peekStrategyView(api,'/scanners/cash'),null);
 finish(view(1));assert.equal(await old,null);
 const pending=readStrategyView(api,'/scanners/cash');await Promise.resolve();
 invalidateStrategyViews(api);finish(view(2));assert.equal(await pending,null);
 assert.equal(peekStrategyView(api,'/scanners/cash'),null);
});

test('only the selected permitted account snapshot is read from storage',()=>{
 const api=apiFor(async()=>view(1)),reads=[];
 localStorage.setItem('strategySnapshot:v1:lite:account-a:scanners/cash',JSON.stringify({saved_at:new Date().toISOString(),data:view(1)}));
 localStorage.setItem('strategySnapshot:v1:lite:account-a:scanners/vcp','malformed unused ledger');
 const original=localStorage.getItem;Object.defineProperty(localStorage,'getItem',{value:key=>{reads.push(key);return original(key);},configurable:true});
 assert.ok(peekStrategyView(api,'/scanners/cash'));
 assert.deepEqual(reads,['strategySnapshot:v1:lite:account-a:scanners/cash']);
 api.analysisScope='lite:account-b';assert.equal(peekStrategyView(api,'/scanners/cash'),null);
});

test('unavailable refreshes keep prior data and detail/export requests are not cached',async()=>{
 let fail=false,calls=0;const api=apiFor(async()=>{calls++;return fail?{status:'unavailable',reason:'offline'}:view(1);});
 await readStrategyView(api,'/scanners/cash');fail=true;
 await assert.rejects(readStrategyView(api,'/scanners/cash',{force:true}),/offline/);
 assert.ok(peekStrategyView(api,'/scanners/cash'));
 await readStrategyView(api,'/scanners/cash/export');await readStrategyView(api,'/scanners/cash/export');
 assert.equal(calls,4);assert.equal(peekStrategyView(api,'/scanners/cash/export'),null);
});
