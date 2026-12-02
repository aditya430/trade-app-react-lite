import test from 'node:test';
import assert from 'node:assert/strict';
import {latestChartRange,updateChartViewport,observeChartInteraction} from './chartViewport.js';
const times=[...Array(4)].flatMap((_,day)=>Array.from({length:75},(_,i)=>Date.UTC(2026,10,12+day,9,15)/1000+i*300));
test('intraday default shows the latest available day with the full year retained',()=>{
 const range=latestChartRange(times,'5m');assert.ok(range.from>=224&&range.from<225);assert.ok(range.to>299);
 assert.deepEqual(latestChartRange(times,'1D'),{from:120,to:304});
});
test('a new exchange day returns to latest rather than retaining yesterday after a pan',()=>{
 let applied;const chart={timeScale:()=>({setVisibleLogicalRange:r=>applied=r})};
 const previous=updateChartViewport(chart,null,times,'same','5m');
 const next=[...times,times.at(-1)+86400];
 const result=updateChartViewport(chart,{...previous,following:false,range:{from:0,to:50}},next,'same','5m');
 assert.equal(result.following,true);assert.ok(applied.from>=times.length-1);
});
test('a crosshair click does not disable following; an actual drag or wheel does',()=>{
 const events={};let count=0;
 const stop=observeChartInteraction({addEventListener:(key,fn)=>events[key]=fn,removeEventListener:key=>delete events[key]},()=>count++);
 events.pointerdown({clientX:10,clientY:10});events.pointerup({});assert.equal(count,0);
 events.pointerdown({clientX:10,clientY:10});events.pointermove({clientX:20,clientY:10,buttons:1});assert.equal(count,1);
 events.wheel({});assert.equal(count,2);stop();assert.deepEqual(events,{});
});
test('an execution anchor beyond the market-data session cannot select a future day',()=>{
 const withFuture=[...times,times.at(-1)+10*86400];
 const session=new Date((times.at(-1)-19800)*1000).toISOString();
 const range=latestChartRange(withFuture,'5m',session);
 assert.equal(range.from,224.5);assert.equal(range.to,303);
 const daily=latestChartRange(withFuture,'1D',session);assert.equal(daily.to,304);
});
test('appending and prepending history follows latest until the user pans, then preserves actual time anchors',()=>{
 let applied;const chart={timeScale:()=>({setVisibleLogicalRange:r=>applied=r})};
 let previous=updateChartViewport(chart,null,times,'A:5m','5m');
 assert.equal(previous.following,true);
 const more=[times[0]-300,...times,times.at(-1)+300];
 previous=updateChartViewport(chart,{...previous,following:false,range:{from:80,to:120}},more,'A:5m','5m');
 assert.deepEqual(applied,{from:81,to:121});
 previous=updateChartViewport(chart,previous,more,'B:5m','5m');assert.equal(previous.following,true);assert.ok(applied.to>300);
});
