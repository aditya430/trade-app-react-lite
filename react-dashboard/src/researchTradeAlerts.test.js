import test from 'node:test';
import assert from 'node:assert/strict';
import {currentTradeAlerts,readTradeAlertState,saveTradeAlertState,tradeAlertStorageKey,unseenTradeAlerts,tradeAlertTime} from './researchTradeAlerts.js';
const start='2026-12-13T18:30:00Z',reset='2026-12-20T18:30:00Z',now=Date.parse('2026-12-16T06:00:00Z');
test('only unseen entries after the quiet baseline are eligible',()=>{
 const data={week_start:start,reset_at:reset,events:[{id:'old',sort_at:'2026-12-16T04:00:00Z'},{id:'fresh',sort_at:'2026-12-16T05:30:00Z'}]};
 assert.deepEqual(unseenTradeAlerts(data,null,now),[]);
 const state={week_start:start,after:'2026-12-16T05:00:00Z',seen:[]};
 assert.deepEqual(unseenTradeAlerts(data,state,now).map(r=>r.id),['fresh']);
 assert.deepEqual(unseenTradeAlerts(data,{...state,seen:['fresh']},now),[]);
 assert.deepEqual(unseenTradeAlerts(data,state,Date.parse(reset)),[]);
 assert.equal(currentTradeAlerts(data,Date.parse(reset)),null);
});
test('seen state is bounded and isolated per login/access scope, without storing trades',()=>{
 const values=new Map(),storage={getItem:k=>values.get(k)||null,setItem:(k,v)=>values.set(k,v)};
 const key=tradeAlertStorageKey('main:user:scope');
 saveTradeAlertState(storage,key,{after:start,week_start:start,seen:Array.from({length:3000},(_,i)=>String(i))});
 assert.equal(readTradeAlertState(storage,key).seen.length,2000);
 assert.equal(readTradeAlertState(storage,tradeAlertStorageKey('another:user')),null);
 values.set(key,'bad json');assert.equal(readTradeAlertState(storage,key),null);
});
test('date-only entry evidence is shown without an invented time',()=>{
 assert.doesNotMatch(tradeAlertTime('2026-12-14'),/00:00|05:30/);
 assert.match(tradeAlertTime('2026-12-14T04:00:00Z'),/9:30|09:30/);
});
test('cached Index notices disappear from the popup and history; other workspaces remain',()=>{
 const data={week_start:start,reset_at:reset,total:4,events:[
  {id:'index',segment:'index',scanner_id:'unknown-index',sort_at:'2026-12-16T05:30:00Z'},
  {id:'legacy-index',scanner_id:'index003',sort_at:'2026-12-16T05:30:00Z'},
  {id:'cash',segment:'cash',scanner_id:'cash',sort_at:'2026-12-16T05:30:00Z'},
  {id:'option',segment:'options',scanner_id:'niftyEmaOtm',sort_at:'2026-12-16T05:30:00Z'},
 ]};
 const visible=currentTradeAlerts(data,now);
 assert.deepEqual(visible.events.map(e=>e.id),['cash','option']);assert.equal(visible.total,2);
 assert.deepEqual(unseenTradeAlerts(data,{week_start:start,after:start,seen:[]},now).map(e=>e.id),['cash','option']);
 assert.equal(data.events.length,4);
});
