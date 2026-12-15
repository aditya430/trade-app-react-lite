import test from 'node:test';
import assert from 'node:assert/strict';
import {currentTradeAlerts,readTradeAlertState,saveTradeAlertState,tradeAlertStorageKey,unseenTradeAlerts,tradeAlertTime,tradeAlertWeekStart} from './researchTradeAlerts.js';
const start='2026-12-13T18:30:00Z',reset='2026-12-20T18:30:00Z',now=Date.parse('2026-12-16T06:00:00Z');
test('first visit and legacy baselines show this week’s entries, never prior-week holdings',()=>{
 const data={week_start:start,reset_at:reset,events:[{id:'old',sort_at:'2026-12-12T04:00:00Z'},{id:'monday',sort_at:start},{id:'fresh',sort_at:'2026-12-16T05:30:00Z'},{id:'future',sort_at:'2026-12-16T07:00:00Z'}]};
 assert.deepEqual(unseenTradeAlerts(data,null,now).map(r=>r.id),['monday','fresh']);
 const state={week_start:start,after:'2026-12-16T05:45:00Z',seen:[]};
 assert.deepEqual(unseenTradeAlerts(data,state,now).map(r=>r.id),['monday','fresh']);
 assert.deepEqual(unseenTradeAlerts(data,{...state,seen:['fresh']},now).map(r=>r.id),['monday']);
 assert.deepEqual(unseenTradeAlerts(data,{week_start:'2026-12-06T18:30:00Z',seen:['monday','fresh']},now).map(r=>r.id),['monday','fresh']);
 assert.deepEqual(unseenTradeAlerts(data,state,Date.parse(reset)),[]);
 assert.equal(currentTradeAlerts(data,Date.parse(reset)),null);
});
test('the request starts at Monday midnight IST across UTC, month and year boundaries',()=>{
 for(const [date,expected] of [
  ['2026-12-13T18:29:59Z','2026-12-06T18:30:00.000Z'],
  ['2026-12-13T18:30:00Z','2026-12-13T18:30:00.000Z'],
  ['2026-12-16T06:00:00Z','2026-12-13T18:30:00.000Z'],
  ['2027-01-01T06:00:00Z','2026-12-27T18:30:00.000Z'],
 ])assert.equal(tradeAlertWeekStart(Date.parse(date)),expected);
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

test('closed trades are excluded while partially open positions remain visible',()=>{
 const data={week_start:start,reset_at:reset,total:3,events:[
  {id:'open',status:'Open',sort_at:'2026-12-16T05:30:00Z'},
  {id:'partial',status:'T1_hit',sort_at:'2026-12-16T05:30:00Z'},
  {id:'closed',status:' closed ',sort_at:'2026-12-16T05:30:00Z'},
 ]};
 const active=currentTradeAlerts(data,now);
 assert.deepEqual(active.events.map(e=>e.id),['open','partial']);assert.equal(active.total,2);
 assert.deepEqual(unseenTradeAlerts(data,null,now).map(e=>e.id),['open','partial']);
 const refreshed=currentTradeAlerts({...data,total:1,events:[data.events[1]]},now);
 assert.equal(refreshed.total,1);assert.deepEqual(refreshed.events.map(e=>e.id),['partial']);
});

test('retired monthly spreads and weekly Existing Rules cannot reappear from older responses',()=>{
 const events=[
  {id:'spread',scanner_id:'monthlyOptionBuying',book:'original',side:'BULL CALL SPREAD'},
  {id:'existing',scanner_id:'weeklyOptionBuying',book:'original',side:'BULLISH'},
  {id:'unknown',scanner_id:'monthlyOptionBuying',side:'BULL CALL SPREAD'},
  {id:'monthly',scanner_id:'monthlyOptionBuying',book:'unhedged',side:'LONG CE'},
  {id:'weekly',scanner_id:'weeklyOptionBuying',book:'unhedged',side:'BULLISH'},
  {id:'selling',scanner_id:'monthlyOptionSelling',side:'SHORT PUT'},
 ].map(event=>({...event,sort_at:'2026-12-16T05:30:00Z'}));
 const data={week_start:start,reset_at:reset,total:events.length,events};
 const visible=currentTradeAlerts(data,now);
 assert.deepEqual(visible.events.map(e=>e.id),['monthly','weekly','selling']);assert.equal(visible.total,3);
 assert.deepEqual(unseenTradeAlerts(data,null,now).map(e=>e.id),['monthly','weekly','selling']);
 assert.equal(data.events[0].side,'BULL CALL SPREAD'); // Never disguise a stored spread as a single call.
});
