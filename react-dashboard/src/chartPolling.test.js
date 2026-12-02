import test from 'node:test';
import assert from 'node:assert/strict';
import {startChartPolling} from './chartPolling.js';
const settle=()=>new Promise(resolve=>setImmediate(resolve));
test('a hidden chart pauses requests and resumes without remounting',async()=>{
  let visible=true,calls=0,tick,cleared=false;
  const stop=startChartPolling(async()=>{calls++;},{intervalMs:15000,shouldPoll:()=>visible,setTimer:fn=>{tick=fn;return 1;},clearTimer:()=>{cleared=true;}});
  await settle();assert.equal(calls,1);visible=false;tick();await settle();assert.equal(calls,1);
  visible=true;tick();await settle();assert.equal(calls,2);stop();tick();await settle();assert.equal(calls,2);assert.equal(cleared,true);
});
test('slow requests never overlap across polling ticks',async()=>{
  let tick,calls=0,resolve;
  const stop=startChartPolling(()=>{calls++;return new Promise(done=>{resolve=done;});},{intervalMs:15000,shouldPoll:()=>true,setTimer:fn=>{tick=fn;return 1;},clearTimer:()=>{}});
  tick();tick();assert.equal(calls,1);resolve();await settle();tick();assert.equal(calls,2);resolve();stop();
});

test('a restored hidden view can defer its initial request until visibility permits it',async()=>{
 let tick,calls=0;const stop=startChartPolling(async()=>{calls++},{intervalMs:15000,shouldPoll:()=>true,immediate:false,setTimer:fn=>{tick=fn;return 1},clearTimer:()=>{}});
 await settle();assert.equal(calls,0);tick();await settle();assert.equal(calls,1);stop();
});
